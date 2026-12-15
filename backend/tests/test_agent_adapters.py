"""운영 경로 테스트: GeminiChatModel(응답 해석·오류 변환), RedisConversationStore, RedisChatQuota.

Gemini는 가짜 클라이언트, Redis는 쓰는 명령만 흉내 낸 가짜로 돌린다(Docker 없이도 돈다).
"""

import asyncio
import time
from datetime import datetime

import httpx
import pytest
from google.genai import errors, types
from redis.exceptions import ConnectionError as RedisConnectionError

from app.adapters.gemini import ChatMessage, GeminiChatModel, ModelRateLimited, ToolResult, _content
from app.core.dates import KST
from app.repositories.ports import SourceUnavailable
from app.services.agent_store import (
    Conversation,
    ConversationBusy,
    QuotaLimits,
    RedisChatQuota,
    RedisConversationStore,
)

# ── Gemini ──


class FakeModels:
    def __init__(self, result):
        self.result = result
        self.config = None

    async def generate_content(self, *, model, contents, config):
        self.config = config
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeClient:
    def __init__(self, result):
        self.models = FakeModels(result)
        self.aio = self


async def _no_sleep(_seconds: float) -> None:
    return None


def gemini(result, **kw) -> tuple[GeminiChatModel, FakeModels]:
    kw.setdefault("sleep", _no_sleep)
    client = FakeClient(result)
    return GeminiChatModel("key", "m", client=client, **kw), client.models  # type: ignore[arg-type]


def generate(model: GeminiChatModel):
    return asyncio.run(model.generate("sys", [ChatMessage(role="user", text="해운대")], [], allow_tools=True))


def response(*parts: types.Part, finish=types.FinishReason.STOP, block=None) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)), finish_reason=finish)],
        prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason=block) if block else None,
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100, candidates_token_count=20, thoughts_token_count=5
        ),
    )


def test_reply_skips_thoughts_and_reads_calls_and_tokens():
    model, fake = gemini(
        response(
            types.Part(text="속으로 생각", thought=True),
            types.Part(text="해운대구에서 찾았어요."),
            types.Part(function_call=types.FunctionCall(name="search_complexes", args={"area": "해운대"}, id="c1")),
        ),
        max_output_tokens=512,
        thinking_level="low",
    )
    reply = generate(model)
    assert reply.text == "해운대구에서 찾았어요."
    assert reply.calls[0].name == "search_complexes" and reply.calls[0].args == {"area": "해운대"}
    assert (reply.input_tokens, reply.output_tokens) == (100, 25)
    assert not reply.blocked
    assert fake.config.max_output_tokens == 512
    assert fake.config.thinking_config.thinking_level == types.ThinkingLevel.LOW


def test_thinking_level_empty_uses_model_default():
    model, fake = gemini(response(types.Part(text="답")), thinking_level="")
    generate(model)
    assert fake.config.thinking_config is None


@pytest.mark.parametrize(
    "resp",
    [
        response(finish=types.FinishReason.SAFETY),
        response(finish=types.FinishReason.PROHIBITED_CONTENT),
        types.GenerateContentResponse(
            prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason=types.BlockedReason.SAFETY)
        ),
    ],
)
def test_safety_block_is_marked(resp):
    model, _ = gemini(resp)
    reply = generate(model)
    assert reply.blocked and reply.text is None


def quota_error(*details) -> errors.APIError:
    return errors.ClientError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "사용자 질문 원문",
                "details": list(details),
            }
        },
    )


@pytest.mark.parametrize(
    ("violation", "kind"),
    [
        ({"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}, "RPM"),
        ({"quotaId": "GenerateContentInputTokensPerModelPerMinute-FreeTier"}, "TPM"),
        ({"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}, "RPD"),
    ],
)
def test_gemini_429_is_rate_limited_with_retry_and_kind(violation, kind):
    model, _ = gemini(
        quota_error(
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [violation]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "36.4s"},
        )
    )
    with pytest.raises(ModelRateLimited) as e:
        generate(model)
    assert e.value.retry_after == 37 and e.value.limit == kind
    assert "원문" not in str(e.value)


def test_gemini_429_without_details_waits_60_seconds():
    model, _ = gemini(quota_error())
    with pytest.raises(ModelRateLimited) as e:
        generate(model)
    assert (e.value.retry_after, e.value.limit) == (60, "unknown")


@pytest.mark.parametrize(
    "error",
    [
        errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "질문 원문"}}),
        httpx.ConnectError("x"),
    ],
)
def test_other_failures_are_source_unavailable_without_body(error):
    model, _ = gemini(error)
    with pytest.raises(SourceUnavailable) as e:
        generate(model)
    assert not isinstance(e.value, ModelRateLimited)
    assert "원문" not in str(e.value)


def test_content_sends_tool_results_as_function_responses():
    msg = ChatMessage(role="user", results=(ToolResult("recommend", {"accepted": 1}, "c1"),))
    content = _content(msg)
    assert content.role == "user"
    assert content.parts[0].function_response.name == "recommend"
    assert content.parts[0].function_response.id == "c1"
    raw = types.Content(role="model", parts=[types.Part(text="그대로")])
    assert _content(ChatMessage(role="model", raw=raw)) is raw


# ── Redis ──


