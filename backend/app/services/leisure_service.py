"""놀거리(PC방·노래방·보드게임카페·방탈출카페·당구장·볼링장): 단지 주변 개수와, 지도 화면 안 장소 목록(사진 포함).

개수: 카카오 키워드 검색으로 단지 반경 1km 안을 찾고, 카카오 분류로 한 번 더 걸러 업종별로 센다.
결과는 같은 좌표(소수 5자리)마다 24시간 서버 메모리에 둔다. 한 업종이라도 실패하면 그 결과는 캐시하지 않는다.
카카오 장애·한도·키 오류는 로그만 남기고, 그 업종의 개수를 null로 준다(500을 내지 않는다).

목록: 지도 사각 범위 안을 같은 방법으로 찾아 화면 가운데에서 가까운 순으로 준다.
카카오에는 범위를 0.005도(약 500m) 격자로 바깥쪽으로 넓혀 묻고, 그 격자 범위를 1시간 캐시한다.
그래서 지도를 조금 움직여도 같은 캐시를 쓰고, 응답은 요청한 범위 안 가게만 남긴다.
사진은 돌려주는 쪽(offset·limit)만 카카오 이미지 검색으로 구해 장소마다 7일 둔다. 사진을 못 구하면 null.

카카오 보호: 같은 키를 주소·역 검색(지오코딩)도 쓰므로 놀거리가 한도를 다 쓰지 않게 한다.
- 업종 하나를 찾는 데 PLACES_DEADLINE_SECONDS를 넘기면 그 업종은 실패로 본다
- 실패한 업종은 FAILURE_CACHE_SECONDS 동안 다시 부르지 않는다(쪽 넘김 사이 결과가 바뀌지 않게)
- 카카오가 429(한도 초과)를 주면 QUOTA_PAUSE_SECONDS 동안 놀거리는 카카오를 부르지 않는다
- 놀거리 전체가 분당 KAKAO_CALLS_PER_MINUTE번 넘게 카카오를 부르지 않는다
"""

import asyncio
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from app.adapters.kakao import Place, PlaceCount, PlaceImage, PlaceList
from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.core.dates import Clock
from app.core.geo import BBox
from app.repositories.ports import SourceUnavailable

logger = logging.getLogger("uvicorn.error")

RADIUS_M = 1000
CACHE_SECONDS = 24 * 60 * 60
CACHE_MAX_ENTRIES = 5_000
SOURCE_ATTRIBUTION = "카카오 로컬"
PLACES_ATTRIBUTION = "카카오 로컬 · 사진: 카카오 이미지 검색"
PLACES_CACHE_SECONDS = 60 * 60
PLACES_CACHE_MAX_ENTRIES = 2_000
IMAGE_CACHE_SECONDS = 7 * 24 * 60 * 60
IMAGE_CACHE_MAX_ENTRIES = 20_000
IMAGE_CONCURRENCY = 6
GRID_DEG = 0.005  # 목록 캐시 격자(약 500m)
FAILURE_CACHE_SECONDS = 60
PLACES_DEADLINE_SECONDS = 10.0  # 업종 하나(최대 3쪽)를 찾는 전체 시간
QUOTA_PAUSE_SECONDS = 5 * 60
KAKAO_CALLS_PER_MINUTE = 600
PAGES_PER_SEARCH = 3  # 키워드 검색 한 번은 카카오 호출 최대 3번으로 센다


class LeisureKind(StrEnum):
    pc_room = "pc_room"
    karaoke = "karaoke"
    board_game = "board_game"
    escape_room = "escape_room"
    billiards = "billiards"
    bowling = "bowling"


