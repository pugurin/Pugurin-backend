"""리포트 받을 이메일 주소의 인증 대기, 하루 발송 기록. 사용자 id나 주소는 발송 기록(email_sends)에 남기지 않는다."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

CODE_VALID = timedelta(minutes=10)
RESEND_WAIT = timedelta(seconds=60)
SEND_WINDOW = timedelta(hours=24)
MAX_CODES_PER_DAY = 5  # 회원당
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class Pending:
    email: str
    expires_at: datetime
    attempts: int


@dataclass(frozen=True)
class EmailStatus:
    address: str | None
    verified: bool
    pending_email: str | None


class StartResult(StrEnum):
    STARTED = "started"
    TOO_SOON = "too_soon"  # 지난 코드를 보낸 지 60초가 안 됐다
    DAILY_LIMIT = "daily_limit"  # 이 회원이 24시간 안에 5번 받았다


class AttemptOutcome(StrEnum):
    VERIFIED = "verified"
    WRONG = "wrong"
    EXPIRED = "expired"  # 대기 행이 없거나 10분이 지났거나 5번 틀려서 지워졌다


@dataclass(frozen=True)
class AttemptResult:
    outcome: AttemptOutcome
    remaining: int = 0  # WRONG일 때 더 틀려도 되는 횟수


# 같은 회원의 요청이 겹치면 행 잠금이 직렬로 세워서, 뒤 요청은 앞 요청이 찍은 sent_at을 보고 막힌다.
# 24시간 창이 지났으면 횟수를 1로 되돌린다
_START = text(
    """
    INSERT INTO email_verifications AS ev
        (user_id, email, code_hash, expires_at, attempts, sent_at, sends_today, sends_window_start)
    VALUES (:user, :email, :hash, :expires, 0, :now, 1, :now)
    ON CONFLICT (user_id) DO UPDATE SET
        email = EXCLUDED.email, code_hash = EXCLUDED.code_hash, expires_at = EXCLUDED.expires_at,
        attempts = 0, sent_at = EXCLUDED.sent_at,
        sends_today = CASE WHEN ev.sends_window_start > :window_before THEN ev.sends_today + 1 ELSE 1 END,
        sends_window_start = CASE WHEN ev.sends_window_start > :window_before
                                  THEN ev.sends_window_start ELSE EXCLUDED.sent_at END
    WHERE ev.sent_at <= :cool_before AND (ev.sends_window_start <= :window_before OR ev.sends_today < :max_codes)
    RETURNING 1
    """
)
_LAST_SENT = text("SELECT sent_at FROM email_verifications WHERE user_id = :user")
_PENDING = text("SELECT email, expires_at, attempts FROM email_verifications WHERE user_id = :user")
_LOCK_PENDING = text(
    "SELECT email, code_hash, expires_at, attempts FROM email_verifications WHERE user_id = :user FOR UPDATE"
)
_BUMP = text("UPDATE email_verifications SET attempts = attempts + 1 WHERE user_id = :user")
_DELETE_PENDING = text("DELETE FROM email_verifications WHERE user_id = :user")
_SAVE_ADDRESS = text(
    "UPDATE users SET report_email = :email, report_email_verified_at = :now WHERE id = :user AND deleted_at IS NULL"
)
_CLEAR_ADDRESS = text("UPDATE users SET report_email = NULL, report_email_verified_at = NULL WHERE id = :user")
_CLEAR_ADDRESS_IF = text(
    """
    UPDATE users SET report_email = NULL, report_email_verified_at = NULL
    WHERE id = :user AND report_email = :email RETURNING 1
    """
)
_ADDRESS = text("SELECT report_email, report_email_verified_at FROM users WHERE id = :user AND deleted_at IS NULL")
_SENDS_SINCE = text("SELECT count(*) FROM email_sends WHERE sent_at > :since")
_RECORD = text("INSERT INTO email_sends (kind, sent_at) VALUES (:kind, :now)")
_PRUNE = text("DELETE FROM email_sends WHERE sent_at < :before")


class PostgresEmailRepository:
    def __init__(self, engine: AsyncEngine):
        self._engine = engine

    async def sends_last_24h(self, now: datetime) -> int:
        async with self._engine.connect() as conn:
            return (await conn.execute(_SENDS_SINCE, {"since": now - SEND_WINDOW})).scalar_one()

    async def record_send(self, kind: str, now: datetime) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(_RECORD, {"kind": kind, "now": now})

    async def prune_sends(self, before: datetime) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(_PRUNE, {"before": before})

    async def pending(self, user_id: UUID) -> Pending | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(_PENDING, {"user": user_id})).first()
        return Pending(row.email, row.expires_at, row.attempts) if row else None

    async def start_verification(
        self,
        user_id: UUID,
        email: str,
        code_hash: str,
        now: datetime,
        deliver: Callable[[], Awaitable[None]] | None = None,
    ) -> StartResult:
        """대기 행을 새 코드로 바꾼다. 60초·하루 5번을 넘으면 아무것도 바꾸지 않는다.

        `deliver`는 행을 바꾼 같은 트랜잭션 안에서 부른다. 메일을 못 보내 예외가 나면 행도 되돌아가서
        받지도 못한 코드가 남지 않고, 횟수도 쓰이지 않는다.
        """
        async with self._engine.begin() as conn:
            params = {
                "user": user_id,
                "email": email,
                "hash": code_hash,
                "now": now,
                "expires": now + CODE_VALID,
                "cool_before": now - RESEND_WAIT,
                "window_before": now - SEND_WINDOW,
                "max_codes": MAX_CODES_PER_DAY,
            }
            if (await conn.execute(_START, params)).first() is None:
                last = (await conn.execute(_LAST_SENT, {"user": user_id})).scalar_one()
                return StartResult.TOO_SOON if last > now - RESEND_WAIT else StartResult.DAILY_LIMIT
            if deliver is not None:
                await deliver()
        return StartResult.STARTED

    async def attempt(self, user_id: UUID, code_hash: str, now: datetime) -> AttemptResult:
        async with self._engine.begin() as conn:
            row = (await conn.execute(_LOCK_PENDING, {"user": user_id})).first()
            # 만료된 행은 남긴다. 지우면 하루 5번 횟수가 되돌아가기 때문이다
            if row is None or row.expires_at <= now:
                return AttemptResult(AttemptOutcome.EXPIRED)
            if hmac.compare_digest(row.code_hash, code_hash):
                await conn.execute(_SAVE_ADDRESS, {"user": user_id, "email": row.email, "now": now})
                await conn.execute(_DELETE_PENDING, {"user": user_id})
                return AttemptResult(AttemptOutcome.VERIFIED)
            if row.attempts + 1 >= MAX_ATTEMPTS:
                await conn.execute(_DELETE_PENDING, {"user": user_id})
                return AttemptResult(AttemptOutcome.EXPIRED)
            await conn.execute(_BUMP, {"user": user_id})
            return AttemptResult(AttemptOutcome.WRONG, MAX_ATTEMPTS - row.attempts - 1)

    async def forget(self, user_id: UUID) -> None:
        """저장된 주소와 대기 행을 함께 지운다."""
        async with self._engine.begin() as conn:
            await conn.execute(_CLEAR_ADDRESS, {"user": user_id})
            await conn.execute(_DELETE_PENDING, {"user": user_id})

    async def remove_if_matches(self, user_id: UUID, email: str) -> bool:
        """저장된 주소가 `email`일 때만 지운다(수신 거부 링크용). 지웠으면 True."""
        async with self._engine.begin() as conn:
            removed = (await conn.execute(_CLEAR_ADDRESS_IF, {"user": user_id, "email": email})).first() is not None
            if removed:
                await conn.execute(_DELETE_PENDING, {"user": user_id})
        return removed

    async def status(self, user_id: UUID, now: datetime) -> EmailStatus:
        async with self._engine.connect() as conn:
            user = (await conn.execute(_ADDRESS, {"user": user_id})).first()
            pending = (await conn.execute(_PENDING, {"user": user_id})).first()
        address = user.report_email if user else None
        live = pending is not None and pending.expires_at > now
        return EmailStatus(
            address=address,
            verified=bool(address and user.report_email_verified_at),
            pending_email=pending.email if live else None,
        )
