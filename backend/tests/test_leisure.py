"""단지 주변 놀거리 개수: 카카오 키워드 검색 해석, 서비스 캐시·실패 처리, API. 실제 카카오는 부르지 않는다(가짜 응답)."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.kakao import KakaoGeocoder, PlaceCount
from app.adapters.molit.types import QuotaExceeded
from app.repositories.ports import SourceUnavailable
from app.services.leisure_service import KEYWORDS, LeisureKind, LeisureService, UnavailableReason
from tests.conftest import API, FIXED_NOW
from tests.fakes.app import create_app

HAEUNDAE = (35.16310, 129.15860)  # (lat, lng)


# ---------- 카카오 어댑터 ----------


def place(id_: str, category: str) -> dict:
    return {"id": id_, "place_name": f"가게{id_}", "category_name": category, "x": "129.15", "y": "35.16"}


def page(docs: list[dict], *, is_end: bool, total: int | None = None, pageable: int | None = None) -> dict:
    total = len(docs) if total is None else total
    return {
        "documents": docs,
        "meta": {"total_count": total, "pageable_count": total if pageable is None else pageable, "is_end": is_end},
    }


def kakao(pages: list[dict]):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        n = int(request.url.params["page"])
        return httpx.Response(200, json=pages[n - 1])

    async def no_sleep(_):
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return KakaoGeocoder("k", http=http, base_url="https://kakao.test", sleep=no_sleep), seen


KARAOKE = "가정,생활 > 여가시설 > 노래방"


def count(geo: KakaoGeocoder, query="노래방", category="노래방") -> PlaceCount:
    return asyncio.run(geo.count_places(query, category, HAEUNDAE[0], HAEUNDAE[1], 1000))


def test_counts_only_places_in_the_wanted_category():
    # "노래방"으로 찾으면 유흥주점·펜션도 섞여 온다(2026-11-30 해운대 실제 응답 모양)
    geo, seen = kakao(
        [
            page(
                [
                    place("1", KARAOKE),
                    place("2", "가정,생활 > 유흥시설 > 유흥주점"),
                    place("3", "여행 > 숙박 > 펜션"),
                    place("4", "가정,생활 > 여가시설 > 노래방 > 코인노래방"),
                ],
                is_end=True,
            )
        ]
    )
    assert count(geo) == PlaceCount(2, capped=False)
    params = seen[0].url.params
    assert (params["x"], params["y"], params["radius"], params["query"]) == (
        "129.158600",
        "35.163100",
        "1000",
        "노래방",
    )
    assert seen[0].headers["Authorization"] == "KakaoAK k"


def test_reads_following_pages_until_the_end():
    geo, seen = kakao(
        [
            page([place(str(i), KARAOKE) for i in range(15)], is_end=False, total=20),
            page([place(str(i), KARAOKE) for i in range(15, 20)], is_end=True, total=20),
        ]
    )
    assert count(geo) == PlaceCount(20, capped=False)
    assert [r.url.params["page"] for r in seen] == ["1", "2"]


def test_more_than_kakao_gives_is_marked_capped():
    full = [place(str(i), KARAOKE) for i in range(15)]
    geo, seen = kakao(
        [
            page(full, is_end=False, total=66, pageable=45),
            page([place(str(i), KARAOKE) for i in range(15, 30)], is_end=False, total=66, pageable=45),
            page([place(str(i), KARAOKE) for i in range(30, 45)], is_end=True, total=66, pageable=45),
        ]
    )
    assert count(geo) == PlaceCount(45, capped=True)
    assert len(seen) == 3


def test_the_category_root_alone_does_not_match():
    # 분류 맨 앞(대분류)만 맞는 경우는 세지 않는다
    geo, _ = kakao([page([place("1", "볼링장 > 기타")], is_end=True)])
    assert count(geo, "볼링장", "볼링장") == PlaceCount(0, capped=False)


# ---------- 서비스 ----------


class FakeCounter:
    def __init__(self, fail: set[str] | None = None, error: Exception | None = None):
        self.calls: list[str] = []
        self.fail = fail or set()
        self.error = error or SourceUnavailable("카카오 장애")

    async def count_places(self, query, category, lat, lng, radius_m):
        self.calls.append(query)
        if query in self.fail or "*" in self.fail:
            raise self.error
        return PlaceCount(len(query), capped=query == "노래방")


class Ticker:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def run(svc: LeisureService, lat=HAEUNDAE[0], lng=HAEUNDAE[1]):
    return asyncio.run(svc.counts(lat, lng))


def test_service_counts_every_kind_and_caches_for_a_day():
    fake, tick = FakeCounter(), Ticker()
    svc = LeisureService(fake, lambda: FIXED_NOW, monotonic=tick)
    result = run(svc)
    assert set(result.counts) == set(LeisureKind)
    assert result.counts[LeisureKind.pc_room] == len("PC방")
    assert result.capped == {LeisureKind.karaoke}
    assert result.unavailable_reason is None
    assert sorted(fake.calls) == sorted(q for q, _ in KEYWORDS.values())
    run(svc, HAEUNDAE[0] + 0.000001, HAEUNDAE[1])  # 소수 5자리가 같으면 같은 곳
    assert len(fake.calls) == len(KEYWORDS)
    tick.now = 24 * 60 * 60 + 1
    run(svc)
    assert len(fake.calls) == 2 * len(KEYWORDS)


def test_a_failed_kind_is_null_and_the_result_is_not_cached():
    fake = FakeCounter(fail={"볼링장"})
    svc = LeisureService(fake, lambda: FIXED_NOW, monotonic=Ticker())
    result = run(svc)
    assert result.counts[LeisureKind.bowling] is None
    assert result.counts[LeisureKind.billiards] == len("당구장")
    assert result.unavailable_reason is None
    run(svc)
    assert len(fake.calls) == 2 * len(KEYWORDS)


def test_after_kakao_quota_error_it_stops_calling_for_five_minutes():
    # 같은 키를 지오코딩도 쓰므로 429를 받으면 놀거리는 잠시 카카오를 부르지 않는다
    fake, tick = FakeCounter(fail={"볼링장"}, error=QuotaExceeded("한도")), Ticker()
    svc = LeisureService(fake, lambda: FIXED_NOW, monotonic=tick)
    run(svc)
    first = len(fake.calls)
    tick.now = 60
    assert run(svc).unavailable_reason == UnavailableReason.source_unavailable
    assert len(fake.calls) == first
    tick.now = 5 * 60 + 1
    run(svc)
    assert len(fake.calls) > first


def test_a_slow_kakao_counts_as_a_failure():
    class Slow(FakeCounter):
        async def count_places(self, *a):
            if a[0] == "볼링장":
                await asyncio.sleep(1)
            return await super().count_places(*a)

    import app.services.leisure_service as mod

    old, mod.PLACES_DEADLINE_SECONDS = mod.PLACES_DEADLINE_SECONDS, 0.05
    try:
        result = run(LeisureService(Slow(), lambda: FIXED_NOW, monotonic=Ticker()))
    finally:
        mod.PLACES_DEADLINE_SECONDS = old
    assert result.counts[LeisureKind.bowling] is None
    assert result.counts[LeisureKind.pc_room] == len("PC방")


@pytest.mark.parametrize("source", [None, FakeCounter(fail={"*"})])
def test_without_a_key_or_when_everything_fails_it_says_source_unavailable(source):
    result = run(LeisureService(source, lambda: FIXED_NOW, monotonic=Ticker()))
    assert result.unavailable_reason == UnavailableReason.source_unavailable
    assert all(v is None for v in result.counts.values())


# ---------- API ----------


def client(source) -> TestClient:
    return TestClient(create_app(clock=lambda: FIXED_NOW, leisure_source=source), headers={"X-Device-Id": str(uuid4())})


def a_complex_id(c: TestClient) -> str:
    hits = c.get(f"{API}/search", params={"q": "해운대"}).json()["data"]
    return next(h["complex_id"] for h in hits if h.get("complex_id"))


def test_api_returns_counts_in_spec_shape():
    with client(FakeCounter(fail={"볼링장"})) as c:
        r = c.get(f"{API}/complexes/{a_complex_id(c)}/leisure")
    assert r.status_code == 200
    body = r.json()
    assert body["data"] == {
        "radius_m": 1000,
        "counts": {
            "pc_room": 3,
            "karaoke": 3,
            "board_game": 4,
            "escape_room": 5,
            "billiards": 3,
            "bowling": None,
        },
        "capped": ["karaoke"],
        "unavailable_reason": None,
    }
    assert body["meta"]["source_attribution"] == "카카오 로컬"
    assert body["meta"]["data_as_of"].startswith("2026-10-06T12:00:00")


def test_api_without_key_is_200_with_source_unavailable():
    with client(None) as c:
        r = c.get(f"{API}/complexes/{a_complex_id(c)}/leisure")
    assert (r.status_code, r.json()["data"]["unavailable_reason"]) == (200, "source_unavailable")


def test_api_unknown_complex_is_404():
    with client(FakeCounter()) as c:
        r = c.get(f"{API}/complexes/{uuid4()}/leisure")
    assert r.status_code == 404
