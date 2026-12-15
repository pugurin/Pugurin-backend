"""PR #78 리뷰 반영: 한도 우회·실패 환불·Gemini 429·안전 차단·기록의 ID·동시 요청·도구 입력·경매 지역."""

import asyncio
import math
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.adapters.gemini import ModelRateLimited, ModelReply, ToolCall
from app.core.config import Settings
from app.core.dates import KST
from app.repositories.ports import SourceUnavailable
from app.services.agent_service import MAX_CALLS_PER_ROUND, AgentService
from app.services.agent_store import (
    Conversation,
    ConversationBusy,
    MemoryChatQuota,
    MemoryConversationStore,
    QuotaLimits,
)
from app.services.agent_tools import AgentTools
from tests.conftest import FIXED_NOW
from tests.fakes.app import create_app
from tests.test_agent import REPO, FakeAuctions, ScriptedModel, auction, call, chat, run, tools

LIMITS = QuotaLimits(per_minute=100, per_day=100, ip_per_minute=100, ip_per_day=100, global_per_day=100)


def client(model, *, device=None, **settings) -> TestClient:
    app = create_app(clock=lambda: FIXED_NOW, chat_model=model, settings=Settings(**settings))
    return TestClient(app, headers={"X-Device-Id": str(device or uuid4())})


def search_and_recommend():
    def search(_):
        return call("search_complexes", area="해운대", limit=3)

    def recommend(messages):
        ids = [c["complex_id"] for c in messages[-1].results[0].response["complexes"]]
        return call(
            "recommend",
            items=[{"kind": "complex", "id": i, "reason": "최근 거래"} for i in ids[:2]],
            reply="해운대구에서 2곳을 골랐어요.",
        )

    return search, recommend


# ── 한도: 기기 ID를 바꿔도 IP·서비스 전체 한도에 걸린다 ──


def test_changing_device_id_still_hits_ip_limit():
    app = create_app(clock=lambda: FIXED_NOW, chat_model=ScriptedModel(), settings=Settings(agent_ip_per_minute=2))
    with TestClient(app) as c:
        codes = [
            chat(c, "해운대 5억", headers={"X-Device-Id": str(uuid4())}).status_code for _ in range(3)
        ]  # fmt: skip
    assert codes == [200, 200, 429]


def test_service_wide_daily_cap_blocks_every_device():
    app = create_app(
        clock=lambda: FIXED_NOW, chat_model=ScriptedModel(), settings=Settings(agent_global_per_day=2)
    )  # fmt: skip
    with TestClient(app) as c:
        codes = [chat(c, "해운대", headers={"X-Device-Id": str(uuid4())}).status_code for _ in range(3)]
        r = chat(c, "해운대", headers={"X-Device-Id": str(uuid4())})
    assert codes == [200, 200, 429]
    assert r.json()["error"]["code"] == "RATE_LIMITED" and "오늘" in r.json()["error"]["message"]


def test_zero_disables_ip_and_global_limits():
    app = create_app(
        clock=lambda: FIXED_NOW,
        chat_model=ScriptedModel(),
        settings=Settings(agent_ip_per_minute=0, agent_ip_per_day=0, agent_global_per_day=0),
    )
    with TestClient(app) as c:
        assert all(chat(c, "해운대", headers={"X-Device-Id": str(uuid4())}).status_code == 200 for _ in range(4))


# ── 실패하면 하루 한도를 돌려준다 ──


def test_failed_chat_does_not_use_daily_quota():
    class Broken:
        async def generate(self, *a, **k):
            raise SourceUnavailable("Gemini 호출 실패: 503 UNAVAILABLE")

    now = datetime(2026, 12, 7, 10, 0, tzinfo=KST)
    quota = MemoryChatQuota(
        QuotaLimits(per_minute=100, per_day=1, ip_per_minute=100, ip_per_day=1, global_per_day=1), lambda: now
    )
    service = AgentService(Broken(), MemoryConversationStore(), quota, REPO, FakeAuctions([]), lambda: FIXED_NOW)

    async def go():
        for _ in range(3):  # 하루 1회 한도지만 실패는 세지 않는다
            with pytest.raises(Exception) as e:
                await service.chat(uuid4(), "1.2.3.4", None, "해운대")
            assert getattr(e.value, "status_code", None) == 503
        service._model = ScriptedModel()
        await service.chat(uuid4(), "1.2.3.4", None, "해운대")

    asyncio.run(go())


