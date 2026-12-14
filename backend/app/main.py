from collections.abc import Mapping
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI

from app.adapters.email import EmailSender
from app.adapters.gemini import ChatModel
from app.adapters.oauth import OAuthProvider, SocialUnlinker
from app.core import access_log, log_retention
from app.core.config import Settings
from app.core.dates import Clock, kst_now
from app.core.errors import install_error_handlers
from app.core.http_cache import NO_CACHE_PATHS, ConditionalGetMiddleware
from app.core.rate_limit import MemoryRateLimiter, RateLimiter, RateLimitMiddleware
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
from app.repositories.types import SocialProvider
from app.routers import (
    agent,
    analysis,
    auctions,
    auth,
    complexes,
    email_unsubscribe,
    facilities,
    glossary,
    health,
    interests,
    internal,
    leisure,
    map,
    notifications,
    parcels,
    redevelopments,
    search,
    stations,
    stats,
    transactions,
    transit,
    users,
)
from app.routers.deps import require_device_id
from app.services.agent_tools import AgentPlaces, PlaceSearch, StationList
from app.services.leisure_service import PlaceCounter, PlaceFinder
from app.services.station_service import BusStopSource, SubwaySource
from app.services.transit_service import TransitSource
from app.wiring import build_container

API_PREFIX = "/api/v1"


async def _data_mode(container) -> str:
    try:
        return "real" if await container.has_market_data() else "none"
    except Exception:  # noqa: BLE001 - DB가 잠깐 닿지 않아도 응답 헤더 때문에 요청을 실패시키지 않는다
        return "none"


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    market_repo: MarketRepository | None = None,
    glossary_repo: GlossaryRepository | None = None,
    parcel_source: ParcelSource | None = None,
    zoning_rules: ZoningRuleRepository | None = None,
    address_search: AddressSearch | None = None,
    rate_limiter: RateLimiter | None = None,
    account_repo: AccountRepository | None = None,
    oauth_providers: Mapping[SocialProvider, OAuthProvider] | None = None,
    social_unlinkers: Mapping[SocialProvider, SocialUnlinker] | None = None,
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
) -> FastAPI:
    settings = settings or Settings()
    # 접속 기록(IP·요청 경로)은 최대 14일만 남긴다(개인정보처리방침)
    log_retention.install(settings.access_log_dir)
    container = build_container(
        settings,
        clock or kst_now,
        market_repo,
        glossary_repo,
        parcel_source,
        zoning_rules,
        address_search,
        account_repo,
        oauth_providers,
        social_unlinkers,
        station_search=station_search,
        transit_source=transit_source,
        leisure_source=leisure_source,
        leisure_finder=leisure_finder,
        subway_source=subway_source,
        bus_stop_source=bus_stop_source,
        school_search=school_search,
        email_sender=email_sender,
        chat_model=chat_model,
        agent_places=agent_places,
        agent_stations=agent_stations,
        agent_place_search=agent_place_search,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await container.startup()
        yield
        await container.aclose()

    app = FastAPI(title="Pugurin Backend", version="0.1.0", lifespan=lifespan)
    app.state.container = container

    install_error_handlers(app)
    # 집·직장 좌표 같은 개인 위치 쿼리는 접근 로그에 남기지 않는다
    access_log.install()
    app.add_middleware(ConditionalGetMiddleware, max_age=settings.cache_max_age_seconds)

    @app.middleware("http")
    async def add_data_mode_header(request, call_next):
        response = await call_next(request)
        # real: 실거래 데이터로 응답 / none: 아직 데이터가 없음(가짜 데이터는 내보내지 않는다)
        response.headers["X-Data-Mode"] = await _data_mode(container)
        return response

    # 가장 바깥에서 먼저 세어, 막힌 요청은 라우터·캐시 계산까지 가지 않게 한다
    if settings.rate_limit_enabled:
        app.add_middleware(
            RateLimitMiddleware,
            limiter=rate_limiter or MemoryRateLimiter(),
            device_per_minute=settings.rate_limit_device_per_minute,
            ip_per_minute=settings.rate_limit_ip_per_minute,
            exempt_paths=frozenset(NO_CACHE_PATHS),
        )

    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(email_unsubscribe.router, prefix=API_PREFIX)  # 메일 링크는 X-Device-Id를 못 보낸다
    app.include_router(internal.router)
    public = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_device_id)])
    # 고정 경로(/parcels/lookup)는 경로 변수(/parcels/{pnu})보다 먼저 등록되도록 각 라우터 안에서 선언 순서를 지켰다
    for module in (
        map,
        search,
        stats,
        transactions,
        complexes,
        parcels,
        analysis,
        glossary,
        auctions,
        facilities,
        leisure,
        stations,
        redevelopments,
        interests,
        notifications,
        transit,
        agent,
        auth,
        users,
    ):
        public.include_router(module.router)
    app.include_router(public)
    return app