# 업종 → (검색어, 카카오 분류에 들어 있어야 하는 말). 2026-11-30 해운대·서면에서 카카오 응답을 보고 정했다
KEYWORDS: dict[LeisureKind, tuple[str, str]] = {
    LeisureKind.pc_room: ("PC방", "PC방"),  # 분류 "게임방,PC방"
    LeisureKind.karaoke: ("노래방", "노래방"),  # 유흥주점·펜션이 섞여 나와 분류로 거른다
    LeisureKind.board_game: ("보드카페", "보드카페"),
    LeisureKind.escape_room: ("방탈출카페", "방탈출카페"),
    LeisureKind.billiards: ("당구장", "당구장"),  # 분류 "당구장,포켓볼"
    LeisureKind.bowling: ("볼링장", "볼링장"),
}


class UnavailableReason(StrEnum):
    source_unavailable = "source_unavailable"


class PlaceCounter(Protocol):
    async def count_places(self, query: str, category: str, lat: float, lng: float, radius_m: int) -> PlaceCount: ...


class PlaceFinder(Protocol):
    async def places_in_rect(
        self, query: str, category: str, rect: tuple[float, float, float, float], center: tuple[float, float]
    ) -> PlaceList: ...

    async def place_image(self, query: str) -> PlaceImage | None: ...


@dataclass(frozen=True)
class LeisurePlace:
    kind: LeisureKind
    place: Place
    image: PlaceImage | None


@dataclass(frozen=True)
class LeisurePlaces:
    items: list[LeisurePlace]
    total: int  # 범위 안에서 찾은 전체 수(이번 쪽 말고)
    capped: frozenset[LeisureKind]
    unavailable_kinds: frozenset[LeisureKind]  # 카카오에서 못 받은 업종
    unavailable_reason: UnavailableReason | None  # 고른 업종을 전부 못 받았을 때만
    data_as_of: datetime


@dataclass
class _Found:
    expires: float
    places: list[tuple[LeisureKind, Place]] | None  # None: 실패(짧게 기억한다)
    capped: frozenset[LeisureKind]
    data_as_of: datetime


