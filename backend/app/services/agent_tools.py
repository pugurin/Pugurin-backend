"""매물 추천 채팅의 도구. Gemini 함수 호출로 넘기고, HTTP가 아니라 기존 저장소·서비스를 직접 부른다.

- 모델에게는 필요한 칸만 추려서(한 번에 최대 20건) 넘긴다.
- 도구가 돌려준 단지·경매는 카드(백엔드 원본 데이터)로 대화에 적어 두고, 추천은 그 안에서만 받는다.
- 토지는 아직 받지 않는다.
"""

import asyncio
import logging
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.adapters.gemini import ToolSpec
from app.adapters.kakao import Place
from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.core.errors import AppError
from app.core.geo import BBox, distance_m, m2_to_pyeong
from app.core.text import normalize
from app.repositories.ports import MarketRepository, SourceUnavailable
from app.repositories.types import (
    AuctionFilter,
    AuctionGroup,
    AuctionSort,
    ComplexMarkerRow,
    DealType,
    Hospital,
    HospitalTier,
    PropertyType,
    Range,
    School,
    SchoolLevel,
    SchoolZone,
    StationHit,
    TransactionFilter,
)
from app.services.agent_store import Conversation
from app.services.auction_service import AuctionService
from app.services.interest_report import format_price
from app.services.transit_service import TransitResult, UnavailableReason

logger = logging.getLogger("uvicorn.error")

MAX_RESULTS = 20
MAX_RECOMMENDATIONS = 6
MAX_FOUND = 200  # 대화 하나에 적어 두는 카드 수
MAX_REASON = 100
AUCTION_SCAN = 100  # 지역·가격은 DB에서 거르고, 법정동 코드가 없는 물건만 조회 뒤 구 이름으로 거른다
MAX_REPLY = 600  # 사용자에게 보일 답 길이 상한
BUSAN_PREFIX = "26"
LAND_NOT_READY = "토지 추천은 아직 준비 중이에요. 지도에서 토지 거래를 직접 볼 수 있어요"
# 법정동 이름이 아닌, 사람들이 흔히 쓰는 지역 이름 → 법정동(띄어쓰기를 뺀 이름으로 찾는다)
AREA_ALIASES = {
    "센텀": "해운대구 우동",
    "센텀시티": "해운대구 우동",
    "마린시티": "해운대구 우동",
    "해운대해수욕장": "해운대구 우동",
    "서면": "부산진구 부전동",
    "광안리": "수영구 광안동",
    "경성대": "남구 대연동",
    "부산대": "금정구 장전동",
    "송도": "서구 암남동",
    "다대포": "사하구 다대동",
    "오시리아": "기장군 기장읍 시랑리",
}

_HOME_TYPES = ["apartment", "officetel", "villa"]


class ComplexSort(StrEnum):
    recent = "recent"
    price_asc = "price_asc"
    price_desc = "price_desc"
    newest_build = "newest_build"
    households_desc = "households_desc"
    station_near = "station_near"


_SORTS = [s.value for s in ComplexSort]
SEARCH_MARGIN_M = 2000  # 지역 경계 밖 역·학교·병원도 보려고 지역 범위를 이만큼 넓혀 찾는다(조건 거리가 더 길면 그만큼)
STATION_WAIT_SECONDS = 3.0  # 역 목록을 이보다 오래 기다리지 않고 역 조건을 뺀다(채팅 전체 25초 제한 안에서)
STATIONS_NOT_READY = "지하철역 정보를 지금 불러올 수 없어 역 거리 조건은 빼고 찾았어요"
FACILITIES_NOT_READY = "학교·병원 정보가 아직 없어 학교·병원 거리 조건은 빼고 찾았어요"
ZONE_NOT_READY = "학구도(통학구역) 정보가 아직 없어 배정 초등학교 조건은 빼고 찾았어요"

# ── 직장(기준 장소)에서 걸리는 시간 ──
MAX_COMMUTE_CHECKS = 15  # 검색 한 번에 대중교통 시간을 물어보는 단지 수(가까운 순). ODsay 하루 한도·채팅 25초 제한
COMMUTE_BUDGET = 30  # 요청 하나(조건을 넓혀 다시 찾는 것까지)에서 쓰는 ODsay 호출 상한
COMMUTE_CONCURRENCY = 5
COMMUTE_MINUTES = (5, 120)
WALK_M_PER_MIN = 67  # 걷기 시속 약 4km
WALK_DETOUR = 1.3  # 직선거리 → 실제 걷는 거리
TRANSIT_M_PER_MIN = 400  # 대중교통 N분이면 직선으로 이 정도 안에서 후보를 고른다
MAX_PLACE_RADIUS_M = 15_000
DEFAULT_RADIUS_M = {"walk": 2_000, "transit": 8_000}  # 시간을 말하지 않았을 때
# 장소 줄임말 → 카카오가 찾는 이름(모델이 풀지 못했을 때 서버가 한 번 더 푼다)
PLACE_ABBREVIATIONS = {
    "소마고": "소프트웨어마이스터고",
    "마이스터고": "마이스터고등학교",
    "과고": "과학고",
    "외고": "외국어고",
    "예고": "예술고",
    "체고": "체육고",
    "국제고": "국제고등학교",
    "부경대": "부경대학교",
    "부산대": "부산대학교",
    "동아대": "동아대학교",
    "해양대": "한국해양대학교",
    "부산시청": "부산광역시청",
}
TRANSIT_NOT_READY = "대중교통 시간을 지금 확인할 수 없어 직선거리로 가까운 곳을 찾았어요"
TRANSIT_NOT_READY_WALK = "대중교통 시간을 지금 확인할 수 없어 걸어서 {minutes}분 안인 곳만 찾았어요"
PLACE_SEARCH_DOWN = "장소 검색을 지금 쓸 수 없어요. 지역 이름(area)으로 찾거나 사용자에게 동네를 물어보세요"
# ── 조건에 맞는 거래가 없을 때 넓혀 찾기 ──
RELAX_PERIOD_MONTHS = 36
RELAX_PRICE_RATIO = 0.3
NO_MATCH = "이 조건 거래 없음"


class PlaceSearch(Protocol):
    async def find_places(self, query: str, limit: int) -> list[Place]:
        """부산 안 장소(학교·회사·역 등)를 이름으로 찾는다(카카오 키워드 검색)."""
        ...


class CommuteRoutes(Protocol):
    async def routes(
        self, from_lat: float, from_lng: float, to_lat: float, to_lng: float, limit: int, *, include_path: bool = False
    ) -> TransitResult: ...


# 학교 이름 끝 줄임: '구포중' → '구포중학교'. 긴 것부터 맞춘다('여중'을 '중'보다 먼저)
SCHOOL_SUFFIXES = (
    ("여중", "여자중학교"),
    ("여고", "여자고등학교"),
    ("초", "초등학교"),
    ("중", "중학교"),
    ("고", "고등학교"),
)


FUZZY_CUTOFF = 0.6  # 오타로 보고 같은 이름이라 치는 최소 비슷함(0~1)
FUZZY_PROBES = 10  # 오타 보정에서 후보를 모으려고 던지는 조각 검색 수
FUZZY_POOL = 100  # 조각 하나로 가져오는 후보 수
_SCHOOL_TAIL = re.compile(r"(초등학교|중학교|고등학교|초|중|고)$")


