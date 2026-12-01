"""리포트 받을 이메일 주소의 인증 대기, 하루 발송 기록. 사용자 id나 주소는 발송 기록(email_sends)에 남기지 않는다."""

from __future__ import annotations

import hmac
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
    WEEKLY_OFF = "weekly_off"  # 확인하는 사이 리포트 받기가 꺼졌다(주소를 저장하지 않는다)
    EXPIRED = "expired"  # 대기 행이 없거나 10분이 지났거나 5번 틀려서 지워졌다


@dataclass(frozen=True)
class AttemptResult:
    outcome: AttemptOutcome
    remaining: int = 0  # WRONG일 때 더 틀려도 되는 횟수


# 횟수와 마지막 발송 시각은 users에 둔다. 대기 행을 지워도(삭제·리포트 끄기·오답 소진·인증 성공) 제한이 풀리지 않게.
# users 행 하나가 같은 회원의 동시 요청을 직렬로 세운다(뒤 요청은 앞 요청이 찍은 시각을 보고 막힌다).
# 24시간 창이 지났으면 횟수를 1로 되돌린다
_COUNT = text(
    """
    UPDATE users SET
        email_code_sends = CASE WHEN email_code_window_start > :window_before THEN email_code_sends + 1 ELSE 1 END,
        email_code_window_start = CASE WHEN email_code_window_start > :window_before
                                       THEN email_code_window_start ELSE :now END,
        email_code_sent_at = :now
    WHERE id = :user AND deleted_at IS NULL
      AND (email_code_sent_at IS NULL OR email_code_sent_at <= :cool_before)
      AND (email_code_window_start IS NULL OR email_code_window_start <= :window_before
           OR email_code_sends < :max_codes)
    RETURNING 1
    """
)
_UPSERT = text(
    """
    INSERT INTO email_verifications (user_id, email, code_hash, expires_at, attempts, sent_at)
    VALUES (:user, :email, :hash, :expires, 0, :now)
    ON CONFLICT (user_id) DO UPDATE SET
        email = EXCLUDED.email, code_hash = EXCLUDED.code_hash, expires_at = EXCLUDED.expires_at,
        attempts = 0, sent_at = EXCLUDED.sent_at
    """
)
_LAST_SENT = text("SELECT email_code_sent_at FROM users WHERE id = :user")
_PENDING = text("SELECT email, expires_at, attempts FROM email_verifications WHERE user_id = :user")
_LOCK_PENDING = text(
    "SELECT email, code_hash, expires_at, attempts FROM email_verifications WHERE user_id = :user FOR UPDATE"
)
_BUMP = text("UPDATE email_verifications SET attempts = attempts + 1 WHERE user_id = :user")
_DELETE_PENDING = text("DELETE FROM email_verifications WHERE user_id = :user")
_DROP_PENDING_CODE = text("DELETE FROM email_verifications WHERE user_id = :user AND code_hash = :hash")
_SAVE_ADDRESS = text(
    """
    UPDATE users SET report_email = :email, report_email_verified_at = :now
    WHERE id = :user AND deleted_at IS NULL AND coalesce((settings->>'weekly_report')::boolean, true)
    RETURNING 1
    """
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
_SENDS_SINCE_KIND = text("SELECT count(*) FROM email_sends WHERE sent_at > :since AND kind = :kind")
_PRUNE_EXPIRED = text("DELETE FROM email_verifications WHERE expires_at < :now")
_RECORD = text("INSERT INTO email_sends (kind, sent_at) VALUES (:kind, :now)")
_PRUNE = text("DELETE FROM email_sends WHERE sent_at < :before")


class PostgresEmailRepository:
    def __init__(self, engine: AsyncEngine):
        self._engine = engine

    async def sends_last_24h(self, now: datetime) -> int:
        async with self._engine.connect() as conn:
            return (await conn.execute(_SENDS_SINCE, {"since": now - SEND_WINDOW})).scalar_one()

    async def sends_last_24h_of_kind(self, kind: str, now: datetime) -> int:
        async with self._engine.connect() as conn:
            return (await conn.execute(_SENDS_SINCE_KIND, {"since": now - SEND_WINDOW, "kind": kind})).scalar_one()

    async def prune_expired_verifications(self, now: datetime) -> None:
        """만료된 인증 대기 행을 지운다. 지우지 않으면 만료된 뒤에도 주소가 남는다."""
        async with self._engine.begin() as conn:
            await conn.execute(_PRUNE_EXPIRED, {"now": now})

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

    async def start_verification(self, user_id: UUID, email: str, code_hash: str, now: datetime) -> StartResult:
        """회원별 횟수를 세고, 대기 행을 새 코드로 바꾸고, 발송 기록을 남긴 뒤 바로 커밋한다.

        60초·하루 5번을 넘으면 아무것도 바꾸지 않는다. 메일은 커밋한 뒤 잠금 없이 보낸다.
        메일 서버를 기다리는 동안 users 행을 잠가 두면 탈퇴·설정 변경·리포트 배치가 같이 막히기 때문이다.
        보내다 실패해도 횟수와 발송 기록은 그대로 둔다(실패를 되풀이해 Gmail 로그인을 끝없이 시도하지 못하게).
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
            if (await conn.execute(_COUNT, params)).first() is None:
                last = (await conn.execute(_LAST_SENT, {"user": user_id})).scalar_one_or_none()
                if last is None:  # 탈퇴한 회원
                    return StartResult.DAILY_LIMIT
                return StartResult.TOO_SOON if last > now - RESEND_WAIT else StartResult.DAILY_LIMIT
            await conn.execute(_UPSERT, params)
            await conn.execute(_RECORD, {"kind": "verify", "now": now})
        return StartResult.STARTED

    async def drop_pending(self, user_id: UUID, code_hash: str) -> None:
        """보내지 못한 코드의 대기 행을 지운다. 그 사이 새 코드로 바뀌었으면 건드리지 않는다."""
        async with self._engine.begin() as conn:
            await conn.execute(_DROP_PENDING_CODE, {"user": user_id, "hash": code_hash})

    async def attempt(self, user_id: UUID, code_hash: str, now: datetime) -> AttemptResult:
        async with self._engine.begin() as conn:
            row = (await conn.execute(_LOCK_PENDING, {"user": user_id})).first()
            if row is None or row.expires_at <= now:
                return AttemptResult(AttemptOutcome.EXPIRED)
            if hmac.compare_digest(row.code_hash, code_hash):
                saved = await conn.execute(_SAVE_ADDRESS, {"user": user_id, "email": row.email, "now": now})
                await conn.execute(_DELETE_PENDING, {"user": user_id})
                if saved.first() is None:
                    return AttemptResult(AttemptOutcome.WEEKLY_OFF)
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
