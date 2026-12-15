"""매물 추천 채팅: 복잡한 조건(신축·대단지·역세권·초등학교·학구도·종합병원·정렬)으로 단지를 거른다."""

import asyncio
from datetime import datetime
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.kakao import KakaoGeocoder
from app.core.dates import KST
from app.core.geo import distance_m
from app.repositories.types import Hospital, HospitalTier, School, SchoolLevel, SchoolZone, StationHit
from app.services.agent_store import Conversation
from app.services.agent_tools import TOOL_SPECS, AgentTools
from tests.conftest import FIXED_NOW
from tests.fakes.app import create_app
from tests.test_agent import REPO, FakeAuctions, ScriptedModel, call, chat, client_with, last_result


def school(i: str, name: str, lat: float, lng: float, level=SchoolLevel.elementary) -> School:
    return School(i, name, "초등학교", level, "공립", "남여공학", "부산", lat, lng, None, None, None)


def hospital(i: str, name: str, lat: float, lng: float) -> Hospital:
    return Hospital(i, name, "종합병원", HospitalTier.general, "부산", lat, lng, None, None, None)


class FakePlaces:
    def __init__(self, schools=(), zones=None, hospitals=(), ready=True):
        self.schools = list(schools)
        self.zones = zones or {}
        self.hospitals = list(hospitals)
        self.ready = ready
        self.calls: list[str] = []

    async def data_as_of(self):
        return datetime(2026, 12, 1, tzinfo=KST) if self.ready else None

    async def school_zone_info(self):
        return object() if self.zones else None

    async def schools_in(self, bbox, levels, *, today, limit):
        self.calls.append("schools_in")
        return [s for s in self.schools if s.level in levels and bbox.contains(s.lat, s.lng)][:limit]

    async def search_schools(self, query, limit, *, today):
        return [s for s in self.schools if query in s.name][:limit]

    async def school_zone(self, school_id):
        geometry = self.zones.get(school_id)
        return SchoolZone(school_id, "통학구역", geometry) if geometry else None

    async def hospitals_in(self, bbox, tiers, *, limit):
        return [h for h in self.hospitals if h.tier in tiers and bbox.contains(h.lat, h.lng)][:limit]


class FakeStations:
    def __init__(self, stations=()):
        self.stations = list(stations)

    async def all_stations(self):
        return self.stations


def tools(places=None, stations=None) -> AgentTools:
    return AgentTools(
        REPO,
        FakeAuctions([]),
        Conversation(id="c", device_id="d"),
        FIXED_NOW.date(),
        places=places,
        stations=stations,
    )


def run(t: AgentTools, **args) -> dict:
    return asyncio.run(t.run("search_complexes", {"area": "해운대", "limit": 20, **args}))


def everything() -> list[dict]:
    return run(tools())["complexes"]


def square(lat: float, lng: float, d: float = 0.0008) -> dict:
    ring = [[lng - d, lat - d], [lng + d, lat - d], [lng + d, lat + d], [lng - d, lat + d], [lng - d, lat - d]]
    return {"type": "Polygon", "coordinates": [ring]}


def card(t: AgentTools, complex_id: str) -> dict:
    return t._conv.found[f"complex:{complex_id}"]


# ── 단지 정보로 거르기(준공연도·세대수) ──


def test_results_carry_build_year_and_households():
    top = everything()[0]
    assert isinstance(top["build_year"], int)
    assert isinstance(top["household_count"], int)


def test_new_and_large_complexes_only():
    base = everything()
    found = run(tools(), build_year_min=2015, household_min=700)["complexes"]
    assert found
    assert all(c["build_year"] >= 2015 and c["household_count"] >= 700 for c in found)
    assert len(found) < len(base)


def test_build_year_max_for_old_complexes():
    found = run(tools(), build_year_max=2000)["complexes"]
    assert found and all(c["build_year"] <= 2000 for c in found)


# ── 역세권 ──


