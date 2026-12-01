"""매물 추천 채팅의 대화 기록과 채팅 전용 한도. Redis가 있으면 Redis, 없으면(로컬·테스트) 메모리.

대화 기록은 마지막 메시지 기준 30분 뒤 지운다(개인정보: 사용자 메시지 원문을 오래 두지 않는다).
"""

import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.dates import KST
from app.core.rate_limit import RateDecision
from app.repositories.ports import SourceUnavailable

CONVERSATION_TTL_SECONDS = 30 * 60
MEMORY_MAX_CONVERSATIONS = 2_000
_PREFIX = "agent:"


@dataclass
class Conversation:
    id: str
    device_id: str
    messages: list[dict[str, str]] = field(default_factory=list)  # {"role": "user"|"model", "text": ...}
    areas: dict[str, dict[str, Any]] = field(default_factory=dict)  # 지역 코드 → 이름·범위(find_area 결과)
    found: dict[str, dict[str, Any]] = field(default_factory=dict)  # "complex:<id>"·"auction:<id>" → 카드(원본 데이터)

    def dumps(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def loads(cls, raw: str | bytes) -> "Conversation":
        return cls(**json.loads(raw))


class ConversationStore(Protocol):
    async def load(self, conversation_id: str) -> Conversation | None: ...

    async def save(self, conversation: Conversation) -> None: ...


class MemoryConversationStore:
    """프로세스 하나에서만 맞다(로컬·테스트용). 오래된 대화부터 지운다."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic):
        self._monotonic = monotonic
        self._items: OrderedDict[str, tuple[float, str]] = OrderedDict()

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


class ChatQuota:
    """기기당 분당·하루(KST 자정 기준) 채팅 횟수. 분 한도에 걸리면 하루 횟수는 늘리지 않는다."""

    def __init__(self, per_minute: int, per_day: int, now: Callable[[], datetime]):
        self._per_minute = per_minute
        self._per_day = per_day
        self._now = now

    async def hit(self, device_id: str) -> RateDecision:
        now = self._now().astimezone(KST)
        ts = now.timestamp()
        minute = int(ts // 60)
        if await self._incr(f"{_PREFIX}rl:m:{device_id}:{minute}", 60) > self._per_minute:
            return RateDecision(False, max(1, math.ceil((minute + 1) * 60 - ts)))
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), KST)
        until_midnight = max(1, math.ceil(midnight.timestamp() - ts))
        if await self._incr(f"{_PREFIX}rl:d:{device_id}:{now.date().isoformat()}", until_midnight) > self._per_day:
            return RateDecision(False, until_midnight)
        return RateDecision(True)

    async def _incr(self, key: str, ttl_seconds: int) -> int:
        raise NotImplementedError


class MemoryChatQuota(ChatQuota):
    def __init__(self, per_minute: int, per_day: int, now: Callable[[], datetime]):
        super().__init__(per_minute, per_day, now)
        self._counts: dict[str, tuple[int, float]] = {}  # key → (횟수, 만료 시각)

    async def _incr(self, key: str, ttl_seconds: int) -> int:
        ts = self._now().timestamp()
        if len(self._counts) > 10_000:
            self._counts = {k: v for k, v in self._counts.items() if v[1] > ts}
        count, expires = self._counts.get(key, (0, ts + ttl_seconds))
        if expires <= ts:
            count, expires = 0, ts + ttl_seconds
        self._counts[key] = (count + 1, expires)
        return count + 1


class RedisChatQuota(ChatQuota):
    def __init__(self, redis: Redis, per_minute: int, per_day: int, now: Callable[[], datetime]):
        super().__init__(per_minute, per_day, now)
        self._redis = redis

    async def _incr(self, key: str, ttl_seconds: int) -> int:
        try:
            count = await self._redis.incr(key)
            if count == 1:
                await self._redis.expire(key, ttl_seconds)
        except RedisError as e:
            raise SourceUnavailable(f"채팅 한도를 확인하지 못했습니다: {type(e).__name__}") from None
        return int(count)
