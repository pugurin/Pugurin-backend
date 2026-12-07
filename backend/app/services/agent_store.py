"""매물 추천 채팅의 대화 기록과 채팅 전용 한도. Redis가 있으면 Redis, 없으면(로컬·테스트) 메모리.

대화 기록은 마지막 메시지 기준 30분 뒤 지운다(개인정보: 사용자 메시지 원문을 오래 두지 않는다).
"""

import json
import math
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.dates import KST
from app.repositories.ports import SourceUnavailable

CONVERSATION_TTL_SECONDS = 30 * 60
MEMORY_MAX_CONVERSATIONS = 2_000
LOCK_SECONDS = 60  # 답하는 중인 대화의 잠금. 서버가 죽어도 이 시간 뒤 풀린다
_PREFIX = "agent:"


class ConversationBusy(Exception):
    """같은 대화에 앞 질문의 답이 아직 안 끝났다(동시에 저장하면 한쪽 기록이 사라진다)."""


@dataclass
class Conversation:
    id: str
    device_id: str
    messages: list[dict[str, str]] = field(default_factory=list)  # {"role": "user"|"model", "text": ...}
    areas: dict[str, dict[str, Any]] = field(default_factory=dict)  # 지역 코드 → 이름·범위(find_area 결과)
    found: dict[str, dict[str, Any]] = field(default_factory=dict)  # "complex:<id>"·"auction:<id>" → 카드(원본 데이터)
    # 지난 답에서 추천한 순서대로 found 키. 기록(messages)에는 번호·이름만 적고 ID는 여기 둔다
    picks: list[str] = field(default_factory=list)

    def dumps(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def loads(cls, raw: str | bytes) -> "Conversation":
        return cls(**json.loads(raw))


class ConversationStore(Protocol):
    async def load(self, conversation_id: str) -> Conversation | None: ...

    async def save(self, conversation: Conversation) -> None: ...

    def lock(self, conversation_id: str) -> Any:
        """`async with`로 대화 하나를 잡는다. 이미 잡혀 있으면 ConversationBusy."""
        ...


class MemoryConversationStore:
    """프로세스 하나에서만 맞다(로컬·테스트용). 오래된 대화부터 지운다."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic):
        self._monotonic = monotonic
        self._items: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._locked: set[str] = set()

    @asynccontextmanager
    async def lock(self, conversation_id: str) -> AsyncIterator[None]:
        if conversation_id in self._locked:
            raise ConversationBusy(conversation_id)
        self._locked.add(conversation_id)
        try:
            yield
        finally:
            self._locked.discard(conversation_id)

    async def load(self, conversation_id: str) -> Conversation | None:
        item = self._items.get(conversation_id)
        if item is None:
            return None
        if item[0] <= self._monotonic():
            del self._items[conversation_id]
            return None
        return Conversation.loads(item[1])

    async def save(self, conversation: Conversation) -> None:
        self._items[conversation.id] = (self._monotonic() + CONVERSATION_TTL_SECONDS, conversation.dumps())
        self._items.move_to_end(conversation.id)
        while len(self._items) > MEMORY_MAX_CONVERSATIONS:
            self._items.popitem(last=False)


class RedisConversationStore:
    def __init__(self, redis: Redis):
        self._redis = redis

    async def load(self, conversation_id: str) -> Conversation | None:
        try:
            raw = await self._redis.get(f"{_PREFIX}conv:{conversation_id}")
        except RedisError as e:
            raise SourceUnavailable(f"대화 기록을 읽지 못했습니다: {type(e).__name__}") from None
        return Conversation.loads(raw) if raw else None

    async def save(self, conversation: Conversation) -> None:
        try:
            await self._redis.set(f"{_PREFIX}conv:{conversation.id}", conversation.dumps(), ex=CONVERSATION_TTL_SECONDS)
        except RedisError as e:
            raise SourceUnavailable(f"대화 기록을 저장하지 못했습니다: {type(e).__name__}") from None

    @asynccontextmanager
    async def lock(self, conversation_id: str) -> AsyncIterator[None]:
        key, token = f"{_PREFIX}lock:{conversation_id}", uuid4().hex
        try:
            acquired = await self._redis.set(key, token, nx=True, ex=LOCK_SECONDS)
        except RedisError as e:
            raise SourceUnavailable(f"대화를 잠그지 못했습니다: {type(e).__name__}") from None
        if not acquired:
            raise ConversationBusy(conversation_id)
        try:
            yield
        finally:
            try:
                # 내가 잡은 잠금만 푼다(시간이 지나 다른 요청이 잡았으면 그대로 둔다)
                current = await self._redis.get(key)
                if current is not None and (current.decode() if isinstance(current, bytes) else current) == token:
                    await self._redis.delete(key)
            except RedisError:
                pass  # 풀지 못해도 LOCK_SECONDS 뒤 풀린다


@dataclass(frozen=True)
class QuotaLimits:
    """0이면 그 한도는 쓰지 않는다."""

    per_minute: int  # 기기당
    per_day: int  # 기기당, KST 자정 기준
    ip_per_minute: int = 0  # 기기 ID를 바꿔 가며 보내도 걸리게
    ip_per_day: int = 0
    global_per_day: int = 0  # 서비스 전체(무료 등급 하루 한도·비용 상한)


Scope = Literal["device", "ip", "global"]


@dataclass(frozen=True)
class QuotaTicket:
    """한도 확인 결과. 허용됐으면 실패했을 때 돌려줄 하루 카운터 키를 들고 있다."""

    allowed: bool
    retry_after: int = 0
    scope: Scope | None = None  # 막힌 한도
    day_keys: tuple[tuple[str, int], ...] = ()  # (키, TTL)


class ChatQuota:
    """기기·IP 분당, 기기·IP·서비스 전체 하루(KST 자정 기준) 채팅 횟수.

    분 한도에 걸리면 하루 횟수는 늘리지 않는다. 하루 한도에 걸리면 이번에 늘린 하루 횟수를 되돌린다.
    답이 실패하면 `refund`로 하루 횟수만 돌려준다(분 횟수는 그대로 둬 실패를 빠르게 반복하지 못하게 한다).
    """

    def __init__(self, limits: QuotaLimits, now: Callable[[], datetime]):
        self._limits = limits
        self._now = now

    async def hit(self, device_id: str, ip: str) -> QuotaTicket:
        lim = self._limits
        now = self._now().astimezone(KST)
        ts = now.timestamp()
        minute = int(ts // 60)
        until_next_minute = max(1, math.ceil((minute + 1) * 60 - ts))
        minute_checks: list[tuple[Scope, str, int]] = [
            ("device", f"{_PREFIX}rl:m:{device_id}:{minute}", lim.per_minute)
        ]
        if lim.ip_per_minute:
            minute_checks.append(("ip", f"{_PREFIX}rl:ip:m:{ip}:{minute}", lim.ip_per_minute))
        for scope, key, limit in minute_checks:
            if await self._add(key, 60, 1) > limit:
                return QuotaTicket(False, until_next_minute, scope)

        day = now.date().isoformat()
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), KST)
        until_midnight = max(1, math.ceil(midnight.timestamp() - ts))
        day_checks: list[tuple[Scope, str, int]] = [("device", f"{_PREFIX}rl:d:{device_id}:{day}", lim.per_day)]
        if lim.ip_per_day:
            day_checks.append(("ip", f"{_PREFIX}rl:ip:d:{ip}:{day}", lim.ip_per_day))
        if lim.global_per_day:
            day_checks.append(("global", f"{_PREFIX}rl:g:d:{day}", lim.global_per_day))
        added: list[tuple[str, int]] = []
        for scope, key, limit in day_checks:
            count = await self._add(key, until_midnight, 1)
            added.append((key, until_midnight))
            if count > limit:
                await self._undo(added)
                return QuotaTicket(False, until_midnight, scope)
        return QuotaTicket(True, day_keys=tuple(added))

    async def refund(self, ticket: QuotaTicket) -> None:
        if ticket.allowed:
            await self._undo(list(ticket.day_keys))

    async def _undo(self, keys: list[tuple[str, int]]) -> None:
        for key, ttl in keys:
            await self._add(key, ttl, -1)

    async def _add(self, key: str, ttl_seconds: int, delta: int) -> int:
        """key에 delta를 더한 값. 키가 없으면 TTL을 걸고 0에서 시작한다."""
        raise NotImplementedError


class MemoryChatQuota(ChatQuota):
    def __init__(self, limits: QuotaLimits, now: Callable[[], datetime]):
        super().__init__(limits, now)
        self._counts: dict[str, tuple[int, float]] = {}  # key → (횟수, 만료 시각)

    async def _add(self, key: str, ttl_seconds: int, delta: int) -> int:
        ts = self._now().timestamp()
        if len(self._counts) > 10_000:
            self._counts = {k: v for k, v in self._counts.items() if v[1] > ts}
        count, expires = self._counts.get(key, (0, ts + ttl_seconds))
        if expires <= ts:
            count, expires = 0, ts + ttl_seconds
        self._counts[key] = (count + delta, expires)
        return count + delta


class RedisChatQuota(ChatQuota):
    def __init__(self, redis: Redis, limits: QuotaLimits, now: Callable[[], datetime]):
        super().__init__(limits, now)
        self._redis = redis

    async def _add(self, key: str, ttl_seconds: int, delta: int) -> int:
        # MULTI 안에서 "없으면 TTL과 함께 0으로 만들기 → 더하기"를 한 번에 한다(중간에 실패해도 TTL 없는 키가 안 남는다)
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.set(key, 0, ex=ttl_seconds, nx=True)
                pipe.incrby(key, delta)
                _, count = await pipe.execute()
        except RedisError as e:
            raise SourceUnavailable(f"채팅 한도를 확인하지 못했습니다: {type(e).__name__}") from None
        return int(count)
