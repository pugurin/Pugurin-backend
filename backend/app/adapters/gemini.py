"""Gemini(generateContent) 함수 호출 대화. 매물 추천 채팅 에이전트(`/agent/chat`)가 쓴다.

- 키(`PUGURIN_GEMINI_API_KEY`)는 요청에만 쓰고 예외 메시지·로그에 넣지 않는다.
- 자동 함수 호출은 끄고, 도구 실행 반복은 서비스(`agent_service`)가 직접 돌린다.
- 모델이 준 내용(`raw`)은 같은 요청 안에서 그대로 돌려준다(Gemini 3의 thought signature를 잃지 않게).
"""

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx
from google import genai
from google.genai import errors, types

from app.repositories.ports import SourceUnavailable

DEFAULT_RETRY_SECONDS = 60
# 잠깐 막혔다 풀리는 서버 쪽 오류(과부하 503 등)는 사용자가 다시 묻지 않게 서버가 한두 번 더 시도한다
TRANSIENT_CODES = {500, 502, 503, 504}
RETRIES = 2
RETRY_BACKOFF_SECONDS = 1.0
# 안전 필터 등으로 답이 막힌 종료 이유. 이때는 "결과 없음"이 아니라 따로 안내한다
_BLOCKED = {
    types.FinishReason.SAFETY,
    types.FinishReason.RECITATION,
    types.FinishReason.BLOCKLIST,
    types.FinishReason.PROHIBITED_CONTENT,
    types.FinishReason.SPII,
}


class ModelRateLimited(SourceUnavailable):
    """Gemini 할당량 초과(429 RESOURCE_EXHAUSTED). limit은 RPM·TPM·RPD 중 무엇이었는지(모르면 unknown)."""

    def __init__(self, retry_after: int, limit: str):
        super().__init__(f"Gemini 할당량 초과({limit})")
        self.retry_after = retry_after
        self.limit = limit


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any]
    id: str | None = None


@dataclass(frozen=True)
class ToolResult:
    name: str
    response: dict[str, Any]
    id: str | None = None


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["user", "model"]
    text: str | None = None
    calls: tuple[ToolCall, ...] = ()
    results: tuple[ToolResult, ...] = ()
    raw: Any = None  # 모델이 준 원래 내용. 있으면 그대로 다시 보낸다


@dataclass(frozen=True)
class ModelReply:
    text: str | None
    calls: tuple[ToolCall, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Any = None
    blocked: bool = False  # 안전 필터 등으로 답이 막혔다


class ChatModel(Protocol):
    async def generate(
        self, system: str, messages: list[ChatMessage], tools: list[ToolSpec], *, allow_tools: bool
    ) -> ModelReply:
        """다음 답 하나. `allow_tools=False`면 도구를 부르지 않고 글로만 답하게 한다.

        Gemini 할당량 초과면 ModelRateLimited, 그 밖의 장애면 SourceUnavailable.
        """
        ...


def _content(message: ChatMessage) -> types.Content:
    if message.raw is not None:
        return message.raw
    if message.results:
        parts = [
            types.Part(function_response=types.FunctionResponse(name=r.name, response=r.response, id=r.id))
            for r in message.results
        ]
        return types.Content(role="user", parts=parts)
    return types.Content(role=message.role, parts=[types.Part(text=message.text or "")])


def _rate_limit(details: Any) -> tuple[int, str]:
    """429 응답 본문에서 (다시 시도할 초, 한도 종류). RetryInfo·QuotaFailure가 없으면 (60, unknown)."""
    error = details.get("error", details) if isinstance(details, dict) else {}
    retry, kind = DEFAULT_RETRY_SECONDS, "unknown"
    for d in (error.get("details") if isinstance(error, dict) else None) or []:
        if not isinstance(d, dict):
            continue
        t = str(d.get("@type", ""))
        if t.endswith("RetryInfo") and (m := re.fullmatch(r"(\d+(?:\.\d+)?)s", str(d.get("retryDelay", "")))):
            retry = max(1, math.ceil(float(m.group(1))))
        elif t.endswith("QuotaFailure"):
            for v in d.get("violations") or []:
                quota = f"{v.get('quotaId', '')} {v.get('quotaMetric', '')}" if isinstance(v, dict) else ""
                if "PerDay" in quota:
                    kind = "RPD"
                elif "PerMinute" in quota:
                    kind = "TPM" if "token" in quota.lower() else "RPM"
                if kind != "unknown":
                    break
    return retry, kind


def _reply(response: types.GenerateContentResponse) -> ModelReply:
    candidate = response.candidates[0] if response.candidates else None
    feedback = response.prompt_feedback
    blocked = bool(feedback and feedback.block_reason) or (
        candidate is not None and candidate.finish_reason in _BLOCKED
    )
    content = candidate.content if candidate else None
    parts = (content.parts if content else None) or []
    calls = tuple(
        ToolCall(p.function_call.name or "", dict(p.function_call.args or {}), p.function_call.id)
        for p in parts
        if p.function_call is not None
    )
    text = "".join(p.text for p in parts if p.text and not p.thought).strip() or None
    usage = response.usage_metadata
    return ModelReply(
        text=text,
        calls=calls,
        input_tokens=(usage.prompt_token_count or 0) if usage else 0,
        output_tokens=((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)) if usage else 0,
        raw=content,
        blocked=blocked,
    )


class GeminiChatModel:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        max_output_tokens: int = 1024,
        thinking_level: str = "",
        client: genai.Client | None = None,
        retries: int = RETRIES,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._retries = retries
        self._sleep = sleep
        self._client = client or genai.Client(api_key=api_key)
        self._model = model
        self._max_output_tokens = max_output_tokens  # 답 길이 상한(긴 답이 기록에 쌓여 다음 입력을 키우지 않게)
        self._thinking_level = thinking_level  # 비우면 모델 기본값

    async def generate(
        self, system: str, messages: list[ChatMessage], tools: list[ToolSpec], *, allow_tools: bool
    ) -> ModelReply:
        mode = types.FunctionCallingConfigMode.AUTO if allow_tools else types.FunctionCallingConfigMode.NONE
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name, description=t.description, parameters_json_schema=t.parameters
                        )
                        for t in tools
                    ]
                )
            ],
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=mode)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            max_output_tokens=self._max_output_tokens,
            thinking_config=(
                types.ThinkingConfig(thinking_level=types.ThinkingLevel(self._thinking_level.upper()))
                if self._thinking_level
                else None
            ),
        )
        contents = [_content(m) for m in messages]
        for attempt in range(self._retries + 1):
            try:
                response = await self._client.aio.models.generate_content(
                    model=self._model, contents=contents, config=config
                )
            except errors.APIError as e:
                if e.code == 429:
                    raise ModelRateLimited(*_rate_limit(e.details)) from None  # 할당량은 다시 시도해도 같다
                # 메시지 본문은 남기지 않는다(요청 내용이 섞일 수 있다)
                failure = SourceUnavailable(f"Gemini 호출 실패: {e.code} {e.status}")
                retry = e.code in TRANSIENT_CODES
            except (httpx.HTTPError, OSError) as e:
                failure = SourceUnavailable(f"Gemini 연결 실패: {type(e).__name__}")
                retry = True
            else:
                return _reply(response)
            if not retry or attempt >= self._retries:
                raise failure from None
            await self._sleep(RETRY_BACKOFF_SECONDS * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def aclose(self) -> None:
        await self._client.aio.aclose()
