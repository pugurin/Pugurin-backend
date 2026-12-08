"""매물 추천 채팅: 직장(장소) 기준 통근 시간, 줄임말 장소, 거래가 없을 때 조건 넓히기."""

import asyncio
from datetime import datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.adapters.kakao import Place
from app.adapters.odsay import Route
from app.core.config import Settings
from app.core.dates import KST
from app.core.geo import distance_m
from app.repositories.types import StationHit
from app.services.agent_store import Conversation
from app.services.agent_tools import TOOL_SPECS, AgentTools, expand_place
from app.services.transit_service import TransitResult, UnavailableReason
from tests.conftest import FIXED_NOW
from tests.fakes.app import create_app
from tests.test_agent import REPO, FakeAuctions, ScriptedModel, call, chat, client_with, last_result

AS_OF = datetime(2026, 12, 1, tzinfo=KST)


def probe_cards() -> list[dict]:
    t = AgentTools(REPO, FakeAuctions([]), Conversation(id="p", device_id="d"), FIXED_NOW.date())
    found = asyncio.run(t.run("search_complexes", {"area": "해운대", "limit": 20}))["complexes"]
    return [t._conv.found[f"complex:{c['complex_id']}"] for c in found]


def place_near(card: dict, name: str = "부산소프트웨어마이스터고등학교") -> Place:
    return Place(
        "p1", name, "교육,학문 > 학교 > 고등학교", "부산 해운대구 어딘가", None, card["lat"], card["lng"], None, None
    )


class FakePlaceSearch:
    def __init__(self, places: list[Place]):
        self.places = places
        self.queries: list[str] = []

    async def find_places(self, query: str, limit: int) -> list[Place]:
        self.queries.append(query)
        return [p for p in self.places if query.replace(" ", "") in p.name.replace(" ", "")][:limit]


def route(minutes: int, transfers: int = 0) -> Route:
    return Route(
        total_minutes=minutes,
        transfer_count=transfers,
        fare=1550,
        walk_minutes=5,
        distance_m=1000,
        legs=[],
        map_obj=None,
    )


class FakeTransit:
    """직선거리 1km마다 4분 + 기본 6분. reason을 주면 모든 경로가 그 이유로 없다."""

    def __init__(self, reason: UnavailableReason | None = None):
        self.reason = reason
        self.calls = 0

    async def routes(self, from_lat, from_lng, to_lat, to_lng, limit, *, include_path=False):
        self.calls += 1
        if self.reason is not None:
            return TransitResult([], self.reason, AS_OF)
        minutes = 6 + round(distance_m(from_lat, from_lng, to_lat, to_lng) / 250)
        return TransitResult([route(minutes)], None, AS_OF)


def tools(place_search=None, transit=None, stations=None, repo=REPO) -> AgentTools:
    return AgentTools(
        repo,
        FakeAuctions([]),
        Conversation(id="c", device_id="d"),
        FIXED_NOW.date(),
        stations=stations,
        place_search=place_search,
        transit=transit,
    )


def search(t: AgentTools, **args) -> dict:
    return asyncio.run(t.run("search_complexes", {"limit": 20, **args}))


# ── 직장(장소) 기준 통근 시간 ──


def test_transit_commute_from_place_without_area():
    cards = probe_cards()
    target = place_near(cards[0])
    transit = FakeTransit()
    t = tools(FakePlaceSearch([target]), transit)
    body = search(t, near_place="부산소프트웨어마이스터고", commute_mode="transit", commute_minutes_max=20)
    assert body["place"]["name"] == target.name
    assert body["complexes"]
    for c in body["complexes"]:
        assert c["commute"]["mode"] == "transit"
        assert c["commute"]["minutes"] <= 20
    # 카드(추천에 쓰는 원본)에도 통근 시간을 적어 둔다
    first = t._conv.found[f"complex:{body['complexes'][0]['complex_id']}"]
    assert first["commute"]["place_name"] == target.name
    assert first["commute"]["minutes"] == body["complexes"][0]["commute"]["minutes"]
    assert t.conditions.near_place == target.name
    assert t.conditions.commute_mode == "transit" and t.conditions.commute_minutes_max == 20
    assert t.place == {"name": target.name, "lat": target.lat, "lng": target.lng}
    # 통근 조건이면 가까운 순으로 보여 준다
    minutes = [c["commute"]["minutes"] for c in body["complexes"]]
    assert minutes == sorted(minutes)


def test_commute_checks_are_capped():
    cards = probe_cards()
    transit = FakeTransit()
    t = tools(FakePlaceSearch([place_near(cards[0])]), transit)
    search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=90)
    assert 0 < transit.calls <= 15