def _probes(name: str, *, school: bool = False) -> list[str]:
    """이름을 낱말(공백 기준)마다 두 글자씩 자른 조각들. 오타가 한 글자여도 다른 조각은 맞는다.

    세 글자 이하 낱말('부젼동')은 조각이 모두 오타를 끼므로 한 글자씩도 쓴다. 학교는 '초·중·고'를 뺀 이름만 쓴다.
    """
    probes: list[str] = []
    for word in name.split() or [name]:
        text = normalize(word)
        if school:
            text = _SCHOOL_TAIL.sub("", text) or text
        if len(text) <= 3:
            probes += list(text)
        probes += [text] if len(text) <= 2 else [text[i : i + 2] for i in range(len(text) - 1)]
    return [p for p in dict.fromkeys(probes) if p][:FUZZY_PROBES]


def _similar(query: str, name: str) -> float:
    """오타를 봐줄 비슷함. 이름 전체와 마지막 낱말('해운대구 송정동'의 '송정동') 중 더 비슷한 쪽."""
    q = normalize(query)
    candidates = [normalize(name), normalize(name.split()[-1])] if name.split() else [normalize(name)]
    return max(SequenceMatcher(None, q, c).ratio() for c in candidates)


def best_matches(query: str, names: dict[str, str]) -> list[str]:
    """{키: 이름} 중 오타 정도로 비슷한 것의 키. 가장 비슷한 것들(동점 포함)만, 없으면 빈 목록."""
    scored = sorted(((_similar(query, n), k) for k, n in names.items()), reverse=True)
    if not scored or scored[0][0] < FUZZY_CUTOFF:
        return []
    return [k for s, k in scored if s == scored[0][0]]


def expand_place(name: str) -> str:
    """'부산소마고' → '부산소프트웨어마이스터고', '구포중' → '구포중학교'. 긴 줄임말부터 맞춘다."""
    text = name.replace(" ", "")
    for short in sorted(PLACE_ABBREVIATIONS, key=len, reverse=True):
        full = PLACE_ABBREVIATIONS[short]
        if text.endswith(short) and not text.endswith(full):
            return text[: -len(short)] + full
    for short, full in SCHOOL_SUFFIXES:
        # 'OO중'처럼 앞에 이름이 있을 때만. '중' 한 글자나 이미 '학교'로 끝나면 그대로 둔다
        if text.endswith(short) and len(text) > len(short) and not text.endswith("학교"):
            return text[: -len(short)] + full
    return text


def walk_minutes(meters: float) -> int:
    return max(1, math.ceil(meters * WALK_DETOUR / WALK_M_PER_MIN))


def _box_around(lat: float, lng: float, meters: int) -> BBox:
    return _widen(BBox(lng, lat, lng, lat), meters)


class AgentPlaces(Protocol):
    """학교·병원·학구도(PostgresFacilityRepository가 맞춘다)."""

    async def data_as_of(self) -> datetime | None: ...

    async def school_zone_info(self) -> Any: ...

    async def schools_in(
        self, bbox: BBox, levels: tuple[SchoolLevel, ...], *, today: date, limit: int
    ) -> list[School]: ...

    async def search_schools(self, query: str, limit: int, *, today: date) -> list[School]: ...

    async def school_zone(self, school_id: str) -> SchoolZone | None: ...

    async def hospitals_in(self, bbox: BBox, tiers: tuple[HospitalTier, ...], *, limit: int) -> list[Hospital]: ...


class StationList(Protocol):
    async def all_stations(self) -> list[StationHit]:
        """부산 지하철역 전체(노선마다 한 건). 원천이 안 되면 SourceUnavailable."""
        ...


_AUCTION_GROUPS = ["apartment", "officetel", "villa", "other"]


def _range_props(name: str, unit: str) -> dict[str, Any]:
    return {
        f"{name}_min": {"type": "number", "description": f"최소 {unit}"},
        f"{name}_max": {"type": "number", "description": f"최대 {unit}"},
    }


_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


_NATIVE = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
# 숫자는 앞에 숫자·소수점이 없어야 하고, 고유어 수사는 앞에 한글이 없어야 한다('편리한 곳'의 '한', '전세'의 '세'는 수가 아니다)
_N = r"(?:(?<![\d.])(\d+)|(?<![가-힣])(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열))"
_HOME = r"(?:단지|매물|물건|경매|집|아파트|오피스텔|빌라)"
_NOT_HOME_COUNT = r"(?<!방\s)(?<!방)(?<!화장실\s)(?<!화장실)(?<!욕실\s)(?<!욕실)"  # 방 3개는 집 개수가 아니다
_NOT_DEALS = r"(?!\s*(?:거래|매매|계약|유찰))"  # 15건 거래는 거래 건수다
# 답 글에서 '추천한 집 개수'로 읽히는 말만 잡는다. '3개월'·'방 3개'·'15건 거래' 같은 숫자는 보지 않는다
_COUNT_PATTERNS = (
    re.compile(_N + r"\s*(?:곳(?!곳)|군데|채)"),  # 2곳, 두 군데, 3채
    re.compile(_NOT_HOME_COUNT + _N + r"\s*(?:개|건)(?!월)\s*(?:의\s*)?" + _HOME),  # 3개 단지, 2건의 경매
    re.compile(_HOME + r"(?:\s*물건)?\s*" + _N + r"\s*(?:개|건)(?!월)" + _NOT_DEALS),  # 단지 3개, 경매 물건 2건
)
RETRY_RECOMMEND = (
    "검색 결과에 없거나 겹치거나 6개를 넘는 항목 {dropped}개를 뺐어요. 남은 {accepted}개는 그대로 두니, "
    "recommend를 items 없이 reply만 넣어 다시 부르거나 글로 다시 답하세요. 개수를 말하면 {accepted}개로 말하세요"
)


def reply_count_matches(text: str, count: int) -> bool:
    """답 글이 말하는 개수가 실제 카드 수와 맞는지. 서로 다른 개수를 여러 번 말하면(나눠 말하면 합일 수 있다) 판단하지 않는다."""
    numbers = {
        int(m.group(1)) if m.group(1) else _NATIVE[m.group(2)] for p in _COUNT_PATTERNS for m in p.finditer(text)
    }
    return len(numbers) != 1 or numbers == {count}


def clean_text(text: str, limit: int) -> str:
    """모델이 쓴 자유 글에서 ID(UUID)를 지우고 길이를 자른다."""
    text = re.sub(r"[ \t]{2,}", " ", _UUID.sub("", text)).strip()
    return text[:limit].rstrip()


