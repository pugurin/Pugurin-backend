"""매물 추천 채팅 에이전트(`POST /agent/chat`). Gemini 함수 호출로 단지·경매를 찾아 추천한다.

- 추천 카드는 이번 대화에서 도구가 실제로 돌려준 것만, 백엔드 원본 데이터로 채운다(모델은 ID와 한 줄 근거만).
- 사용자 메시지 원문은 로그에 남기지 않는다. 요청마다 토큰 사용량만 남긴다.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from app.adapters.gemini import ChatMessage, ChatModel, ToolResult
from app.core.dates import Clock
from app.core.errors import source_unavailable
from app.core.rate_limit import RateDecision
from app.repositories.ports import MarketRepository, SourceUnavailable
from app.services.agent_store import ChatQuota, Conversation, ConversationStore
from app.services.agent_tools import TOOL_SPECS, AgentTools, AppliedConditions
from app.services.auction_service import AuctionService

logger = logging.getLogger("uvicorn.error")

MAX_TOOL_ROUNDS = 6
TIMEOUT_SECONDS = 25.0
MAX_USER_MESSAGES = 20
UNAVAILABLE = "AI 도우미를 지금 쓸 수 없어요. 잠시 후 다시 시도해 주세요"
FALLBACK_FOUND = "찾은 결과를 정리했어요. 아래 목록을 확인해 주세요."
FALLBACK_EMPTY = "조건에 맞는 결과를 찾지 못했어요. 지역이나 예산을 바꿔서 다시 말씀해 주세요."

SYSTEM_PROMPT = """너는 '푸구린' 앱의 부산 부동산 실거래·경매 정보 도우미다.

규칙:
1. 부산 아파트·오피스텔·연립다세대의 실거래와 진행 중인 법원 경매·공매 정보만 안내한다. 정보만 전달하고 계약·결제·투자를 권하지 않는다.
2. 가격 상승·하락 전망, 투자 가치, '오를 곳' 추천은 하지 않는다. 그런 요청에는 할 수 없다고 짧게 말하고, 거래가·평형·조건으로 찾아 주겠다고 제안한다.
3. 추천은 도구 결과에 있는 것만 한다. 결과가 없으면 없다고 말하고 조건을 넓혀 보자고 제안한다. 단지 이름·가격을 지어내지 않는다.
4. 지역이나 예산이 없으면 검색하지 말고 한 번 되묻는다(recommend를 items 없이 needs_more_info=true로 부른다). 나머지는 기본값(매매, 아파트, 최근 12개월)으로 찾고, 어떤 기본값을 썼는지 말한다.
5. 짧고 쉬운 한국어로 3~4문장으로 답한다. 어려운 부동산 용어(전용면적, 감정가, 최저가, 유찰 등)에는 짧은 설명을 붙인다.
6. 부산 밖 지역은 데이터가 없다고 말한다. 토지 추천은 아직 준비 중이라 "토지 추천은 아직 준비 중이에요. 지도에서 토지 거래를 직접 볼 수 있어요"라고 답한다.