def test_minute_counter_is_not_refunded():
    now = datetime(2026, 12, 7, 10, 0, tzinfo=KST)
    quota = MemoryChatQuota(
        QuotaLimits(per_minute=1, per_day=100, ip_per_minute=100, ip_per_day=100, global_per_day=100), lambda: now
    )

    async def go():
        ticket = await quota.hit("d", "ip")
        await quota.refund(ticket)
        return (await quota.hit("d", "ip")).allowed

    assert asyncio.run(go()) is False


# ── Gemini 429는 429 RATE_LIMITED로 ──


def test_gemini_quota_is_429_with_retry_after_and_refunds():
    class Limited:
        async def generate(self, *a, **k):
            raise ModelRateLimited(retry_after=37, limit="RPM")

    with client(Limited(), agent_per_day=1) as c:
        r = chat(c, "해운대 5억")
        again = chat(c, "해운대 5억")  # 하루 1회지만 앞의 실패는 환불됐다
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "37"
    body = r.json()["error"]
    assert body["code"] == "RATE_LIMITED"
    assert "AI 사용량" in body["message"] and "1분" in body["message"]
    assert again.status_code == 429 and again.headers["Retry-After"] == "37"


# ── 안전 차단은 "결과 없음"이 아니라 따로 안내 ──


def test_safety_block_gets_its_own_message():
    class Blocked:
        async def generate(self, *a, **k):
            return ModelReply(text=None, blocked=True)

    with client(Blocked()) as c:
        body = chat(c, "아무 말").json()["data"]
    assert "답할 수 없어요" in body["reply"]
    assert "찾지 못했어요" not in body["reply"]
    assert body["recommendations"] == []


# ── 대화 기록에는 ID 대신 번호·이름만 ──


def test_history_has_numbers_and_names_not_ids_and_pick_refers_back():
    search, recommend = search_and_recommend()
    first = ScriptedModel(search, recommend)
    device = uuid4()
    with client(first, device=device) as c:
        body = chat(c, "해운대 아파트").json()["data"]
        conv = body["conversation_id"]
        ids = [r["complex_id"] for r in body["recommendations"]]
        second = ScriptedModel(lambda _: call("get_complex", pick=2), final="두 번째 단지 정보예요.")
        c.app.state.container.agent_service._model = second
        chat(c, "두 번째 거 자세히", conv)
    history = " ".join(m.text or "" for m in second.calls[0][0])
    assert "1. " in history and "2. " in history
    assert not any(i in history for i in ids)
    detail = second.calls[1][0][-1].results[0].response
    assert detail["complex_id"] == ids[1]


def test_recommend_accepts_pick_number_from_last_answer():
    t = tools()
    ids = [c["complex_id"] for c in run(t, "search_complexes", area="해운대", limit=3)["complexes"]]
    t._conv.picks = [f"complex:{i}" for i in ids]
    run(t, "recommend", items=[{"kind": "complex", "pick": 3, "reason": "다시"}], reply="다시 골랐어요")
    assert [r["complex_id"] for r in t.recommendations] == [ids[2]]
    assert "error" in run(t, "get_complex", pick=9)


def test_reply_drops_ids_and_is_capped():
    leaked = str(uuid4())

    def recommend(_):
        return call("recommend", items=[], reply=f"단지 {leaked}를 보세요. " + "가" * 2000)

    with client(ScriptedModel(recommend)) as c:
        reply = chat(c, "해운대").json()["data"]["reply"]
    assert leaked not in reply
    assert len(reply) <= 600


# ── 같은 대화에 동시에 보내면 409 ──


def test_same_conversation_at_once_is_409_and_refunded():
    store = MemoryConversationStore()

    async def go():
        await store.save(Conversation(id="c1", device_id="d"))
        async with store.lock("c1"):
            with pytest.raises(ConversationBusy):
                async with store.lock("c1"):
                    pass
        async with store.lock("c1"):  # 풀린 뒤에는 다시 잡힌다
            pass

    asyncio.run(go())

    model = ScriptedModel(delay=0.3)
    device = uuid4()
    with client(model, device=device) as c:
        conv = chat(c, "해운대").json()["data"]["conversation_id"]
        service = c.app.state.container.agent_service

        async def both():
            return await asyncio.gather(
                service.chat(device, "ip", conv, "하나"), service.chat(device, "ip", conv, "둘"), return_exceptions=True
            )

        results = asyncio.run(both())
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1 and errors[0].status_code == 409


