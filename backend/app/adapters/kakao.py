import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.adapters.molit.types import QuotaExceeded, SourceAuthError
from app.core.text import normalize
from app.repositories.ports import SourceUnavailable
from app.repositories.types import AddressHit, StationHit

logger = logging.getLogger(__name__)

SUBWAY_CATEGORY = "SW8"  # 카카오 장소 분류: 지하철역
BUSAN_RECT = "128.75,34.85,129.35,35.4"  # 부산 범위(경도,위도,경도,위도). 설정의 busan_bbox와 같다
STATION_CACHE_SIZE = 1000  # 역 이름은 거의 안 바뀌어 검색어별 결과를 메모리에 둔다
# 역 검색은 글자를 칠 때마다 불린다. 카카오가 느리면 기다리지 않고 역 결과만 뺀다(재시도도 하지 않는다)
STATION_TIMEOUT_SECONDS = 3.0
ALL_STATIONS_TTL_SECONDS = 24 * 3600  # 부산 지하철역 전체 목록(AI 도우미 역세권 조건). 하루에 한 번만 새로 받는다
ALL_STATIONS_RETRY_SECONDS = 5 * 60  # 받지 못했으면 이 동안은 다시 묻지 않는다(질문마다 카카오를 두드리지 않게)
ALL_STATIONS_MAX_DEPTH = 4  # 카카오는 한 검색에 45개까지만 줘서, 넘으면 범위를 4칸으로 나눠 다시 묻는다
# 키워드 검색은 한 번에 15개, 최대 3쪽(45개)까지만 준다
KEYWORD_PAGE_SIZE = 15
KEYWORD_MAX_PAGES = 3
# 놀거리 검색 한 쪽의 시간 제한과 재시도. 서비스가 업종마다 전체 시간도 따로 자른다
KEYWORD_TIMEOUT_SECONDS = 5.0
KEYWORD_RETRIES = 1
# 단지 주변 지하철역(카테고리 검색 SW8) 한 번에 받는 수. 환승역은 노선마다 한 건이라 넉넉히 받는다
NEARBY_STATIONS_SIZE = 15
_STATION_NAME = re.compile(r"^(.+?역)(?:\s|$)")  # "서면역 2호선" → "서면역"
# 장소 사진은 카카오 이미지 검색(웹 문서·블로그 사진) 첫 장. 늦으면 사진 없이 보여 준다
IMAGE_TIMEOUT_SECONDS = 3.0
# 이미지 검색 썸네일은 130×130이라 큰 카드엔 흐리다. 같은 카카오 CDN의 가로 656 크기로 바꿔 준다(2026-12-01 확인).
# 원본(image_url)은 대부분 네이버 블로그라 다른 사이트에서 부르면 403이어서 쓰지 않는다
_THUMB_SIZE = re.compile(r"/argon/\d+x\d+_\d+_c/")
LARGE_SIZE = "/argon/656x0_80_wr/"


@dataclass(frozen=True)
class GeoResult:
    lat: float
    lng: float
    b_code: str | None  # 법정동 코드 10자리
    pnu: str | None  # 지번까지 맞았을 때만
    precise: bool  # True: 지번 단위, False: 법정동 중심점


@dataclass(frozen=True)
class PlaceCount:
    count: int
    capped: bool  # 카카오가 45개까지만 줘서 실제로는 더 있을 수 있다


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    category_name: str  # 예: "가정,생활 > 여가시설 > 노래방"
    address: str  # 도로명 주소가 있으면 도로명, 없으면 지번
    phone: str | None
    lat: float
    lng: float
    place_url: str | None  # 카카오맵 장소 페이지
    distance_m: int | None  # 검색 중심에서 거리


@dataclass(frozen=True)
class PlaceList:
    places: list[Place]
    capped: bool  # 카카오가 45개까지만 줘서 실제로는 더 있을 수 있다


@dataclass(frozen=True)
class PlaceImage:
    url: str  # 큰 사진(가로 656, 카카오 CDN). 크기를 못 바꾸는 주소면 썸네일과 같다
    thumbnail_url: str  # 130×130 썸네일. 큰 사진을 못 부를 때 대신 쓴다
    source_url: str | None  # 사진이 실린 문서(블로그 등)