진행 순서: find_area로 지역을 찾고 → search_complexes·search_auctions로 찾고 → recommend로 최대 6개를 확정한 뒤 → 글로 답한다.
금액은 원 단위 정수로 넘긴다(5억 = 500000000). '30평대'처럼 말하는 평형은 보통 공급 평형이라 전용 평형으로 바꿔 넣는다(전용 ≈ 공급 × 0.77).
답에는 ID를 쓰지 않는다. 추천 목록은 앱이 카드로 따로 보여 준다."""


class ChatRateLimited(Exception):
    def __init__(self, decision: RateDecision):
        super().__init__("채팅 한도 초과")
        self.retry_after = decision.retry_after


@dataclass
class AgentAnswer:
    conversation_id: str
    reply: str
    recommendations: list[dict[str, Any]]
    needs_more_info: bool
    applied_conditions: AppliedConditions | None
    data_as_of: datetime
    rounds: int = 0
    usage: dict[str, int] = field(default_factory=dict)


class AgentService:
    def __init__(
        self,
        model: ChatModel | None,
        store: ConversationStore,
        quota: ChatQuota,
        repo: MarketRepository,
        auctions: AuctionService,
        clock: Clock,
        *,
        max_tool_rounds: int = MAX_TOOL_ROUNDS,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ):
        self._model = model
        self._store = store
        self._quota = quota
        self._repo = repo
        self._auctions = auctions
        self._clock = clock
        self._max_rounds = max_tool_rounds
        self._timeout = timeout_seconds

    async def chat(self, device_id: UUID, conversation_id: str | None, message: str) -> AgentAnswer:
        if self._model is None:
            logger.warning("PUGURIN_GEMINI_API_KEY가 없어 AI 도우미를 쓸 수 없습니다")
            raise source_unavailable(UNAVAILABLE)
        try:
            decision = await self._quota.hit(str(device_id))
            if not decision.allowed:
                raise ChatRateLimited(decision)
            conversation = await self._conversation(str(device_id), conversation_id)
            async with asyncio.timeout(self._timeout):
                answer = await self._answer(self._model, conversation, message)
            self._remember(conversation, message, answer)
            await self._store.save(conversation)
        except TimeoutError:
            logger.warning("AI 도우미가 %.0f초 안에 답하지 못했습니다", self._timeout)
            raise source_unavailable(UNAVAILABLE) from None
        except SourceUnavailable as e:
            logger.warning("AI 도우미 실패: %s", e)
            raise source_unavailable(UNAVAILABLE) from None
        return answer

    async def _conversation(self, device_id: str, conversation_id: str | None) -> Conversation:
        """기기 ID와 대화 ID가 맞지 않거나 30분이 지났으면 새 대화로 시작한다."""
        if conversation_id:
            found = await self._store.load(conversation_id)
            if found is not None and found.device_id == device_id:
                return found
        return Conversation(id=str(uuid4()), device_id=device_id)

    async def _answer(self, model: ChatModel, conversation: Conversation, message: str) -> AgentAnswer:
        tools = AgentTools(self._repo, self._auctions, conversation, self._clock().date())
        messages = [ChatMessage(role=m["role"], text=m["text"]) for m in conversation.messages]  # type: ignore[arg-type]
        messages.append(ChatMessage(role="user", text=message))
        text: str | None = None
        tokens_in = tokens_out = rounds = 0
        while True:
            allow_tools = rounds < self._max_rounds
            reply = await model.generate(SYSTEM_PROMPT, messages, TOOL_SPECS, allow_tools=allow_tools)
            tokens_in += reply.input_tokens
            tokens_out += reply.output_tokens
            if not reply.calls or not allow_tools:
                text = reply.text
                break
            rounds += 1
            messages.append(ChatMessage(role="model", calls=reply.calls, raw=reply.raw))
            results = [ToolResult(c.name, await tools.run(c.name, c.args), c.id) for c in reply.calls]
            messages.append(ChatMessage(role="user", results=tuple(results)))
        logger.info("AI 도우미 토큰 입력 %d 출력 %d (도구 반복 %d회)", tokens_in, tokens_out, rounds)
        recommendations = tools.recommendations
        needs_more_info = tools.needs_more_info and not recommendations
        if not text:
            text = FALLBACK_FOUND if recommendations else FALLBACK_EMPTY
        return AgentAnswer(
            conversation_id=conversation.id,
            reply=text,
            recommendations=recommendations,
            needs_more_info=needs_more_info,
            applied_conditions=None if needs_more_info else tools.conditions,
            data_as_of=self._repo.data_as_of,
            rounds=rounds,
            usage={"input": tokens_in, "output": tokens_out},
        )

    @staticmethod
    def _remember(conversation: Conversation, message: str, answer: AgentAnswer) -> None:
        """다음 요청에 넘길 기록. 추천한 카드는 이름과 ID를 같이 적어 '두 번째 거' 같은 말을 알아듣게 한다."""
        reply = answer.reply
        if answer.recommendations:
            listed = ", ".join(
                f"{c['kind']} {c.get('complex_id') or c.get('auction_id')} {c.get('name') or c.get('title') or ''}".strip()
                for c in answer.recommendations
            )
            reply += f"\n[추천한 목록: {listed}]"
        conversation.messages += [{"role": "user", "text": message}, {"role": "model", "text": reply}]
        user_turns = [i for i, m in enumerate(conversation.messages) if m["role"] == "user"]
        if len(user_turns) > MAX_USER_MESSAGES:
            conversation.messages = conversation.messages[user_turns[-MAX_USER_MESSAGES] :]
