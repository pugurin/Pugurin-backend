"""Gemini(generateContent) 함수 호출 대화. 매물 추천 채팅 에이전트(`/agent/chat`)가 쓴다.

- 키(`PUGURIN_GEMINI_API_KEY`)는 요청에만 쓰고 예외 메시지·로그에 넣지 않는다.
- 자동 함수 호출은 끄고, 도구 실행 반복은 서비스(`agent_service`)가 직접 돌린다.
- 모델이 준 내용(`raw`)은 같은 요청 안에서 그대로 돌려준다(Gemini 3의 thought signature를 잃지 않게).
"""

from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx
from google import genai
from google.genai import errors, types

from app.repositories.ports import SourceUnavailable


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


class ChatModel(Protocol):
    async def generate(
        self, system: str, messages: list[ChatMessage], tools: list[ToolSpec], *, allow_tools: bool
    ) -> ModelReply:
        """다음 답 하나. `allow_tools=False`면 도구를 부르지 않고 글로만 답하게 한다. 장애·한도면 SourceUnavailable."""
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


def _reply(response: types.GenerateContentResponse) -> ModelReply:
    content = response.candidates[0].content if response.candidates else None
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
    )


class GeminiChatModel:
    def __init__(self, api_key: str, model: str, *, client: genai.Client | None = None):
        self._client = client or genai.Client(api_key=api_key)
        self._model = model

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
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model, contents=[_content(m) for m in messages], config=config
            )
        except errors.APIError as e:
            # 메시지 본문은 남기지 않는다(요청 내용이 섞일 수 있다)
            raise SourceUnavailable(f"Gemini 호출 실패: {e.code} {e.status}") from None
        except (httpx.HTTPError, OSError) as e:
            raise SourceUnavailable(f"Gemini 연결 실패: {type(e).__name__}") from None
        return _reply(response)

    async def aclose(self) -> None:
        await self._client.aio.aclose()