@dataclass(frozen=True)
class NearbyStation:
    """좌표 주변 지하철역 한 건. 카카오는 환승역을 노선마다 따로 준다(예: "서면역 1호선", "서면역 2호선")."""

    id: str  # 카카오 장소 ID
    name: str  # 노선 꼬리를 뗀 역 이름(예: "서면역"). 환승역을 합치는 기준
    line: str | None  # 분류 마지막 단계(예: "부산도시철도 2호선"). 없으면 None
    lat: float
    lng: float
    distance_m: int | None  # 검색 중심에서 직선거리(카카오 distance)


class Geocoder(Protocol):
    async def address(self, sgg_name: str, umd_nm: str, jibun: str) -> GeoResult | None: ...

    async def region(self, sgg_name: str, umd_nm: str) -> GeoResult | None: ...


def make_pnu(b_code: str, main_no: str, sub_no: str, mountain: bool) -> str | None:
    if len(b_code) != 10 or not main_no.isdigit() or (sub_no and not sub_no.isdigit()):
        return None
    return f"{b_code}{2 if mountain else 1}{int(main_no):04d}{int(sub_no or 0):04d}"


def parse_documents(documents: list[dict], *, want_address: bool) -> GeoResult | None:
    """카카오 주소 검색 결과에서 쓸 수 있는 첫 문서를 고른다."""
    for doc in documents:
        addr = doc.get("address") or {}
        b_code = (addr.get("b_code") or "").strip() or None
        try:
            lng, lat = float(doc["x"]), float(doc["y"])
        except (KeyError, ValueError):
            continue
        if doc.get("address_type") in ("REGION_ADDR", "ROAD_ADDR") and want_address and b_code:
            pnu = make_pnu(
                b_code, addr.get("main_address_no", ""), addr.get("sub_address_no", ""), addr.get("mountain_yn") == "Y"
            )
            if pnu:
                return GeoResult(lat, lng, b_code, pnu, precise=True)
        if b_code:  # 지번을 못 찾았어도 법정동은 찾은 경우
            return GeoResult(lat, lng, b_code, None, precise=False)
    return None


