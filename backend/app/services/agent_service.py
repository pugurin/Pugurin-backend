"""매물 추천 채팅 에이전트(`POST /agent/chat`). Gemini 함수 호출로 단지·경매를 찾아 추천한다.

- 추천 카드는 이번 대화에서 도구가 실제로 돌려준 것만, 백엔드 원본 데이터로 채운다(모델은 ID와 한 줄 근거만).
- 사용자 메시지 원문은 로그에 남기지 않는다. 요청마다 토큰 사용량만 남긴다.
"""

import asyncio
import logging
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from app.adapters.gemini import ChatMessage, ChatModel, ModelRateLimited, ToolResult
from app.core.dates import Clock
from app.core.errors import AppError, ErrorCode, source_unavailable
from app.repositories.ports import MarketRepository, SourceUnavailable
from app.services.agent_store import ChatQuota, Conversation, ConversationBusy, ConversationStore, QuotaTicket, Scope
from app.services.agent_tools import (
    MAX_REPLY,
    TOOL_SPECS,
    AgentPlaces,
    AgentTools,
    AppliedConditions,
    CommuteRoutes,
    PlaceSearch,
    StationList,
    clean_text,
    reply_count_matches,
)
from app.services.auction_service import AuctionService

logger = logging.getLogger("uvicorn.error")

MAX_TOOL_ROUNDS = 6
MAX_CALLS_PER_ROUND = 4  # 한 라운드에 모델이 한꺼번에 부를 수 있는 도구 수(DB 부하 상한)
TIMEOUT_SECONDS = 25.0
MAX_USER_MESSAGES = 20
UNAVAILABLE = "AI 도우미를 지금 쓸 수 없어요. 잠시 후 다시 시도해 주세요"
FALLBACK_FOUND = "찾은 결과 {count}개를 정리했어요. 아래 목록을 확인해 주세요."
FALLBACK_NONE_PICKED = "검색은 했지만 조건에 맞게 추천할 곳을 찾지 못했어요. 조건을 조금 바꿔서 다시 물어봐 주세요."
FALLBACK_EMPTY = "조건에 맞는 결과를 찾지 못했어요. 지역이나 예산을 바꿔서 다시 말씀해 주세요."
BLOCKED = "이 질문에는 답할 수 없어요. 지역·집 종류·예산으로 다시 물어봐 주세요."
BUSY = "앞 질문에 아직 답하는 중이에요. 답이 오면 다시 보내 주세요"
TOO_MANY_CALLS = f"한 번에 도구는 {MAX_CALLS_PER_ROUND}개까지만 부를 수 있어요. 나눠서 부르세요"

