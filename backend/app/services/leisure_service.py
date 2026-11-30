"""놀거리(PC방·노래방·보드게임카페·방탈출카페·당구장·볼링장): 단지 주변 개수와, 지도 화면 안 장소 목록(사진 포함).

개수: 카카오 키워드 검색으로 단지 반경 1km 안을 찾고, 카카오 분류로 한 번 더 걸러 업종별로 센다.
결과는 같은 좌표(소수 5자리)마다 24시간 서버 메모리에 둔다. 한 업종이라도 실패하면 그 결과는 캐시하지 않는다.
카카오 장애·한도·키 오류는 로그만 남기고, 그 업종의 개수를 null로 준다(500을 내지 않는다).

목록: 지도 사각 범위 안을 같은 방법으로 찾아 화면 가운데에서 가까운 순으로 준다(같은 범위는 1시간 캐시).
사진은 돌려주는 쪽(offset·limit)만 카카오 이미지 검색으로 구해 장소마다 7일 둔다. 사진을 못 구하면 null.
"""

import asyncio
import logging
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
    places: list[tuple[LeisureKind, Place]]
    capped: frozenset[LeisureKind]
    data_as_of: datetime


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


def _rect_key(area: BBox) -> tuple[float, float, float, float]:
    return round(area.min_lng, 4), round(area.min_lat, 4), round(area.max_lng, 4), round(area.max_lat, 4)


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
        assert self._source is not None
        try:
            return await self._source.count_places(query, category, lat, lng, RADIUS_M)
        except (SourceUnavailable, QuotaExceeded, SourceAuthError) as e:
            logger.warning("카카오 놀거리 검색 실패(%s): %s: %s", kind, type(e).__name__, e)
            return None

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
        lists = await asyncio.gather(*(self._find(k, area, center) for k in kinds))
        failed = frozenset(k for k, f in zip(kinds, lists, strict=True) if f is None)
        found = [f for f in lists if f is not None]
        merged: dict[str, tuple[LeisureKind, Place]] = {}
        for f in found:
            for kind, p in f.places:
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

    async def _find(self, kind: LeisureKind, area: BBox, center: tuple[float, float]) -> _Found | None:
        key = (kind, _rect_key(area))
        hit = self._found.get(key)
        if hit and hit.expires > self._monotonic():
            self._found.move_to_end(key)
            return hit
        query, category = KEYWORDS[kind]
        assert self._finder is not None
        rect = (area.min_lng, area.min_lat, area.max_lng, area.max_lat)
        try:
            got = await self._finder.places_in_rect(query, category, rect, center)
        except (SourceUnavailable, QuotaExceeded, SourceAuthError) as e:
            logger.warning("카카오 놀거리 목록 실패(%s): %s: %s", kind, type(e).__name__, e)
            return None
        entry = _Found(
            expires=self._monotonic() + PLACES_CACHE_SECONDS,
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
            assert self._finder is not None
            async with gate:
                try:
                    image = await self._finder.place_image(_image_query(p))
                except (SourceUnavailable, QuotaExceeded, SourceAuthError) as e:
                    logger.warning("카카오 이미지 검색 실패(%s): %s: %s", p.id, type(e).__name__, e)
                    return None  # 실패는 기억하지 않고 다음에 다시 찾는다
            self._images[p.id] = (self._monotonic() + IMAGE_CACHE_SECONDS, image)
            self._images.move_to_end(p.id)
            while len(self._images) > IMAGE_CACHE_MAX_ENTRIES:
                self._images.popitem(last=False)
            return image

        return list(await asyncio.gather(*(one(p) for p in places)))


def _distance_key(p: Place, center: tuple[float, float]) -> float:
    """화면 가운데에서의 대략 거리(제곱, 경도는 위도 35도 기준으로 줄인다). 정렬에만 쓴다."""
    dlat = p.lat - center[0]
    dlng = (p.lng - center[1]) * 0.82
    return dlat * dlat + dlng * dlng
