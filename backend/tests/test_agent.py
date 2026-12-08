"""매물 추천 채팅 에이전트: 도구, 대화 루프, 한도, API. Gemini는 부르지 않는다(가짜 모델)."""

import asyncio
from datetime import date, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.adapters.gemini import ChatMessage, ModelReply, ToolCall
from app.core.config import Settings
from app.core.dates import KST, latest_etl_time
from app.repositories.ports import SourceUnavailable
from app.repositories.types import Auction, AuctionGroup, AuctionPage, AuctionSource
from app.services.agent_store import Conversation, MemoryChatQuota, MemoryConversationStore, QuotaLimits
from app.services.agent_tools import LAND_NOT_READY, AgentTools
from tests.conftest import API, FIXED_NOW
from tests.fakes.app import create_app, sample_repo

REPO = sample_repo(latest_etl_time(FIXED_NOW))


def call(name: str, **args) -> ModelReply:
    return ModelReply(text=None, calls=(ToolCall(name, args, id=f"c-{name}"),))


def last_result(messages: list[ChatMessage]) -> dict:
    return messages[-1].results[0].response


class ScriptedModel:
    """steps: (이번까지의 messages) → ModelReply 함수 목록. 다 쓰면 글로 답한다."""

    def __init__(self, *steps, final: str = "해운대구에서 찾았어요.", delay: float = 0):
        self.steps = list(steps)
        self.final = final
        self.delay = delay
        self.calls: list[tuple[list[ChatMessage], bool]] = []

    async def generate(self, system, messages, tools, *, allow_tools):
        self.calls.append((list(messages), allow_tools))
        if self.delay:
            await asyncio.sleep(self.delay)
        if allow_tools and self.steps:
            return self.steps.pop(0)(messages)
        return ModelReply(text=self.final, input_tokens=10, output_tokens=5)


def find_haeundae(_):
    return call("find_area", query="해운대")


def search_under_10eok(messages):
    code = last_result(messages)["areas"][0]["area_code"]
    return call("search_complexes", area_code=code, price_max=1_000_000_000, exclusive_area_pyeong_min=20)


def recommend_first_and_fake(messages):
    first = last_result(messages)["complexes"][0]["complex_id"]
    return call(
        "recommend",
        items=[
            {"kind": "complex", "id": first, "reason": "최근 매매 8.5억"},
            {"kind": "complex", "id": str(uuid4()), "reason": "지어낸 단지"},
            {"kind": "auction", "id": "없는경매", "reason": "지어낸 경매"},
        ],
    )


def client_with(model, **settings) -> TestClient:
    app = create_app(clock=lambda: FIXED_NOW, chat_model=model, settings=Settings(**settings))
    return TestClient(app, headers={"X-Device-Id": str(uuid4())})


def chat(c: TestClient, message: str, conversation_id: str | None = None, **kw):
    return c.post(f"{API}/agent/chat", json={"conversation_id": conversation_id, "message": message}, **kw)


# ── API ──


def test_recommends_only_ids_tools_returned_with_backend_card_data():
    model = ScriptedModel(find_haeundae, search_under_10eok, recommend_first_and_fake)
    with client_with(model) as c:
        r = chat(c, "해운대에 10억 이하 아파트")
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["reply"] == "해운대구에서 찾았어요."
    assert body["needs_more_info"] is False
    [card] = body["recommendations"]  # 지어낸 ID 2개는 버린다
    assert card["kind"] == "complex" and card["reason"] == "최근 매매 8.5억"
    assert card["latest"]["price"] <= 1_000_000_000  # 카드 값은 모델이 아니라 원본 거래
    assert set(card["latest"]) == {
        "deal_type", "price", "deposit", "monthly_rent", "exclusive_area_pyeong",
        "supply_area_pyeong", "floor", "contract_date",
    }  # fmt: skip
    assert body["applied_conditions"]["region"] == "해운대구"
    assert body["applied_conditions"]["property_type"] == "apartment"
    assert body["applied_conditions"]["deal_type"] == "sale"
    assert body["applied_conditions"]["price_max"] == 1_000_000_000
    assert body["applied_conditions"]["exclusive_area_pyeong_min"] == 20
    assert r.json()["meta"]["data_as_of"]
    # 도구 결과는 가격을 읽기 쉬운 글자로도 준다
    top = model.calls[2][0][-1].results[0].response["complexes"][0]
    assert top["latest_price"].endswith(("억", "만"))


def test_asks_back_when_region_or_budget_missing():
    model = ScriptedModel(lambda _: call("recommend", items=[], needs_more_info=True), final="어느 지역을 보세요?")
    with client_with(model) as c:
        body = chat(c, "아파트 사고 싶어").json()["data"]
    assert body["needs_more_info"] is True
    assert body["recommendations"] == []
    assert body["applied_conditions"] is None


def test_stops_tools_after_6_rounds_and_finishes_with_text():
    model = ScriptedModel(*[find_haeundae] * 10, final="여기까지 찾았어요.")
    with client_with(model) as c:
        body = chat(c, "해운대 5억").json()["data"]
    assert body["reply"] == "여기까지 찾았어요."
    assert [allow for _, allow in model.calls] == [True] * 6 + [False]


