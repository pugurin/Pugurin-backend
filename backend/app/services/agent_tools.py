"""매물 추천 채팅의 도구. Gemini 함수 호출로 넘기고, HTTP가 아니라 기존 저장소·서비스를 직접 부른다.

- 모델에게는 필요한 칸만 추려서(한 번에 최대 20건) 넘긴다.
- 도구가 돌려준 단지·경매는 카드(백엔드 원본 데이터)로 대화에 적어 두고, 추천은 그 안에서만 받는다.
- 토지는 아직 받지 않는다.
"""

import logging
import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.adapters.gemini import ToolSpec
from app.core.errors import AppError
from app.core.geo import BBox, m2_to_pyeong
from app.repositories.ports import MarketRepository
from app.repositories.types import (
    AuctionFilter,
    AuctionGroup,
    AuctionSort,
    ComplexMarkerRow,
    DealType,
    PropertyType,
    Range,
    TransactionFilter,
)
from app.services.agent_store import Conversation
from app.services.auction_service import AuctionService
from app.services.interest_report import format_price

logger = logging.getLogger("uvicorn.error")

MAX_RESULTS = 20
MAX_RECOMMENDATIONS = 6
MAX_FOUND = 200  # 대화 하나에 적어 두는 카드 수
MAX_REASON = 100
AUCTION_SCAN = 100  # 지역·가격은 DB에서 거르고, 법정동 코드가 없는 물건만 조회 뒤 구 이름으로 거른다
MAX_REPLY = 600  # 사용자에게 보일 답 길이 상한
BUSAN_PREFIX = "26"
LAND_NOT_READY = "토지 추천은 아직 준비 중이에요. 지도에서 토지 거래를 직접 볼 수 있어요"

_HOME_TYPES = ["apartment", "officetel", "villa"]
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
        "지역 안에서 조건에 맞는 최근 실거래가 있는 단지(아파트·오피스텔·연립다세대)를 최근 거래 순으로 찾는다. "
        "금액은 원 단위 정수(5억 = 500000000). 면적은 전용 평형이다. 사용자가 말하는 'N평대'는 보통 공급 평형이라 "
        "전용으로는 약 0.77배다(예: 30평대 → 전용 23~30평).",
        {
            "type": "object",
            "properties": {
                "area": {
                    "type": "string",
                    "description": "사용자가 말한 지역 이름 그대로(예: '해운대', '부산진구 전포동'). 부산만 찾을 수 있다",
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
                "limit": {"type": "integer", "description": "최대 개수(1~20, 기본 10)"},
            },
            "required": ["area"],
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


def _won(value: float | None) -> int | None:
    return round(value) if value is not None else None


class AgentTools:
    """요청 하나 동안 쓰는 도구 묶음. 찾은 지역·카드는 대화(conversation)에 적어 다음 요청에서도 쓴다."""

    def __init__(self, repo: MarketRepository, auctions: AuctionService, conversation: Conversation, today: date):
        self._repo = repo
        self._auctions = auctions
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
        """지역 이름(area)을 바로 찾는다. 무료 등급 분당 한도를 아끼려고 find_area 호출을 따로 거치지 않는다."""
        code = str(args.get("area_code") or "")
        if code in self._conv.areas:
            return code, self._conv.areas[code]
        name = str(args.get("area") or "").strip()
        if not name:
            raise ToolInputError("area에 지역 이름을 넣으세요(또는 find_area로 찾은 area_code)")
        hits = [h for h in await self._repo.search_regions(name, 5) if h.code.startswith(BUSAN_PREFIX)]
        if not hits:
            raise ToolInputError("부산 밖이거나 모르는 지역이라 데이터가 없어요")
        h = hits[0]
        area = {"name": h.name, "level": h.level, "bbox": list(h.bbox)}
        self._conv.areas[h.code] = area
        return h.code, area

    # ── 단지 ──

    async def _search_complexes(self, args: dict) -> dict:
        if args.get("property_type") == "land":
            return {"error": LAND_NOT_READY}
        code, area = await self._area(args)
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
        rows = [
            r
            for r in await self._repo.complex_markers(BBox(*area["bbox"]), flt)
            if r.complex.region_code.startswith(code)
        ]
        rows.sort(key=lambda r: (r.latest.contract_date, r.transaction_count), reverse=True)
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
        )
        self._complex_conditions = True
        items = []
        for row in rows[:limit]:
            card = _complex_card(row)
            self._remember(f"complex:{card['complex_id']}", card)
            latest = card["latest"]
            items.append(
                {
                    "complex_id": card["complex_id"],
                    "name": card["name"],
                    "latest_price": _price_text(latest["price"]),
                    "latest_deposit": _price_text(latest["deposit"]),
                    "latest_monthly_rent": _price_text(latest["monthly_rent"]),
                    "exclusive_area_pyeong": latest["exclusive_area_pyeong"],
                    "supply_area_pyeong": latest["supply_area_pyeong"],
                    "floor": latest["floor"],
                    "contract_date": latest["contract_date"],
                    "transaction_count": row.transaction_count,
                }
            )
        return {"total": len(rows), "complexes": items}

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
