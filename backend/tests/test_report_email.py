"""리포트 메일 발송 배치 (실제 PostGIS, 가짜 발송기)."""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from app.adapters.email import EmailAuthError, OutgoingEmail
from app.core.email_token import token_matches
from app.db import migrate
from app.db.engine import make_engine
from app.services.report_email import REPORT_LOCK_KEY, EmailRun, send_report_emails
from tests.conftest import create_database
from tests.fakes.email import FakeSender

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
SECRET = "s" * 32
URL = "https://pugurin.example"
PAYLOAD = {
    "period": {"start": "2026-11-16", "end": "2026-11-22"},
    "headline": "관심 단지 1곳 중 1곳에 새 소식이 있어요",
    "total": 1,
    "with_news": 1,
    "complexes": [
        {
            "id": "c1",
            "name": "가람단지",
            "sigungu_name": "남구",
            "dong_name": "대연동",
            "lines": [],
            "sales": {"count": 2, "areas": [], "more_areas": 0},
            "auctions": [],
            "redevelopments": [],
        }
    ],
    "quiet": [],
    "sources": ["국토교통부 실거래가 공개시스템"],
    "lag_notice": "최근 30일 거래는 아직 신고되지 않았을 수 있어요",
}


@pytest.fixture(scope="module")
def mail_db(postgis: str) -> str:
    url = create_database(postgis, "report_email")
    migrate.upgrade(url)
    return url


@pytest.fixture
async def engine(mail_db):
    engine = make_engine(mail_db)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE notifications, email_verifications, email_sends, users CASCADE"))
    yield engine
    await engine.dispose()


async def member(
    engine, email: str | None = "a@b.com", *, weekly: bool = True, deleted: bool = False, report_at: datetime = NOW
) -> tuple[UUID, UUID]:
    """회원과 그 회원의 리포트 알림 하나를 넣는다. (user_id, notification_id)."""
    user_id, nid = uuid4(), uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO users (id, nickname, agreed_at, created_at, deleted_at, settings, "
                "report_email, report_email_verified_at) "
                "VALUES (:id, 'n', :t, :t, :del, CAST(:s AS jsonb), :email, :ver)"
            ),
            {
                "id": user_id,
                "t": NOW - timedelta(days=200),
                "del": NOW if deleted else None,
                "s": json.dumps({"weekly_report": weekly}),
                "email": email,
                "ver": NOW if email else None,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO notifications (id, user_id, kind, period_start, title, summary, payload, created_at) "
                "VALUES (:id, :u, 'interest_report', :p, '주간 리포트 · 11/16~11/22', 's', CAST(:pl AS jsonb), :at)"
            ),
            {
                "id": nid,
                "u": user_id,
                "p": (report_at - timedelta(days=1)).date(),
                "pl": json.dumps(PAYLOAD, ensure_ascii=False),
                "at": report_at,
            },
        )
    return user_id, nid


async def emailed(engine, nid: UUID) -> datetime | None:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT emailed_at FROM notifications WHERE id = :i"), {"i": nid})).scalar_one()


async def add_sends(engine, kind: str, n: int, at: datetime = NOW) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO email_sends (kind, sent_at) SELECT :k, :t FROM generate_series(1, :n)"),
            {"k": kind, "t": at - timedelta(hours=1), "n": n},
        )


async def send(engine, sender, **kw) -> EmailRun:
    return await send_report_emails(engine, sender, now=NOW, secret=SECRET, public_web_url=URL, **kw)


async def test_sends_one_mail_per_pending_report_and_marks_it(engine):
    _, n1 = await member(engine, "a@b.com")
    _, n2 = await member(engine, "c@d.com")
    sender = FakeSender()

    run = await send(engine, sender)

    assert (run.sent, run.failed, run.left, run.stopped) == (2, 0, 0, None)
    assert sorted(m.to for m in sender.sent) == ["a@b.com", "c@d.com"]
    assert await emailed(engine, n1) is not None and await emailed(engine, n2) is not None
    async with engine.connect() as conn:
        kinds = (await conn.execute(text("SELECT kind FROM email_sends"))).scalars().all()
    assert kinds == ["report", "report"]
    assert (await send(engine, sender)).sent == 0
    assert len(sender.sent) == 2


async def test_skips_unverified_off_withdrawn_and_old(engine):
    await member(engine, None)
    await member(engine, "b@b.com", weekly=False)
    await member(engine, "c@b.com", deleted=True)
    await member(engine, "d@b.com", report_at=NOW - timedelta(days=8))
    sender = FakeSender()

    run = await send(engine, sender)

    assert (run.sent, run.left) == (0, 0)
    assert sender.sent == []


async def test_report_quota_leaves_room_for_codes(engine):
    await add_sends(engine, "report", 349)
    for i in range(3):
        await member(engine, f"u{i}@b.com", report_at=NOW - timedelta(minutes=10 - i))
    sender = FakeSender()

    run = await send(engine, sender)

    assert (run.sent, run.left) == (1, 2)
    assert [m.to for m in sender.sent] == ["u0@b.com"]  # 오래된 것부터


