import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.adapters.email import EmailSender, GmailSmtpSender
from app.adapters.gemini import ChatModel, GeminiChatModel
from app.adapters.kakao import KakaoGeocoder
from app.adapters.oauth import GoogleOAuth, KakaoOAuth, KakaoUnlink, NaverOAuth, OAuthProvider, SocialUnlinker
from app.adapters.odsay import OdsayClient
from app.adapters.unconfigured import UnconfiguredParcelSource
from app.auth.tokens import MIN_SECRET_BYTES, JwtSigner
from app.core.config import Settings
from app.core.dates import Clock, latest_etl_time
from app.core.rate_limit import MemoryRateLimiter, RateLimiter
from app.db.engine import make_engine
from app.ingestion.rawcache import RawCache
from app.ingestion.real import load_real_data
from app.repositories.memory.dataset import MarketDataset
from app.repositories.memory.glossary import InMemoryGlossaryRepository
from app.repositories.memory.market import InMemoryMarketRepository
from app.repositories.memory.zoning import NoZoningRules
from app.repositories.ports import (
    AccountRepository,
    AddressSearch,
    GlossaryRepository,
    MarketRepository,
    ParcelSource,
    SchoolSearch,
    StationSearch,
    ZoningRuleRepository,
)
from app.repositories.postgres.accounts import PostgresAccountRepository
from app.repositories.postgres.auctions import PostgresAuctionRepository
from app.repositories.postgres.emails import PostgresEmailRepository
from app.repositories.postgres.facilities import PostgresFacilityRepository
from app.repositories.postgres.interests import PostgresInterestRepository
from app.repositories.postgres.market import PostgresMarketRepository
from app.repositories.postgres.notifications import PostgresNotificationRepository
from app.repositories.postgres.redevelopments import PostgresRedevelopmentRepository
from app.repositories.types import SocialProvider
from app.services.agent_service import AgentService
from app.services.agent_store import (
    MemoryChatQuota,
    MemoryConversationStore,
    QuotaLimits,
    RedisChatQuota,
    RedisConversationStore,
)
from app.services.agent_tools import AgentPlaces, PlaceSearch, StationList
from app.services.analysis_service import AnalysisService
from app.services.auction_service import AuctionService
from app.services.auth_service import AuthService
from app.services.complex_service import ComplexService
from app.services.email_service import EmailService
from app.services.facility_service import FacilityService
from app.services.glossary_service import GlossaryService
from app.services.interest_service import InterestService
from app.services.leisure_service import LeisureService, PlaceCounter, PlaceFinder
from app.services.map_service import MapService
from app.services.notification_service import NotificationService
from app.services.parcel_service import ParcelService
from app.services.readiness_service import ReadinessService
from app.services.redevelopment_service import RedevelopmentService
from app.services.search_service import SearchService
from app.services.station_service import BusStopSource, StationService, SubwaySource
from app.services.stats_service import StatsService
from app.services.transaction_service import TransactionService
from app.services.transit_service import RedisTransitCache, TransitService, TransitSource

# uvicorn이 기본으로 출력하는 로거에 남겨야 서버 로그에서 보인다
logger = logging.getLogger("uvicorn.error")


