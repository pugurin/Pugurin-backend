from datetime import datetime

from pydantic import BaseModel

from app.services.leisure_service import (
    KEYWORDS,
    PLACES_ATTRIBUTION,
    SOURCE_ATTRIBUTION,
    LeisureKind,
    LeisurePlace,
    LeisurePlaces,
    LeisureResult,
    UnavailableReason,
)


class LeisureOut(BaseModel):
    radius_m: int
    # 업종별 개수. 그 업종을 카카오에서 못 받았으면 null
    counts: dict[LeisureKind, int | None]
    # 거르기 전 카카오 검색 결과가 45개를 넘어 실제로는 더 있을 수 있는 업종.
    # 거른 뒤 개수는 45보다 작을 수 있으니 "그 개수 이상"(예: "30곳 이상")으로 보여 준다
    capped: list[LeisureKind]
    unavailable_reason: UnavailableReason | None  # 전부 못 받았을 때만 source_unavailable


class LeisureMeta(BaseModel):
    data_as_of: datetime  # 카카오에서 받은 시각(24시간 캐시)
    source_attribution: str = SOURCE_ATTRIBUTION


class LeisureResponse(BaseModel):
    data: LeisureOut
    meta: LeisureMeta

    @classmethod
    def from_result(cls, r: LeisureResult) -> "LeisureResponse":
        return cls(
            data=LeisureOut(
                radius_m=r.radius_m,
                counts=r.counts,
                capped=sorted(r.capped, key=list(LeisureKind).index),
                unavailable_reason=r.unavailable_reason,
            ),
            meta=LeisureMeta(data_as_of=r.data_as_of),
        )


class LeisureImageOut(BaseModel):
    url: str  # 큰 사진(가로 656, 카카오 CDN, https)
    thumbnail_url: str  # 130×130. url을 못 부르면 이걸 쓴다
    source_url: str | None  # 사진이 실린 문서. 앱은 사진 아래 출처로 연결한다


class LeisurePlaceOut(BaseModel):
    id: str  # 카카오 장소 ID
    kind: LeisureKind
    name: str
    category: str  # 카카오 분류 마지막 단계(예: "코인노래방")
    address: str
    phone: str | None
    lat: float
    lng: float
    place_url: str | None  # 카카오맵 장소 페이지
    image: LeisureImageOut | None  # 못 구하면 null(앱은 업종 그림으로 대신한다)

    @classmethod
    def from_domain(cls, item: LeisurePlace) -> "LeisurePlaceOut":
        p = item.place
        return cls(
            id=p.id,
            kind=item.kind,
            name=p.name,
            category=_category_label(p.category_name, p.name, KEYWORDS[item.kind][1]),
            address=p.address,
            phone=p.phone,
            lat=p.lat,
            lng=p.lng,
            place_url=_web_url(p.place_url),
            image=LeisureImageOut(
                url=item.image.url, thumbnail_url=item.image.thumbnail_url, source_url=_web_url(item.image.source_url)
            )
            if item.image
            else None,
        )


def _web_url(url: str | None) -> str | None:
    """앱이 그대로 여는 링크라 http(s)만 내려 준다(javascript: 같은 것은 null)."""
    return url if url and url.lower().startswith(("https://", "http://")) else None


def _category_label(category_name: str, name: str, keyword: str) -> str:
    """카카오 분류의 마지막 단계. 마지막이 가게 상호(체인 이름, 예: "보드카페 > 홈즈앤루팡")면 한 단계 위를 쓴다.

    업종 말(keyword, 예: "노래방")이 든 단계는 상호가 아니다. "77노래방"처럼 이름에 "노래방"이 들어 있어도 그대로 쓴다.
    """
    parts = [c.strip() for c in category_name.split(">") if c.strip()]
    last = parts[-1] if parts else ""
    if len(parts) > 2 and keyword not in last and last.replace(" ", "") in name.replace(" ", ""):
        return parts[-2]
    return parts[-1] if parts else ""


class LeisurePlacesOut(BaseModel):
    items: list[LeisurePlaceOut]  # 화면 가운데에서 가까운 순
    total: int  # 범위 안 전체 수. offset + items 수 < total이면 더 있다
    offset: int
    capped: list[LeisureKind]  # 카카오가 45개까지만 줘서 실제로는 더 있을 수 있는 업종
    unavailable_kinds: list[LeisureKind]  # 카카오에서 못 받은 업종
    unavailable_reason: UnavailableReason | None  # 고른 업종을 전부 못 받았을 때만 source_unavailable


class LeisurePlacesMeta(BaseModel):
    data_as_of: datetime
    source_attribution: str = PLACES_ATTRIBUTION


class LeisurePlacesResponse(BaseModel):
    data: LeisurePlacesOut
    meta: LeisurePlacesMeta

    @classmethod
    def from_result(cls, r: LeisurePlaces, offset: int) -> "LeisurePlacesResponse":
        order = list(LeisureKind).index
        return cls(
            data=LeisurePlacesOut(
                items=[LeisurePlaceOut.from_domain(i) for i in r.items],
                total=r.total,
                offset=offset,
                capped=sorted(r.capped, key=order),
                unavailable_kinds=sorted(r.unavailable_kinds, key=order),
                unavailable_reason=r.unavailable_reason,
            ),
            meta=LeisurePlacesMeta(data_as_of=r.data_as_of),
        )