_PICK = {"type": "integer", "description": "지난 답에서 추천한 순번(1부터). 기록의 [추천한 목록: 1. 이름 …] 번호"}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        "search_complexes",
        "지역(area)이나 기준 장소(near_place) 주변에서 조건에 맞는 최근 실거래가 있는 단지(아파트·오피스텔·연립다세대)를 찾는다. "
        "금액은 원 단위 정수(5억 = 500000000). 면적은 전용 평형이다. 사용자가 말하는 'N평대'는 보통 공급 평형이라 "
        "전용으로는 약 0.77배다(예: 30평대 → 전용 23~30평). "
        "조건에 맞는 거래가 없으면 서버가 기간·가격·역 거리를 넓혀 다시 찾고 relaxed에 적는다.",
        {
            "type": "object",
            "properties": {
                "area": {
                    "type": "string",
                    "description": "사용자가 말한 지역 이름 그대로(예: '해운대', '부산진구 전포동'). 부산만 찾을 수 있다. "
                    "near_place만으로 찾을 때는 비운다(지역을 지어내지 않는다)",
                },
                "near_place": {
                    "type": "string",
                    "description": "직장·학교·역 같은 기준 장소의 정식 이름(줄임말은 풀어서, 예: '부산소마고' → "
                    "'부산소프트웨어마이스터고등학교'). 이 장소에서 가까운 단지를 찾고 걸리는 시간을 붙인다",
                },
                "commute_mode": {
                    "type": "string",
                    "enum": ["transit", "walk"],
                    "description": "기준 장소까지 가는 방법. transit 대중교통(기본), walk 걸어서",
                },
                "commute_minutes_max": {
                    "type": "integer",
                    "description": "기준 장소까지 걸리는 시간 최대(분, 5~120). 예: '30분 이내' → 30",
                },
                "property_type": {"type": "string", "enum": _HOME_TYPES, "description": "기본 apartment"},
                "deal_type": {
                    "type": "string",
                    "enum": ["sale", "jeonse", "monthly"],
                    "description": "기본 sale(매매)",
                },
                **_range_props("price", "매매가(원)"),
                **_range_props("deposit", "보증금(원)"),
                **_range_props("monthly_rent", "월세(원)"),
                **_range_props("exclusive_area_pyeong", "전용 평형"),
                "period_months": {"type": "integer", "description": "최근 몇 개월 거래(1~36, 기본 12)"},
                "build_year_min": {
                    "type": "integer",
                    "description": "준공연도 최소. '신축'은 보통 최근 5년, '10년 이내'는 올해-10",
                },
                "build_year_max": {"type": "integer", "description": "준공연도 최대('구축', '재건축 연한' 등)"},
                "household_min": {"type": "integer", "description": "세대수 최소. '대단지'는 보통 1000"},
                "station_within_m": {
                    "type": "integer",
                    "description": "가장 가까운 지하철역까지 직선거리 최대(m, 100~2000). '역세권'은 보통 500",
                },
                "elementary_within_m": {
                    "type": "integer",
                    "description": "가장 가까운 초등학교까지 직선거리 최대(m, 100~2000). '초품아'는 보통 400",
                },
                "assigned_elementary": {
                    "type": "string",
                    "description": "이 초등학교 통학구역(학구도) 안 단지만. 학교 이름(예: '해운대초')",
                },
                "general_hospital_within_m": {
                    "type": "integer",
                    "description": "가장 가까운 종합병원까지 직선거리 최대(m, 300~5000)",
                },
                "sort": {
                    "type": "string",
                    "enum": _SORTS,
                    "description": "recent 최근 거래순(기본), price_asc 싼 순, price_desc 비싼 순, newest_build 새 아파트순, "
                    "households_desc 세대수 많은 순, station_near 역 가까운 순",
                },
                "limit": {"type": "integer", "description": "최대 개수(1~20, 기본 10)"},
            },
        },
    ),
    ToolSpec(
        "search_auctions",
        "지역 안에서 진행 중인 법원 경매·공매 물건을 찾는다. 금액은 최저 매각가 기준 원 단위 정수.",
        {
            "type": "object",
            "properties": {
                "area": {
                    "type": "string",
                    "description": "사용자가 말한 지역 이름 그대로(예: '해운대', '부산진구 전포동'). 부산만 찾을 수 있다",
                },
                "property_group": {
                    "type": "string",
                    "enum": _AUCTION_GROUPS,
                    "description": "생략하면 전부(토지 제외)",
                },
                **_range_props("price", "최저 매각가(원)"),
                "exclude_share": {"type": "boolean", "description": "지분 매각 물건 제외(기본 true)"},
                "sort": {"type": "string", "enum": ["sale_date", "min_price_ratio", "min_price"]},
                "limit": {"type": "integer", "description": "최대 개수(1~20, 기본 10)"},
            },
            "required": ["area"],
        },
    ),
    ToolSpec(
        "get_complex",
        "검색 결과에 나온 단지 하나의 상세(준공연도·세대수·평형)와 최근 거래 10건. "
        "검색 결과의 complex_id나, 지난 답에서 추천한 순번(pick) 중 하나로 고른다.",
        {
            "type": "object",
            "properties": {
                "complex_id": {"type": "string"},
                "pick": _PICK,
                "deal_type": {"type": "string", "enum": ["sale", "jeonse", "monthly"], "description": "기본 sale"},
            },
        },
    ),
    ToolSpec(
        "recommend",
        "추천과 최종 답을 한 번에 확정한다. 마지막에 한 번만 부르고, 부르면 대화가 끝난다. id는 검색 도구가 돌려준 것만 쓴다(최대 6개). "
        "지난 답에서 추천한 것을 다시 고르려면 id 대신 pick(순번)을 쓴다. "
        "reason은 사용자에게 보일 한 줄 근거(가격·평형·날짜). reply는 사용자에게 그대로 보일 최종 답(쉬운 한국어 3~4문장, ID 없이). "
        "지역이나 예산을 되묻는 답이면 items는 비우고 needs_more_info=true, reply에 질문을 쓴다.",
        {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["complex", "auction"]},
                            "id": {"type": "string"},
                            "pick": _PICK,
                            "reason": {"type": "string"},
                        },
                        "required": ["kind", "reason"],
                    },
                },
                "needs_more_info": {"type": "boolean"},
                "reply": {"type": "string", "description": "사용자에게 그대로 보일 최종 답"},
            },
            "required": ["items", "reply"],
        },
    ),
]


class ToolInputError(ValueError):
    pass


def _num(args: dict, name: str) -> float | None:
    value = args.get(name)
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ToolInputError(f"{name}는 숫자여야 합니다") from None
    if not math.isfinite(number):  # "nan"·"inf"·"1e400"은 float()를 통과하지만 int()·round()에서 터진다
        raise ToolInputError(f"{name}는 유한한 숫자여야 합니다")
    return number


def _int(args: dict, name: str, default: int, low: int, high: int) -> int:
    value = _num(args, name)
    return default if value is None else max(low, min(int(value), high))


def _range(args: dict, name: str) -> Range:
    return Range(_num(args, f"{name}_min"), _num(args, f"{name}_max"))


def _enum(enum, args: dict, name: str, default):
    value = args.get(name)
    if value in (None, ""):
        return default
    try:
        return enum(value)
    except ValueError:
        raise ToolInputError(f"{name} 값이 올바르지 않습니다: {value}") from None


def _price_text(won: int | None) -> str | None:
    return format_price(won) if won is not None else None


def _complex_card(row: ComplexMarkerRow) -> dict[str, Any]:
    tx = row.latest
    return {
        "kind": "complex",
        "complex_id": str(row.complex.id),
        "name": row.complex.name,
        "lat": row.complex.lat,
        "lng": row.complex.lng,
        "latest": {
            "deal_type": tx.deal_type.value,
            "price": tx.price,
            "deposit": tx.deposit,
            "monthly_rent": tx.monthly_rent,
            "exclusive_area_pyeong": m2_to_pyeong(tx.exclusive_area_m2 or 0),
            "supply_area_pyeong": tx.supply_area_pyeong,
            "floor": tx.floor,
            "contract_date": tx.contract_date.isoformat(),
        },
    }


