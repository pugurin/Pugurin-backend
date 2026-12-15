"""ODsay LAB 대중교통 길찾기(`searchPubTransPathT`), 노선 그래픽(`loadLane`), 반경 안 버스정류장(`pointSearch`).

- 좌표는 WGS84이고, ODsay는 X=경도·Y=위도로 받는다.
- 키(`ODSAY_API_KEY`, Server 플랫폼 키, 허용 IP 등록)는 요청 파라미터로만 쓰고 예외 메시지·로그에 넣지 않는다.
- 에러 응답 모양은 문서에 없어서 `{"error": {...}}`와 `{"error": [{...}]}` 둘 다 받는다.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

import httpx

from app.adapters.json_http import JsonApiClient

BASE_URL = "https://api.odsay.com/v1/api"

# trafficType: 1 지하철, 2 버스, 3 도보. 4 열차·5 고속버스·6 시외버스·7 항공 등은 etc
_MODES = {1: "subway", 2: "bus", 3: "walk"}
# loadLane의 class: 1 버스, 2 지하철
_LANE_CLASS = {"bus": 1, "subway": 2}

# pointSearch의 stationClass: 1 버스정류장, 2 지하철역
BUS_STATION_CLASS = 1
# 결과가 없을 때의 에러 코드. 빈 목록으로 본다
_NO_RESULT = {"-99"}

# 부산권 도시철도 공식 노선색. 이름에 이 글자가 들어 있으면 그 색을 쓴다(모르면 null)
_SUBWAY_COLORS = (
    ("부산 1호선", "#F06A00"),
    ("부산 2호선", "#81BF48"),
    ("부산 3호선", "#BB8C00"),
    ("부산 4호선", "#217DCB"),
    ("동해", "#0054A6"),
    ("김해", "#8652A1"),
)


# 부산 환승 운임(#83). ODsay `payment`는 탄 것마다 더한 값이라, 확실한 경우에만 다시 계산한다.
# 근거: 부산김해경전철 운임표(2025-09-22 수정) "환승: 무료, 총운임: 이용수단 중 가장 높은 운임",
# 앞 수단 하차 후 30분 안 2회까지(총 3회), 2025-09-19 부산·김해·양산 광역환승운임(어른 500원) 폐지.
# 교통카드 어른 요금: 시내버스 1,550원(2023-10-06), 도시철도·경전철 1구간 1,600원·2구간 1,800원(2024-05-03)
BUSAN_BUS_FARE = 1550
BUSAN_RAIL_FARE = (1600, 1800)  # 1구간, 2구간
METRO_ZONE1_M = 10_000  # 도시철도 1구간: 출발역에서 10km까지
REGULAR_BUS_TYPES = {1}  # ODsay 버스 종류 1(일반)
VILLAGE_BUS_TYPES = {3}  # ODsay 버스 종류 3(마을버스)
# 노선번호로도 구분한다(#85): 부산 일반 버스가 ODsay에서 1이 아닌 종류로 올 수 있다
_REGULAR_BUS_NO = re.compile(r"\d{1,3}(-\d+)?")  # 189-1. 4자리(급행 1000번대 등)는 요금이 달라 모름으로 둔다
_VILLAGE_BUS_NO = re.compile(r"[가-힣]+[구군]\s*\d.*")  # 강서구7-1·기장군3
_METRO = re.compile(r"부산\s*[1-4]호선")
# 부산김해경전철 2구간: 외곽1구역(가야대~인제대) ↔ 외곽2구역(대저~사상). 나머지는 1구간
_GIMHAE_OUTER1 = {"가야대", "장신대", "연지공원", "박물관", "수로왕릉", "봉황", "부원", "김해시청", "인제대"}
_GIMHAE_OUTER2 = {"대저", "등구", "덕두", "공항", "서부산유통지구", "괘법르네시떼", "사상"}


def _station(v) -> str:
    name = _text(v) or ""
    return name[:-1] if name.endswith("역") else name


def _bus_kind(lane: dict) -> str | None:
    """regular(일반)·village(마을버스). 급행·좌석 등 요금이 다르거나 모르면 None."""
    bus_type, no = _int(lane.get("type")), str(lane.get("busNo") or "").strip()
    if bus_type in VILLAGE_BUS_TYPES or _VILLAGE_BUS_NO.fullmatch(no):
        return "village"
    if bus_type in REGULAR_BUS_TYPES or _REGULAR_BUS_NO.fullmatch(no):
        return "regular"
    return None


def busan_transfer_fare(subpaths: list[dict]) -> int | None:
    """부산 시내버스(일반)·마을버스·도시철도 1~4호선·부산김해경전철만 2~3번 타는 경로의 요금(가장 높은 운임).

    모르면 None.

    마을버스는 일반 버스보다 싸서 가장 높은 운임에 영향이 없다. 마을버스만 탔으면 요금을 몰라 None.
    """
    rides = [sp for sp in subpaths if _int(sp.get("trafficType")) != 3]
    if not 2 <= len(rides) <= 3:
        return None
    fares: list[int] = []
    metro_m = 0
    metro_trips = 0
    prev_metro = False
    for sp in rides:
        kind = _int(sp.get("trafficType"))
        lane = sp.get("lane")
        lane = (lane[0] if lane else {}) if isinstance(lane, list) else (lane if isinstance(lane, dict) else {})
        is_metro = False
        if kind == 2:
            bus = _bus_kind(lane)
            if bus is None:
                return None
            if bus == "regular":
                fares.append(BUSAN_BUS_FARE)
        elif kind == 1 and "김해" in str(lane.get("name") or ""):
            ends = {_station(sp.get("startName")), _station(sp.get("endName"))}
            fares.append(BUSAN_RAIL_FARE[bool(ends & _GIMHAE_OUTER1) and bool(ends & _GIMHAE_OUTER2)])
        elif kind == 1 and _METRO.search(str(lane.get("name") or "")):
            is_metro = True
            metro_trips += not prev_metro  # 역 안에서 갈아탄 연속 구간은 한 번 탄 것
            metro_m += _int(sp.get("distance")) or 0
        else:
            return None  # 동해선·열차·시외버스 등
        prev_metro = is_metro
    if metro_trips > 1:
        return None  # 도시철도에서 내렸다 다시 타면 환승 할인이 없다
    if metro_trips:
        fares.append(BUSAN_RAIL_FARE[metro_m > METRO_ZONE1_M])
    return max(fares) if fares else None


class OdsayError(Exception):
    """ODsay가 돌려준 에러 코드(-98 700m 이내, -99 결과 없음, 3~6 정류장 없음·서비스 지역 아님, -8·-9·500 등)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"ODsay 오류 {code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Line:
    name: str
    color: str | None


