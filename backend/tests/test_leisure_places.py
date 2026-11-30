"""지도 화면 안 놀거리 목록(사진 포함): 카카오 응답 해석, 서비스 정렬·쪽 나누기·캐시·실패 처리, API. 실제 카카오는 부르지 않는다."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.kakao import KakaoGeocoder, Place, PlaceImage, PlaceList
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


def test_failed_kinds_are_listed_and_not_cached():
    finder = FakeFinder({"PC방": PlaceList([p("1", 35.16)], capped=False)}, fail={"노래방"})
    s = service(finder)
    r = asyncio.run(s.places(AREA, [LeisureKind.pc_room, LeisureKind.karaoke], 0, 20))
    assert r.unavailable_kinds == {LeisureKind.karaoke}
    assert r.unavailable_reason is None
    asyncio.run(s.places(AREA, [LeisureKind.pc_room, LeisureKind.karaoke], 0, 20))
    assert finder.place_calls.count("노래방") == 2
    assert finder.place_calls.count("PC방") == 1


@pytest.mark.parametrize("finder", [None, FakeFinder(fail=set(q for q, _ in KEYWORDS.values()))])
def test_without_a_key_or_when_everything_fails_it_says_source_unavailable(finder):
    r = asyncio.run(service(finder).places(AREA, [], 0, 20))
    assert (r.items, r.unavailable_reason) == ([], UnavailableReason.source_unavailable)
    assert r.unavailable_kinds == set(LeisureKind)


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