async def test_daily_cap_counts_codes_too(engine):
    await add_sends(engine, "verify", 399)
    await member(engine, "a@b.com")
    await member(engine, "c@b.com")

    run = await send(engine, FakeSender())

    assert (run.sent, run.left) == (1, 1)


async def test_failed_send_is_retried_next_run(engine):
    _, bad = await member(engine, "a@b.com")
    _, good = await member(engine, "c@b.com")
    sender = FakeSender(fail_on={"a@b.com"})

    run = await send(engine, sender)

    assert (run.sent, run.failed, run.left, run.stopped) == (1, 1, 1, None)
    assert await emailed(engine, bad) is None
    assert await emailed(engine, good) is not None

    run = await send(engine, FakeSender())
    assert (run.sent, run.failed, run.left) == (1, 0, 0)
    assert await emailed(engine, bad) is not None


async def test_unexpected_error_is_treated_like_a_failed_send(engine):
    class Broken:
        async def send(self, message: OutgoingEmail) -> None:
            raise ValueError("헤더에 개행")

    _, nid = await member(engine, "a@b.com")

    run = await send(engine, Broken())

    assert (run.sent, run.failed, run.stopped) == (0, 1, None)
    assert await emailed(engine, nid) is None


async def test_auth_error_stops_the_run(engine):
    class NoAuth:
        async def send(self, message: OutgoingEmail) -> None:
            raise EmailAuthError("로그인 실패")

    nids = [(await member(engine, f"u{i}@b.com", report_at=NOW - timedelta(minutes=10 - i)))[1] for i in range(3)]

    run = await send(engine, NoAuth())

    assert run.stopped
    assert (run.sent, run.left) == (0, 3)
    assert [await emailed(engine, n) for n in nids] == [None, None, None]


async def test_mail_links_to_report_and_unsubscribe(engine):
    uid, nid = await member(engine, "a@b.com")
    sender = FakeSender()

    await send(engine, sender)

    mail = sender.sent[0]
    assert f"{URL}/?report={nid}" in mail.text
    unsub = mail.headers["List-Unsubscribe"].strip("<>")
    parsed = urlparse(unsub)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == f"{URL}/api/v1/email/unsubscribe"
    query = parse_qs(parsed.query)
    assert query["u"] == [str(uid)]
    assert token_matches(SECRET, uid, "a@b.com", query["token"][0])


async def test_uses_the_current_address(engine):
    uid, _ = await member(engine, "old@b.com")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET report_email = 'new@b.com' WHERE id = :u"), {"u": uid})
    sender = FakeSender()

    await send(engine, sender)

    assert [m.to for m in sender.sent] == ["new@b.com"]


async def test_old_send_records_are_pruned(engine):
    await add_sends(engine, "report", 2, at=NOW - timedelta(days=8))
    await add_sends(engine, "report", 1, at=NOW)

    await send(engine, FakeSender())

    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM email_sends"))).scalar_one() == 1


async def test_expired_pending_rows_are_pruned(engine):
    expired, _ = await member(engine, None)
    alive, _ = await member(engine, None)
    async with engine.begin() as conn:
        for uid, expires in [(expired, NOW - timedelta(seconds=1)), (alive, NOW + timedelta(minutes=5))]:
            await conn.execute(
                text(
                    "INSERT INTO email_verifications (user_id, email, code_hash, expires_at, attempts, sent_at) "
                    "VALUES (:u, 'p@b.com', 'h', :e, 0, :n)"
                ),
                {"u": uid, "e": expires, "n": NOW - timedelta(minutes=5)},
            )

    await send(engine, FakeSender())

    async with engine.connect() as conn:
        left = (await conn.execute(text("SELECT user_id FROM email_verifications"))).scalars().all()
    assert left == [alive]


async def test_concurrent_run_is_refused_while_lock_is_held(engine):
    """다른 발송이 돌고 있으면(잠금을 쥐고 있으면) 한 통도 보내지 않고 멈춘다."""
    await member(engine, "a@b.com")
    sender = FakeSender()
    async with engine.connect() as other:
        assert (await other.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": REPORT_LOCK_KEY})).scalar()
        try:
            run = await send(engine, sender)
        finally:
            await other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": REPORT_LOCK_KEY})
    assert run.sent == 0 and run.stopped == "다른 발송이 진행 중"
    assert sender.sent == []
    assert (await send(engine, sender)).sent == 1  # 잠금이 풀리면 보낸다


def test_report_lock_key_differs_from_ingestion_locks():
    # 같은 advisory lock 번호를 쓰면 경매·시설 등 동기화와 메일 발송이 서로를 막는다
    from app.ingestion.auctions import AUCTION_LOCK_KEY
    from app.ingestion.facilities import FACILITY_LOCK_KEY
    from app.ingestion.load import LOAD_LOCK_KEY
    from app.ingestion.redevelopment import REDEVELOPMENT_LOCK_KEY
    from app.ingestion.supply import SUPPLY_LOCK_KEY
    from app.services.report_email import REPORT_LOCK_KEY

    others = {LOAD_LOCK_KEY, AUCTION_LOCK_KEY, FACILITY_LOCK_KEY, REDEVELOPMENT_LOCK_KEY, SUPPLY_LOCK_KEY}
    assert REPORT_LOCK_KEY not in others