def test_conversation_continues_for_same_device_only():
    model = ScriptedModel()
    app = create_app(clock=lambda: FIXED_NOW, chat_model=model, settings=Settings())
    device = str(uuid4())
    with TestClient(app) as c:
        first = chat(c, "안녕", headers={"X-Device-Id": device}).json()["data"]["conversation_id"]
        again = chat(c, "다시", first, headers={"X-Device-Id": device}).json()["data"]["conversation_id"]
        other = chat(c, "남의 대화", first, headers={"X-Device-Id": str(uuid4())}).json()["data"]["conversation_id"]
    assert again == first
    assert other != first
    history = [m.text for m in model.calls[1][0]]
    assert history == ["안녕", "해운대구에서 찾았어요.", "다시"]
    assert [m.text for m in model.calls[2][0]] == ["남의 대화"]


def test_without_key_is_503_source_unavailable():
    with client_with(None) as c:
        r = chat(c, "해운대 5억")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "SOURCE_UNAVAILABLE"


def test_model_failure_and_timeout_are_503():
    class Broken:
        async def generate(self, *a, **k):
            raise SourceUnavailable("Gemini 호출 실패: 429 RESOURCE_EXHAUSTED")

    with client_with(Broken()) as c:
        assert chat(c, "해운대 5억").status_code == 503
    with client_with(ScriptedModel(delay=0.5), agent_timeout_seconds=0.05) as c:
        r = chat(c, "해운대 5억")
    assert r.status_code == 503 and r.json()["error"]["code"] == "SOURCE_UNAVAILABLE"


def test_chat_limit_per_device_is_429_with_retry_after():
    with client_with(ScriptedModel(), agent_per_minute=2) as c:
        assert chat(c, "1").status_code == 200
        assert chat(c, "2").status_code == 200
        r = chat(c, "3")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "RATE_LIMITED"
    assert 1 <= int(r.headers["Retry-After"]) <= 60


@pytest.mark.parametrize("message", ["", "   ", "가" * 501])
def test_message_must_be_1_to_500_chars(message):
    with client_with(ScriptedModel()) as c:
        r = chat(c, message)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


# ── 한도 ──


def test_daily_quota_resets_at_kst_midnight():
    now = datetime(2026, 12, 1, 23, 0, tzinfo=KST)
    quota = MemoryChatQuota(QuotaLimits(per_minute=100, per_day=2), now=lambda: now)

    async def run():
        return [await quota.hit("d", "ip") for _ in range(3)]

    first, second, third = asyncio.run(run())
    assert first.allowed and second.allowed
    assert not third.allowed and third.retry_after == 3600


def test_memory_conversation_expires_after_30_minutes():
    clock = [0.0]
    store = MemoryConversationStore(monotonic=lambda: clock[0])
    asyncio.run(store.save(Conversation(id="c", device_id="d")))
    clock[0] = 30 * 60 - 1
    assert asyncio.run(store.load("c")) is not None
    clock[0] = 30 * 60 + 1
    assert asyncio.run(store.load("c")) is None


# ── 도구 ──


class FakeAuctions:
    def __init__(self, items):
        self.items = items
        self.flt = None

    async def search(self, flt, *, sort, page, page_size):
        self.flt = flt
        return AuctionPage(self.items, len(self.items)), FIXED_NOW


def auction(aid: str, address: str, min_price: int, group=AuctionGroup.apartment, region_code=None) -> Auction:
    return Auction(
        id=aid, source=AuctionSource.court, case_no="2026타경1", court_name="부산지방법원", title=f"{aid} 101동",
        usage="아파트", group=group, address=address, lat=35.16, lng=129.16, location_precise=True, complex_id=None,
        appraisal_price=500_000_000, min_price=min_price, deposit=None, fail_count=1, sale_date=date(2026, 12, 18),
        bid_start_at=None, bid_end_at=None, land_area_m2=None, building_area_m2=84.0, is_share=False, status=None,
        closed_at=None, region_code=region_code,
    )  # fmt: skip


def tools(auctions=None) -> AgentTools:
    return AgentTools(REPO, auctions or FakeAuctions([]), Conversation(id="c", device_id="d"), FIXED_NOW.date())


def run(t: AgentTools, name: str, **args) -> dict:
    return asyncio.run(t.run(name, args))


def test_find_area_outside_busan_has_no_data():
    t = tools()
    assert run(t, "find_area", query="서울 강남")["found"] is False


def test_land_is_not_recommended_yet():
    t = tools()
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    assert run(t, "search_complexes", area_code=code, property_type="land") == {"error": LAND_NOT_READY}
    assert run(t, "search_auctions", area_code=code, property_group="land") == {"error": LAND_NOT_READY}


def test_search_needs_find_area_first_and_rejects_bad_values():
    t = tools()
    assert "find_area" in run(t, "search_complexes", area_code="26350")["error"]
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    assert "error" in run(t, "search_complexes", area_code=code, deal_type="lease")
    assert "error" in run(t, "search_complexes", area_code=code, price_max="많이")