def test_station_within_keeps_only_complexes_near_a_station():
    probe = tools()
    target = run(probe)["complexes"][0]
    lat, lng = card(probe, target["complex_id"])["lat"], card(probe, target["complex_id"])["lng"]
    stations = FakeStations([StationHit("s1", "가짜역 2호선", "부산도시철도 2호선", "부산", lat + 0.001, lng)])
    found = run(tools(stations=stations), station_within_m=300)["complexes"]
    assert target["complex_id"] in [x["complex_id"] for x in found]
    for x in found:
        assert x["nearest_station"]["name"] == "가짜역 2호선"
        assert x["nearest_station"]["distance_m"] <= 300
    assert len(found) < len(everything())


def test_station_near_sort_orders_by_distance():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    stations = FakeStations([StationHit("s1", "가짜역", None, "부산", c["lat"], c["lng"])])
    found = run(tools(stations=stations), sort="station_near")["complexes"]
    distances = [x["nearest_station"]["distance_m"] for x in found]
    assert distances == sorted(distances)
    assert found[0]["complex_id"] == first["complex_id"]


def test_missing_station_source_is_reported_not_silently_ignored():
    body = run(tools(), station_within_m=500)
    assert body["complexes"]  # 거르지 못한 조건은 빼고 찾는다
    assert any("역" in note for note in body["not_applied"])


# ── 초등학교·학구도·종합병원 ──


def test_elementary_within_uses_nearest_elementary_school():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    places = FakePlaces(
        schools=[
            school("e1", "가짜초등학교", c["lat"], c["lng"] + 0.002),
            school("m1", "가짜중학교", c["lat"], c["lng"], level=SchoolLevel.middle),  # 중학교는 보지 않는다
        ]
    )
    found = run(tools(places=places), elementary_within_m=300)["complexes"]
    assert first["complex_id"] in [x["complex_id"] for x in found]
    for x in found:
        assert x["nearest_elementary"]["name"] == "가짜초등학교"
        assert x["nearest_elementary"]["distance_m"] <= 300


def test_assigned_elementary_keeps_only_complexes_inside_the_school_zone():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    places = FakePlaces(
        schools=[school("e1", "가짜초등학교", c["lat"], c["lng"])],
        zones={"e1": square(c["lat"], c["lng"])},
    )
    t = tools(places=places)
    found = run(t, assigned_elementary="가짜초")["complexes"]
    assert first["complex_id"] in [x["complex_id"] for x in found]
    assert len(found) < len(everything())
    assert t.conditions.assigned_elementary == "가짜초등학교"


def test_unknown_school_for_assignment_is_reported():
    body = run(tools(places=FakePlaces(zones={"x": square(35, 129)})), assigned_elementary="없는초")
    assert any("없는초" in note for note in body["not_applied"])


def test_general_hospital_within():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    places = FakePlaces(hospitals=[hospital("h1", "가짜병원", c["lat"], c["lng"] + 0.005)])
    found = run(tools(places=places), general_hospital_within_m=1000)["complexes"]
    assert first["complex_id"] in [x["complex_id"] for x in found]
    assert all(x["nearest_general_hospital"]["distance_m"] <= 1000 for x in found)


def test_facility_data_not_ready_is_reported():
    body = run(tools(places=FakePlaces(ready=False)), elementary_within_m=300)
    assert body["complexes"]
    assert any("학교" in note for note in body["not_applied"])


# ── 정렬·적용 조건 ──


@pytest.mark.parametrize(
    ("sort", "key", "descending"),
    [
        ("newest_build", "build_year", True),
        ("households_desc", "household_count", True),
    ],
)
def test_sort_by_complex_info(sort, key, descending):
    values = [x[key] for x in run(tools(), sort=sort)["complexes"]]
    assert values == sorted(values, reverse=descending)


def test_price_asc_sort_uses_latest_price():
    t = tools()
    found = run(t, sort="price_asc")["complexes"]
    prices = [card(t, x["complex_id"])["latest"]["price"] for x in found]
    assert prices == sorted(prices)


def test_applied_conditions_include_new_filters():
    t = tools(stations=FakeStations([]))
    run(t, build_year_min=2010, household_min=1000, station_within_m=500, sort="newest_build")
    assert t.conditions.build_year_min == 2010
    assert t.conditions.household_min == 1000
    assert t.conditions.station_within_m == 500
    assert t.conditions.sort == "newest_build"