class KakaoGeocoder:
    """카카오 로컬 주소 검색(REST 키). 지번 주소 → 좌표·법정동 코드·PNU, 법정동 이름 → 중심점·법정동 코드."""

    def __init__(
        self,
        rest_key: str,
        *,
        http: httpx.AsyncClient | None = None,
        base_url: str = "https://dapi.kakao.com",
        retries: int = 2,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._key = rest_key
        self._http = http or httpx.AsyncClient(timeout=15)
        self._url = f"{base_url.rstrip('/')}/v2/local/search/address.json"
        self._keyword_url = f"{base_url.rstrip('/')}/v2/local/search/keyword.json"
        self._image_url = f"{base_url.rstrip('/')}/v2/search/image"
        self._category_url = f"{base_url.rstrip('/')}/v2/local/search/category.json"
        self._all_stations: tuple[float, list[StationHit]] | None = None
        self._stations_task: asyncio.Task[list[StationHit]] | None = None
        self._stations_failed_until = 0.0
        self._stations: OrderedDict[str, list[StationHit]] = OrderedDict()
        self._retries = retries
        self._backoff = backoff_seconds
        self._sleep = sleep
        self.calls_made = 0

    async def address(self, sgg_name: str, umd_nm: str, jibun: str) -> GeoResult | None:
        return parse_documents(await self._search(f"부산 {sgg_name} {umd_nm} {jibun}"), want_address=True)

    async def region(self, sgg_name: str, umd_nm: str) -> GeoResult | None:
        return parse_documents(await self._search(f"부산 {sgg_name} {umd_nm}".strip()), want_address=False)

    async def lookup(self, query: str) -> GeoResult | None:
        """완성된 주소 한 줄(예: "부산 해운대구 우동 639-3") → 좌표·법정동 코드·PNU."""
        return parse_documents(await self._search(query), want_address=True)

    async def search_addresses(self, query: str, limit: int) -> list[AddressHit]:
        """자유 입력 주소를 검색한다. 부산 밖(법정동 코드가 26으로 시작하지 않는 것)은 버린다."""
        text = query.strip()
        if not text.startswith("부산"):
            text = f"부산 {text}"
        hits: list[AddressHit] = []
        for doc in await self._search(text):
            addr = doc.get("address") or {}
            b_code = (addr.get("b_code") or "").strip()
            if not b_code.startswith("26") or doc.get("address_type") not in ("REGION_ADDR", "ROAD_ADDR"):
                continue
            try:
                lng, lat = float(doc["x"]), float(doc["y"])
            except (KeyError, ValueError):
                continue
            pnu = make_pnu(
                b_code, addr.get("main_address_no", ""), addr.get("sub_address_no", ""), addr.get("mountain_yn") == "Y"
            )
            hits.append(AddressHit(addr.get("address_name") or doc.get("address_name", ""), lat, lng, pnu))
            if len(hits) >= limit:
                break
        return hits

    async def search_stations(self, query: str, limit: int) -> list[StationHit]:
        """부산 안의 지하철역을 이름으로 찾는다(카카오 키워드 검색, 지하철역 분류만). 검색어별로 기억해 둔다."""
        key = normalize(query)
        if key not in self._stations:
            params = {"query": query.strip(), "category_group_code": SUBWAY_CATEGORY, "rect": BUSAN_RECT, "size": 15}
            documents = await self._get(self._keyword_url, params, retries=0, timeout=STATION_TIMEOUT_SECONDS)
            self._stations[key] = [h for h in map(_station, documents) if h]
            if len(self._stations) > STATION_CACHE_SIZE:
                self._stations.popitem(last=False)
        self._stations.move_to_end(key)
        return self._stations[key][:limit]

    async def all_stations(self) -> list[StationHit]:
        """부산 안 지하철역 전체(카카오 카테고리 검색 SW8). 노선마다 한 건이다. 하루 동안 메모리에 둔다.

        동시에 불러도 한 번만 받고(같은 작업을 기다린다), 실패하면 5분 동안은 다시 묻지 않고 바로 SourceUnavailable.
        부른 쪽이 기다리다 그만둬도(시간 제한) 받기는 계속해서 다음 요청이 쓴다.
        """
        now = time.monotonic()
        if self._all_stations is not None and self._all_stations[0] > now:
            return self._all_stations[1]
        if self._stations_failed_until > now:
            raise SourceUnavailable("카카오 역 목록을 최근에 받지 못했습니다")
        if self._stations_task is None or self._stations_task.done():
            self._stations_task = asyncio.create_task(self._load_all_stations())
        return await asyncio.shield(self._stations_task)

    async def _load_all_stations(self) -> list[StationHit]:
        rect = tuple(float(v) for v in BUSAN_RECT.split(","))
        found: dict[str, StationHit] = {}
        try:
            await self._stations_in(rect, found, 0)  # type: ignore[arg-type]
        except SourceUnavailable:
            self._stations_failed_until = time.monotonic() + ALL_STATIONS_RETRY_SECONDS
            raise
        stations = sorted(found.values(), key=lambda h: h.station_id)
        self._all_stations = (time.monotonic() + ALL_STATIONS_TTL_SECONDS, stations)
        return stations

    async def _stations_in(self, rect: tuple[float, float, float, float], found: dict[str, StationHit], depth: int):
        docs: list[dict] = []
        for page in range(1, KEYWORD_MAX_PAGES + 1):
            params = {
                "category_group_code": SUBWAY_CATEGORY,
                "rect": ",".join(f"{v:.6f}" for v in rect),
                "size": KEYWORD_PAGE_SIZE,
                "page": page,
            }
            body = await self._get_json(
                self._category_url, params, retries=KEYWORD_RETRIES, timeout=KEYWORD_TIMEOUT_SECONDS, strict=True
            )
            meta = body.get("meta") or {}
            if (
                int(meta.get("total_count") or 0) > int(meta.get("pageable_count") or 0)
                and depth < ALL_STATIONS_MAX_DEPTH
            ):
                # 다 받을 수 없는 범위라 4칸으로 나눈다(받은 것은 버리고 칸마다 새로 받는다)
                x0, y0, x1, y1 = rect
                xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
                for part in ((x0, y0, xm, ym), (xm, y0, x1, ym), (x0, ym, xm, y1), (xm, ym, x1, y1)):
                    await self._stations_in(part, found, depth + 1)
                return
            docs += body.get("documents", [])
            if meta.get("is_end", True):
                break
        for hit in map(_station, docs):
            if hit:
                found[hit.station_id] = hit

    async def find_places(self, query: str, limit: int) -> list[Place]:
        """부산 안 장소(학교·회사·역 등)를 이름으로 찾는다(AI 도우미의 기준 장소). 정확도 순, 부산 주소만."""
        params = {"query": query.strip(), "rect": BUSAN_RECT, "size": max(1, min(limit, KEYWORD_PAGE_SIZE))}
        body = await self._get_json(
            self._keyword_url, params, retries=KEYWORD_RETRIES, timeout=KEYWORD_TIMEOUT_SECONDS, strict=True
        )
        found = [p for p in map(_place, body.get("documents", [])) if p]
        return [p for p in found if p.address.startswith("부산")][:limit]

    async def count_places(self, query: str, category: str, lat: float, lng: float, radius_m: int) -> PlaceCount:
        """좌표 반경 안에서 키워드로 찾은 장소 중 분류(category_name)에 category가 든 곳의 수.

        키워드만으로 세면 다른 업종이 섞인다(예: "노래방"에 유흥주점·펜션). 그래서 분류로 한 번 더 거른다.
        """
        found = await self._places(query, category, {"x": f"{lng:.6f}", "y": f"{lat:.6f}", "radius": radius_m})
        return PlaceCount(len(found.places), capped=found.capped)

    async def places_in_rect(
        self, query: str, category: str, rect: tuple[float, float, float, float], center: tuple[float, float]
    ) -> PlaceList:
        """사각 범위(경도,위도,경도,위도) 안에서 키워드로 찾고 분류로 거른 장소. center(위도,경도)에서 가까운 순."""
        lat, lng = center
        params = {"rect": ",".join(f"{v:.6f}" for v in rect), "x": f"{lng:.6f}", "y": f"{lat:.6f}"}
        return await self._places(query, category, params)

    async def nearby_stations(self, lat: float, lng: float, radius_m: int) -> list[NearbyStation]:
        """좌표 반경 안 지하철역(카카오 카테고리 검색 SW8), 가까운 순. 노선마다 한 건이다(환승역은 서비스가 합친다).

        4xx·JSON이 아닌 응답은 빈 목록이 아니라 SourceUnavailable로 올린다(역이 없다고 캐시되지 않게).
        """
        params = {
            "category_group_code": SUBWAY_CATEGORY,
            "x": f"{lng:.6f}",
            "y": f"{lat:.6f}",
            "radius": radius_m,
            "sort": "distance",
            "size": NEARBY_STATIONS_SIZE,
        }
        body = await self._get_json(
            self._category_url, params, retries=KEYWORD_RETRIES, timeout=KEYWORD_TIMEOUT_SECONDS, strict=True
        )
        return [s for s in map(_nearby_station, body.get("documents") or []) if s]

    async def place_image(self, query: str) -> PlaceImage | None:
        """검색어(가게 이름 + 동네)로 카카오 이미지 검색 첫 사진. 없거나 카카오가 4xx면 None."""
        body = await self._get_json(
            self._image_url,
            {"query": query, "sort": "accuracy", "size": 1},
            retries=0,
            timeout=IMAGE_TIMEOUT_SECONDS,
            strict=True,
        )
        for doc in body.get("documents", []):
            thumb = doc.get("thumbnail_url") or ""
            if thumb.startswith("https://"):
                return PlaceImage(_THUMB_SIZE.sub(LARGE_SIZE, thumb, count=1), thumb, doc.get("doc_url") or None)
        return None

    async def _places(self, query: str, category: str, where: dict) -> PlaceList:
        found: dict[str, Place] = {}
        for page in range(1, KEYWORD_MAX_PAGES + 1):
            params = {**where, "query": query, "sort": "distance", "size": KEYWORD_PAGE_SIZE, "page": page}
            body = await self._get_json(
                self._keyword_url, params, retries=KEYWORD_RETRIES, timeout=KEYWORD_TIMEOUT_SECONDS, strict=True
            )
            for doc in body.get("documents", []):
                if _in_category(doc, category) and (p := _place(doc)) and p.id not in found:
                    found[p.id] = p
            meta = body.get("meta") or {}
            more = int(meta.get("total_count") or 0) > int(meta.get("pageable_count") or 0)
            if meta.get("is_end", True):
                return PlaceList(list(found.values()), capped=more)
        return PlaceList(list(found.values()), capped=True)

    async def _search(self, query: str) -> list[dict]:
        return await self._get(self._url, {"query": query})

    async def _get(
        self, url: str, params: dict, *, retries: int | None = None, timeout: float | None = None
    ) -> list[dict]:
        return (await self._get_json(url, params, retries=retries, timeout=timeout)).get("documents", [])

    async def _get_json(
        self, url: str, params: dict, *, retries: int | None = None, timeout: float | None = None, strict: bool = False
    ) -> dict:
        """strict: 4xx·JSON이 아닌 응답을 SourceUnavailable로 올린다(빈 결과로 캐시되지 않게).
        아니면 4xx는 빈 결과({})다(주소·역 검색의 예전 동작)."""
        last: Exception | None = None
        retries = self._retries if retries is None else retries
        extra = {} if timeout is None else {"timeout": timeout}
        for attempt in range(retries + 1):
            self.calls_made += 1
            try:
                response = await self._http.get(
                    url, params=params, headers={"Authorization": f"KakaoAK {self._key}"}, **extra
                )
            except httpx.TransportError as e:
                last = e
            else:
                code = response.status_code
                if code in (401, 403):
                    raise SourceAuthError(f"카카오 인증 거부(HTTP {code})")
                if code == 429:
                    raise QuotaExceeded("카카오 호출 한도 초과(HTTP 429)")
                if code >= 500:
                    last = SourceUnavailable(f"카카오 서버 오류(HTTP {code})")
                elif code >= 400:
                    if strict:
                        raise SourceUnavailable(f"카카오 요청 거부(HTTP {code})")
                    return {}
                else:
                    try:
                        return response.json()
                    except ValueError as e:
                        raise SourceUnavailable("카카오 응답이 JSON이 아님") from e
            if attempt < retries:
                await self._sleep(self._backoff * 2**attempt)
        raise SourceUnavailable(f"카카오 호출 실패: {last}") from last

    async def aclose(self) -> None:
        await self._http.aclose()


def _in_category(doc: dict, category: str) -> bool:
    """분류 예: "가정,생활 > 여가시설 > 게임방,PC방". 단계 중 하나에 category가 들어 있으면 맞다."""
    parts = [p.strip() for p in (doc.get("category_name") or "").split(">")]
    return any(category in p for p in parts[1:])


def _place(doc: dict) -> Place | None:
    try:
        lng, lat = float(doc["x"]), float(doc["y"])
    except (KeyError, ValueError):
        return None
    distance = str(doc.get("distance") or "")
    return Place(
        id=str(doc.get("id", "")),
        name=doc.get("place_name") or "",
        category_name=doc.get("category_name") or "",
        address=doc.get("road_address_name") or doc.get("address_name") or "",
        phone=doc.get("phone") or None,
        lat=lat,
        lng=lng,
        place_url=doc.get("place_url") or None,
        distance_m=int(distance) if distance.isdigit() else None,
    )


def _station(doc: dict) -> StationHit | None:
    """카카오 장소 한 건 → 역. 부산 밖(사각 범위에 걸친 김해·양산 등)이나 좌표가 없으면 버린다."""
    address = doc.get("road_address_name") or doc.get("address_name") or ""
    if doc.get("category_group_code") != SUBWAY_CATEGORY or not (doc.get("address_name") or "").startswith("부산"):
        return None
    try:
        lng, lat = float(doc["x"]), float(doc["y"])
    except (KeyError, ValueError):
        return None
    # 분류 예: "교통,수송 > 지하철,전철 > 부산도시철도 1호선". 노선 단계가 없으면 비운다
    parts = [p.strip() for p in (doc.get("category_name") or "").split(">")]
    line = parts[2] if len(parts) > 2 and parts[2] else None
    return StationHit(str(doc.get("id", "")), doc.get("place_name", ""), line, address, lat, lng)


def station_name(place_name: str) -> str:
    """카카오 역 이름에서 노선 꼬리를 뗀다. "서면역 2호선" → "서면역". "역"으로 끝나는 첫 단어가 없으면 그대로."""
    name = place_name.strip()
    found = _STATION_NAME.match(name)
    return found.group(1) if found else name


def _nearby_station(doc: dict) -> NearbyStation | None:
    """카테고리 검색 한 건 → 주변 역. 지하철역 분류가 아니거나 좌표가 없으면 버린다(부산 밖 역도 가까우면 준다)."""
    if doc.get("category_group_code", SUBWAY_CATEGORY) != SUBWAY_CATEGORY:
        return None
    try:
        lng, lat = float(doc["x"]), float(doc["y"])
    except (KeyError, TypeError, ValueError):
        return None
    name = station_name(doc.get("place_name") or "")
    if not name:
        return None
    # 분류 예: "교통,수송 > 지하철,전철 > 부산도시철도 2호선". 노선 단계가 없으면 None
    parts = [p.strip() for p in (doc.get("category_name") or "").split(">")]
    line = parts[-1] if len(parts) > 2 and parts[-1] else None
    distance = str(doc.get("distance") or "")
    return NearbyStation(
        id=str(doc.get("id", "")),
        name=name,
        line=line,
        lat=lat,
        lng=lng,
        distance_m=int(distance) if distance.isdigit() else None,
    )
