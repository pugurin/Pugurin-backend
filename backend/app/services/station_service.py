"""단지 주변 지하철역(카카오)·버스정류장(ODsay). 단지 비교 화면과 단지 시트가 쓴다.

- 지하철 반경 1,000m, 버스 반경 500m. 반경 안에서 가까운 순으로 최대 3개. `distance_m`은 직선거리(m, 정수)
- 카카오는 환승역을 노선마다 따로 준다("서면역 1호선", "서면역 2호선"). 노선 꼬리를 뗀 역 이름이 같으면 한 줄로
  합치고 노선을 쉼표로 잇는다. 거리·좌표·ID는 그중 가까운 쪽을 쓴다
- ODsay는 거리를 주지 않아 단지 좌표에서 하버사인으로 계산한다. 같은 이름의 방향별 정류장은 둘 다 준다(ars_id로 구분)
- 두 곳을 동시에 부르고 각각 SOURCE_TIMEOUT_SECONDS 안에 끝나지 않으면 그쪽만 실패로 본다(한쪽이 느려도 다른 쪽은 준다)
- 실패·키 없음은 그쪽만 None. 성공한 결과는 같은 좌표(소수 5자리)·같은 쪽마다 24시간 메모리에 두고,
  실패는 캐시하지 않는다
"""

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.adapters.kakao import NearbyStation
from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.adapters.odsay import BusStop, OdsayError
from app.core.dates import Clock
from app.core.geo import distance_m
from app.repositories.ports import SourceUnavailable

logger = logging.getLogger("uvicorn.error")

SUBWAY_RADIUS_M = 1000
BUS_RADIUS_M = 500
MAX_ITEMS = 3
SUBWAY_CACHE_SECONDS = 24 * 60 * 60
BUS_CACHE_SECONDS = 24 * 60 * 60  # ODsay 무료 할당량이 작아 길게 둔다
CACHE_MAX_ENTRIES = 5_000
SOURCE_TIMEOUT_SECONDS = 10.0
SOURCE_ATTRIBUTION = "지하철역: 카카오 · 버스정류장: ODsay"


class SubwaySource(Protocol):
    async def nearby_stations(self, lat: float, lng: float, radius_m: int) -> list[NearbyStation]: ...


class BusStopSource(Protocol):
    async def nearby_bus_stops(self, lat: float, lng: float, radius_m: int) -> list[BusStop]: ...


@dataclass(frozen=True)
class Station:
    id: str  # "kakao:{장소 ID}"
    name: str
    line: str | None  # 환승역은 "부산도시철도 1호선, 부산도시철도 2호선"처럼 쉼표로 잇는다
    lat: float
    lng: float
    distance_m: int


@dataclass(frozen=True)
class Stop:
    id: str  # "odsay:{stationID}"
    name: str
    ars_id: str | None
    lat: float
    lng: float
    distance_m: int


@dataclass(frozen=True)
class SubwayResult:
    radius_m: int
    stations: list[Station]
    fetched_at: datetime


@dataclass(frozen=True)
class BusResult:
    radius_m: int
    stops: list[Stop]
    fetched_at: datetime


@dataclass(frozen=True)
class NearbyStations:
    subway: SubwayResult | None  # 카카오 실패·키 없음
    bus: BusResult | None  # ODsay 실패·키 없음


def _key(lat: float, lng: float) -> tuple[float, float]:
    return round(lat, 5), round(lng, 5)


def merge_stations(found: list[NearbyStation], lat: float, lng: float, radius_m: int) -> list[Station]:
    """노선별 역을 역 이름으로 합쳐 가까운 순 최대 MAX_ITEMS개. 반경 밖은 버린다."""
    groups: dict[str, list[tuple[int, NearbyStation]]] = {}
    for s in found:
        d = s.distance_m if s.distance_m is not None else distance_m(lat, lng, s.lat, s.lng)
        if d > radius_m:
            continue
        groups.setdefault(s.name, []).append((d, s))
    merged: list[Station] = []
    for name, items in groups.items():
        items.sort(key=lambda ds: (ds[0], ds[1].id))
        d, nearest = items[0]
        lines = list(dict.fromkeys(s.line for _, s in items if s.line))
        merged.append(
            Station(
                id=f"kakao:{nearest.id}",
                name=name,
                line=", ".join(sorted(lines)) if lines else None,
                lat=nearest.lat,
                lng=nearest.lng,
                distance_m=d,
            )
        )
    merged.sort(key=lambda s: (s.distance_m, s.name))
    return merged[:MAX_ITEMS]