def test_tool_spec_documents_the_new_filters():
    props = {s.name: s for s in TOOL_SPECS}["search_complexes"].parameters["properties"]
    for name in (
        "build_year_min",
        "household_min",
        "station_within_m",
        "elementary_within_m",
        "assigned_elementary",
        "general_hospital_within_m",
        "sort",
    ):
        assert name in props


def test_api_returns_new_applied_conditions():
    def search(_):
        return call("search_complexes", area="해운대", build_year_min=2015, household_min=700)

    def recommend(messages):
        first = last_result(messages)["complexes"][0]["complex_id"]
        return call("recommend", items=[{"kind": "complex", "id": first, "reason": "신축"}], reply="한 곳을 골랐어요.")

    with client_with(ScriptedModel(search, recommend)) as c:
        body = chat(c, "해운대 2015년 이후 700세대 이상").json()["data"]
    assert body["applied_conditions"]["build_year_min"] == 2015
    assert body["applied_conditions"]["household_min"] == 700
    assert body["applied_conditions"]["station_within_m"] is None


def test_api_uses_injected_station_list():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    stations = FakeStations([StationHit("s1", "가짜역", None, "부산", c["lat"], c["lng"])])

    def search(_):
        return call("search_complexes", area="해운대", station_within_m=200)

    def recommend(messages):
        found = last_result(messages)["complexes"]
        return call(
            "recommend",
            items=[{"kind": "complex", "id": found[0]["complex_id"], "reason": "역 앞"}],
            reply="역 앞 단지예요.",
        )

    model = ScriptedModel(search, recommend)
    app = create_app(clock=lambda: FIXED_NOW, chat_model=model, agent_stations=stations)
    with TestClient(app, headers={"X-Device-Id": str(uuid4())}) as client:
        body = chat(client, "해운대 역 앞").json()["data"]
    assert body["applied_conditions"]["station_within_m"] == 200
    assert body["recommendations"][0]["complex_id"] == first["complex_id"]
    seen = last_result(model.calls[1][0])["complexes"]
    assert all(x["nearest_station"]["distance_m"] <= 200 for x in seen)


# ── 거리 ──


def test_distance_m_is_close_to_real_distance():
    # 위도 0.01도 ≈ 1112m
    assert 1100 < distance_m(35.0, 129.0, 35.01, 129.0) < 1125


# ── 카카오: 부산 지하철역 전체(카테고리 검색, 45개를 넘으면 범위를 나눈다) ──


def test_all_stations_splits_rect_when_kakao_caps_results_and_caches():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        rect = [float(v) for v in request.url.params["rect"].split(",")]
        whole = rect[2] - rect[0] > 0.5  # 부산 전체 범위면 46개라 나눠야 한다
        x, y = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        doc = {
            "id": f"{x:.4f},{y:.4f}",
            "place_name": "가짜역 1호선",
            "category_group_code": "SW8",
            "category_name": "교통,수송 > 지하철,전철 > 부산도시철도 1호선",
            "address_name": "부산 해운대구",
            "x": str(x),
            "y": str(y),
        }
        meta = {"total_count": 46 if whole else 1, "pageable_count": 45 if whole else 1, "is_end": True}
        return httpx.Response(200, json={"documents": [] if whole else [doc], "meta": meta})

    async def no_sleep(_):
        return None

    kakao = KakaoGeocoder(
        "k",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        base_url="https://kakao.test",
        sleep=no_sleep,
    )

    async def twice():
        return await kakao.all_stations(), await kakao.all_stations()

    first, second = asyncio.run(twice())
    assert len(first) == 4  # 4칸으로 나눠 다시 물었다
    assert first == second
    assert all("category.json" in str(r.url) and r.url.params["category_group_code"] == "SW8" for r in seen)
    assert len(seen) == 5  # 두 번째는 캐시


def test_system_prompt_has_today_and_filter_hints():
    seen: list[str] = []

    class Capture(ScriptedModel):
        async def generate(self, system, messages, tools, *, allow_tools):
            seen.append(system)
            return await super().generate(system, messages, tools, allow_tools=allow_tools)

    with client_with(Capture()) as c:
        chat(c, "해운대 신축")
    assert FIXED_NOW.date().isoformat() in seen[0]
    for hint in ("build_year_min", "station_within_m", "assigned_elementary", "not_applied"):
        assert hint in seen[0]