@dataclass(frozen=True)
class Leg:
    mode: str  # subway·bus·walk·etc
    minutes: int
    distance_m: int
    line: Line | None
    start_name: str | None
    end_name: str | None
    stop_count: int | None
    path: list[list[float]] | None = None  # [[lng, lat], ...]


@dataclass(frozen=True)
class Route:
    total_minutes: int
    transfer_count: int
    fare: int | None
    walk_minutes: int
    distance_m: int
    legs: list[Leg]
    map_obj: str | None = field(default=None, compare=False)


def _error(data: dict) -> OdsayError | None:
    err = data.get("error")
    if isinstance(err, list):
        err = err[0] if err else None
    if not isinstance(err, dict):
        return None
    code = str(err.get("code", "")).strip()
    return OdsayError(code, str(err.get("msg") or err.get("message") or ""))


def _int(v) -> int | None:
    try:
        return round(float(v))
    except (TypeError, ValueError):
        return None


def _text(v) -> str | None:
    s = str(v).strip() if v is not None else ""
    return s or None


def line_color(name: str) -> str | None:
    return next((color for key, color in _SUBWAY_COLORS if key in name), None)


def _line(mode: str, lanes) -> Line | None:
    if isinstance(lanes, dict):  # 문서 예시는 lane을 배열이 아니라 객체로 보여준다
        lanes = [lanes]
    if mode not in ("subway", "bus") or not lanes:
        return None
    first = lanes[0]
    name = _text(first.get("name")) if mode == "subway" else _text(first.get("busNo"))
    if name is None:
        return None
    return Line(name, line_color(name) if mode == "subway" else None)