def nearest_stops(found: list[BusStop], lat: float, lng: float, radius_m: int) -> list[Stop]:
    """정류장마다 단지 좌표에서의 직선거리를 붙여 가까운 순 최대 MAX_ITEMS개. 반경 밖은 버린다."""
    stops = [Stop(f"odsay:{b.id}", b.name, b.ars_id, b.lat, b.lng, distance_m(lat, lng, b.lat, b.lng)) for b in found]
    stops = [s for s in stops if s.distance_m <= radius_m]
    stops.sort(key=lambda s: (s.distance_m, s.name, s.ars_id or "", s.id))
    return stops[:MAX_ITEMS]


class StationService:
    def __init__(
        self,
        subway: SubwaySource | None,
        bus: BusStopSource | None,
        clock: Clock,
        monotonic: Callable[[], float] = time.monotonic,
        timeout_seconds: float = SOURCE_TIMEOUT_SECONDS,
    ):
        self._subway = subway
        self._bus = bus
        self._clock = clock
        self._monotonic = monotonic
        self._timeout = timeout_seconds
        self._subway_cache: OrderedDict[tuple[float, float], tuple[float, SubwayResult]] = OrderedDict()
        self._bus_cache: OrderedDict[tuple[float, float], tuple[float, BusResult]] = OrderedDict()

    async def nearby(self, lat: float, lng: float) -> NearbyStations:
        subway, bus = await asyncio.gather(self._subway_result(lat, lng), self._bus_result(lat, lng))
        return NearbyStations(subway=subway, bus=bus)

    async def _subway_result(self, lat: float, lng: float) -> SubwayResult | None:
        key = _key(lat, lng)
        if (hit := self._cached(self._subway_cache, key)) is not None:
            return hit
        source = self._subway
        if source is None:
            return None
        found = await self._call("카카오 지하철역", lambda: source.nearby_stations(lat, lng, SUBWAY_RADIUS_M))
        if found is None:
            return None
        result = SubwayResult(SUBWAY_RADIUS_M, merge_stations(found, lat, lng, SUBWAY_RADIUS_M), self._clock())
        self._store(self._subway_cache, key, result, SUBWAY_CACHE_SECONDS)
        return result

    async def _bus_result(self, lat: float, lng: float) -> BusResult | None:
        key = _key(lat, lng)
        if (hit := self._cached(self._bus_cache, key)) is not None:
            return hit
        source = self._bus
        if source is None:
            return None
        found = await self._call("ODsay 버스정류장", lambda: source.nearby_bus_stops(lat, lng, BUS_RADIUS_M))
        if found is None:
            return None
        result = BusResult(BUS_RADIUS_M, nearest_stops(found, lat, lng, BUS_RADIUS_M), self._clock())
        self._store(self._bus_cache, key, result, BUS_CACHE_SECONDS)
        return result

    async def _call[T](self, what: str, make: Callable[[], Awaitable[T]]) -> T | None:
        """외부 호출 하나. 시간 초과·장애·한도·키 오류는 로그만 남기고 None(키는 예외 메시지에 들어 있지 않다)."""
        try:
            return await asyncio.wait_for(make(), self._timeout)
        except TimeoutError:
            logger.warning("%s 시간 초과: %.0f초", what, self._timeout)
        except (SourceUnavailable, SourceAuthError, QuotaExceeded, OdsayError) as e:
            logger.warning("%s 실패: %s: %s", what, type(e).__name__, e)
        return None

    def _cached[R](
        self, cache: OrderedDict[tuple[float, float], tuple[float, R]], key: tuple[float, float]
    ) -> R | None:
        hit = cache.get(key)
        if hit is None or hit[0] <= self._monotonic():
            return None
        cache.move_to_end(key)
        return hit[1]

    def _store[R](
        self, cache: OrderedDict[tuple[float, float], tuple[float, R]], key: tuple[float, float], value: R, ttl: float
    ) -> None:
        cache[key] = (self._monotonic() + ttl, value)
        cache.move_to_end(key)
        while len(cache) > CACHE_MAX_ENTRIES:
            cache.popitem(last=False)