class _KakaoGuard:
    """놀거리가 카카오를 부르기 전에 묻는다. 429 뒤 잠시 멈춤 + 분당 호출 수 상한."""

    def __init__(self, monotonic: Callable[[], float]):
        self._monotonic = monotonic
        self._paused_until = 0.0
        self._window = -1
        self._used = 0

    def take(self, calls: int) -> bool:
        now = self._monotonic()
        if now < self._paused_until:
            return False
        window = int(now // 60)
        if window != self._window:
            self._window, self._used = window, 0
        if self._used + calls > KAKAO_CALLS_PER_MINUTE:
            return False
        self._used += calls
        return True

    def quota_exceeded(self) -> None:
        self._paused_until = self._monotonic() + QUOTA_PAUSE_SECONDS


@dataclass(frozen=True)
class LeisureResult:
    radius_m: int
    # 업종별 개수. 그 업종을 못 셌으면 None
    counts: dict[LeisureKind, int | None]
    # 45개를 넘어 실제로는 더 있을 수 있는 업종
    capped: frozenset[LeisureKind]
    unavailable_reason: UnavailableReason | None
    data_as_of: datetime


@dataclass
class _Entry:
    expires: float
    result: LeisureResult


def _key(lat: float, lng: float) -> tuple[float, float]:
    return round(lat, 5), round(lng, 5)


def _snap(area: BBox) -> tuple[float, float, float, float]:
    """범위를 GRID_DEG 격자로 바깥쪽으로 넓힌다(경도,위도,경도,위도). 캐시 키와 카카오에 묻는 범위로 쓴다."""
    lo = lambda v: round(math.floor(round(v / GRID_DEG, 6)) * GRID_DEG, 6)  # noqa: E731
    hi = lambda v: round(math.ceil(round(v / GRID_DEG, 6)) * GRID_DEG, 6)  # noqa: E731
    return lo(area.min_lng), lo(area.min_lat), hi(area.max_lng), hi(area.max_lat)


def _image_query(p: Place) -> str:
    """가게 이름만으로는 다른 지점 사진이 나오기 쉬워 구 이름을 붙인다(예: "럭키노래방 해운대구")."""
    parts = p.address.split()
    return f"{p.name} {parts[1]}" if len(parts) > 1 else p.name


class LeisureService:
    def __init__(
        self,
        source: PlaceCounter | None,
        clock: Clock,
        monotonic: Callable[[], float] = time.monotonic,
        finder: PlaceFinder | None = None,
    ):
        self._source = source
        self._finder = finder
        self._clock = clock
        self._monotonic = monotonic
        self._cache: OrderedDict[tuple[float, float], _Entry] = OrderedDict()
        self._found: OrderedDict[tuple, _Found] = OrderedDict()
        self._images: OrderedDict[str, tuple[float, PlaceImage | None]] = OrderedDict()
        self._guard = _KakaoGuard(monotonic)

    async def _call[T](self, calls: int, what: str, make) -> T | None:
        """카카오 호출 하나를 보호 규칙 안에서 부른다. 못 불렀거나 실패하면 None."""
        if not self._guard.take(calls):
            logger.warning("카카오 놀거리 호출 보류(%s): 한도 보호 중", what)
            return None
        try:
            return await asyncio.wait_for(make(), PLACES_DEADLINE_SECONDS)
        except QuotaExceeded as e:
            self._guard.quota_exceeded()
            logger.warning("카카오 한도 초과(%s), %d초 멈춤: %s", what, QUOTA_PAUSE_SECONDS, e)
        except TimeoutError:
            logger.warning("카카오 놀거리 시간 초과(%s): %.0f초", what, PLACES_DEADLINE_SECONDS)
        except (SourceUnavailable, SourceAuthError) as e:
            logger.warning("카카오 놀거리 실패(%s): %s: %s", what, type(e).__name__, e)
        return None

    async def counts(self, lat: float, lng: float) -> LeisureResult:
        key = _key(lat, lng)
        hit = self._cache.get(key)
        if hit and hit.expires > self._monotonic():
            self._cache.move_to_end(key)
            return hit.result
        if self._source is None:
            return self._empty()
        kinds = list(KEYWORDS)
        found = await asyncio.gather(*(self._count(k, lat, lng) for k in kinds))
        counts = {k: (c.count if c else None) for k, c in zip(kinds, found, strict=True)}
        capped = frozenset(k for k, c in zip(kinds, found, strict=True) if c and c.capped)
        all_failed = all(c is None for c in found)
        result = LeisureResult(
            radius_m=RADIUS_M,
            counts=counts,
            capped=capped,
            unavailable_reason=UnavailableReason.source_unavailable if all_failed else None,
            data_as_of=self._clock(),
        )
        if all(c is not None for c in found):
            self._cache[key] = _Entry(self._monotonic() + CACHE_SECONDS, result)
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_MAX_ENTRIES:
                self._cache.popitem(last=False)
        return result

    async def _count(self, kind: LeisureKind, lat: float, lng: float) -> PlaceCount | None:
        query, category = KEYWORDS[kind]
        source = self._source
        assert source is not None
        return await self._call(
            PAGES_PER_SEARCH, f"개수 {kind}", lambda: source.count_places(query, category, lat, lng, RADIUS_M)
        )

    def _empty(self) -> LeisureResult:
        return LeisureResult(
            radius_m=RADIUS_M,
            counts=dict.fromkeys(KEYWORDS),
            capped=frozenset(),
            unavailable_reason=UnavailableReason.source_unavailable,
            data_as_of=self._clock(),
        )

    # ---------- 지도 범위 안 장소 목록 ----------

    async def places(self, area: BBox, kinds: list[LeisureKind], offset: int, limit: int) -> LeisurePlaces:
        kinds = [k for k in LeisureKind if k in kinds] or list(LeisureKind)
        if self._finder is None:
            return LeisurePlaces(
                [], 0, frozenset(), frozenset(kinds), UnavailableReason.source_unavailable, self._clock()
            )
        center = ((area.min_lat + area.max_lat) / 2, (area.min_lng + area.max_lng) / 2)
        rect = _snap(area)
        lists = await asyncio.gather(*(self._find(k, rect) for k in kinds))
        failed = frozenset(k for k, f in zip(kinds, lists, strict=True) if f.places is None)
        found = [f for f in lists if f.places is not None]
        merged: dict[str, tuple[LeisureKind, Place]] = {}
        for f in found:
            for kind, p in f.places or []:
                if area.contains(p.lat, p.lng):  # 격자로 넓혀 찾은 것 중 요청 범위 안만
                    merged.setdefault(p.id, (kind, p))
        ordered = sorted(merged.values(), key=lambda kp: _distance_key(kp[1], center))
        page = ordered[offset : offset + limit]
        images = await self._images_for([p for _, p in page])
        return LeisurePlaces(
            items=[LeisurePlace(k, p, img) for (k, p), img in zip(page, images, strict=True)],
            total=len(ordered),
            capped=frozenset().union(*(f.capped for f in found)),
            unavailable_kinds=failed,
            unavailable_reason=UnavailableReason.source_unavailable if len(failed) == len(kinds) else None,
            data_as_of=min((f.data_as_of for f in found), default=self._clock()),
        )

    async def _find(self, kind: LeisureKind, rect: tuple[float, float, float, float]) -> _Found:
        key = (kind, rect)
        hit = self._found.get(key)
        if hit and hit.expires > self._monotonic():
            self._found.move_to_end(key)
            return hit
        query, category = KEYWORDS[kind]
        finder = self._finder
        assert finder is not None
        center = ((rect[1] + rect[3]) / 2, (rect[0] + rect[2]) / 2)
        got: PlaceList | None = await self._call(
            PAGES_PER_SEARCH, f"목록 {kind}", lambda: finder.places_in_rect(query, category, rect, center)
        )
        now = self._monotonic()
        if got is None:
            entry = _Found(now + FAILURE_CACHE_SECONDS, None, frozenset(), self._clock())
        else:
            entry = _Found(
                expires=now + PLACES_CACHE_SECONDS,
                places=[(kind, p) for p in got.places],
                capped=frozenset({kind}) if got.capped else frozenset(),
                data_as_of=self._clock(),
            )
        self._found[key] = entry
        self._found.move_to_end(key)
        while len(self._found) > PLACES_CACHE_MAX_ENTRIES:
            self._found.popitem(last=False)
        return entry

    async def _images_for(self, places: list[Place]) -> list[PlaceImage | None]:
        gate = asyncio.Semaphore(IMAGE_CONCURRENCY)

        async def one(p: Place) -> PlaceImage | None:
            hit = self._images.get(p.id)
            if hit and hit[0] > self._monotonic():
                return hit[1]
            finder = self._finder
            assert finder is not None
            async with gate:
                image = await self._call(1, f"사진 {p.id}", lambda: _Got.wrap(finder.place_image(_image_query(p))))
            if image is None:
                return None  # 실패는 기억하지 않고 다음에 다시 찾는다
            image = image.value
            self._images[p.id] = (self._monotonic() + IMAGE_CACHE_SECONDS, image)
            self._images.move_to_end(p.id)
            while len(self._images) > IMAGE_CACHE_MAX_ENTRIES:
                self._images.popitem(last=False)
            return image

        return list(await asyncio.gather(*(one(p) for p in places)))


@dataclass(frozen=True)
class _Got:
    """'사진 없음'(None)과 '못 불렀음'(None)을 가르려고 결과를 한 번 감싼다."""

    value: PlaceImage | None

    @staticmethod
    async def wrap(coro) -> "_Got":
        return _Got(await coro)


def _distance_key(p: Place, center: tuple[float, float]) -> float:
    """화면 가운데에서의 대략 거리(제곱, 경도는 위도 35도 기준으로 줄인다). 정렬에만 쓴다."""
    dlat = p.lat - center[0]
    dlng = (p.lng - center[1]) * 0.82
    return dlat * dlat + dlng * dlng
