"""단지 주변 지하철역·버스정류장: 카카오·ODsay 응답 해석, 서비스(합치기·정렬·캐시·실패), API. 실제 외부 API는 부르지 않는다."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.kakao import KakaoGeocoder, NearbyStation, station_name
from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.adapters.odsay import BusStop, OdsayClient, OdsayError, parse_bus_stops
from app.core.geo import distance_m
from app.repositories.ports import SourceUnavailable
from app.services.station_service import StationService, merge_stations, nearest_stops
from tests.conftest import API, FIXED_NOW
from tests.fakes.app import create_app

HAEUNDAE = (35.16310, 129.15860)  # (lat, lng)


# ---------- 카카오 어댑터 ----------


def sw8(id_: str, name: str, category: str, distance: str = "300", x="129.1586", y="35.1631") -> dict:
    return {
        "id": id_,
        "place_name": name,
        "category_name": category,
        "category_group_code": "SW8",
        "distance": distance,
        "x": x,
        "y": y,
        "address_name": "부산 부산진구 부전동",
    }


def kakao(body: dict | None = None, status: int = 200):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body or {"documents": [], "meta": {"is_end": True}})

    async def no_sleep(_):
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return KakaoGeocoder("k", http=http, base_url="https://kakao.test", sleep=no_sleep), seen


def test_kakao_nearby_stations_reads_line_from_category_and_strips_it_from_the_name():
    geo, seen = kakao(
        {
            "documents": [
                sw8("1", "서면역 1호선", "교통,수송 > 지하철,전철 > 부산도시철도 1호선", "120"),
                sw8("2", "서면역 2호선", "교통,수송 > 지하철,전철 > 부산도시철도 2호선", "180"),
                sw8("3", "어딘가역", "교통,수송 > 지하철,전철", ""),  # 노선 단계·거리 없음
                {"id": "4", "place_name": "좌표 없음역", "category_group_code": "SW8"},
            ],
            "meta": {"is_end": True},
        }
    )
    found = asyncio.run(geo.nearby_stations(HAEUNDAE[0], HAEUNDAE[1], 1000))
    assert found == [
        NearbyStation("1", "서면역", "부산도시철도 1호선", 35.1631, 129.1586, 120),
        NearbyStation("2", "서면역", "부산도시철도 2호선", 35.1631, 129.1586, 180),
        NearbyStation("3", "어딘가역", None, 35.1631, 129.1586, None),
    ]
    q = seen[0].url.params
    assert seen[0].url.path == "/v2/local/search/category.json"
    assert (q["category_group_code"], q["x"], q["y"], q["radius"], q["sort"]) == (
        "SW8",
        "129.158600",
        "35.163100",
        "1000",
        "distance",
    )
    assert seen[0].headers["Authorization"] == "KakaoAK k"


def test_kakao_4xx_is_a_failure_not_an_empty_list():
    geo, _ = kakao(status=400)
    with pytest.raises(SourceUnavailable):
        asyncio.run(geo.nearby_stations(HAEUNDAE[0], HAEUNDAE[1], 1000))


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("서면역 2호선", "서면역"),
        ("부산대양산캠퍼스역 2호선", "부산대양산캠퍼스역"),
        ("해운대역", "해운대역"),
        ("벡스코", "벡스코"),
    ],
)
def test_station_name_strips_the_line_suffix(raw, name):
    assert station_name(raw) == name


# ---------- ODsay 어댑터 ----------


def point_search(*stations: dict) -> dict:
    return {"result": {"count": len(stations), "station": list(stations)}}


def bus(sid: int, name: str, ars: str | None, lat: float, lng: float) -> dict:
    item = {"stationClass": 1, "stationName": name, "stationID": sid, "x": lng, "y": lat}
    if ars is not None:
        item["arsID"] = ars
    return item


def test_parse_bus_stops_keeps_both_directions_and_drops_subway_and_duplicates():
    stops = parse_bus_stops(
        point_search(
            bus(1, "해운대구청", "09-123", 35.1630, 129.1631),
            bus(2, "해운대구청", "09-124", 35.1632, 129.1633),
            bus(1, "해운대구청", "09-123", 35.1630, 129.1631),
            {"stationClass": 2, "stationName": "해운대", "stationID": 9, "x": 129.15, "y": 35.16},
            bus(3, "이름만", "", 35.1, 129.1) | {"x": None},
        )
    )
    assert stops == [
        BusStop("1", "해운대구청", "09-123", 35.1630, 129.1631),
        BusStop("2", "해운대구청", "09-124", 35.1632, 129.1633),
    ]


def test_parse_bus_stops_no_result_is_empty_and_other_errors_raise():
    assert parse_bus_stops({"error": {"code": "-99", "msg": "검색결과가 없습니다"}}) == []
    assert parse_bus_stops({"result": {"count": 0}}) == []
    with pytest.raises(OdsayError):
        parse_bus_stops({"error": [{"code": "500", "message": "서버 오류"}]})


def test_odsay_client_sends_lng_as_x_and_keeps_key_out_of_errors():
    seen: list[httpx.Request] = []
    responses = [httpx.Response(200, json=point_search(bus(1, "A", "1", 35.16, 129.16))), httpx.Response(503)]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses.pop(0)

    client = OdsayClient("SECRET-KEY", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retries=0)

    async def run():
        stops = await client.nearby_bus_stops(HAEUNDAE[0], HAEUNDAE[1], 500)
        with pytest.raises(SourceUnavailable) as e:
            await client.nearby_bus_stops(HAEUNDAE[0], HAEUNDAE[1], 500)
        return stops, str(e.value)

    stops, message = asyncio.run(run())
    assert [s.id for s in stops] == ["1"]
    q = seen[0].url.params
    assert seen[0].url.path.endswith("/pointSearch")
    assert (q["x"], q["y"], q["radius"], q["stationClass"]) == (str(HAEUNDAE[1]), str(HAEUNDAE[0]), "500", "1")
    assert "SECRET-KEY" not in message


# ---------- 합치기·정렬 ----------


def station(id_, name, line, d, lat=35.16, lng=129.16) -> NearbyStation:
    return NearbyStation(id_, name, line, lat, lng, d)


def test_transfer_stations_become_one_row_with_lines_joined_and_the_nearest_position():
    merged = merge_stations(
        [
            station("21", "서면역", "부산도시철도 2호선", 150, lat=35.158),
            station("11", "서면역", "부산도시철도 1호선", 120, lat=35.157),
            station("12", "서면역", "부산도시철도 1호선", 130),  # 같은 노선 중복은 한 번만
            station("30", "부전역", None, 400),
        ],
        *HAEUNDAE,
        1000,
    )
    assert [(s.id, s.name, s.line, s.distance_m, s.lat) for s in merged] == [
        ("kakao:11", "서면역", "부산도시철도 1호선, 부산도시철도 2호선", 120, 35.157),
        ("kakao:30", "부전역", None, 400, 35.16),
    ]


def test_stations_are_sorted_limited_to_three_and_outside_radius_is_dropped():
    merged = merge_stations(
        [
            station("1", "A역", "1호선", 900),
            station("2", "B역", "1호선", 100),
            station("3", "C역", "1호선", 1001),
            station("4", "D역", "1호선", 500),
            station("5", "E역", "1호선", 700),
        ],
        *HAEUNDAE,
        1000,
    )
    assert [(s.name, s.distance_m) for s in merged] == [("B역", 100), ("D역", 500), ("E역", 700)]


def test_station_without_kakao_distance_uses_straight_line_distance():
    lat, lng = HAEUNDAE
    merged = merge_stations([station("1", "A역", None, None, lat=lat + 0.003, lng=lng)], lat, lng, 1000)
    assert merged[0].distance_m == distance_m(lat, lng, lat + 0.003, lng)
    assert isinstance(merged[0].distance_m, int)


def test_bus_stops_get_haversine_distance_sorted_limited_and_radius_filtered():
    lat, lng = HAEUNDAE
    stops = nearest_stops(
        [
            BusStop("1", "먼곳", "1", lat + 0.004, lng),  # 약 445m
            BusStop("2", "가까운곳", "2", lat + 0.001, lng),  # 약 111m
            BusStop("3", "반경밖", "3", lat + 0.006, lng),  # 약 667m
            BusStop("4", "중간", "4", lat + 0.002, lng),
            BusStop("5", "중간2", None, lat + 0.003, lng),
        ],
        lat,
        lng,
        500,
    )
    assert [(s.id, s.distance_m) for s in stops] == [("odsay:2", 111), ("odsay:4", 222), ("odsay:5", 334)]
    assert all(isinstance(s.distance_m, int) for s in stops)


# ---------- 서비스 ----------


class FakeSubway:
    def __init__(self, stations: list[NearbyStation] | None = None, error: Exception | None = None, delay=0.0):
        self.stations = stations if stations is not None else [station("11", "서면역", "부산도시철도 1호선", 120)]
        self.error = error
        self.delay = delay
        self.calls = 0

    async def nearby_stations(self, lat, lng, radius_m):
        self.calls += 1
        assert radius_m == 1000
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.stations


class FakeBus:
    def __init__(self, stops: list[BusStop] | None = None, error: Exception | None = None):
        lat, lng = HAEUNDAE
        self.stops = stops if stops is not None else [BusStop("7", "해운대구청", "09-123", lat + 0.001, lng)]
        self.error = error
        self.calls = 0

    async def nearby_bus_stops(self, lat, lng, radius_m):
        self.calls += 1
        assert radius_m == 500
        if self.error:
            raise self.error
        return self.stops


class Ticker:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def service(subway, bus, ticker=None, timeout=10.0) -> StationService:
    return StationService(subway, bus, lambda: FIXED_NOW, monotonic=ticker or Ticker(), timeout_seconds=timeout)


def nearby(svc: StationService):
    return asyncio.run(svc.nearby(*HAEUNDAE))


def test_results_are_cached_for_a_day_per_side():
    subway, bus, ticker = FakeSubway(), FakeBus(), Ticker()
    svc = service(subway, bus, ticker)
    first = nearby(svc)
    ticker.now = 24 * 3600 - 1
    assert nearby(svc) == first
    assert (subway.calls, bus.calls) == (1, 1)
    ticker.now = 24 * 3600 + 1
    nearby(svc)
    assert (subway.calls, bus.calls) == (2, 2)


def test_a_failed_side_is_none_and_is_not_cached():
    subway, bus = FakeSubway(), FakeBus(error=SourceUnavailable("ODsay 장애"))
    svc = service(subway, bus)
    r = nearby(svc)
    assert r.subway is not None and r.bus is None
    bus.error = None
    r = nearby(svc)
    assert r.bus is not None and [s.id for s in r.bus.stops] == ["odsay:7"]
    assert (subway.calls, bus.calls) == (1, 2)


@pytest.mark.parametrize(
    "error", [SourceAuthError("키 오류"), QuotaExceeded("한도"), OdsayError("-8", "입력 오류"), SourceUnavailable("x")]
)
def test_every_known_source_error_makes_that_side_none(error):
    r = nearby(service(FakeSubway(error=error), FakeBus(error=error)))
    assert (r.subway, r.bus) == (None, None)


def test_a_slow_source_times_out_without_blocking_the_other():
    r = nearby(service(FakeSubway(delay=1.0), FakeBus(), timeout=0.05))
    assert r.subway is None and r.bus is not None


def test_without_keys_the_side_is_none_and_nothing_is_called():
    r = nearby(service(None, FakeBus()))
    assert r.subway is None and r.bus is not None
    r = nearby(service(FakeSubway(), None))
    assert r.subway is not None and r.bus is None


# ---------- API ----------


def client(subway, bus) -> TestClient:
    app = create_app(clock=lambda: FIXED_NOW, subway_source=subway, bus_stop_source=bus)
    return TestClient(app, headers={"X-Device-Id": str(uuid4())})


def a_complex(c: TestClient) -> dict:
    hits = c.get(f"{API}/search", params={"q": "해운대"}).json()["data"]
    complex_id = next(h["complex_id"] for h in hits if h.get("complex_id"))
    return c.get(f"{API}/complexes/{complex_id}").json()["data"]


def stops_around(lat: float, lng: float) -> list[BusStop]:
    return [
        BusStop("3", "먼정류장", "09-300", lat + 0.004, lng),
        BusStop("1", "해운대구청", "09-123", lat + 0.001, lng),
        BusStop("2", "해운대구청", "09-124", lat + 0.0011, lng),
        BusStop("4", "더먼정류장", None, lat + 0.0042, lng),
        BusStop("5", "반경밖", "09-500", lat + 0.01, lng),
    ]


def test_api_returns_both_sides_in_spec_shape():
    subway = FakeSubway(
        [
            station("21", "서면역", "부산도시철도 2호선", 180, lat=35.1578, lng=129.0594),
            station("11", "서면역", "부산도시철도 1호선", 120, lat=35.1577, lng=129.0592),
            station("30", "부전역", "부산도시철도 1호선", 400),
            station("40", "범내골역", "부산도시철도 1호선", 800),
            station("50", "전포역", "부산도시철도 2호선", 950),
        ]
    )
    bus = FakeBus()
    with client(subway, bus) as c:
        cx = a_complex(c)
        bus.stops = stops_around(cx["lat"], cx["lng"])
        r = c.get(f"{API}/complexes/{cx['id']}/stations")
    assert r.status_code == 200
    body = r.json()
    assert body["data"]["subway"] == {
        "radius_m": 1000,
        "stations": [
            {
                "id": "kakao:11",
                "name": "서면역",
                "line": "부산도시철도 1호선, 부산도시철도 2호선",
                "lat": 35.1577,
                "lng": 129.0592,
                "distance_m": 120,
            },
            {
                "id": "kakao:30",
                "name": "부전역",
                "line": "부산도시철도 1호선",
                "lat": 35.16,
                "lng": 129.16,
                "distance_m": 400,
            },
            {
                "id": "kakao:40",
                "name": "범내골역",
                "line": "부산도시철도 1호선",
                "lat": 35.16,
                "lng": 129.16,
                "distance_m": 800,
            },
        ],
    }
    bus_out = body["data"]["bus"]
    assert bus_out["radius_m"] == 500
    assert [(s["id"], s["name"], s["ars_id"]) for s in bus_out["stops"]] == [
        ("odsay:1", "해운대구청", "09-123"),
        ("odsay:2", "해운대구청", "09-124"),
        ("odsay:3", "먼정류장", "09-300"),
    ]
    assert [s["distance_m"] for s in bus_out["stops"]] == [111, 122, 445]
    assert body["meta"] == {"source_attribution": "지하철역: 카카오 · 버스정류장: ODsay", "as_of": "2026-10-06"}


def test_api_empty_radius_is_an_empty_list():
    with client(FakeSubway([]), FakeBus([])) as c:
        r = c.get(f"{API}/complexes/{a_complex(c)['id']}/stations")
    assert r.status_code == 200
    assert r.json()["data"] == {"subway": {"radius_m": 1000, "stations": []}, "bus": {"radius_m": 500, "stops": []}}


def test_api_one_side_failing_is_null_and_the_other_is_kept():
    with client(FakeSubway(), FakeBus(error=SourceUnavailable("ODsay 장애"))) as c:
        r = c.get(f"{API}/complexes/{a_complex(c)['id']}/stations")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["bus"] is None
    assert [s["name"] for s in data["subway"]["stations"]] == ["서면역"]


def test_api_both_failing_is_503():
    error = SourceUnavailable("장애")
    with client(FakeSubway(error=error), FakeBus(error=error)) as c:
        r = c.get(f"{API}/complexes/{a_complex(c)['id']}/stations")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "SOURCE_UNAVAILABLE"


def test_api_missing_key_makes_that_side_null():
    # 테스트 설정에는 카카오·ODsay 키가 없어 넘기지 않은 쪽은 null이다
    with client(None, FakeBus([])) as c:
        r = c.get(f"{API}/complexes/{a_complex(c)['id']}/stations")
    assert (r.status_code, r.json()["data"]["subway"]) == (200, None)
    with client(None, None) as c:
        r = c.get(f"{API}/complexes/{a_complex(c)['id']}/stations")
    assert r.status_code == 503


def test_api_unknown_complex_is_404():
    subway, bus = FakeSubway(), FakeBus()
    with client(subway, bus) as c:
        r = c.get(f"{API}/complexes/{uuid4()}/stations")
    assert r.status_code == 404
    assert (subway.calls, bus.calls) == (0, 0)
