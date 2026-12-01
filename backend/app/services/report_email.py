"""알림함에 쌓인 주간 리포트를 이메일로 보낸다(docs/EMAIL_REPORT.md §7)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote, urlencode

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.adapters.email import EmailAuthError, EmailSender
from app.core.email_token import unsubscribe_token
from app.repositories.postgres.emails import PostgresEmailRepository
from app.services.email_render import report_email

log = logging.getLogger(__name__)

# 일간·주간 워커가 겹쳐 돌아도 하루 상한을 넘기지 않게 발송을 하나로 세운다.
# 수집·동기화 잠금(3800_0001~0004)과 겹치지 않는 값이어야 서로를 막지 않는다
REPORT_LOCK_KEY = 3800_0005
REPORT_MAX_AGE = timedelta(days=7)  # 지난주 리포트를 늦게 보내지 않는다
SEND_RECORD_KEEP = timedelta(days=7)

# 대상 리포트 id를 오래된 것부터. 회원 조건은 잡는 순간(_CLAIM)에도 다시 본다
_PENDING = text(
    """
    SELECT n.id FROM notifications n JOIN users u ON u.id = n.user_id
    WHERE n.kind = 'interest_report' AND n.emailed_at IS NULL AND n.created_at >= :since
      AND u.deleted_at IS NULL AND coalesce((u.settings->>'weekly_report')::boolean, true)
      AND u.report_email IS NOT NULL
    ORDER BY n.created_at, n.id
    """
)
# 보내기 전에 이 리포트를 잡는다. 주소는 보내는 시점의 회원 주소를 쓴다
_CLAIM = text(
    """
    UPDATE notifications n SET emailed_at = :now
    FROM users u
    WHERE n.id = :id AND n.emailed_at IS NULL AND u.id = n.user_id
      AND u.deleted_at IS NULL AND coalesce((u.settings->>'weekly_report')::boolean, true)
      AND u.report_email IS NOT NULL
    RETURNING n.user_id, n.title, n.payload, u.report_email AS email
    """
)
_TRY_LOCK = text("SELECT pg_try_advisory_lock(:k)")
_UNLOCK = text("SELECT pg_advisory_unlock(:k)")
_RELEASE = text("UPDATE notifications SET emailed_at = NULL WHERE id = :id")


@dataclass(frozen=True)
class EmailRun:
    sent: int
    failed: int  # 이번에 못 보낸 것(다음 실행에서 다시 한다)
    left: int  # 아직 안 보낸 대상 수
    stopped: str | None  # 도중에 멈춘 까닭. 끝까지 갔으면 None


async def send_report_emails(
    engine: AsyncEngine,
    sender: EmailSender,
    *,
    now: datetime,
    secret: str,
    public_web_url: str,
    report_quota: int = 350,
    daily_cap: int = 400,
) -> EmailRun:
    # 세션 잠금이라 커밋해도 유지된다. 발송 내내 트랜잭션을 열어 두지 않는다
    async with engine.connect() as lock:
        if not (await lock.execute(_TRY_LOCK, {"k": REPORT_LOCK_KEY})).scalar():
            return EmailRun(sent=0, failed=0, left=0, stopped="다른 발송이 진행 중")
        await lock.commit()
        try:
            return await _send(
                engine, sender, now, secret, public_web_url, report_quota=report_quota, daily_cap=daily_cap
            )
        finally:
            await lock.execute(_UNLOCK, {"k": REPORT_LOCK_KEY})
            await lock.commit()


async def _send(
    engine: AsyncEngine,
    sender: EmailSender,
    now: datetime,
    secret: str,
    public_web_url: str,
    *,
    report_quota: int,
    daily_cap: int,
) -> EmailRun:
    repo = PostgresEmailRepository(engine)
    await repo.prune_sends(now - SEND_RECORD_KEEP)
    await repo.prune_expired_verifications(now)
    quota = min(
        report_quota - await repo.sends_last_24h_of_kind("report", now),
        daily_cap - await repo.sends_last_24h(now),
    )
    async with engine.connect() as conn:
        pending = list((await conn.execute(_PENDING, {"since": now - REPORT_MAX_AGE})).scalars())

    sent = failed = 0
    stopped: str | None = None
    for nid in pending:
        if sent >= quota:
            stopped = "하루 발송 상한"
            break
        async with engine.begin() as conn:
            row = (await conn.execute(_CLAIM, {"id": nid, "now": now})).first()
        if row is None:  # 그 사이 보냈거나, 회원이 탈퇴·수신 끔
            continue
        try:
            unsubscribe = f"{public_web_url}/api/v1/email/unsubscribe?" + urlencode(
                {"u": row.user_id, "token": unsubscribe_token(secret, row.user_id, row.email)}
            )
            message = report_email(
                row.email, row.title, row.payload, f"{public_web_url}/?report={quote(str(nid))}", unsubscribe
            )
            await sender.send(message)
        except Exception as e:  # noqa: BLE001 - 한 통의 오류(잘못된 헤더 값 등)가 나머지를 막지 않게 한다
            await _release(engine, nid)
            if isinstance(e, EmailAuthError):
                log.warning("리포트 메일: SMTP 로그인 실패로 멈춤")
                stopped = "SMTP 로그인 실패"
                break
            failed += 1
            log.warning("리포트 메일 발송 실패(%s), 다음 실행에서 다시 보냄: %s", nid, type(e).__name__)
            continue
        await repo.record_send("report", now)
        sent += 1
    return EmailRun(sent=sent, failed=failed, left=len(pending) - sent, stopped=stopped)


async def _release(engine: AsyncEngine, nid) -> None:
    async with engine.begin() as conn:
        await conn.execute(_RELEASE, {"id": nid})