# ── 한 라운드에 도구 호출 개수 상한 ──


def test_too_many_parallel_calls_are_refused():
    many = ModelReply(
        text=None,
        calls=tuple(
            ToolCall("search_auctions", {"area": "해운대"}, id=f"c{i}") for i in range(MAX_CALLS_PER_ROUND + 3)
        ),
    )
    model = ScriptedModel(lambda _: many)
    fake = FakeAuctions([])
    searches = 0
    original = fake.search

    async def counting(*a, **k):
        nonlocal searches
        searches += 1
        return await original(*a, **k)

    fake.search = counting
    service = AgentService(
        model, MemoryConversationStore(), MemoryChatQuota(LIMITS, lambda: FIXED_NOW), REPO, fake, lambda: FIXED_NOW
    )
    asyncio.run(service.chat(uuid4(), "ip", None, "해운대 경매"))
    results = model.calls[1][0][-1].results
    assert len(results) == MAX_CALLS_PER_ROUND + 3  # 모든 호출에 답은 한다
    assert searches == MAX_CALLS_PER_ROUND
    assert all("error" in r.response for r in results[MAX_CALLS_PER_ROUND:])


# ── 도구 입력: NaN·무한대는 500이 아니라 도구 오류 ──


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e400", float("nan")])
def test_nan_and_inf_are_tool_errors(value):
    t = tools()
    assert "error" in run(t, "search_complexes", area="해운대", limit=value)
    assert "error" in run(t, "search_complexes", area="해운대", price_max=value)
    assert "error" in run(t, "search_auctions", area="해운대", price_max=value)


# ── 경매 지역: 법정동 코드로, 없으면 구 단위·토큰으로 ──


def test_auction_area_uses_region_code_then_district_tokens():
    fake = FakeAuctions(
        [
            auction("도로명", "부산광역시 해운대구 해운대로 100", 300_000_000, region_code="2635010500"),
            auction("코드없음-구일치", "부산광역시 해운대구 센텀중앙로 1", 300_000_000),
            auction("강서구", "부산광역시 강서구 명지동 1", 300_000_000),
            auction("다른동", "부산광역시 해운대구 중동 1", 300_000_000, region_code="2635010600"),
        ]
    )
    t = tools(fake)
    found = run(t, "search_auctions", area="해운대구 우동", price_max=500_000_000)
    ids = [a["auction_id"] for a in found["auctions"]]
    assert "도로명" in ids  # 주소에 '우동'이 없어도 법정동 코드로 찾는다
    assert "코드없음-구일치" in ids  # 코드가 없으면 구까지만 비교
    assert "다른동" not in ids
    assert fake.flt.region_code == "2635010500"  # 지역·가격은 DB에서 거른다(500건만 보고 놓치지 않게)
    assert fake.flt.min_price.max == 500_000_000

    t2 = tools(FakeAuctions([auction("강서구", "부산광역시 강서구 명지동 1", 300_000_000)]))
    assert run(t2, "search_auctions", area="서구")["auctions"] == []  # '서구'가 '강서구'에 맞지 않는다


def test_retry_after_minutes_text_rounds_up():
    from app.routers.agent import ai_limited_message

    assert "1분" in ai_limited_message(37)
    assert f"{math.ceil(130 / 60)}분" in ai_limited_message(130)


def test_quota_day_resets_and_ticket_keys_are_dated():
    now = [datetime(2026, 12, 7, 23, 59, 30, tzinfo=KST)]
    quota = MemoryChatQuota(
        QuotaLimits(per_minute=100, per_day=1, ip_per_minute=100, ip_per_day=100, global_per_day=100), lambda: now[0]
    )

    async def go():
        assert (await quota.hit("d", "ip")).allowed
        assert not (await quota.hit("d", "ip")).allowed
        now[0] += timedelta(minutes=1)
        return (await quota.hit("d", "ip")).allowed

    assert asyncio.run(go())


def test_device_limit_message_says_when_to_retry():
    with client(ScriptedModel(), agent_per_minute=1) as c:
        chat(c, "1")
        minute = chat(c, "2").json()["error"]["message"]
    with client(ScriptedModel(), agent_per_day=1) as c:
        chat(c, "1")
        day = chat(c, "2").json()["error"]["message"]
    assert "1분 뒤" in minute
    assert "내일" in day or "시간 뒤" in day