def test_walk_commute_is_estimated_without_transit_calls():
    cards = probe_cards()
    transit = FakeTransit()
    t = tools(FakePlaceSearch([place_near(cards[0])]), transit)
    body = search(t, near_place="부산소프트웨어마이스터고", commute_mode="walk", commute_minutes_max=15)
    assert transit.calls == 0
    assert body["complexes"]
    for c in body["complexes"]:
        assert c["commute"]["mode"] == "walk" and c["commute"]["minutes"] <= 15


def test_too_close_for_transit_counts_as_walk():
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit(UnavailableReason.too_close))
    body = search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=30)
    nearest = body["complexes"][0]
    assert nearest["commute"]["mode"] == "walk"


def test_transit_down_falls_back_to_distance_and_says_so():
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit(UnavailableReason.source_unavailable))
    body = search(t, near_place="부산소프트웨어마이스터고")
    assert body["complexes"]
    assert any("대중교통" in n for n in body["not_applied"])
    assert all(c.get("commute") is None or c["commute"]["mode"] == "walk" for c in body["complexes"])


def test_transit_down_with_time_limit_keeps_only_homes_walkable_in_time():
    # 대중교통 시간을 못 받으면 'N분 안'을 확인할 수 없다. 걸어서도 N분 안인 곳만 남긴다
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit(UnavailableReason.source_unavailable))
    body = search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=10)
    assert body["complexes"]
    assert len(body["complexes"]) < len(cards)
    for c in body["complexes"]:
        assert c["commute"]["mode"] == "walk" and c["commute"]["minutes"] <= 10
    assert any("걸어서 10분" in n for n in body["not_applied"])


def recommend(t: AgentTools, ids: list[str]) -> dict:
    items = [{"kind": "complex", "id": i, "reason": "가까워요"} for i in ids]
    return asyncio.run(t.run("recommend", {"items": items, "reply": f"{len(ids)}곳을 찾았어요"}))


def test_recommend_drops_homes_outside_the_commute_limit():
    # 같은 대화에서 시간 조건 없이 찾은 단지(지역 검색·지난 질문)를 모델이 추천해도 'N분 안'이 아니면 뺀다
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit())
    area = search(t, area="해운대")
    near = search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=10)
    inside = {c["complex_id"] for c in near["complexes"][:5]}  # 추천은 6개까지
    timed = {c["complex_id"] for c in near["complexes"]}
    outside = [c["complex_id"] for c in area["complexes"] if c["complex_id"] not in timed]
    assert inside and outside
    result = recommend(t, [*inside, outside[0]])
    assert result["accepted"] == len(inside) and result["dropped"] == 1
    assert {r["complex_id"] for r in t.recommendations} == inside
    assert all(r["commute"]["minutes"] <= 10 for r in t.recommendations)


def test_recommend_drops_homes_timed_to_another_place():
    cards = probe_cards()
    other = place_near(cards[-1], "부산대학교")
    t = tools(FakePlaceSearch([place_near(cards[0]), other]), FakeTransit())
    far = search(t, near_place="부산대학교", commute_minutes_max=90)
    near = search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=10)
    inside = {c["complex_id"] for c in near["complexes"]}
    stale = [c["complex_id"] for c in far["complexes"] if c["complex_id"] not in inside]
    assert stale
    result = recommend(t, [stale[0]])
    assert result["accepted"] == 0 and result["dropped"] == 1


def test_recommend_keeps_everything_without_a_time_limit():
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit())
    area = search(t, area="해운대")
    ids = [c["complex_id"] for c in area["complexes"][:3]]
    assert recommend(t, ids) == {"accepted": 3}


def test_abbreviated_place_is_expanded_before_lookup():
    cards = probe_cards()
    finder = FakePlaceSearch([place_near(cards[0])])
    t = tools(finder, FakeTransit())
    body = search(t, near_place="부산소마고", commute_minutes_max=30)
    assert "부산소프트웨어마이스터고" in finder.queries
    assert body["place"]["name"] == "부산소프트웨어마이스터고등학교"


def test_school_short_names_are_expanded():
    # '구포중으로 30분'처럼 학교를 줄여 말해도 정식 이름으로 찾는다
    assert expand_place("구포중") == "구포중학교"
    assert expand_place("덕천초") == "덕천초등학교"
    assert expand_place("부산중앙고") == "부산중앙고등학교"
    assert expand_place("구포여중") == "구포여자중학교"
    assert expand_place("부산여고") == "부산여자고등학교"
    # 이미 정식 이름이거나 다른 줄임말이면 그대로 둔다
    assert expand_place("구포중학교") == "구포중학교"
    assert expand_place("부산소마고") == "부산소프트웨어마이스터고"
    assert expand_place("부산과고") == "부산과학고"
    assert expand_place("해운대") == "해운대"
    assert expand_place("중") == "중"


