from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.core.errors import AppError, ErrorCode, validation_error
from app.core.geo import BBox
from app.core.rate_limit import MESSAGE as RATE_LIMITED_MESSAGE
from app.core.rate_limit import WINDOW_SECONDS
from app.routers.deps import ContainerDep, DeviceIdDep, require_market_data
from app.schemas.leisure import LeisurePlacesResponse, LeisureResponse
from app.services.leisure_service import LeisureKind

# 화면이 이보다 넓으면(동네 몇 개를 넘는 줌) 카카오가 45개씩만 줘서 목록이 의미가 없다
MAX_SPAN_DEG = 0.2

router = APIRouter(tags=["leisure"])


@router.get(
    "/complexes/{complex_id}/leisure",
    response_model=LeisureResponse,
    summary="단지 주변 놀거리 개수 (PC방·노래방·보드게임카페·방탈출카페·당구장·볼링장, 카카오)",
)
async def get_complex_leisure(complex_id: UUID, container: ContainerDep) -> LeisureResponse:
    """단지 반경 1km 안 업종별 개수. 카카오 장애·키 없음은 200에 `counts`의 null과 `unavailable_reason`으로 알린다."""
    await require_market_data(container)
    complex_ = await container.complex_service.get(complex_id)
    return LeisureResponse.from_result(await container.leisure_service.counts(complex_.lat, complex_.lng))


@router.get(
    "/leisure/places",
    response_model=LeisurePlacesResponse,
    summary="지도 화면 안 놀거리 목록(사진 포함, 카카오)",
)
async def list_leisure_places(
    container: ContainerDep,
    device_id: DeviceIdDep,
    bbox: Annotated[str, Query(description="min_lng,min_lat,max_lng,max_lat (가로·세로 0.2도 이하)")],
    kind: Annotated[
        str | None,
        Query(description="쉼표 구분: pc_room,karaoke,board_game,escape_room,billiards,bowling. 없으면 전부"),
    ] = None,
    offset: Annotated[int, Query(ge=0, le=500)] = 0,
    limit: Annotated[int, Query(ge=1, le=30)] = 20,
) -> LeisurePlacesResponse:
    """화면 가운데에서 가까운 순. 카카오 장애·키 없음은 200에 `unavailable_reason`·`unavailable_kinds`로 알린다.

    카카오 한도를 지키려고 기기당 분당 `rate_limit_leisure_places_per_minute`번까지만 받는다(넘으면 429).
    """
    area = _busan_area(BBox.parse(bbox), container.settings.busan_bbox)
    settings = container.settings
    if settings.rate_limit_enabled:
        decision = await container.leisure_limiter.hit(
            f"leisure:{device_id}", settings.rate_limit_leisure_places_per_minute, WINDOW_SECONDS
        )
        if not decision.allowed:
            raise AppError(ErrorCode.RATE_LIMITED, RATE_LIMITED_MESSAGE)
    kinds: list[LeisureKind] = []
    for raw in (kind or "").split(","):
        if not raw.strip():
            continue
        try:
            kinds.append(LeisureKind(raw.strip()))
        except ValueError:
            allowed = ",".join(k.value for k in LeisureKind)
            raise validation_error("kind", f"kind는 {allowed} 중에서 고르세요") from None
    result = await container.leisure_service.places(area, kinds, offset, limit)
    return LeisurePlacesResponse.from_result(result, offset)


def _busan_area(area: BBox, busan: tuple[float, float, float, float]) -> BBox:
    """요청 범위를 부산 범위로 자른다. 넓이가 0이거나, 부산과 겹치지 않거나, 0.2도를 넘으면 400."""
    if area.max_lng <= area.min_lng or area.max_lat <= area.min_lat:
        raise validation_error("bbox", "bbox 넓이가 0입니다")
    span = MAX_SPAN_DEG + 1e-9  # 129.4 - 129.2 같은 부동소수 오차는 0.2로 본다
    if area.max_lng - area.min_lng > span or area.max_lat - area.min_lat > span:
        raise validation_error("bbox", "지도를 더 확대해 주세요(가로·세로 0.2도 이하)")
    min_lng, min_lat, max_lng, max_lat = busan
    clipped = BBox(
        max(area.min_lng, min_lng), max(area.min_lat, min_lat), min(area.max_lng, max_lng), min(area.max_lat, max_lat)
    )
    if clipped.max_lng <= clipped.min_lng or clipped.max_lat <= clipped.min_lat:
        raise validation_error("bbox", "부산 지역만 볼 수 있어요")
    return clipped