@dataclass
class AppliedConditions:
    region: str
    property_type: str | None  # 경매만 찾았으면 경매 용도(전부면 null)
    deal_type: str | None  # 경매만 찾았으면 null
    price_min: int | None = None
    price_max: int | None = None
    deposit_min: int | None = None
    deposit_max: int | None = None
    monthly_rent_min: int | None = None
    monthly_rent_max: int | None = None
    exclusive_area_pyeong_min: float | None = None
    exclusive_area_pyeong_max: float | None = None
    build_year_min: int | None = None
    build_year_max: int | None = None
    household_min: int | None = None
    station_within_m: int | None = None
    elementary_within_m: int | None = None
    assigned_elementary: str | None = None  # 실제로 찾은 학교 이름
    general_hospital_within_m: int | None = None
    sort: str | None = None
    near_place: str | None = None  # 기준 장소(직장 등)의 찾은 이름
    commute_mode: str | None = None  # transit·walk
    commute_minutes_max: int | None = None


def _won(value: float | None) -> int | None:
    return round(value) if value is not None else None


def _looser(r: Range) -> Range:
    """가격 범위를 위아래로 RELAX_PRICE_RATIO만큼 넓힌다."""
    if not r.active:
        return r
    return Range(
        r.min * (1 - RELAX_PRICE_RATIO) if r.min is not None else None,
        r.max * (1 + RELAX_PRICE_RATIO) if r.max is not None else None,
    )


def _opt_int(args: dict, name: str, low: int, high: int) -> int | None:
    value = _num(args, name)
    return None if value is None else max(low, min(int(value), high))


@dataclass
class _Extras:
    sort: str
    keep: set[str] = field(default_factory=set)
    applied: dict[str, Any] = field(default_factory=dict)
    not_applied: list[str] = field(default_factory=list)
    near: dict[str, dict[str, Any]] = field(default_factory=dict)  # complex_id → {"nearest_station": {...}, ...}


def _widen(box: BBox, meters: int) -> BBox:
    dlat = meters / 111_000
    dlng = meters / (111_000 * math.cos(math.radians((box.min_lat + box.max_lat) / 2)))
    return BBox(box.min_lng - dlng, box.min_lat - dlat, box.max_lng + dlng, box.max_lat + dlat)


def _attach_nearest(rows, extra: _Extras, key: str, points, within: int | None):
    """단지마다 가장 가까운 곳(이름·거리)을 붙이고, within이 있으면 그 안인 단지만 남긴다."""
    kept = []
    for r in rows:
        best = min(
            ((distance_m(r.complex.lat, r.complex.lng, p.lat, p.lng), p.name) for p in points),
            default=None,
        )
        if best is not None:
            extra.near.setdefault(str(r.complex.id), {})[key] = {"name": best[1], "distance_m": best[0]}
        if within is None or (best is not None and best[0] <= within):
            kept.append(r)
    return kept


def _sorted(rows: list[ComplexMarkerRow], extra: _Extras, deal_type: DealType, sort: str) -> list[ComplexMarkerRow]:
    def price(r: ComplexMarkerRow) -> int:
        tx = r.latest
        value = tx.price if deal_type == DealType.sale else tx.deposit
        return value if value is not None else 0

    if sort == "price_asc":
        return sorted(rows, key=price)
    if sort == "price_desc":
        return sorted(rows, key=price, reverse=True)
    if sort == "newest_build":
        return sorted(rows, key=lambda r: r.complex.build_year or 0, reverse=True)
    if sort == "households_desc":
        return sorted(rows, key=lambda r: r.complex.household_count or 0, reverse=True)
    if sort == "station_near":
        far = 10**9
        return sorted(
            rows, key=lambda r: extra.near.get(str(r.complex.id), {}).get("nearest_station", {}).get("distance_m", far)
        )
    return rows


def _in_ring(ring: list, lat: float, lng: float) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=False):
        if (y1 > lat) != (y2 > lat) and lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _in_geometry(geometry: dict, lat: float, lng: float) -> bool:
    """GeoJSON Polygon·MultiPolygon 안인지(구멍 제외). 좌표는 [경도, 위도]."""
    polygons = [geometry["coordinates"]] if geometry.get("type") == "Polygon" else geometry.get("coordinates", [])
    for rings in polygons:
        if rings and _in_ring([tuple(p[:2]) for p in rings[0]], lat, lng):
            if not any(_in_ring([tuple(p[:2]) for p in hole], lat, lng) for hole in rings[1:]):
                return True
    return False