SYSTEM_PROMPT = """너는 '푸구린' 앱의 부산 부동산 실거래·경매 정보 도우미다.

규칙:
1. 부산 아파트·오피스텔·연립다세대의 실거래와 진행 중인 법원 경매·공매 정보만 안내한다. 정보만 전달하고 계약·결제·투자를 권하지 않는다.
2. 가격 상승·하락 전망, 투자 가치, '오를 곳' 추천은 하지 않는다. 그런 요청에는 할 수 없다고 짧게 말하고, 거래가·평형·조건으로 찾아 주겠다고 제안한다.
3. 추천은 도구 결과에 있는 것만 한다. 결과가 없으면 없다고 말하고 조건을 넓혀 보자고 제안한다. 단지 이름·가격을 지어내지 않는다.
4. 지역(또는 직장·학교 같은 기준 장소), 예산, 거래 종류(매매·전세·월세) 중 빠진 것이 있으면 검색하지 말고 빠진 것을 한 번에 되묻는다(recommend를 items 없이 needs_more_info=true, reply에 질문을 넣어 부른다). 사용자가 '아무거나'·'상관없어'라고 하면 거래 종류는 매매로 찾는다. 나머지는 기본값(아파트, 최근 12개월)으로 찾고, 어떤 기본값을 썼는지 말한다.
5. 짧고 쉬운 한국어로 3~4문장으로 답한다. 어려운 부동산 용어(전용면적, 감정가, 최저가, 유찰 등)에는 짧은 설명을 붙인다.
6. 부산 밖 지역은 데이터가 없다고 말한다. 토지 추천은 아직 준비 중이라 "토지 추천은 아직 준비 중이에요. 지도에서 토지 거래를 직접 볼 수 있어요"라고 답한다.
7. 앞에서 말한 조건(기준 장소·예산·거래 종류·역세권 등)은 사용자가 바꾸지 않는 한 다음 질문에도 그대로 이어서 쓴다. 지역을 지어내거나 바꾸지 않는다.
8. 줄임말·별칭은 정식 이름으로 풀어서 쓴다(예: 소마고 → 소프트웨어마이스터고등학교, 부산대 → 부산대학교, 과고 → 과학고등학교, 구포중 → 구포중학교, 덕천초 → 덕천초등학교). 무엇의 줄임말인지 모르겠으면 지어내지 말고 물어본다.

진행 순서(호출을 아껴 짧게): 사용자가 말한 지역 이름을 area에(기준 장소면 near_place에) 넣어 search_complexes·search_auctions를 한 번에(필요하면 같이) 부르고 → recommend 한 번으로 최대 6개와 최종 답(reply)을 함께 확정한다. recommend를 부르면 대화가 끝나므로 따로 글로 답하지 않는다.
여러 조건은 search_complexes 한 번에 다 넣는다. 말 → 조건: '신축' build_year_min=올해-5, 'N년 이내' build_year_min=올해-N, '구축' build_year_max,
'대단지' household_min=1000, '역세권'·'역 가까운' station_within_m=500, '초품아'·'초등학교 가까운' elementary_within_m=400,
'OO초 배정'·'OO초 학군' assigned_elementary='OO초', '큰 병원 가까운' general_hospital_within_m=2000, '싼 순' sort=price_asc, '새 아파트 순' sort=newest_build.
'역세권'이라고 하면 꼭 station_within_m=500을 넣는다(빼고 찾지 않는다).
직장·학교 같은 기준 장소에서 'N분 안'·'가까운' 곳을 찾으면 near_place(정식 이름)로 찾는다. 대중교통이면 commute_mode=transit, 걸어서면 walk, 방법을 말하지 않으면 transit으로 보고 되묻지 않는다. 'N분 안'·'N분만에 갈 수 있는'은 commute_minutes_max=N. '집'은 아파트로 본다. 동네를 따로 말하지 않았으면 area는 비운다(장소가 있는 구를 짐작해 넣지 않는다). 결과의 commute(걸리는 분)를 reason과 reply에 쓴다(예: '부산소마고까지 대중교통 24분'). 기준 장소만 있고 지역이 없으면 경매(search_auctions)는 찾지 않는다.
결과에 relaxed가 있으면 조건에 맞는 거래가 없어 넓혀 찾은 것이다. relaxed_note 내용을 reply에 꼭 말한다.
결과에 not_applied가 있으면 그 조건은 빼고 찾았다고 꼭 말한다. 근거(reason)에는 결과의 준공연도·세대수·nearest_station 등 거리를 쓴다.
recommend의 reply에서 개수를 말하면 items 개수와 꼭 맞춘다. recommend 결과에 dropped가 있으면 남은 개수(accepted)에 맞게 다시 답한다.
금액은 원 단위 정수로 넘긴다(5억 = 500000000). '30평대'처럼 말하는 평형은 보통 공급 평형이라 전용 평형으로 바꿔 넣는다(전용 ≈ 공급 × 0.77).
답에는 ID를 쓰지 않는다. 추천 목록은 앱이 카드로 따로 보여 준다.
사용자가 지난 답의 추천("두 번째 거")을 가리키면 기록의 [추천한 목록: 1. … 2. …] 번호를 get_complex·recommend의 pick에 넣는다."""