# ── 리뷰 반영 ──


def test_far_hospital_limit_looks_beyond_the_default_margin():
    probe = tools()
    found = run(probe)["complexes"]
    east = max((card(probe, x["complex_id"]) for x in found), key=lambda c: c["lng"])
    box = probe._conv.areas[next(iter(probe._conv.areas))]["bbox"]
    # 지역 범위 밖 2km(기본 여유)보다 먼 곳: 경도 0.025도 ≈ 2.3km(부산 위도)
    far_lng = box[2] + 0.025
    assert distance_m(east["lat"], east["lng"], east["lat"], far_lng) <= 5000
    places = FakePlaces(hospitals=[hospital("h1", "먼병원", east["lat"], far_lng)])
    t = tools(places=places)
    near = run(t, general_hospital_within_m=5000)["complexes"]
    assert east["complex_id"] in [x["complex_id"] for x in near]


def test_slow_station_list_is_skipped_not_a_timeout_for_the_whole_chat():
    class Slow:
        async def all_stations(self):
            await asyncio.sleep(10)
            return []

    t = tools(stations=Slow())
    t._station_wait = 0.05
    body = run(t, station_within_m=500)
    assert body["complexes"]
    assert any("역" in note for note in body["not_applied"])


def test_school_zone_lookup_finds_elementary_even_behind_other_schools():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    others = [school(f"m{i}", f"가짜중학교{i}", c["lat"], c["lng"], level=SchoolLevel.middle) for i in range(6)]
    places = FakePlaces(
        schools=[*others, school("e1", "가짜초등학교", c["lat"], c["lng"])],
        zones={"e1": square(c["lat"], c["lng"])},
    )
    t = tools(places=places)
    run(t, assigned_elementary="가짜")
    assert t.conditions.assigned_elementary == "가짜초등학교"


def test_fallback_reply_keeps_the_not_applied_notice():
    def search(_):
        return call("search_complexes", area="해운대", station_within_m=500)

    def recommend(messages):
        found = last_result(messages)["complexes"]
        # 2곳이라고 썼지만 카드는 1개 → 대체 글로 바뀐다
        return call(
            "recommend",
            items=[{"kind": "complex", "id": found[0]["complex_id"], "reason": "역"}],
            reply="2곳을 골랐어요.",
        )

    with client_with(ScriptedModel(search, recommend)) as c:
        body = chat(c, "해운대 역세권").json()["data"]
    assert "1개" in body["reply"]
    assert "역 거리 조건은 빼고" in body["reply"]


def test_kakao_station_failure_is_cached_briefly_and_concurrent_calls_share_one_fetch():
    calls = 0

    def failing(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    async def no_sleep(_):
        return None

    kakao = KakaoGeocoder(
        "k",
        http=httpx.AsyncClient(transport=httpx.MockTransport(failing)),
        base_url="https://kakao.test",
        sleep=no_sleep,
        retries=0,
    )

    async def go():
        results = await asyncio.gather(kakao.all_stations(), kakao.all_stations(), return_exceptions=True)
        first_calls = calls
        again = await asyncio.gather(kakao.all_stations(), return_exceptions=True)
        return results, again, first_calls

    results, again, first_calls = asyncio.run(go())
    assert all(isinstance(r, Exception) for r in [*results, *again])
    assert first_calls == 2  # 동시 요청 둘이 받기 한 번(첫 칸 + 재시도 1회)을 같이 기다렸다
    assert calls == first_calls  # 실패는 잠깐 기억해 바로 다시 묻지 않는다


def test_assigned_elementary_with_a_typo_still_finds_the_school():
    probe = tools()
    first = run(probe)["complexes"][0]
    c = card(probe, first["complex_id"])
    places = FakePlaces(
        schools=[school("e1", "가짜초등학교", c["lat"], c["lng"])],
        zones={"e1": square(c["lat"], c["lng"])},
    )
    t = tools(places=places)
    found = run(t, assigned_elementary="가자초")["complexes"]  # 한 글자 오타
    assert first["complex_id"] in [x["complex_id"] for x in found]
    assert t.conditions.assigned_elementary == "가짜초등학교"