class AgentTools:
    """요청 하나 동안 쓰는 도구 묶음. 찾은 지역·카드는 대화(conversation)에 적어 다음 요청에서도 쓴다."""

    def __init__(
        self,
        repo: MarketRepository,
        auctions: AuctionService,
        conversation: Conversation,
        today: date,
        *,
        places: AgentPlaces | None = None,
        stations: StationList | None = None,
        place_search: PlaceSearch | None = None,
        transit: CommuteRoutes | None = None,
    ):
        self._repo = repo
        self._auctions = auctions
        self._places = places
        self._stations = stations
        self._place_search = place_search
        self._transit = transit
        self._commute_left = COMMUTE_BUDGET
        self.place: dict[str, Any] | None = None  # 이번 요청에서 찾은 기준 장소(직장 등): 이름·좌표
        # 이번 요청에서 'N분 안'으로 찾은 기준 장소 이름과 N. 추천할 때 이 안에 드는 단지만 받는다
        self._commute_limit: tuple[str, int] | None = None
        self._station_wait = STATION_WAIT_SECONDS
        self.not_applied: list[str] = []  # 이번 요청에서 빼고 찾은 조건 안내(대체 글에도 붙인다)
        self._conv = conversation
        self._today = today
        self.recommendations: list[dict[str, Any]] = []
        self.needs_more_info = False
        self.recommended = False
        self.reply: str | None = None  # recommend가 함께 준 최종 답. 있으면 모델을 한 번 더 부르지 않는다
        self.conditions: AppliedConditions | None = None
        self._complex_conditions = False
        self.rejected_ids = 0
        self.dropped = 0  # 마지막 recommend에서 뺀 항목 수(지어낸 ID·중복·6개 초과)
        self.rewrite_asked = False  # 빠진 항목 때문에 답을 다시 쓰라고 한 번 말했는지(한 번만 말한다)
        self.final = False  # 더 부르지 말고 지금 카드와 답(없으면 대체 글)으로 끝낸다

    async def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = {
            "find_area": self._find_area,
            "search_complexes": self._search_complexes,
            "search_auctions": self._search_auctions,
            "get_complex": self._get_complex,
            "recommend": self._recommend,
        }.get(name)
        if handler is None:
            return {"error": f"모르는 도구입니다: {name}"}
        try:
            return await handler(args or {})
        except ToolInputError as e:
            return {"error": str(e)}
        except AppError as e:  # 경매 데이터가 아직 없음 등
            return {"error": e.message}
        except (SQLAlchemyError, OSError) as e:
            logger.warning("AI 도우미 도구 %s 실패: %s", name, type(e).__name__)
            return {"error": "데이터를 불러오지 못했어요"}

    # ── 지역 ──

    async def _find_area(self, args: dict) -> dict:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolInputError("query가 비었습니다")
        hits = [h for h in await self._repo.search_regions(query, 5) if h.code.startswith(BUSAN_PREFIX)]
        if not hits:
            return {"found": False, "message": "부산 밖이거나 모르는 지역이라 데이터가 없어요"}
        for h in hits:
            self._conv.areas[h.code] = {"name": h.name, "level": h.level, "bbox": list(h.bbox)}
        return {"found": True, "areas": [{"area_code": h.code, "name": h.name, "level": h.level} for h in hits]}

    async def _area(self, args: dict) -> tuple[str, dict]:
        """지역 이름(area)을 바로 찾는다. 무료 등급 분당 한도를 아끼려고 find_area 호출을 따로 거치지 않는다.

        사람들이 말하는 이름을 법정동으로 맞춘다(#81): 별칭(센텀·서면), 줄인 구·군 이름(기장 서부리),
        읍·면만 말하면 그 읍·면 전체(정관 → 정관읍의 리 전부), 같은 동 이름이 여러 구에 있으면 되묻게 오류를 낸다.
        """
        code = str(args.get("area_code") or "")
        if code in self._conv.areas:
            return code, self._conv.areas[code]
        name = str(args.get("area") or "").strip()
        if not name:
            raise ToolInputError("area에 지역 이름을 넣으세요(또는 find_area로 찾은 area_code)")
        query = await self._full_sigungu(AREA_ALIASES.get(name.replace(" ", ""), name))
        hits = await self._busan_hits(query, 10)
        top = [h for h in hits if h.score == hits[0].score] if hits else []
        if not hits:
            top = await self._fuzzy_regions(query)  # '송졍동'처럼 글자가 하나 틀려도 비슷한 이름을 찾는다
            if not top:
                raise ToolInputError("부산 밖이거나 모르는 지역이라 데이터가 없어요")
            hits = top
        found = await self._eup(top, query)
        if found is None:
            if len(top) > 1 and all(h.level == "dong" for h in top) and len({h.code[:5] for h in top}) > 1:
                raise ToolInputError(
                    f"'{name}'은(는) 여러 곳에 있어요: {', '.join(h.name for h in top)}. "
                    "어느 곳인지 사용자에게 묻거나 구·군 이름을 붙여 다시 찾으세요"
                )
            h = top[0]
            found = h.code, {"name": h.name, "level": h.level, "bbox": list(h.bbox)}
        self._conv.areas[found[0]] = found[1]
        return found

    async def _busan_hits(self, query: str, limit: int):
        return [h for h in await self._repo.search_regions(query, limit) if h.code.startswith(BUSAN_PREFIX)]

    async def _fuzzy_regions(self, query: str) -> list:
        """이름이 안 맞을 때 오타를 봐 준다: 조각으로 후보를 모아 가장 비슷한 부산 지역을 돌려준다."""
        found: dict[str, Any] = {}
        if normalize(query).endswith(("구", "군")):
            return []  # 구·군 이름은 몇 개 안 돼서 오타로 보지 않는다('강남구'를 '강서구'로 잘못 알아듣지 않게)
        for probe in _probes(query):
            for h in await self._busan_hits(probe, FUZZY_POOL):
                if h.level == "dong":
                    found.setdefault(h.code, h)
        keys = best_matches(query, {code: h.name for code, h in found.items()})
        return [found[k] for k in keys]

    async def _full_sigungu(self, query: str) -> str:
        """'기장 서부리'·'해운대 송정동'처럼 구·군을 줄여 말했으면 '기장군 서부리'로 바꾼다."""
        first, _, rest = query.partition(" ")
        if not rest or first.endswith(("구", "군")):
            return query
        for suffix in ("구", "군"):
            full = first + suffix
            if any(h.level == "sigungu" and h.name == full for h in await self._busan_hits(full, 3)):
                return f"{full} {rest}"
        return query

    async def _eup(self, top, query: str) -> tuple[str, dict] | None:
        """맞은 것이 모두 한 읍·면의 리이고 리 이름은 말하지 않았으면, 그 읍·면 전체(코드 앞 8자리)."""
        parts = [h.name.split() for h in top]
        if not all(
            h.level == "dong" and len(p) == 3 and p[1].endswith(("읍", "면")) for h, p in zip(top, parts, strict=True)
        ):
            return None
        prefixes = {h.code[:8] for h in top}
        said = query.replace(" ", "")
        if len(prefixes) != 1 or any(p[2] in said for p in parts):
            return None
        prefix, (sigungu, eup, _) = prefixes.pop(), parts[0]
        children = [h for h in await self._busan_hits(f"{sigungu} {eup}", 100) if h.code.startswith(prefix)] or top
        bbox = [
            min(h.bbox[0] for h in children),
            min(h.bbox[1] for h in children),
            max(h.bbox[2] for h in children),
            max(h.bbox[3] for h in children),
        ]
        return prefix, {"name": f"{sigungu} {eup}", "level": "eup", "bbox": bbox}

    # ── 단지 ──

    async def _search_complexes(self, args: dict) -> dict:
        if args.get("property_type") == "land":
            return {"error": LAND_NOT_READY}
        has_area = bool(str(args.get("area") or "").strip() or args.get("area_code"))
        near = str(args.get("near_place") or "").strip()
        if not has_area and not near:
            raise ToolInputError("area(지역 이름)나 near_place(직장 같은 기준 장소)를 넣으세요")
        place = await self._find_place(near) if near else None
        mode = "walk" if args.get("commute_mode") == "walk" else "transit"
        minutes = _opt_int(args, "commute_minutes_max", *COMMUTE_MINUTES)
        if has_area:
            code, area = await self._area(args)
            box = BBox(*area["bbox"])
        else:
            assert place is not None
            code, area = BUSAN_PREFIX, {"name": place["name"]}
            box = _box_around(place["lat"], place["lng"], self._place_radius(mode, minutes))
        flt = TransactionFilter(
            property_type=_enum(PropertyType, args, "property_type", PropertyType.apartment),
            deal_type=_enum(DealType, args, "deal_type", DealType.sale),
            period_months=_int(args, "period_months", 12, 1, 36),
            price=_range(args, "price"),
            deposit=_range(args, "deposit"),
            rent=_range(args, "monthly_rent"),
            exclusive_area_pyeong=_range(args, "exclusive_area_pyeong"),
        )
        if flt.property_type == PropertyType.land:
            return {"error": LAND_NOT_READY}
        limit = _int(args, "limit", 10, 1, MAX_RESULTS)
        commute = (place, mode, minutes) if place else None
        if place and minutes is not None:
            self._commute_limit = (place["name"], minutes)

        async def find(f: TransactionFilter, a: dict):
            found = [r for r in await self._repo.complex_markers(box, f) if r.complex.region_code.startswith(code)]
            found.sort(key=lambda r: (r.latest.contract_date, r.transaction_count), reverse=True)
            extra = await self._complex_extras(found, box, a)
            found = [r for r in found if str(r.complex.id) in extra.keep]
            found = _sorted(found, extra, f.deal_type, extra.sort)
            times: dict[str, dict[str, Any]] = {}
            if commute:
                found, times = await self._commute(found, extra, *commute)
            return found, extra, times

        rows, extra, times = await find(flt, args)
        first = (flt, args, rows, extra, times)
        relaxed: list[str] = []
        notes: list[str] = []
        if not rows and flt.period_months < RELAX_PERIOD_MONTHS:
            notes.append(f"최근 {flt.period_months}개월엔 없어 {RELAX_PERIOD_MONTHS}개월 거래로 찾았어요")
            flt = replace(flt, period_months=RELAX_PERIOD_MONTHS)
            relaxed.append("period")
            rows, extra, times = await find(flt, args)
        if not rows and (flt.price.active or flt.deposit.active or flt.rent.active):
            flt = replace(flt, price=_looser(flt.price), deposit=_looser(flt.deposit), rent=_looser(flt.rent))
            relaxed.append("price")
            notes.append(f"가격 범위를 {round(RELAX_PRICE_RATIO * 100)}% 넓혀 찾았어요")
            rows, extra, times = await find(flt, args)
        station_m = _opt_int(args, "station_within_m", 100, 2000)
        if not rows and station_m and station_m < 2000:
            wider = min(station_m * 2, 2000)
            args = {**args, "station_within_m": wider}
            relaxed.append("station")
            notes.append(f"역까지 거리를 {wider}m로 넓혀 찾았어요")
            rows, extra, times = await find(flt, args)
        if not rows:
            # 넓혀도 없으면 처음 조건 그대로 '없음'으로 알린다(넓힌 값을 조건으로 보이지 않는다)
            flt, args, rows, extra, times = first
            relaxed = []
        note = f"{NO_MATCH} · {', '.join(notes)}" if relaxed else None
        self.conditions = AppliedConditions(
            region=area["name"],
            property_type=flt.property_type.value,
            deal_type=flt.deal_type.value,
            price_min=_won(flt.price.min),
            price_max=_won(flt.price.max),
            deposit_min=_won(flt.deposit.min),
            deposit_max=_won(flt.deposit.max),
            monthly_rent_min=_won(flt.rent.min),
            monthly_rent_max=_won(flt.rent.max),
            exclusive_area_pyeong_min=flt.exclusive_area_pyeong.min,
            exclusive_area_pyeong_max=flt.exclusive_area_pyeong.max,
            **extra.applied,
            near_place=place["name"] if place else None,
            commute_mode=mode if place else None,
            commute_minutes_max=minutes if place else None,
        )
        self._complex_conditions = True
        items = []
        for row in rows[:limit]:
            card = _complex_card(row)
            cid = card["complex_id"]
            if cid in times:
                card["commute"] = times[cid]
            if note:
                card["note"] = note
            self._remember(f"complex:{cid}", card)
            latest = card["latest"]
            item = {
                "complex_id": cid,
                "name": card["name"],
                "latest_price": _price_text(latest["price"]),
                "latest_deposit": _price_text(latest["deposit"]),
                "latest_monthly_rent": _price_text(latest["monthly_rent"]),
                "exclusive_area_pyeong": latest["exclusive_area_pyeong"],
                "supply_area_pyeong": latest["supply_area_pyeong"],
                "floor": latest["floor"],
                "contract_date": latest["contract_date"],
                "transaction_count": row.transaction_count,
                "build_year": row.complex.build_year,
                "household_count": row.complex.household_count,
                **extra.near.get(cid, {}),
            }
            if cid in times:
                t = times[cid]
                item["commute"] = {"mode": t["mode"], "minutes": t["minutes"], "transfer_count": t["transfer_count"]}
            items.append(item)
        body: dict[str, Any] = {"total": len(rows), "complexes": items}
        if place:
            body["place"] = {"name": place["name"], "address": place["address"]}
        if relaxed and rows:
            body["relaxed"] = relaxed
            body["relaxed_note"] = note
        if extra.not_applied:
            body["not_applied"] = extra.not_applied
            self.not_applied += [n for n in extra.not_applied if n not in self.not_applied]
        return body

    # ── 기준 장소(직장 등)와 걸리는 시간 ──

    async def _find_place(self, name: str) -> dict[str, Any]:
        if self._place_search is None:
            raise ToolInputError(PLACE_SEARCH_DOWN)
        expanded = expand_place(name)
        queries = list(dict.fromkeys([expanded, name.replace(" ", ""), name]))
        for query in queries:
            try:
                hits = await self._place_search.find_places(query, 5)
            except (SourceUnavailable, SourceAuthError, QuotaExceeded) as e:
                logger.warning("AI 도우미 장소 검색 실패: %s", e)
                raise ToolInputError(PLACE_SEARCH_DOWN) from None
            if hits:
                # '교무실'·'행정실' 같은 부속시설보다 본 장소를 먼저 고른다
                best = min(hits, key=lambda p: ("부속" in p.category_name, len(p.name)))
                self.place = {"name": best.name, "lat": best.lat, "lng": best.lng}
                return {"name": best.name, "lat": best.lat, "lng": best.lng, "address": best.address}
        raise ToolInputError(f"'{name}'을(를) 부산에서 찾지 못했어요. 정확한 이름을 사용자에게 물어보세요")

    @staticmethod
    def _place_radius(mode: str, minutes: int | None) -> int:
        if minutes is None:
            return DEFAULT_RADIUS_M[mode]
        per_minute = WALK_M_PER_MIN if mode == "walk" else TRANSIT_M_PER_MIN
        return min(minutes * per_minute, MAX_PLACE_RADIUS_M)

    async def _commute(
        self, rows: list[ComplexMarkerRow], extra: "_Extras", place: dict, mode: str, minutes: int | None
    ) -> tuple[list[ComplexMarkerRow], dict[str, dict[str, Any]]]:
        """기준 장소에서 가까운 순으로 걸리는 시간을 붙이고, 시간 조건이 있으면 그 안인 단지만 남긴다.

        걷기는 직선거리로 어림하고, 대중교통은 가까운 단지 MAX_COMMUTE_CHECKS곳만 ODsay로 묻는다(24시간 캐시).
        """
        radius = self._place_radius(mode, minutes)
        lat, lng = place["lat"], place["lng"]
        near = sorted(((distance_m(r.complex.lat, r.complex.lng, lat, lng), r) for r in rows), key=lambda x: x[0])
        near = [(d, r) for d, r in near if d <= radius]
        base = {"place_name": place["name"], "place_lat": lat, "place_lng": lng}

        def walk(d: float) -> dict[str, Any]:
            return {**base, "mode": "walk", "minutes": walk_minutes(d), "transfer_count": None}

        times: dict[str, dict[str, Any]] = {}
        if mode == "walk":
            for d, r in near:
                times[str(r.complex.id)] = walk(d)
        else:
            checks = near[: min(MAX_COMMUTE_CHECKS, self._commute_left)]
            # 호출 상한을 다 썼으면 ODsay가 안 될 때와 같이 다룬다(빈 결과를 '없음'으로 보이지 않는다)
            results = await self._transit_times([r for _, r in checks], lat, lng) if checks or not near else None
            if results is None:
                if minutes is None:
                    extra.not_applied.append(TRANSIT_NOT_READY)
                    return [r for _, r in near], {}
                # 'N분 안'을 대중교통으로 확인할 수 없으면 걸어서도 N분 안인 곳만 남긴다(넘는 곳을 보여 주지 않는다)
                note = TRANSIT_NOT_READY_WALK.format(minutes=minutes)
                if note not in extra.not_applied:
                    extra.not_applied.append(note)
                checks, results = [], []
                for d, r in near:
                    times[str(r.complex.id)] = walk(d)
            for (d, r), res in zip(checks, results, strict=True):
                if res is None:
                    continue
                if isinstance(res, UnavailableReason):
                    if res == UnavailableReason.too_close or walk_minutes(d) <= (minutes or 0):
                        times[str(r.complex.id)] = walk(d)
                    continue
                times[str(r.complex.id)] = {
                    **base,
                    "mode": "transit",
                    "minutes": res.total_minutes,
                    "transfer_count": res.transfer_count,
                }
        kept = [r for _, r in near if str(r.complex.id) in times]
        if minutes is not None:
            kept = [r for r in kept if times[str(r.complex.id)]["minutes"] <= minutes]
        if extra.sort == "recent":
            kept.sort(key=lambda r: times[str(r.complex.id)]["minutes"])
        return kept, times

    async def _transit_times(self, rows: list[ComplexMarkerRow], lat: float, lng: float):
        """단지마다 가장 빠른 경로(Route) 또는 이유(UnavailableReason). ODsay가 모두 안 되면 None."""
        if self._transit is None or not rows:
            return None if self._transit is None else []
        self._commute_left -= len(rows)
        gate = asyncio.Semaphore(COMMUTE_CONCURRENCY)
        transit = self._transit

        async def one(r: ComplexMarkerRow):
            async with gate:
                result = await transit.routes(r.complex.lat, r.complex.lng, lat, lng, 1)
            if result.unavailable_reason is not None:
                return result.unavailable_reason
            return result.routes[0] if result.routes else UnavailableReason.no_route

        results = await asyncio.gather(*(one(r) for r in rows))
        if all(x == UnavailableReason.source_unavailable for x in results):
            return None
        return [None if x == UnavailableReason.source_unavailable else x for x in results]

    async def _complex_extras(self, rows: list[ComplexMarkerRow], box: BBox, args: dict) -> "_Extras":
        """단지 정보(준공연도·세대수)와 주변(역·초등학교·학구도·종합병원) 조건을 적용한다.

        주변 정보는 조건이나 정렬에 쓸 때만 불러온다. 원천이 없으면 그 조건은 빼고 not_applied에 적는다(모델이 사용자에게 말한다).
        """
        year_min = _opt_int(args, "build_year_min", 1950, 2100)
        year_max = _opt_int(args, "build_year_max", 1950, 2100)
        households = _opt_int(args, "household_min", 1, 100_000)
        station_m = _opt_int(args, "station_within_m", 100, 2000)
        elementary_m = _opt_int(args, "elementary_within_m", 100, 2000)
        hospital_m = _opt_int(args, "general_hospital_within_m", 300, 5000)
        school_name = str(args.get("assigned_elementary") or "").strip()
        sort = _enum(ComplexSort, args, "sort", ComplexSort.recent).value
        extra = _Extras(sort=sort)
        extra.applied = {"build_year_min": year_min, "build_year_max": year_max, "household_min": households}
        extra.applied["sort"] = None if sort == "recent" else sort

        def basic(r: ComplexMarkerRow) -> bool:
            c = r.complex
            if (year_min or year_max) and c.build_year is None:
                return False
            if year_min and c.build_year < year_min:  # type: ignore[operator]
                return False
            if year_max and c.build_year > year_max:  # type: ignore[operator]
                return False
            return not (households and (c.household_count or 0) < households)

        rows = [r for r in rows if basic(r)]
        wide = _widen(box, SEARCH_MARGIN_M)

        if station_m or sort == "station_near":
            stations = await self._station_points()
            if stations is None:
                extra.not_applied.append(STATIONS_NOT_READY)
                if sort == "station_near":
                    extra.sort = "recent"
                    extra.applied["sort"] = None
            else:
                stations = [s for s in stations if wide.contains(s.lat, s.lng)]
                rows = _attach_nearest(rows, extra, "nearest_station", stations, station_m)
                extra.applied["station_within_m"] = station_m

        if elementary_m or hospital_m or school_name:
            ready = await self._places_ready()
            if not ready:
                extra.not_applied.append(FACILITIES_NOT_READY)
            else:
                places = self._places
                assert places is not None
                if elementary_m:
                    schools = await places.schools_in(wide, (SchoolLevel.elementary,), today=self._today, limit=500)
                    points = [s for s in schools if s.lat is not None and s.lng is not None]
                    rows = _attach_nearest(rows, extra, "nearest_elementary", points, elementary_m)
                    extra.applied["elementary_within_m"] = elementary_m
                if hospital_m:
                    around = _widen(box, max(SEARCH_MARGIN_M, hospital_m))
                    hospitals = await places.hospitals_in(around, (HospitalTier.general,), limit=500)
                    points = [h for h in hospitals if h.lat is not None and h.lng is not None]
                    rows = _attach_nearest(rows, extra, "nearest_general_hospital", points, hospital_m)
                    extra.applied["general_hospital_within_m"] = hospital_m
                if school_name:
                    rows = await self._in_school_zone(rows, extra, school_name)
        extra.keep = {str(r.complex.id) for r in rows}
        return extra

    async def _station_points(self) -> list[StationHit] | None:
        if self._stations is None:
            return None
        try:
            return await asyncio.wait_for(self._stations.all_stations(), self._station_wait)
        except TimeoutError:
            logger.warning("AI 도우미 역 목록이 %.0f초 안에 오지 않아 역 조건을 뺐습니다", self._station_wait)
            return None
        except SourceUnavailable as e:
            logger.warning("AI 도우미 역 목록 실패: %s", e)
            return None

    async def _places_ready(self) -> bool:
        if self._places is None:
            return False
        try:
            return await self._places.data_as_of() is not None
        except (SQLAlchemyError, OSError) as e:
            logger.warning("AI 도우미 학교·병원 정보 실패: %s", type(e).__name__)
            return False

    async def _in_school_zone(self, rows: list[ComplexMarkerRow], extra: "_Extras", name: str):
        places = self._places
        assert places is not None
        if await places.school_zone_info() is None:
            extra.not_applied.append(ZONE_NOT_READY)
            return rows
        schools = [
            s for s in await places.search_schools(name, 20, today=self._today) if s.level == SchoolLevel.elementary
        ]
        if not schools:
            schools = await self._fuzzy_elementary(places, name)  # '구프초'처럼 오타가 있어도 비슷한 학교를 찾는다
        zone = await places.school_zone(schools[0].id) if schools else None
        if zone is None:
            extra.not_applied.append(f"'{name}' 초등학교의 통학구역을 찾지 못해 배정 조건은 빼고 찾았어요")
            return rows
        extra.applied["assigned_elementary"] = schools[0].name
        return [r for r in rows if _in_geometry(zone.geometry, r.complex.lat, r.complex.lng)]

    async def _fuzzy_elementary(self, places, name: str) -> list:
        found: dict[str, Any] = {}
        for probe in _probes(name, school=True):
            for s in await places.search_schools(probe, FUZZY_POOL, today=self._today):
                if s.level == SchoolLevel.elementary:
                    found.setdefault(s.id, s)
        keys = best_matches(expand_place(name), {i: s.name for i, s in found.items()})
        return [found[k] for k in keys]

    def _picked(self, pick: Any) -> str:
        """지난 답의 순번(1부터) → found 키."""
        try:
            n = int(pick)
        except (TypeError, ValueError, OverflowError):
            raise ToolInputError("pick은 지난 답에서 추천한 순번(1부터)이어야 합니다") from None
        if not 1 <= n <= len(self._conv.picks):
            raise ToolInputError(f"지난 답에서 추천한 것은 {len(self._conv.picks)}개입니다")
        return self._conv.picks[n - 1]

    async def _get_complex(self, args: dict) -> dict:
        key = self._picked(args["pick"]) if args.get("pick") is not None else f"complex:{args.get('complex_id')}"
        if not key.startswith("complex:"):
            raise ToolInputError("그 순번은 단지가 아니라 경매 물건입니다")
        if key not in self._conv.found:
            raise ToolInputError("검색 결과에 나온 complex_id만 쓸 수 있습니다")
        complex_id = UUID(self._conv.found[key]["complex_id"])
        found = await self._repo.get_complex(complex_id)
        if found is None:
            return {"error": "단지를 찾을 수 없어요"}
        deal_type = _enum(DealType, args, "deal_type", DealType.sale)
        page = await self._repo.complex_transactions(
            complex_id,
            deal_type=deal_type,
            exclude_direct=False,
            include_cancelled=False,
            sort="contract_date_desc",
            offset=0,
            limit=10,
        )
        return {
            "complex_id": str(found.id),
            "name": found.name,
            "address": found.address,
            "build_year": found.build_year,
            "household_count": found.household_count,
            "area_types": [
                {"exclusive_area_pyeong": m2_to_pyeong(a.exclusive_area_m2), "supply_area_pyeong": a.supply_area_pyeong}
                for a in found.area_types
            ],
            "recent_transactions": [
                {
                    "price": _price_text(t.price),
                    "deposit": _price_text(t.deposit),
                    "monthly_rent": _price_text(t.monthly_rent),
                    "exclusive_area_pyeong": m2_to_pyeong(t.exclusive_area_m2 or 0),
                    "floor": t.floor,
                    "contract_date": t.contract_date.isoformat(),
                }
                for t in page.items
            ],
        }

    # ── 경매 ──

    async def _search_auctions(self, args: dict) -> dict:
        if args.get("property_group") == "land":
            return {"error": LAND_NOT_READY}
        code, area = await self._area(args)
        group = _enum(AuctionGroup, args, "property_group", None)
        if group == AuctionGroup.land:
            return {"error": LAND_NOT_READY}
        groups = (group,) if group else tuple(g for g in AuctionGroup if g != AuctionGroup.land)
        price = _range(args, "price")
        sort = _enum(AuctionSort, args, "sort", AuctionSort.sale_date)
        flt = AuctionFilter(
            bbox=BBox(*area["bbox"]),
            groups=groups,
            exclude_share=bool(args.get("exclude_share", True)),
            region_code=code,
            min_price=price,
        )
        page, _ = await self._auctions.search(flt, sort=sort, page=1, page_size=AUCTION_SCAN)
        matched = [a for a in page.items if _in_area(a, code, area["name"]) and price.accepts(a.min_price)]
        limit = _int(args, "limit", 10, 1, MAX_RESULTS)
        if not self._complex_conditions:
            self.conditions = AppliedConditions(
                region=area["name"],
                property_type=group.value if group else None,
                deal_type=None,
                price_min=_won(price.min),
                price_max=_won(price.max),
            )
        items = []
        for a in matched[:limit]:
            ratio = (
                round(a.min_price * 100 / a.appraisal_price) if a.min_price is not None and a.appraisal_price else None
            )
            card = {
                "kind": "auction",
                "auction_id": a.id,
                "title": a.title,
                "address": a.address,
                "lat": a.lat,
                "lng": a.lng,
                "property_group": a.group.value,
                "min_price": a.min_price,
                "appraisal_price": a.appraisal_price,
                "min_price_ratio": ratio,
                "sale_date": a.sale_date.isoformat() if a.sale_date else None,
            }
            self._remember(f"auction:{a.id}", card)
            items.append(
                {
                    "auction_id": a.id,
                    "title": a.title,
                    "address": a.address,
                    "property_group": a.group.value,
                    "min_price": _price_text(a.min_price),
                    "appraisal_price": _price_text(a.appraisal_price),
                    "min_price_ratio": ratio,
                    "fail_count": a.fail_count,
                    "sale_date": card["sale_date"],
                    "is_share": a.is_share,
                }
            )
        return {"total": len(matched), "auctions": items}

    # ── 추천 ──

    async def _recommend(self, args: dict) -> dict:
        self.recommended = True
        self.needs_more_info = bool(args.get("needs_more_info"))
        self.reply = clean_text(str(args.get("reply") or ""), MAX_REPLY) or None
        items = args.get("items") or []
        if not items and self.recommendations and not self.needs_more_info:
            # 다시 쓰라는 말에 답만 고쳐 부른 경우다. 앞에서 받은 카드는 그대로 둔다
            self.dropped = 0
            self.final = True
            return {"accepted": len(self.recommendations)}
        picked: list[dict[str, Any]] = []
        seen = set()
        dropped = rejected = 0
        for item in items:
            if not isinstance(item, dict):
                dropped += 1
                continue
            if item.get("pick") is not None:
                try:
                    key = self._picked(item["pick"])
                except ToolInputError:
                    key = ""
            else:
                key = f"{item.get('kind')}:{item.get('id')}"
            card = self._conv.found.get(key)
            if card is None:
                # 도구가 돌려주지 않은 ID(지어낸 결과)는 버린다
                rejected += 1
                dropped += 1
                continue
            if not self._within_commute(key, card):
                # 'N분 안'을 찾는데 시간 조건 없이 찾은 단지(지역 검색·지난 질문)나 N분을 넘는 단지는 뺀다
                dropped += 1
                continue
            if key in seen or len(picked) >= MAX_RECOMMENDATIONS:
                dropped += 1
                continue
            seen.add(key)
            reason = clean_text(str(item.get("reason") or ""), MAX_REASON)
            picked.append({**card, "reason": reason})
        self.recommendations = picked
        self.dropped = dropped
        self.rejected_ids += rejected
        if rejected:
            logger.warning("AI 도우미가 검색 결과에 없는 ID %d개를 추천해 버렸습니다", rejected)
        if not dropped:
            return {"accepted": len(picked)}
        if self.rewrite_asked:
            # 두 번째도 빠졌으면 더 부르지 않는다(비용·시간). 답 글은 서비스가 개수를 보고 고친다
            self.final = True
            return {"accepted": len(picked), "dropped": dropped}
        # 모델이 쓴 답은 뺀 항목까지 센 글이라 버리고, 남은 개수에 맞게 한 번만 다시 쓰게 한다
        self.rewrite_asked = True
        self.reply = None
        return {
            "accepted": len(picked),
            "dropped": dropped,
            "kept": [c.get("name") or c.get("title") or c.get("address") for c in picked],
            "message": RETRY_RECOMMEND.format(dropped=dropped, accepted=len(picked)),
        }

    def _within_commute(self, key: str, card: dict[str, Any]) -> bool:
        if self._commute_limit is None or not key.startswith("complex:"):
            return True
        name, minutes = self._commute_limit
        commute = card.get("commute")
        return bool(commute) and commute["place_name"] == name and commute["minutes"] <= minutes

    def _remember(self, key: str, card: dict[str, Any]) -> None:
        found = self._conv.found
        found.pop(key, None)
        found[key] = card
        while len(found) > MAX_FOUND:
            found.pop(next(iter(found)))


def _in_area(a, code: str, name: str) -> bool:
    """경매 물건이 찾는 지역 안인지. 법정동 코드가 있으면 코드로, 없으면 주소의 구·군 이름(띄어쓰기 단위)으로 본다.

    도로명 주소에는 동 이름이 없어 동까지 글자로 비교하면 빠지고, 글자 포함으로 비교하면 '서구'가 '강서구'에 맞는다.
    """
    if a.region_code:
        return a.region_code.startswith(code)
    tokens = a.address.split()
    districts = [w for w in name.split() if w.endswith(("구", "군"))] or name.split()[:1]
    return all(w in tokens for w in districts)