def test_school_short_name_is_looked_up_by_full_name():
    cards = probe_cards()
    finder = FakePlaceSearch([place_near(cards[0])])
    t = tools(finder, FakeTransit())
    search(t, near_place="구포중", commute_minutes_max=30)
    assert finder.queries[0] == "구포중학교"


def test_unknown_place_asks_model_to_check_name():
    t = tools(FakePlaceSearch([]), FakeTransit())
    body = search(t, near_place="없는회사", commute_minutes_max=30)
    assert "error" in body and "없는회사" in body["error"]


def test_area_or_place_is_required():
    body = search(tools(FakePlaceSearch([]), FakeTransit()))
    assert "error" in body


def test_place_with_area_keeps_area_filter():
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit())
    body = search(t, area="해운대", near_place="부산소프트웨어마이스터고", commute_minutes_max=60)
    assert body["complexes"]
    assert t.conditions.region.startswith("해운대")


def test_tool_spec_describes_place_commute_and_area_is_optional():
    spec = next(s for s in TOOL_SPECS if s.name == "search_complexes")
    props = spec.parameters["properties"]
    assert {"near_place", "commute_mode", "commute_minutes_max"} <= set(props)
    assert "area" not in spec.parameters.get("required", [])


# ── 조건에 맞는 거래가 없으면 넓혀서 찾는다 ──


