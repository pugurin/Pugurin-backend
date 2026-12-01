from dataclasses import asdict

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core.errors import ErrorCode, error_body
from app.routers.deps import ContainerDep, DeviceIdDep, require_market_data
from app.schemas.agent import AgentChatData, AgentChatRequest, AgentChatResponse, AppliedConditionsOut
from app.schemas.common import DataMeta
from app.services.agent_service import ChatRateLimited

router = APIRouter(tags=["agent"], dependencies=[Depends(require_market_data)])

RATE_LIMITED = "AI 도우미 질문 한도를 넘었어요. 잠시 후 다시 시도해 주세요"


@router.post(
    "/agent/chat",
    response_model=AgentChatResponse,
    summary="매물 추천 채팅 (Gemini)",
    responses={429: {"description": "채팅 한도 초과(기기당 분당·하루)"}, 503: {"description": "AI·데이터 준비 안 됨"}},
)
async def chat(body: AgentChatRequest, container: ContainerDep, device_id: DeviceIdDep):
    try:
        answer = await container.agent_service.chat(device_id, body.conversation_id, body.message)
    except ChatRateLimited as e:
        return JSONResponse(
            error_body(ErrorCode.RATE_LIMITED, RATE_LIMITED),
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
        ),
        meta=DataMeta(data_as_of=answer.data_as_of),
    )
