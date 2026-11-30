from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.core.errors import validation_error
from app.core.geo import BBox
from app.routers.deps import ContainerDep, require_market_data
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
    bbox: Annotated[str, Query(description="min_lng,min_lat,max_lng,max_lat (가로·세로 0.2도 이하)")],
    kind: Annotated[
        str | None,
        Query(description="쉼표 구분: pc_room,karaoke,board_game,escape_room,billiards,bowling. 없으면 전부"),
    ] = None,
    offset: Annotated[int, Query(ge=0, le=500)] = 0,
    limit: Annotated[int, Query(ge=1, le=30)] = 20,
) -> LeisurePlacesResponse:
    """화면 가운데에서 가까운 순. 카카오 장애·키 없음은 200에 `unavailable_reason`·`unavailable_kinds`로 알린다."""
    area = BBox.parse(bbox)
    if area.max_lng - area.min_lng > MAX_SPAN_DEG or area.max_lat - area.min_lat > MAX_SPAN_DEG:
        raise validation_error("bbox", "지도를 더 확대해 주세요(가로·세로 0.2도 이하)")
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