def _leg(sub: dict) -> Leg:
    mode = _MODES.get(_int(sub.get("trafficType")), "etc")
    walk = mode == "walk"
    return Leg(
        mode=mode,
        minutes=_int(sub.get("sectionTime")) or 0,
        distance_m=_int(sub.get("distance")) or 0,
        line=_line(mode, sub.get("lane")),
        start_name=None if walk else _text(sub.get("startName")),
        end_name=None if walk else _text(sub.get("endName")),
        stop_count=None if walk else _int(sub.get("stationCount")),
    )


def _name_walks(legs: list[Leg]) -> list[Leg]:
    """걷기 구간 이름은 앞뒤 대중교통 정류장 이름. 처음·끝은 null."""
    named = []
    for i, leg in enumerate(legs):
        if leg.mode == "walk":
            before = legs[i - 1].end_name if i > 0 else None
            after = legs[i + 1].start_name if i + 1 < len(legs) else None
            leg = replace(leg, start_name=before, end_name=after)
        named.append(leg)
    return named


def _route(path: dict) -> Route | None:
    info = path.get("info") or {}
    total = _int(info.get("totalTime"))
    if total is None:
        return None
    legs = _name_walks([_leg(s) for s in path.get("subPath") or [] if isinstance(s, dict)])
    bus, subway = _int(info.get("busTransitCount")), _int(info.get("subwayTransitCount"))
    if bus is None and subway is None:  # 도시간 경로는 transitCount 하나만 준다
        rides = _int(info.get("transitCount")) or 0
    else:
        rides = (bus or 0) + (subway or 0)
    fare = _int(info.get("payment"))
    if fare is None:
        fare = _int(info.get("totalPayment"))
    # ODsay가 환승 할인 없이 더한 요금이면 부산 환승 운임으로 낮춘다(더 비싸게는 바꾸지 않는다)
    transfer_fare = busan_transfer_fare([s for s in path.get("subPath") or [] if isinstance(s, dict)])
    if transfer_fare is not None and (fare is None or transfer_fare < fare):
        fare = transfer_fare
    return Route(
        total_minutes=total,
        transfer_count=max(rides - 1, 0),
        fare=fare,
        walk_minutes=sum(leg.minutes for leg in legs if leg.mode == "walk"),
        distance_m=_int(info.get("totalDistance")) or sum(leg.distance_m for leg in legs),
        legs=legs,
        map_obj=_text(info.get("mapObj")),
    )


def parse_routes(data: dict) -> list[Route]:
    """searchPubTransPathT 응답 → 소요시간 짧은 순 경로. 에러 응답이면 OdsayError."""
    if (err := _error(data)) is not None:
        raise err
    paths = (data.get("result") or {}).get("path") or []
    routes = [r for p in paths if isinstance(p, dict) and (r := _route(p)) is not None]
    return sorted(routes, key=lambda r: (r.total_minutes, r.transfer_count, r.walk_minutes))


def parse_lanes(data: dict) -> list[tuple[int | None, list[list[float]]]]:
    """loadLane 응답 → (class, [[lng, lat], ...]) 목록. 한 노선의 여러 section은 이어 붙인다."""
    if (err := _error(data)) is not None:
        raise err
    lanes = []
    for lane in (data.get("result") or {}).get("lane") or []:
        coords = [
            [float(p["x"]), float(p["y"])]
            for section in lane.get("section") or []
            for p in section.get("graphPos") or []
            if p.get("x") is not None and p.get("y") is not None
        ]
        lanes.append((_int(lane.get("class")), coords))
    return lanes


def attach_paths(route: Route, lanes: list[tuple[int | None, list[list[float]]]]) -> Route:
    """노선 그래픽을 대중교통 구간에 순서대로 붙인다(같은 종류 class끼리). 짝이 안 맞는 구간은 path=null."""
    queue = list(lanes)
    legs = []
    for leg in route.legs:
        wanted = _LANE_CLASS.get(leg.mode)
        if wanted is not None:
            i = next((k for k, (cls, _) in enumerate(queue) if cls == wanted), None)
            if i is not None:
                _, coords = queue.pop(i)
                leg = replace(leg, path=coords or None)
        legs.append(leg)
    return replace(route, legs=legs)