class FakeRedis:
    """쓰는 명령만: get·set(nx, ex)·delete·incrby, MULTI 파이프라인."""

    def __init__(self):
        self.data: dict[str, tuple[object, float | None]] = {}
        self.fail = False

    def _alive(self, key):
        item = self.data.get(key)
        if item and item[1] is not None and item[1] <= time.monotonic():
            del self.data[key]
            return None
        return item

    def _check(self):
        if self.fail:
            raise RedisConnectionError("down")

    async def get(self, key):
        self._check()
        item = self._alive(key)
        return None if item is None else str(item[0]).encode()

    async def set(self, key, value, ex=None, nx=False):
        self._check()
        if nx and self._alive(key) is not None:
            return None
        self.data[key] = (value, time.monotonic() + ex if ex else None)
        return True

    async def delete(self, key):
        self._check()
        return 1 if self.data.pop(key, None) else 0

    def ttl(self, key):
        item = self._alive(key)
        return -2 if item is None else (-1 if item[1] is None else item[1] - time.monotonic())

    def pipeline(self, transaction=True):
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis):
        self.redis = redis
        self.ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def set(self, key, value, ex=None, nx=False):
        self.ops.append(("set", key, value, ex, nx))

    def incrby(self, key, delta):
        self.ops.append(("incrby", key, delta))

    async def execute(self):
        self.redis._check()
        out = []
        for op in self.ops:
            if op[0] == "set":
                out.append(await self.redis.set(op[1], op[2], ex=op[3], nx=op[4]))
            else:
                _, key, delta = op
                value, expires = self.redis._alive(key) or (0, None)
                self.redis.data[key] = (int(value) + delta, expires)
                out.append(int(value) + delta)
        return out


def test_redis_conversation_roundtrip_ttl_and_lock():
    redis = FakeRedis()
    store = RedisConversationStore(redis)  # type: ignore[arg-type]

    async def go():
        conv = Conversation(id="c1", device_id="d", picks=["complex:x"])
        await store.save(conv)
        loaded = await store.load("c1")
        assert loaded == conv
        assert 0 < redis.ttl("agent:conv:c1") <= 30 * 60
        async with store.lock("c1"):
            with pytest.raises(ConversationBusy):
                async with store.lock("c1"):
                    pass
        assert redis.ttl("agent:lock:c1") == -2  # 끝나면 잠금을 푼다
        async with store.lock("c1"):
            pass

    asyncio.run(go())


def test_old_conversation_without_picks_still_loads():
    raw = '{"id": "c", "device_id": "d", "messages": [], "areas": {}, "found": {}}'
    assert Conversation.loads(raw).picks == []


def test_redis_store_failure_is_source_unavailable():
    redis = FakeRedis()
    redis.fail = True
    store = RedisConversationStore(redis)  # type: ignore[arg-type]
    with pytest.raises(SourceUnavailable):
        asyncio.run(store.load("c"))


def test_redis_quota_sets_ttl_with_the_count_and_refunds_day_only():
    redis = FakeRedis()
    now = datetime(2026, 12, 7, 10, 0, 30, tzinfo=KST)
    limits = QuotaLimits(per_minute=5, per_day=1, ip_per_minute=5, ip_per_day=5, global_per_day=5)
    quota = RedisChatQuota(redis, limits, lambda: now)  # type: ignore[arg-type]

    async def go():
        ticket = await quota.hit("d", "1.2.3.4")
        assert ticket.allowed
        assert all(redis.ttl(k) > 0 for k in redis.data)  # TTL 없는 키가 남지 않는다
        blocked = await quota.hit("d", "1.2.3.4")
        assert not blocked.allowed and blocked.scope == "device"
        await quota.refund(ticket)
        again = await quota.hit("d", "1.2.3.4")
        assert again.allowed
        day = now.date().isoformat()
        assert redis.data[f"agent:rl:g:d:{day}"][0] == 1  # 막힌 요청과 환불은 전체 횟수에 남지 않는다
        assert redis.data[f"agent:rl:m:d:{int(now.timestamp() // 60)}"][0] == 3  # 분 횟수는 그대로

    asyncio.run(go())


def test_redis_quota_failure_is_source_unavailable():
    redis = FakeRedis()
    redis.fail = True
    quota = RedisChatQuota(redis, QuotaLimits(per_minute=5, per_day=5), lambda: datetime.now(KST))  # type: ignore[arg-type]
    with pytest.raises(SourceUnavailable):
        asyncio.run(quota.hit("d", "ip"))


class FlakyModels(FakeModels):
    """앞의 몇 번은 오류, 그다음은 성공."""

    def __init__(self, errors_first: list[Exception], ok):
        super().__init__(ok)
        self.errors_first = errors_first
        self.calls = 0

    async def generate_content(self, *, model, contents, config):
        self.calls += 1
        if self.errors_first:
            raise self.errors_first.pop(0)
        return self.result


def flaky(errors_first, ok, **kw) -> tuple[GeminiChatModel, FlakyModels]:
    client = FakeClient(ok)
    client.models = FlakyModels(errors_first, ok)
    kw.setdefault("sleep", _no_sleep)
    return GeminiChatModel("key", "m", client=client, **kw), client.models  # type: ignore[arg-type]


def overloaded():
    return errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "x"}})


def test_gemini_retries_a_transient_503_so_the_user_need_not_ask_again():
    model, fake = flaky([overloaded()], response(types.Part(text="찾았어요.")))
    assert generate(model).text == "찾았어요." and fake.calls == 2


def test_gemini_gives_up_after_the_retries():
    model, fake = flaky([overloaded(), overloaded(), overloaded()], response(types.Part(text="x")))
    with pytest.raises(SourceUnavailable):
        generate(model)
    assert fake.calls == 3  # 처음 + 재시도 2번


def test_gemini_retries_connection_errors():
    model, fake = flaky([httpx.ConnectError("x")], response(types.Part(text="ok")))
    assert generate(model).text == "ok" and fake.calls == 2


def test_gemini_quota_and_client_errors_are_not_retried():
    bad = errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "x"}})
    model, fake = flaky([bad], response(types.Part(text="x")))
    with pytest.raises(SourceUnavailable):
        generate(model)
    assert fake.calls == 1
