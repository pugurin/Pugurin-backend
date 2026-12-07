from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.repositories.types import AuctionGroup
from app.schemas.common import DataMeta
from app.schemas.map import ComplexLatest


class AgentChatRequest(BaseModel):
    conversation_id: Annotated[str | None, Field(max_length=64, description="이어지는 대화면 앞 응답의 값")] = None
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class CommuteOut(BaseModel):
    """기준 장소(직장 등)까지 걸리는 시간. 걷기는 직선거리로 어림한 값이다."""

    place_name: str
    place_lat: float
    place_lng: float
    mode: Literal["transit", "walk"]
    minutes: int
    transfer_count: int | None = Field(None, description="대중교통 환승 횟수. 걷기는 null")


class ComplexRecommendation(BaseModel):
    kind: Literal["complex"] = "complex"
    complex_id: UUID
    name: str
    lat: float
    lng: float
    reason: str
    latest: ComplexLatest  # /map/markers의 단지 latest와 같다
    commute: CommuteOut | None = Field(None, description="기준 장소를 말했을 때만")
    note: str | None = Field(None, description="조건에 맞는 거래가 없어 넓혀 찾았으면 '이 조건 거래 없음 · …'")


class AuctionRecommendation(BaseModel):
    kind: Literal["auction"] = "auction"
    auction_id: str  # AuctionOut.id와 같다
    title: str | None
    address: str
    lat: float | None
    lng: float | None
    reason: str
    property_group: AuctionGroup
    min_price: int | None
    appraisal_price: int | None
    min_price_ratio: int | None
    sale_date: date | None


Recommendation = Annotated[ComplexRecommendation | AuctionRecommendation, Field(discriminator="kind")]


class AppliedConditionsOut(BaseModel):
    """실제로 검색에 쓴 조건. 금액은 원, 면적은 전용 평. 경매만 찾았으면 deal_type은 null."""

    region: str
    property_type: str | None
    deal_type: str | None
    price_min: int | None
    price_max: int | None
    deposit_min: int | None
    deposit_max: int | None
    monthly_rent_min: int | None
    monthly_rent_max: int | None
    exclusive_area_pyeong_min: float | None
    exclusive_area_pyeong_max: float | None
    build_year_min: int | None = None
    build_year_max: int | None = None
    household_min: int | None = None
    station_within_m: int | None = Field(None, description="지하철역까지 직선거리 최대(m)")
    elementary_within_m: int | None = Field(None, description="가장 가까운 초등학교까지 직선거리 최대(m)")
    assigned_elementary: str | None = Field(None, description="통학구역(학구도) 안 단지만 찾은 초등학교 이름")
    general_hospital_within_m: int | None = Field(None, description="종합병원까지 직선거리 최대(m)")
    sort: str | None = Field(None, description="최근 거래순이 아니면 정렬 방식")
    near_place: str | None = Field(None, description="기준 장소(직장 등)의 찾은 이름")
    commute_mode: Literal["transit", "walk"] | None = None
    commute_minutes_max: int | None = Field(None, description="기준 장소까지 걸리는 시간 최대(분)")


class AgentPlaceOut(BaseModel):
    name: str
    lat: float
    lng: float


class AgentChatData(BaseModel):
    conversation_id: str
    reply: str
    recommendations: list[Recommendation]
    needs_more_info: bool
    applied_conditions: AppliedConditionsOut | None
    place: AgentPlaceOut | None = Field(None, description="이번 답이 기준으로 삼은 장소(직장 등). 없으면 null")


class AgentChatResponse(BaseModel):
    data: AgentChatData
    meta: DataMeta
