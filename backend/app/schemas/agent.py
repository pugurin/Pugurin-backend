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


class ComplexRecommendation(BaseModel):
    kind: Literal["complex"] = "complex"
    complex_id: UUID
    name: str
    lat: float
    lng: float
    reason: str
    latest: ComplexLatest  # /map/markers의 단지 latest와 같다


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


class AgentChatData(BaseModel):
    conversation_id: str
    reply: str
    recommendations: list[Recommendation]
    needs_more_info: bool
    applied_conditions: AppliedConditionsOut | None


class AgentChatResponse(BaseModel):
    data: AgentChatData
    meta: DataMeta