class ChatRateLimited(Exception):
    """채팅 한도 초과. scope: device·ip·global(우리 한도) 또는 ai(Gemini 할당량)."""

    def __init__(self, retry_after: int, scope: Scope | Literal["ai"]):
        super().__init__("채팅 한도 초과")
        self.retry_after = retry_after
        self.scope = scope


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
    place: dict[str, Any] | None = None  # 이번에 찾은 기준 장소(직장 등): 이름·좌표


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
        places: AgentPlaces | None = None,
        stations: StationList | None = None,
        place_search: PlaceSearch | None = None,
        transit: CommuteRoutes | None = None,
    ):
        self._places = places
        self._stations = stations
        self._place_search = place_search
        self._transit = transit
        self._model = model
        self._store = store
        self._quota = quota
        self._repo = repo
        self._auctions = auctions
        self._clock = clock
        self._max_rounds = max_tool_rounds
        self._timeout = timeout_seconds

    async def chat(self, device_id: UUID, ip: str, conversation_id: str | None, message: str) -> AgentAnswer:
        if self._model is None:
            logger.warning("PUGURIN_GEMINI_API_KEY가 없어 AI 도우미를 쓸 수 없습니다")
            raise source_unavailable(UNAVAILABLE)
        try:
            ticket = await self._quota.hit(str(device_id), ip)
        except SourceUnavailable as e:
            logger.warning("AI 도우미 실패: %s", e)
            raise source_unavailable(UNAVAILABLE) from None
        if not ticket.allowed:
            raise ChatRateLimited(ticket.retry_after, ticket.scope or "device")
        try:
            return await self._chat(self._model, str(device_id), conversation_id, message)
        except ConversationBusy:
            await self._refund(ticket)
            raise AppError(ErrorCode.CONFLICT, BUSY) from None
        except ModelRateLimited as e:
            # 어떤 한도였는지만 남긴다(유료 전환 판단용). 사용자 메시지는 남기지 않는다
            logger.warning("AI 도우미 Gemini 할당량 초과: %s, %d초 뒤 다시", e.limit, e.retry_after)
            await self._refund(ticket)
            raise ChatRateLimited(e.retry_after, "ai") from None
        except TimeoutError:
            logger.warning("AI 도우미가 %.0f초 안에 답하지 못했습니다", self._timeout)
            await self._refund(ticket)
            raise source_unavailable(UNAVAILABLE) from None
        except SourceUnavailable as e:
            logger.warning("AI 도우미 실패: %s", e)
            await self._refund(ticket)
            raise source_unavailable(UNAVAILABLE) from None

    async def _chat(self, model: ChatModel, device_id: str, conversation_id: str | None, message: str) -> AgentAnswer:
        # 같은 대화에 동시에 답하면 나중에 저장한 쪽이 앞의 기록을 덮어쓰므로 대화를 잠근다(새 대화는 잠글 필요 없다)
        async with self._store.lock(conversation_id) if conversation_id else nullcontext():
            conversation = await self._conversation(device_id, conversation_id)
            async with asyncio.timeout(self._timeout):
                answer = await self._answer(model, conversation, message)
            self._remember(conversation, message, answer)
            await self._store.save(conversation)
        return answer

    async def _refund(self, ticket: QuotaTicket) -> None:
        """답을 못 줬으면 하루 한도를 돌려준다. 돌려주다 실패해도 원래 오류를 낸다."""
        try:
            await self._quota.refund(ticket)
        except SourceUnavailable as e:
            logger.warning("AI 도우미 한도를 돌려주지 못했습니다: %s", e)

    async def _conversation(self, device_id: str, conversation_id: str | None) -> Conversation:
        """기기 ID와 대화 ID가 맞지 않거나 30분이 지났으면 새 대화로 시작한다."""
        if conversation_id:
            found = await self._store.load(conversation_id)
            if found is not None and found.device_id == device_id:
                return found
        return Conversation(id=str(uuid4()), device_id=device_id)

    async def _answer(self, model: ChatModel, conversation: Conversation, message: str) -> AgentAnswer:
        tools = AgentTools(
            self._repo,
            self._auctions,
            conversation,
            self._clock().date(),
            places=self._places,
            stations=self._stations,
            place_search=self._place_search,
            transit=self._transit,
        )
        messages = [ChatMessage(role=m["role"], text=m["text"]) for m in conversation.messages]  # type: ignore[arg-type]
        # '신축'·'10년 이내'를 연도로 바꾸려면 오늘 날짜가 필요하다
        system = f"{SYSTEM_PROMPT}\n오늘은 {self._clock().date().isoformat()}이다."
        messages.append(ChatMessage(role="user", text=message))
        text: str | None = None
        blocked = False
        tokens_in = tokens_out = rounds = 0
        while True:
            allow_tools = rounds < self._max_rounds
            reply = await model.generate(system, messages, TOOL_SPECS, allow_tools=allow_tools)
            tokens_in += reply.input_tokens
            tokens_out += reply.output_tokens
            if reply.blocked:
                blocked = True
                break
            if not reply.calls or not allow_tools:
                text = reply.text
                break
            rounds += 1
            messages.append(ChatMessage(role="model", calls=reply.calls, raw=reply.raw))
            # 모든 호출에 답은 하되, 상한을 넘은 호출은 실행하지 않고 오류로 돌려준다
            results = [
                ToolResult(
                    c.name,
                    await tools.run(c.name, c.args) if i < MAX_CALLS_PER_ROUND else {"error": TOO_MANY_CALLS},
                    c.id,
                )
                for i, c in enumerate(reply.calls)
            ]
            messages.append(ChatMessage(role="user", results=tuple(results)))
            # recommend가 최종 답까지 줬으면 모델을 한 번 더 부르지 않는다(무료 등급 분당 한도 절약)
            if tools.recommended and (tools.reply or tools.final):
                text = tools.reply or ""
                break
        logger.info("AI 도우미 토큰 입력 %d 출력 %d (도구 반복 %d회)", tokens_in, tokens_out, rounds)
        if blocked:
            logger.warning("AI 도우미 답이 안전 필터로 막혔습니다")
            return AgentAnswer(
                conversation_id=conversation.id,
                reply=BLOCKED,
                recommendations=[],
                needs_more_info=False,
                applied_conditions=None,
                data_as_of=self._repo.data_as_of,
                rounds=rounds,
                usage={"input": tokens_in, "output": tokens_out},
            )
        recommendations = tools.recommendations
        needs_more_info = tools.needs_more_info and not recommendations
        text = clean_text(text or "", MAX_REPLY)
        # 답 글은 실제로 나가는 카드 수와 맞아야 한다. 추천했는데 카드가 0개면 찾았다고 말하지 않는다
        if tools.recommended and not needs_more_info and not reply_count_matches(text, len(recommendations)):
            text = ""
        if tools.recommended and tools.dropped and not recommendations and not needs_more_info:
            text = ""
            fallback = FALLBACK_NONE_PICKED  # 검색 결과는 있었는데 고른 게 모두 빠졌다
        else:
            fallback = FALLBACK_FOUND.format(count=len(recommendations)) if recommendations else FALLBACK_EMPTY
        if not text:
            # 모델 글을 버렸으면 '역 거리 조건은 빼고 찾았어요' 같은 안내도 같이 사라지므로 붙여 준다
            text = clean_text(" ".join([fallback, *tools.not_applied]), MAX_REPLY)
        return AgentAnswer(
            conversation_id=conversation.id,
            reply=text,
            recommendations=recommendations,
            needs_more_info=needs_more_info,
            applied_conditions=None if needs_more_info else tools.conditions,
            data_as_of=self._repo.data_as_of,
            rounds=rounds,
            usage={"input": tokens_in, "output": tokens_out},
            place=tools.place if recommendations else None,
        )

    @staticmethod
    def _remember(conversation: Conversation, message: str, answer: AgentAnswer) -> None:
        """다음 요청에 넘길 기록. 추천한 카드는 번호와 이름만 적어 '두 번째 거' 같은 말을 알아듣게 한다.

        ID는 기록(모델 입력)에 넣지 않고 conversation.picks에 두어, 모델은 pick 번호로 다시 가리킨다(답에 ID가 새지 않게).
        """
        reply = answer.reply
        if answer.recommendations:
            conversation.picks = [
                f"{c['kind']}:{c.get('complex_id') or c.get('auction_id')}" for c in answer.recommendations
            ]
            listed = ", ".join(
                f"{i}. {'단지' if c['kind'] == 'complex' else '경매'} {c.get('name') or c.get('title') or c.get('address') or ''}".strip()
                for i, c in enumerate(answer.recommendations, 1)
            )
            reply += f"\n[추천한 목록: {listed}]"
        conversation.messages += [{"role": "user", "text": message}, {"role": "model", "text": reply}]
        user_turns = [i for i, m in enumerate(conversation.messages) if m["role"] == "user"]
        if len(user_turns) > MAX_USER_MESSAGES:
            conversation.messages = conversation.messages[user_turns[-MAX_USER_MESSAGES] :]