@dataclass(frozen=True)
class BusStop:
    id: str  # ODsay stationID
    name: str
    ars_id: str | None  # 정류장 번호(예: "09-123"). 같은 이름의 방향별 정류장을 가른다
    lat: float
    lng: float


def _bus_stop(item: dict) -> BusStop | None:
    station_class = _int(item.get("stationClass"))
    if station_class is not None and station_class != BUS_STATION_CLASS:
        return None
    sid, name = _text(item.get("stationID")), _text(item.get("stationName"))
    try:
        lng, lat = float(item["x"]), float(item["y"])
    except (KeyError, TypeError, ValueError):
        return None
    if sid is None or name is None:
        return None
    return BusStop(sid, name, _text(item.get("arsID")), lat, lng)


def parse_bus_stops(data: dict) -> list[BusStop]:
    """pointSearch 응답 → 버스정류장(같은 stationID는 한 번). 결과 없음(-99)은 빈 목록, 다른 에러는 OdsayError."""
    if (err := _error(data)) is not None:
        if err.code in _NO_RESULT:
            return []
        raise err
    stations = (data.get("result") or {}).get("station") or []
    if isinstance(stations, dict):
        stations = [stations]
    found: dict[str, BusStop] = {}
    for item in stations:
        if isinstance(item, dict) and (stop := _bus_stop(item)) is not None:
            found.setdefault(stop.id, stop)
    return list(found.values())


class OdsayClient(JsonApiClient):
    def __init__(
        self,
        key: str,
        *,
        base_url: str = BASE_URL,
        http: httpx.AsyncClient | None = None,
        retries: int = 1,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limit_retries: int = 2,
        max_concurrent: int = 3,
    ):
        super().__init__(http or httpx.AsyncClient(timeout=10), retries, backoff_seconds, sleep)
        self._key = key
        self._base = base_url.rstrip("/")
        self._rate_limit_retries = rate_limit_retries
        # ODsay는 순간 호출이 몰리면 429를 주므로 동시에 나가는 호출 수를 제한한다
        self._gate = asyncio.Semaphore(max_concurrent)

    async def get_json(self, url: str, params: dict, name: str) -> dict:
        """호출이 몰리면 ODsay는 HTTP 200 본문에 오류 429를 준다. 하루 한도가 아니면 쉬고 다시 부른다."""
        async with self._gate:
            for attempt in range(self._rate_limit_retries + 1):
                data = await super().get_json(url, params, name)
                err = _error(data) if isinstance(data, dict) else None
                burst = err is not None and err.code == "429" and "daily" not in str(err).lower()
                if not burst or attempt >= self._rate_limit_retries:
                    return data
                await self._sleep(self._backoff * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def search(self, from_lng: float, from_lat: float, to_lng: float, to_lat: float) -> list[Route]:
        params = {"SX": from_lng, "SY": from_lat, "EX": to_lng, "EY": to_lat, "apiKey": self._key}
        return parse_routes(await self.get_json(f"{self._base}/searchPubTransPathT", params, "ODsay 길찾기"))

    async def nearby_bus_stops(self, lat: float, lng: float, radius_m: int) -> list[BusStop]:
        """좌표 반경 안 버스정류장(거리는 주지 않는다. 정렬·거리는 서비스가 좌표로 계산한다)."""
        params = {"x": lng, "y": lat, "radius": radius_m, "stationClass": BUS_STATION_CLASS, "apiKey": self._key}
        return parse_bus_stops(await self.get_json(f"{self._base}/pointSearch", params, "ODsay 정류장 검색"))

    async def lanes(self, map_obj: str) -> list[tuple[int | None, list[list[float]]]]:
        params = {"mapObject": f"0:0@{map_obj}", "apiKey": self._key}
        return parse_lanes(await self.get_json(f"{self._base}/loadLane", params, "ODsay 노선 그래픽"))