# ── 지역 이름 해석(#81): 읍·면, 같은 이름, 줄인 구·군 이름, 별칭 ──


class RegionsOnly:
    """search_regions만 있는 가짜 저장소(실제 지역 검색 함수를 그대로 쓴다)."""

    def __init__(self):
        from app.repositories.memory.market import region_boxes
        from app.repositories.types import RegionRef

        names = {
            "26350": "해운대구",
            "2635010500": "우동",
            "2635010800": "송정동",
            "26440": "강서구",
            "2644010900": "송정동",
            "26230": "부산진구",
            "2623010200": "부전동",
            "26710": "기장군",
            "2671025025": "기장읍 서부리",
            "2671025621": "정관읍 방곡리",
            "2671025625": "정관읍 달산리",
            "2671025924": "일광읍 동백리",
            "2671025930": "일광읍 원리",
            "2671033024": "철마면 송정리",
        }
        self.regions = {
            code: RegionRef(code, name, 35.2 + i * 0.01, 129.0 + i * 0.01)
            for i, (code, name) in enumerate(names.items())
        }
        self.boxes = region_boxes(self.regions, [])

    async def search_regions(self, query, limit):
        from app.repositories.memory.market import search_region_hits

        return search_region_hits(self.regions, self.boxes, query, limit)


def area_of(name):
    t = AgentTools(RegionsOnly(), FakeAuctions([]), Conversation(id="c", device_id="d"), FIXED_NOW.date())
    return asyncio.run(t._area({"area": name}))


@pytest.mark.parametrize(
    ("name", "code", "region"),
    [
        ("정관", "26710256", "기장군 정관읍"),  # 읍만 말하면 리 하나가 아니라 읍 전체
        ("정관읍", "26710256", "기장군 정관읍"),
        ("기장군 일광읍", "26710259", "기장군 일광읍"),
        ("일광", "26710259", "기장군 일광읍"),
        ("정관읍 달산리", "2671025625", "기장군 정관읍 달산리"),  # 리까지 말하면 그 리
        ("기장 서부리", "2671025025", "기장군 기장읍 서부리"),  # '기장군'을 줄여 말해도
        ("해운대 송정동", "2635010800", "해운대구 송정동"),
        ("센텀", "2635010500", "해운대구 우동"),  # 별칭
        ("서면", "2623010200", "부산진구 부전동"),
        ("해운대", "26350", "해운대구"),
    ],
)
def test_area_names_people_use(name, code, region):
    got_code, area = area_of(name)
    assert (got_code, area["name"]) == (code, region)


def test_same_dong_name_in_two_districts_asks_which():
    from app.services.agent_tools import ToolInputError

    with pytest.raises(ToolInputError) as e:
        area_of("송정")
    assert "강서구 송정동" in str(e.value) and "해운대구 송정동" in str(e.value)


def test_eup_area_box_covers_all_its_ri():
    t = AgentTools(RegionsOnly(), FakeAuctions([]), Conversation(id="c", device_id="d"), FIXED_NOW.date())
    _, area = asyncio.run(t._area({"area": "정관"}))
    boxes = [t._repo.boxes[c] for c in ("2671025621", "2671025625")]
    min_lng, min_lat, max_lng, max_lat = area["bbox"]
    assert all(min_lng <= b[0] and min_lat <= b[1] and b[2] <= max_lng and b[3] <= max_lat for b in boxes)


@pytest.mark.parametrize(
    ("typo", "code"),
    [
        ("해운대구 송졍동", "2635010800"),
        ("부젼동", "2623010200"),
        ("강서구", "26440"),  # 오타가 아니면 그대로
    ],
)
def test_area_typos_are_forgiven(typo, code):
    got_code, _ = area_of(typo)
    assert got_code == code


@pytest.mark.parametrize("name", ["서울", "강남구", "아무데나", "뉴욕"])
def test_unrelated_names_are_not_guessed(name):
    from app.services.agent_tools import ToolInputError

    with pytest.raises(ToolInputError):
        area_of(name)


def test_typo_in_a_name_shared_by_two_districts_still_asks_which():
    from app.services.agent_tools import ToolInputError

    with pytest.raises(ToolInputError) as e:
        area_of("송졍동")
    assert "강서구 송정동" in str(e.value) and "해운대구 송정동" in str(e.value)