class OnlyLongPeriodRepo:
    """36개월로 찾을 때만 거래가 나오는 저장소(최근 12개월엔 그 조건 거래가 없다)."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def complex_markers(self, box, flt):
        if flt.period_months < 36:
            return []
        return await self._inner.complex_markers(box, flt)


def test_widens_period_when_no_recent_deals_and_marks_cards():
    t = tools(repo=OnlyLongPeriodRepo(REPO))
    body = search(t, area="해운대")
    assert body["complexes"]
    assert "period" in body["relaxed"]
    first = t._conv.found[f"complex:{body['complexes'][0]['complex_id']}"]
    assert "이 조건 거래 없음" in first["note"]


def test_widens_price_by_30_percent_when_nothing_matches():
    cheapest = min(c["latest"]["price"] for c in probe_cards() if c["latest"]["price"])
    t = tools()
    body = search(t, area="해운대", period_months=36, price_max=int(cheapest / 1.2))
    assert body["complexes"]
    assert body["relaxed"] == ["price"]
    for c in body["complexes"]:
        assert "이 조건 거래 없음" in t._conv.found[f"complex:{c['complex_id']}"]["note"]


def test_widens_station_distance_when_no_complex_is_that_close():
    probe = tools()
    found = search(probe, area="해운대", period_months=36)["complexes"]
    points = [
        (probe._conv.found[f"complex:{c['complex_id']}"]["lat"], probe._conv.found[f"complex:{c['complex_id']}"]["lng"])
        for c in found
    ]
    base_lat, base_lng = points[0]
    # 가장 가까운 단지가 520~950m 떨어진 자리를 찾아 역 하나를 둔다
    spot = None
    for step in range(1, 80):
        for dlat, dlng in ((step, 0), (-step, 0), (0, step), (0, -step)):
            lat, lng = base_lat + dlat * 0.0005, base_lng + dlng * 0.0005
            nearest = min(distance_m(lat, lng, a, b) for a, b in points)
            if 520 < nearest < 950:
                spot = (lat, lng)
                break
        if spot:
            break
    assert spot, "역을 둘 자리를 찾지 못했다"
    station = StationHit("s1", "가짜역", "2호선", "부산", *spot)
    t = tools(stations=FakeStationsList([station]))
    body = search(t, area="해운대", period_months=36, station_within_m=500)
    assert body["complexes"]
    assert body["relaxed"] == ["station"]
    assert all(c["nearest_station"]["distance_m"] <= 1000 for c in body["complexes"])


def test_matching_results_are_not_marked():
    t = tools()
    body = search(t, area="해운대")
    assert body["complexes"] and "relaxed" not in body
    assert "note" not in t._conv.found[f"complex:{body['complexes'][0]['complex_id']}"]


class FakeStationsList:
    def __init__(self, stations):
        self.stations = stations

    async def all_stations(self):
        return self.stations


# ── API: 카드에 통근 시간·안내, 응답에 기준 장소 ──


class FakeOdsay:
    """TransitService가 부르는 ODsay 자리. 직선거리 1km마다 4분 + 기본 6분."""

    async def search(self, from_lng, from_lat, to_lng, to_lat):
        return [route(6 + round(distance_m(from_lat, from_lng, to_lat, to_lng) / 250))]

    async def lanes(self, map_obj):
        return []


def test_api_returns_commute_note_and_place():
    cards = probe_cards()
    target = place_near(cards[0])

    def search_step(_):
        return call("search_complexes", near_place="부산소프트웨어마이스터고", commute_minutes_max=30)

    def recommend_step(messages):
        first = last_result(messages)["complexes"][0]["complex_id"]
        return call("recommend", items=[{"kind": "complex", "id": first, "reason": "가까워요"}], reply="찾았어요.")

    model = ScriptedModel(search_step, recommend_step)
    app = create_app(
        clock=lambda: FIXED_NOW,
        chat_model=model,
        settings=Settings(),
        agent_place_search=FakePlaceSearch([target]),
        transit_source=FakeOdsay(),
    )
    with TestClient(app, headers={"X-Device-Id": str(uuid4())}) as c:
        r = chat(c, "부산소프트웨어마이스터고에서 대중교통 30분 안 아파트 매매")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    [card] = data["recommendations"]
    assert card["commute"]["place_name"] == target.name
    assert card["commute"]["mode"] in ("transit", "walk") and isinstance(card["commute"]["minutes"], int)
    assert card.get("note") is None
    assert data["place"] == {"name": target.name, "lat": target.lat, "lng": target.lng}
    assert data["applied_conditions"]["near_place"] == target.name
    assert data["applied_conditions"]["commute_minutes_max"] == 30


def test_api_place_is_null_without_place_search():
    def search_step(_):
        return call("search_complexes", area="해운대", deal_type="sale")

    def recommend_step(messages):
        first = last_result(messages)["complexes"][0]["complex_id"]
        return call("recommend", items=[{"kind": "complex", "id": first, "reason": "최근 거래"}], reply="찾았어요.")

    with client_with(ScriptedModel(search_step, recommend_step)) as c:
        data = chat(c, "해운대 아파트 매매").json()["data"]
    assert data["place"] is None
    assert data["recommendations"][0].get("commute") is None


def test_system_prompt_asks_deal_type_and_expands_abbreviations():
    from app.services.agent_service import SYSTEM_PROMPT

    assert "거래 종류" in SYSTEM_PROMPT
    assert "상관없" in SYSTEM_PROMPT  # '상관없다'면 매매로
    assert "줄임말" in SYSTEM_PROMPT
    assert "near_place" in SYSTEM_PROMPT
    assert "구포중 → 구포중학교" in SYSTEM_PROMPT
    # 방법을 말하지 않은 'N분'은 대중교통으로 본다(되묻지 않는다)
    assert "방법을 말하지 않으면 transit" in SYSTEM_PROMPT


# ── 카카오 장소 검색 ──


def test_kakao_find_places_searches_busan_only():
    import httpx

    from app.adapters.kakao import KakaoGeocoder

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        docs = [
            {
                "id": "1",
                "place_name": "부산소프트웨어마이스터고등학교",
                "category_name": "교육,학문 > 학교",
                "address_name": "부산 강서구 봉림동 15",
                "road_address_name": "",
                "x": "128.9",
                "y": "35.2",
            },
            {
                "id": "2",
                "place_name": "다른 지역 학교",
                "category_name": "교육,학문 > 학교",
                "address_name": "경남 김해시 어딘가",
                "road_address_name": "",
                "x": "128.8",
                "y": "35.25",
            },
        ]
        return httpx.Response(200, json={"documents": docs, "meta": {"is_end": True}})

    async def no_sleep(_):
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    geo = KakaoGeocoder("k", http=http, base_url="https://kakao.test", sleep=no_sleep)
    places = asyncio.run(geo.find_places("부산소프트웨어마이스터고", 5))
    assert [p.name for p in places] == ["부산소프트웨어마이스터고등학교"]
    assert places[0].lat == 35.2 and places[0].lng == 128.9
    params = seen[0].url.params
    assert (
        params["query"] == "부산소프트웨어마이스터고" and params["rect"] and seen[0].url.path.endswith("keyword.json")
    )


def test_used_up_transit_budget_falls_back_to_walk_instead_of_nothing():
    # 요청 하나의 ODsay 호출 상한을 다 쓰면 '없음'이 아니라 걸어서 N분 안인 곳으로 찾는다
    cards = probe_cards()
    t = tools(FakePlaceSearch([place_near(cards[0])]), FakeTransit())
    t._commute_left = 0
    body = search(t, near_place="부산소프트웨어마이스터고", commute_minutes_max=10)
    assert body["complexes"]
    assert all(c["commute"]["mode"] == "walk" and c["commute"]["minutes"] <= 10 for c in body["complexes"])