@dataclass
class Container:
    settings: Settings
    map_service: MapService
    complex_service: ComplexService
    parcel_service: ParcelService
    glossary_service: GlossaryService
    search_service: SearchService
    stats_service: StatsService
    transaction_service: TransactionService
    analysis_service: AnalysisService
    readiness_service: ReadinessService
    auction_service: AuctionService
    facility_service: FacilityService
    redevelopment_service: RedevelopmentService
    interest_service: InterestService
    notification_service: NotificationService
    email_service: EmailService
    transit_service: TransitService
    leisure_service: LeisureService
    station_service: StationService
    auth_service: AuthService
    agent_service: AgentService
    oauth_providers: Mapping[SocialProvider, OAuthProvider] = field(default_factory=dict)
    social_unlinkers: Mapping[SocialProvider, SocialUnlinker] = field(default_factory=dict)
    address_search: AddressSearch | None = None
    db_engine: AsyncEngine | None = None
    redis: Redis | None = None
    transit_source: TransitSource | None = None
    bus_stop_source: BusStopSource | None = None
    chat_model: ChatModel | None = None
    market_repo: MarketRepository | None = None
    # /leisure/places 전용 기기별 한도(카카오 호출 보호)
    leisure_limiter: RateLimiter = field(default_factory=MemoryRateLimiter)

    async def has_market_data(self) -> bool:
        """실거래 데이터가 있는지. DB면 새 적재가 있는지 확인한 뒤 답한다."""
        repo = self.market_repo
        if isinstance(repo, PostgresMarketRepository):
            await repo.refresh()
        return bool(getattr(repo, "has_data", True))

    async def startup(self) -> None:
        """DB에서 조회하면 지역·단지 스냅샷을 미리 읽는다. DB가 아직 안 떠 있어도 서버는 뜨고 readiness가 알린다."""
        if isinstance(self.market_repo, PostgresMarketRepository):
            try:
                await self.market_repo.refresh()
            except Exception as e:  # noqa: BLE001
                logger.warning("DB 스냅샷을 읽지 못했습니다: %s: %s", type(e).__name__, e)

    async def aclose(self) -> None:
        close = getattr(self.address_search, "aclose", None)
        if close is not None:
            await close()
        for provider in (*self.oauth_providers.values(), *self.social_unlinkers.values()):
            await provider.aclose()
        sources = (self.transit_source, self.bus_stop_source, self.chat_model)
        # 버스정류장은 보통 길찾기와 같은 ODsay 클라이언트라 한 번만 닫는다
        for source in {id(s): s for s in sources if s is not None}.values():
            close = getattr(source, "aclose", None)
            if close is not None:
                await close()
        if self.db_engine is not None:
            await self.db_engine.dispose()
        if self.redis is not None:
            await self.redis.aclose()


def _real_market(settings: Settings, db_engine: AsyncEngine | None, as_of) -> MarketRepository:
    """실데이터만 쓴다: DB → 수집 캐시(.cache) 순서. 둘 다 없으면 빈 저장소이고 API는 '데이터 없음'으로 답한다."""
    if db_engine is not None:
        logger.info("데이터: DB")
        return PostgresMarketRepository(
            db_engine,
            fallback_as_of=as_of,
            exclude_share_deals=settings.exclude_share_deals,
            exclude_road_land=settings.exclude_road_land,
        )
    if RawCache(settings.data_dir).latest_fetch() is not None:
        logger.info("데이터: 수집 캐시 %s", settings.data_dir)
        real = load_real_data(settings)
        return InMemoryMarketRepository(real.as_of, real.dataset, real.regions)
    logger.warning("실데이터가 없습니다. PUGURIN_DATABASE_URL을 넣거나 `python -m app.ingestion refresh`로 수집하세요")
    return InMemoryMarketRepository(as_of, MarketDataset((), ()), {})


def _oauth_providers(settings: Settings) -> dict[SocialProvider, OAuthProvider]:
    """키가 있는 제공자만 켠다. 없는 제공자로 로그인하면 503(가짜로 통과시키지 않는다)."""
    providers: dict[SocialProvider, OAuthProvider] = {}
    if settings.kakao_rest_key:
        providers[SocialProvider.kakao] = KakaoOAuth(
            settings.kakao_rest_key, settings.kakao_client_secret, app_id=settings.kakao_app_id
        )
    if settings.naver_client_id and settings.naver_client_secret:
        providers[SocialProvider.naver] = NaverOAuth(settings.naver_client_id, settings.naver_client_secret)
    if settings.google_client_id or settings.google_client_ids:
        providers[SocialProvider.google] = GoogleOAuth(
            settings.google_client_id, settings.google_client_secret, audiences=settings.google_client_ids
        )
    return providers


def _redirect_uris(settings: Settings) -> list[str]:
    """웹 로그인 redirect_uri는 https만 받는다. 아닌 항목은 무시하고 시작할 때 경고한다."""
    allowed = []
    for uri in settings.auth_redirect_uris:
        if uri.startswith("https://"):
            allowed.append(uri)
        else:
            logger.warning("PUGURIN_AUTH_REDIRECT_URIS의 https가 아닌 주소를 무시합니다: %s", uri)
    return allowed


def _jwt_signer(settings: Settings) -> JwtSigner | None:
    if len(settings.jwt_secret.encode()) >= MIN_SECRET_BYTES:
        return JwtSigner(settings.jwt_secret)
    if settings.jwt_secret:
        logger.warning("PUGURIN_JWT_SECRET이 %d바이트보다 짧아 로그인을 끕니다", MIN_SECRET_BYTES)
    return None


