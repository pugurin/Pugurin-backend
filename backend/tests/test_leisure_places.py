"""지도 화면 안 놀거리 목록(사진 포함): 카카오 응답 해석, 서비스 정렬·쪽 나누기·캐시·실패 처리, API. 실제 카카오는 부르지 않는다."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.kakao import KakaoGeocoder, Place, PlaceImage, PlaceList
from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.core.geo import BBox
from app.repositories.ports import SourceUnavailable
from app.services.leisure_service import KEYWORDS, LeisureKind, LeisureService, UnavailableReason
from tests.conftest import API, FIXED_NOW
from tests.fakes.app import create_app

AREA = BBox(129.15, 35.15, 129.17, 35.17)  # 해운대 근처
CENTER = (35.16, 129.16)
BBOX = "129.15,35.15,129.17,35.17"


# ---------- 카카오 어댑터 ----------


def adapter(handler) -> tuple[KakaoGeocoder, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def no_sleep(_):
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    return KakaoGeocoder("k", http=http, base_url="https://kakao.test", sleep=no_sleep), seen


def test_places_in_rect_sends_rect_and_keeps_only_the_category():
    docs = [
        {
            "id": "1",
            "place_name": "럭키노래방",
            "category_name": "가정,생활 > 여가시설 > 노래방 > 코인노래방",
            "road_address_name": "부산 해운대구 구남로 1",
            "address_name": "부산 해운대구 우동 1",
            "phone": "051-000-0000",
            "x": "129.16",
            "y": "35.161",
            "place_url": "http://place.map.kakao.com/1",
            "distance": "120",
        },
        {
            "id": "2",
            "place_name": "어떤주점",
            "category_name": "가정,생활 > 유흥시설 > 유흥주점",
            "x": "129.16",
            "y": "35.16",
        },
        {"id": "3", "place_name": "좌표없음", "category_name": "가정,생활 > 여가시설 > 노래방"},
    ]
    geo, seen = adapter(
        lambda r: httpx.Response(
            200, json={"documents": docs, "meta": {"total_count": 3, "pageable_count": 3, "is_end": True}}
        )
    )
    got = asyncio.run(geo.places_in_rect("노래방", "노래방", (129.15, 35.15, 129.17, 35.17), CENTER))
    assert got == PlaceList(
        [
            Place(
                id="1",
                name="럭키노래방",
                category_name="가정,생활 > 여가시설 > 노래방 > 코인노래방",
                address="부산 해운대구 구남로 1",
                phone="051-000-0000",
                lat=35.161,
                lng=129.16,
                place_url="http://place.map.kakao.com/1",
                distance_m=120,
            )
        ],
        capped=False,
    )
    params = seen[0].url.params
    assert params["rect"] == "129.150000,35.150000,129.170000,35.170000"
    assert (params["x"], params["y"], params["sort"]) == ("129.160000", "35.160000", "distance")
    assert "radius" not in params


def test_place_image_takes_the_first_https_thumbnail():
    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.path == "/v2/search/image"
        assert r.url.params["query"] == "럭키노래방 해운대구"
        return httpx.Response(
            200,
            json={
                "documents": [
                    {"thumbnail_url": "http://insecure/x.jpg", "doc_url": "http://a"},
                    {"thumbnail_url": "https://search1.kakaocdn.net/t.jpg", "doc_url": "https://blog/1"},
                ]
            },
        )

    geo, _ = adapter(handler)
    assert asyncio.run(geo.place_image("럭키노래방 해운대구")) == PlaceImage(
        "https://search1.kakaocdn.net/t.jpg", "https://search1.kakaocdn.net/t.jpg", "https://blog/1"
    )


def test_place_image_asks_the_kakao_cdn_for_a_bigger_size():
    thumb = "https://search3.kakaocdn.net/argon/130x130_85_c/9hoSVcm0oaz"
    geo, _ = adapter(lambda r: httpx.Response(200, json={"documents": [{"thumbnail_url": thumb, "doc_url": None}]}))
    assert asyncio.run(geo.place_image("q")) == PlaceImage(
        "https://search3.kakaocdn.net/argon/656x0_80_wr/9hoSVcm0oaz", thumb, None
    )


def test_place_image_none_when_nothing_found():
    geo, _ = adapter(lambda r: httpx.Response(200, json={"documents": []}))
    assert asyncio.run(geo.place_image("없는가게")) is None


# ---------- 서비스 ----------


def p(id_: str, lat: float, lng: float = 129.16, name: str | None = None) -> Place:
    return Place(id_, name or f"가게{id_}", "x > y > z", "부산 해운대구 우동 1", None, lat, lng, None, None)


class FakeFinder:
    def __init__(self, by_query: dict[str, PlaceList] | None = None, fail: set[str] | None = None, no_image=()):
        self.by_query = by_query or {}
        self.fail = fail or set()
        self.no_image = set(no_image)
        self.place_calls: list[str] = []
        self.image_calls: list[str] = []

    async def places_in_rect(self, query, category, rect, center):
        self.place_calls.append(query)
        if query in self.fail:
            raise SourceUnavailable("down")
        return self.by_query.get(query, PlaceList([], capped=False))

    async def place_image(self, query):
        self.image_calls.append(query)
        name = query.split()[0]
        return (
            None if name in self.no_image else PlaceImage(f"https://img/{name}.jpg", f"https://thumb/{name}.jpg", None)
        )


def service(finder) -> LeisureService:
    return LeisureService(None, lambda: FIXED_NOW, monotonic=lambda: 0.0, finder=finder)


def test_merges_kinds_nearest_first_and_pages():
    finder = FakeFinder(
        {
            "PC방": PlaceList([p("far", 35.169), p("near", 35.1601)], capped=False),
            "노래방": PlaceList([p("mid", 35.163)], capped=True),
        }
    )
    s = service(finder)
    r = asyncio.run(s.places(AREA, [], offset=0, limit=2))
    assert [(i.place.id, i.kind) for i in r.items] == [("near", LeisureKind.pc_room), ("mid", LeisureKind.karaoke)]
    assert r.total == 3
    assert r.capped == {LeisureKind.karaoke}
    assert r.items[0].image == PlaceImage("https://img/가게near.jpg", "https://thumb/가게near.jpg", None)
    assert finder.image_calls == ["가게near 해운대구", "가게mid 해운대구"]  # 이번 쪽만 사진을 찾는다
    assert len(finder.place_calls) == len(KEYWORDS)

    r2 = asyncio.run(s.places(AREA, [], offset=2, limit=2))
    assert [i.place.id for i in r2.items] == ["far"]
    assert len(finder.place_calls) == len(KEYWORDS)  # 같은 범위는 캐시


def test_only_asked_kinds_are_searched():
    finder = FakeFinder({"볼링장": PlaceList([p("b", 35.16)], capped=False)})
    r = asyncio.run(service(finder).places(AREA, [LeisureKind.bowling], 0, 20))
    assert finder.place_calls == ["볼링장"]
    assert [i.kind for i in r.items] == [LeisureKind.bowling]


def test_images_are_cached_per_place_including_misses():
    finder = FakeFinder({"PC방": PlaceList([p("1", 35.16), p("2", 35.161)], capped=False)}, no_image={"가게2"})
    s = service(finder)
    first = asyncio.run(s.places(AREA, [LeisureKind.pc_room], 0, 20))
    assert [i.image is None for i in first.items] == [False, True]
    asyncio.run(s.places(AREA, [LeisureKind.pc_room], 0, 20))
    assert len(finder.image_calls) == 2


def test_failed_kinds_are_listed_and_retried_after_a_minute():
    finder = FakeFinder({"PC방": PlaceList([p("1", 35.16)], capped=False)}, fail={"노래방"})
    now = [0.0]
    s = LeisureService(None, lambda: FIXED_NOW, monotonic=lambda: now[0], finder=finder)
    kinds = [LeisureKind.pc_room, LeisureKind.karaoke]
    r = asyncio.run(s.places(AREA, kinds, 0, 20))
    assert r.unavailable_kinds == {LeisureKind.karaoke}
    assert r.unavailable_reason is None
    # 쪽을 넘기는 동안(1분 안)은 같은 결과를 줘서 순서·total이 바뀌지 않는다
    now[0] = 30
    assert asyncio.run(s.places(AREA, kinds, 0, 20)).unavailable_kinds == {LeisureKind.karaoke}
    assert finder.place_calls.count("노래방") == 1
    now[0] = 61
    asyncio.run(s.places(AREA, kinds, 0, 20))
    assert finder.place_calls.count("노래방") == 2
    assert finder.place_calls.count("PC방") == 1


@pytest.mark.parametrize("finder", [None, FakeFinder(fail=set(q for q, _ in KEYWORDS.values()))])
def test_without_a_key_or_when_everything_fails_it_says_source_unavailable(finder):
    r = asyncio.run(service(finder).places(AREA, [], 0, 20))
    assert (r.items, r.unavailable_reason) == ([], UnavailableReason.source_unavailable)
    assert r.unavailable_kinds == set(LeisureKind)


def test_a_small_map_move_reuses_the_cache_and_keeps_only_places_inside():
    finder = FakeFinder({"PC방": PlaceList([p("in", 35.16), p("out", 35.1725)], capped=False)})
    s = service(finder)
    r = asyncio.run(s.places(AREA, [LeisureKind.pc_room], 0, 20))
    assert [i.place.id for i in r.items] == ["in"]  # 격자로 넓혀 찾았어도 요청 범위 밖은 뺀다
    finder.place_calls.clear()
    start = BBox(129.1512, 35.1531, 129.1688, 35.1649)
    asyncio.run(s.places(start, [LeisureKind.pc_room], 0, 20))
    moved = BBox(129.1517, 35.1531, 129.1693, 35.1649)  # 동쪽으로 50m쯤 옮김(같은 격자 안)
    asyncio.run(s.places(moved, [LeisureKind.pc_room], 0, 20))
    assert finder.place_calls == ["PC방"]  # start에서 한 번, moved는 캐시


def test_kakao_is_asked_with_the_grid_rect():
    seen = []

    class Spy(FakeFinder):
        async def places_in_rect(self, query, category, rect, center):
            seen.append(rect)
            return await super().places_in_rect(query, category, rect, center)

    asyncio.run(service(Spy()).places(BBox(129.1512, 35.1531, 129.1688, 35.1649), [LeisureKind.pc_room], 0, 20))
    assert seen == [(129.15, 35.15, 129.17, 35.165)]


def test_offset_past_the_end_is_an_empty_page():
    finder = FakeFinder({"PC방": PlaceList([p("1", 35.16)], capped=False)})
    r = asyncio.run(service(finder).places(AREA, [LeisureKind.pc_room], 50, 20))
    assert (r.items, r.total) == ([], 1)


def test_quota_error_pauses_list_and_photo_calls():
    finder = FakeFinder({"PC방": PlaceList([p("1", 35.16)], capped=False)}, fail={"노래방"})

    async def quota(*_):
        raise QuotaExceeded("한도")

    finder.places_in_rect_original = finder.places_in_rect

    async def places(query, category, rect, center):
        if query == "노래방":
            return await quota()
        return await finder.places_in_rect_original(query, category, rect, center)

    finder.places_in_rect = places
    s = service(finder)
    r = asyncio.run(s.places(AREA, [LeisureKind.karaoke, LeisureKind.pc_room], 0, 20))
    # 노래방에서 429 → 그 뒤 PC방 목록·사진은 부르지 않는다(동시에 나간 호출은 예외)
    assert LeisureKind.karaoke in r.unavailable_kinds
    before = len(finder.image_calls)
    asyncio.run(s.places(BBox(129.20, 35.15, 129.22, 35.17), [LeisureKind.pc_room], 0, 20))
    assert len(finder.image_calls) == before


# ---------- 카카오 어댑터: 실패를 빈 결과로 바꾸지 않는다 ----------


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (400, {"errorType": "InvalidArgument"}, SourceUnavailable),
        (429, {}, QuotaExceeded),
        (401, {}, SourceAuthError),
        (503, {}, SourceUnavailable),
    ],
)
def test_places_in_rect_raises_instead_of_returning_empty(status, body, error):
    geo, _ = adapter(lambda r: httpx.Response(status, json=body))
    with pytest.raises(error):
        asyncio.run(geo.places_in_rect("노래방", "노래방", (129.15, 35.15, 129.17, 35.17), CENTER))


def test_non_json_response_is_source_unavailable():
    geo, _ = adapter(lambda r: httpx.Response(200, text="<html>점검 중</html>"))
    with pytest.raises(SourceUnavailable):
        asyncio.run(geo.place_image("q"))


def test_a_kakao_4xx_on_photos_is_not_remembered_as_no_photo():
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(400 if len(calls) == 1 else 200, json={"documents": []})

    geo, _ = adapter(handler)
    s = LeisureService(None, lambda: FIXED_NOW, monotonic=lambda: 0.0, finder=geo)
    asyncio.run(s._images_for([p("1", 35.16)]))
    asyncio.run(s._images_for([p("1", 35.16)]))
    assert len(calls) == 2  # 첫 번째 4xx는 "사진 없음"으로 7일 캐시되지 않았다


def test_address_search_still_treats_4xx_as_no_result():
    geo, _ = adapter(lambda r: httpx.Response(400, json={}))
    assert asyncio.run(geo.search_addresses("해운대", 5)) == []


# ---------- API ----------


def client(finder) -> TestClient:
    return TestClient(create_app(clock=lambda: FIXED_NOW, leisure_finder=finder), headers={"X-Device-Id": str(uuid4())})


def test_api_returns_places_in_spec_shape():
    kakao_place = Place(
        "1", "럭키노래방", "가정,생활 > 여가시설 > 노래방 > 코인노래방", "부산 해운대구 구남로 1",
        "051-000-0000", 35.161, 129.16, "http://place.map.kakao.com/1", 120,
    )  # fmt: skip
    finder = FakeFinder({"노래방": PlaceList([kakao_place], capped=True)})
    with client(finder) as c:
        r = c.get(f"{API}/leisure/places", params={"bbox": BBOX, "kind": "karaoke,bowling", "limit": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["data"] == {
        "items": [
            {
                "id": "1",
                "kind": "karaoke",
                "name": "럭키노래방",
                "category": "코인노래방",
                "address": "부산 해운대구 구남로 1",
                "phone": "051-000-0000",
                "lat": 35.161,
                "lng": 129.16,
                "place_url": "http://place.map.kakao.com/1",
                "image": {
                    "url": "https://img/럭키노래방.jpg",
                    "thumbnail_url": "https://thumb/럭키노래방.jpg",
                    "source_url": None,
                },
            }
        ],
        "total": 1,
        "offset": 0,
        "capped": ["karaoke"],
        "unavailable_kinds": [],
        "unavailable_reason": None,
    }
    assert body["meta"]["source_attribution"] == "카카오 로컬 · 사진: 카카오 이미지 검색"


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"bbox": "129.0,35.0,129.5,35.1"}, "bbox"),  # 너무 넓다
        ({"bbox": "129.0,35.0,129.2000001,35.1"}, "bbox"),  # 0.2도를 조금 넘는다
        ({"bbox": "129.1,35.1,129.1,35.2"}, "bbox"),  # 넓이 0
        ({"bbox": "126.9,37.5,127.0,37.6"}, "bbox"),  # 서울(부산 밖)
        ({"bbox": BBOX, "kind": "casino"}, "kind"),
        ({"bbox": "nope"}, "bbox"),
    ],
)
def test_api_rejects_bad_input(params, field):
    with client(FakeFinder()) as c:
        r = c.get(f"{API}/leisure/places", params=params)
    assert r.status_code == 400
    assert r.json()["error"]["field"] == field


def test_api_without_key_is_200_with_source_unavailable():
    with client(None) as c:
        r = c.get(f"{API}/leisure/places", params={"bbox": BBOX})
    assert (r.status_code, r.json()["data"]["unavailable_reason"]) == (200, "source_unavailable")


@pytest.mark.parametrize(
    ("category_name", "name", "keyword", "label"),
    [
        ("가정,생활 > 여가시설 > 노래방 > 코인노래방", "아이코인노래연습장", "노래방", "코인노래방"),
        ("가정,생활 > 여가시설 > 보드카페 > 홈즈앤루팡", "홈즈앤루팡 해운대점", "보드카페", "보드카페"),
        ("가정,생활 > 여가시설 > 게임방,PC방", "OXPC", "PC방", "게임방,PC방"),
        # 2026-12-01 서면: 이름에 "노래방"이 들어 있어도 업종 말이라 "여가시설"로 올라가지 않는다
        ("가정,생활 > 여가시설 > 노래방", "77노래방", "노래방", "노래방"),
        ("", "가게", "노래방", ""),
    ],
)
def test_category_label_skips_the_chain_name(category_name, name, keyword, label):
    from app.schemas.leisure import _category_label

    assert _category_label(category_name, name, keyword) == label


def test_api_accepts_exactly_point_two_degrees_and_clips_to_busan():
    seen = []

    class Spy(FakeFinder):
        async def places_in_rect(self, query, category, rect, center):
            seen.append(rect)
            return await super().places_in_rect(query, category, rect, center)

    with client(Spy()) as c:
        # 동쪽 끝이 부산 범위(129.35)를 넘는다 → 잘라서 찾는다
        r = c.get(f"{API}/leisure/places", params={"bbox": "129.2,35.1,129.4,35.3", "kind": "bowling"})
    assert r.status_code == 200
    assert seen == [(129.2, 35.1, 129.35, 35.3)]


def test_api_has_its_own_per_device_limit():
    from app.core.config import Settings
    from app.core.rate_limit import MemoryRateLimiter

    settings = Settings(rate_limit_enabled=True, rate_limit_device_per_minute=1000, rate_limit_ip_per_minute=1000)
    app = create_app(settings=settings, clock=lambda: FIXED_NOW, leisure_finder=FakeFinder())
    app.state.container.leisure_limiter = MemoryRateLimiter(now=lambda: 1_000_020.0)  # 분 경계에 걸리지 않게
    headers = {"X-Device-Id": str(uuid4())}
    with TestClient(app, headers=headers) as c:
        codes = [c.get(f"{API}/leisure/places", params={"bbox": BBOX}).status_code for _ in range(31)]
        other = c.get(f"{API}/leisure/places", params={"bbox": BBOX}, headers={"X-Device-Id": str(uuid4())})
    assert codes[:30] == [200] * 30
    assert codes[30] == 429
    assert other.status_code == 200


def test_api_drops_links_that_are_not_http():
    bad = Place("1", "가게", "x > y > 노래방", "부산 해운대구 우동 1", None, 35.16, 129.16, "javascript:alert(1)", None)

    class BadImage(FakeFinder):
        async def place_image(self, query):
            return PlaceImage("https://img/1.jpg", "https://thumb/1.jpg", "javascript:alert(1)")

    with client(BadImage({"노래방": PlaceList([bad], capped=False)})) as c:
        item = c.get(f"{API}/leisure/places", params={"bbox": BBOX, "kind": "karaoke"}).json()["data"]["items"][0]
    assert item["place_url"] is None
    assert item["image"]["source_url"] is None
