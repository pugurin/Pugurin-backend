from uuid import UUID

from fastapi import APIRouter

from app.core.errors import source_unavailable
from app.routers.deps import ContainerDep, require_market_data
from app.schemas.station import StationsResponse

router = APIRouter(tags=["stations"])


@router.get(
    "/complexes/{complex_id}/stations",
    response_model=StationsResponse,
    summary="단지에서 가까운 지하철역(카카오)·버스정류장(ODsay)",
)
async def get_complex_stations(complex_id: UUID, container: ContainerDep) -> StationsResponse:
    """지하철 반경 1,000m·버스 반경 500m 안에서 가까운 순 최대 3개씩(직선거리).

    한쪽 외부 API가 실패하거나 키가 없으면 그쪽만 null. 둘 다 못 받으면 503 SOURCE_UNAVAILABLE.
    """
    await require_market_data(container)
    complex_ = await container.complex_service.get(complex_id)
    result = await container.station_service.nearby(complex_.lat, complex_.lng)
    if result.subway is None and result.bus is None:
        raise source_unavailable("지하철역·버스정류장 정보를 불러오지 못했어요. 잠시 뒤 다시 시도해 주세요")
    return StationsResponse.from_result(result)
