import math
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.core.errors import ErrorCode, error_body
from app.routers.deps import ContainerDep, DeviceIdDep, require_market_data
from app.schemas.agent import (
    AgentChatData,
    AgentChatRequest,
    AgentChatResponse,
    AgentPlaceOut,
    AppliedConditionsOut,
)
from app.schemas.common import DataMeta
from app.services.agent_service import ChatRateLimited

router = APIRouter(tags=["agent"], dependencies=[Depends(require_market_data)])

SERVICE_LIMITED = "오늘 AI 도우미 질문이 많아 더 받을 수 없어요. 내일 다시 시도해 주세요"


def ai_limited_message(retry_after: int) -> str:
    """Gemini 할당량 초과(우리 기기 한도와 다른 문구)."""
    return f"AI 사용량이 많아 잠시 쉬고 있어요. {max(1, math.ceil(retry_after / 60))}분 뒤 다시 시도해 주세요"


def _limited_message(e: ChatRateLimited) -> str:
    """앱은 이 문구를 그대로 보여 준다. 기기·IP 한도는 언제 다시 되는지 함께 말한다."""
    if e.scope == "ai":
        return ai_limited_message(e.retry_after)
    if e.scope == "global":
        return SERVICE_LIMITED
    if e.retry_after > 12 * 3600:
        return "AI 도우미 질문 한도를 다 썼어요. 내일 다시 시도해 주세요"
    wait = (
        f"{math.ceil(e.retry_after / 3600)}시간"
        if e.retry_after >= 3600
        else f"{max(1, math.ceil(e.retry_after / 60))}분"
    )
    return f"AI 도우미 질문 한도를 다 썼어요. {wait} 뒤 다시 시도해 주세요"


@router.post(
    "/agent/chat",
    response_model=AgentChatResponse,
    summary="매물 추천 채팅 (Gemini)",
    responses={
        409: {"description": "같은 대화의 앞 질문에 아직 답하는 중"},
        429: {"description": "채팅 한도 초과(기기·IP·서비스 전체) 또는 Gemini 할당량 초과"},
        503: {"description": "AI·데이터 준비 안 됨"},
    },
)
async def chat(body: AgentChatRequest, request: Request, container: ContainerDep, device_id: DeviceIdDep):
    ip = request.client.host if request.client else "unknown"
    try:
        answer = await container.agent_service.chat(device_id, ip, body.conversation_id, body.message)
    except ChatRateLimited as e:
        return JSONResponse(
            error_body(ErrorCode.RATE_LIMITED, _limited_message(e)),
            status_code=429,
            headers={"Retry-After": str(e.retry_after), "Cache-Control": "no-store"},
        )
    conditions = answer.applied_conditions
    return AgentChatResponse(
        data=AgentChatData(
            conversation_id=answer.conversation_id,
            reply=answer.reply,
            recommendations=answer.recommendations,
            needs_more_info=answer.needs_more_info,
            applied_conditions=AppliedConditionsOut(**asdict(conditions)) if conditions else None,
            place=AgentPlaceOut(**answer.place) if answer.place else None,
        ),
        meta=DataMeta(data_as_of=answer.data_as_of),
    )