def build_container(
    settings: Settings,
    clock: Clock,
    market_repo: MarketRepository | None = None,
    glossary_repo: GlossaryRepository | None = None,
    parcel_source: ParcelSource | None = None,
    zoning_rules: ZoningRuleRepository | None = None,
    address_search: AddressSearch | None = None,
    account_repo: AccountRepository | None = None,
    oauth_providers: Mapping[SocialProvider, OAuthProvider] | None = None,
    social_unlinkers: Mapping[SocialProvider, SocialUnlinker] | None = None,
    *,
    station_search: StationSearch | None = None,
    school_search: SchoolSearch | None = None,
    transit_source: TransitSource | None = None,
    leisure_source: PlaceCounter | None = None,
    leisure_finder: PlaceFinder | None = None,
    subway_source: SubwaySource | None = None,
    bus_stop_source: BusStopSource | None = None,
    email_sender: EmailSender | None = None,
    chat_model: ChatModel | None = None,
    agent_places: AgentPlaces | None = None,
    agent_stations: StationList | None = None,
    agent_place_search: PlaceSearch | None = None,
) -> Container:
    as_of = latest_etl_time(clock())
    # 발송 계정이 설정돼 있을 때만 메일 기능을 켠다(테스트는 가짜 발송기를 넘긴다)
    if not settings.email_enabled:
        email_sender = None
    elif email_sender is None:
        email_sender = GmailSmtpSender(settings.smtp_user, settings.smtp_password)
    if chat_model is None and settings.gemini_api_key:
        chat_model = GeminiChatModel(
            settings.gemini_api_key,
            settings.gemini_model,
            max_output_tokens=settings.agent_max_output_tokens,
            thinking_level=settings.agent_thinking_level,
        )
    if transit_source is None and settings.odsay_api_key:
        transit_source = OdsayClient(settings.odsay_api_key)
    # 단지 주변 버스정류장도 같은 ODsay 키를 쓴다. 키가 없으면 bus: null
    if bus_stop_source is None and isinstance(transit_source, OdsayClient):
        bus_stop_source = transit_source
    db_engine = make_engine(settings.database_url) if settings.database_url else None
    if market_repo is None:
        market_repo = _real_market(settings, db_engine, as_of)
    glossary_repo = glossary_repo or InMemoryGlossaryRepository()
    # 토지 정보 공급처와 부산시 조례 표가 정해지기 전에는 추정값을 내지 않고 '불러올 수 없음'으로 응답한다
    parcel_source = parcel_source or UnconfiguredParcelSource()
    zoning_rules = zoning_rules or NoZoningRules()
    # 주소 검색은 카카오 REST 키가 있을 때만 켠다
    if address_search is None and settings.kakao_rest_key:
        address_search = KakaoGeocoder(settings.kakao_rest_key)
    # 역 검색도 같은 카카오 키(키워드 검색)를 쓴다. 키가 없으면 역 결과 없이 검색한다
    if station_search is None and isinstance(address_search, KakaoGeocoder):
        station_search = address_search
    # 놀거리 개수도 같은 카카오 키(키워드 검색)를 쓴다. 키가 없으면 source_unavailable
    if leisure_source is None and isinstance(address_search, KakaoGeocoder):
        leisure_source = address_search
    if leisure_finder is None and isinstance(address_search, KakaoGeocoder):
        leisure_finder = address_search
    # 단지 주변 지하철역도 같은 카카오 키(카테고리 검색)를 쓴다. 키가 없으면 subway: null
    if subway_source is None and isinstance(address_search, KakaoGeocoder):
        subway_source = address_search
    facility_repo = PostgresFacilityRepository(db_engine) if db_engine else None
    # 학교 이름 검색은 학교 표(DB)에서 한다
    if school_search is None:
        school_search = facility_repo
    redis = Redis.from_url(settings.redis_url) if settings.redis_url else None
    # 계정은 DB에만 둔다. DB가 없으면 인증 API가 503
    if account_repo is None and db_engine is not None:
        account_repo = PostgresAccountRepository(db_engine)
    if oauth_providers is None:
        oauth_providers = _oauth_providers(settings)
    if social_unlinkers is None:
        social_unlinkers = (
            {SocialProvider.kakao: KakaoUnlink(settings.kakao_admin_key)} if settings.kakao_admin_key else {}
        )
    auth_service = AuthService(
        account_repo,
        oauth_providers,
        _jwt_signer(settings),
        _redirect_uris(settings),
        clock,
        unlinkers=social_unlinkers,
        reuse_grace=timedelta(seconds=settings.refresh_reuse_grace_seconds),
    )
    parcel_service = ParcelService(parcel_source, glossary_repo, zoning_rules, settings, clock)
    auction_repo = PostgresAuctionRepository(db_engine) if db_engine else None
    complex_service = ComplexService(market_repo)
    auction_service = AuctionService(auction_repo, clock)
    # 채팅 기록·한도는 Redis에 둔다(여러 인스턴스). Redis가 없으면(로컬) 메모리
    limits = QuotaLimits(
        per_minute=settings.agent_per_minute,
        per_day=settings.agent_per_day,
        ip_per_minute=settings.agent_ip_per_minute,
        ip_per_day=settings.agent_ip_per_day,
        global_per_day=settings.agent_global_per_day,
    )
    if redis is not None:
        agent_store, agent_quota = RedisConversationStore(redis), RedisChatQuota(redis, limits, clock)
    else:
        agent_store, agent_quota = MemoryConversationStore(), MemoryChatQuota(limits, clock)
    # 대중교통 길찾기는 ODsay 키가 있을 때만 부른다(없으면 source_unavailable). AI 도우미도 같은 캐시를 쓴다
    transit_service = TransitService(
        transit_source, clock, cache=RedisTransitCache(redis, clock) if redis is not None else None
    )
    agent_service = AgentService(
        chat_model,
        agent_store,
        agent_quota,
        market_repo,
        auction_service,
        clock,
        max_tool_rounds=settings.agent_max_tool_rounds,
        timeout_seconds=settings.agent_timeout_seconds,
        places=agent_places or facility_repo,
        stations=agent_stations or (address_search if isinstance(address_search, KakaoGeocoder) else None),
        place_search=agent_place_search or (address_search if isinstance(address_search, KakaoGeocoder) else None),
        transit=transit_service,
    )
    return Container(
        settings=settings,
        map_service=MapService(market_repo, settings),
        complex_service=complex_service,
        parcel_service=parcel_service,
        glossary_service=GlossaryService(glossary_repo),
        search_service=SearchService(
            market_repo,
            address_search,
            station_search=station_search,
            school_search=school_search,
            today=lambda: clock().date(),
        ),
        stats_service=StatsService(market_repo),
        transaction_service=TransactionService(market_repo),
        analysis_service=AnalysisService(market_repo, parcel_service),
        readiness_service=ReadinessService(db_engine, redis, market_repo),
        # 경매·공매는 DB에만 있다(파일 캐시 모드에서는 503 DATA_NOT_READY)
        auction_service=auction_service,
        facility_service=FacilityService(facility_repo, clock),
        redevelopment_service=RedevelopmentService(PostgresRedevelopmentRepository(db_engine) if db_engine else None),
        # 관심 목록은 로그인 전이라 앱 설치(X-Device-Id) 단위로 DB에 둔다
        interest_service=InterestService(
            PostgresInterestRepository(db_engine) if db_engine else None,
            market_repo,
            complex_service,
            auction_service,
            auction_repo,
            clock,
        ),  # fmt: skip
        notification_service=NotificationService(
            PostgresNotificationRepository(db_engine) if db_engine else None, clock
        ),
        email_service=EmailService(
            PostgresEmailRepository(db_engine) if db_engine else None,
            email_sender,
            clock,
            settings.jwt_secret,
            settings.public_web_url,
        ),
        transit_service=transit_service,
        leisure_service=LeisureService(leisure_source, clock, finder=leisure_finder),
        station_service=StationService(subway_source, bus_stop_source, clock),
        transit_source=transit_source,
        bus_stop_source=bus_stop_source,
        auth_service=auth_service,
        agent_service=agent_service,
        chat_model=chat_model,
        oauth_providers=oauth_providers,
        social_unlinkers=social_unlinkers,
        address_search=address_search,
        db_engine=db_engine,
        redis=redis,
        market_repo=market_repo,
    )