def test_search_complexes_stays_in_area_newest_first_and_caps_results():
    t = tools()
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    found = run(t, "search_complexes", area_code=code, limit=50)
    assert len(found["complexes"]) <= 20
    dates = [c["contract_date"] for c in found["complexes"]]
    assert dates == sorted(dates, reverse=True)
    cards = [v for k, v in t._conv.found.items() if k.startswith("complex:")]
    assert cards and all(REPO._complexes[UUID(c["complex_id"])].region_code.startswith(code) for c in cards)


def test_auction_price_is_filtered_after_lookup_and_by_area_name():
    fake = FakeAuctions(
        [
            auction("싼", "부산광역시 해운대구 우동 1", 300_000_000),
            auction("비싼", "부산광역시 해운대구 우동 2", 700_000_000),
            auction("다른구", "부산광역시 수영구 남천동 3", 300_000_000),
        ]
    )
    t = tools(fake)
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    found = run(t, "search_auctions", area_code=code, price_max=500_000_000)
    assert [a["auction_id"] for a in found["auctions"]] == ["싼"]
    assert AuctionGroup.land not in fake.flt.groups and fake.flt.exclude_share is True
    run(t, "recommend", items=[{"kind": "auction", "id": "싼", "reason": "감정가의 60%"}])
    [card] = t.recommendations
    assert card["min_price"] == 300_000_000 and card["min_price_ratio"] == 60 and card["sale_date"] == "2026-12-18"
    assert t.conditions.deal_type is None and t.conditions.price_max == 500_000_000


def test_auction_data_not_ready_is_told_to_model():
    class NotReady:
        async def search(self, *a, **k):
            from app.core.errors import data_not_ready

            raise data_not_ready("경매·공매 데이터가 아직 없어요")

    t = tools(NotReady())
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    assert run(t, "search_auctions", area_code=code) == {"error": "경매·공매 데이터가 아직 없어요"}


def test_recommend_caps_at_6_and_get_complex_only_for_found_ids():
    t = tools()
    code = run(t, "find_area", query="해운대")["areas"][0]["area_code"]
    ids = [c["complex_id"] for c in run(t, "search_complexes", area_code=code, limit=20)["complexes"]]
    assert "error" in run(t, "get_complex", complex_id=str(uuid4()))
    detail = run(t, "get_complex", complex_id=ids[0])
    assert detail["name"] and len(detail["recent_transactions"]) <= 10
    run(t, "recommend", items=[{"kind": "complex", "id": i, "reason": "r" * 300} for i in ids + ids])
    assert len(t.recommendations) == min(6, len(ids))
    assert all(len(c["reason"]) == 100 for c in t.recommendations)


# ── Gemini 호출 줄이기(무료 등급 분당 한도) ──


def test_search_takes_area_name_without_find_area():
    t = tools()
    found = run(t, "search_complexes", area="해운대", limit=5)
    assert found["complexes"]
    assert t.conditions.region == "해운대구"
    assert "부산" in run(t, "search_complexes", area="서울 강남")["error"]
    assert run(t, "search_auctions", area="해운대") == {"total": 0, "auctions": []}


def test_tool_specs_drop_find_area_and_search_by_area_name():
    from app.services.agent_tools import TOOL_SPECS

    specs = {s.name: s for s in TOOL_SPECS}
    assert "find_area" not in specs
    assert specs["search_auctions"].parameters["required"] == ["area"]
    # 단지는 지역(area) 대신 기준 장소(near_place)로도 찾는다
    assert "required" not in specs["search_complexes"].parameters
    assert "reply" in specs["recommend"].parameters["required"]


def test_finishes_in_two_model_calls_when_recommend_carries_the_reply():
    def search(_):
        return call("search_complexes", area="해운대", price_max=1_000_000_000)

    def recommend(messages):
        first = last_result(messages)["complexes"][0]["complex_id"]
        return call(
            "recommend",
            items=[{"kind": "complex", "id": first, "reason": "최근 매매"}],
            reply="해운대구 10억 이하 단지를 골랐어요.",
        )

    model = ScriptedModel(search, recommend, final="이 글은 쓰이면 안 돼요")
    with client_with(model) as c:
        body = chat(c, "해운대 10억 이하 아파트").json()["data"]
    assert len(model.calls) == 2
    assert body["reply"] == "해운대구 10억 이하 단지를 골랐어요."
    assert len(body["recommendations"]) == 1


def test_asks_back_in_one_model_call():
    model = ScriptedModel(
        lambda _: call("recommend", items=[], needs_more_info=True, reply="어느 지역에서 찾으세요?"),
        final="쓰이면 안 돼요",
    )
    with client_with(model) as c:
        body = chat(c, "아파트 사고 싶어").json()["data"]
    assert len(model.calls) == 1
    assert body["reply"] == "어느 지역에서 찾으세요?"
    assert body["needs_more_info"] is True
