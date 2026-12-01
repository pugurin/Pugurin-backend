"""리포트 이메일 주소 인증·설정 API (실제 PostGIS). 메일은 가짜 발송기가 모으고, 시계는 테스트가 돌린다."""

import asyncio
import re
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import Settings
from app.core.email_token import unsubscribe_token
from app.db import migrate
from app.db.engine import make_engine
from app.main import create_app
from app.repositories.types import SocialProvider
from tests.conftest import API, FIXED_NOW, create_database
from tests.fakes.email import FakeSender
from tests.fakes.oauth import FakeOAuth
from tests.test_interest_api import SECRET, sign_up

URL = f"{API}/notifications"


@pytest.fixture(scope="module")
def email_db(postgis: str) -> str:
    url = create_database(postgis, "email_api")
    migrate.upgrade(url)
    return url


class Clock:
    def __init__(self):
        self.now = FIXED_NOW

    def __call__(self):
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class Env:
    def __init__(self, c: TestClient, sender: FakeSender, clock: Clock, url: str):
        self.c, self.sender, self.clock, self.url = c, sender, clock, url

    def settings(self) -> dict:
        r = self.c.get(f"{URL}/settings")
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def last_code(self) -> str:
        return re.search(r"인증 코드: (\d{6})", self.sender.sent[-1].text).group(1)

    def wrong_code(self) -> str:
        real = self.last_code()
        return "000000" if real != "000000" else "111111"

    def request(self, email: str = "a@b.com"):
        return self.c.post(f"{URL}/email", json={"email": email})

    def verify(self, code: str):
        return self.c.post(f"{URL}/email/verify", json={"code": code})

    def rows(self, sql: str, **params):
        async def run():
            engine = make_engine(self.url)
            try:
                async with engine.begin() as conn:
                    result = await conn.execute(text(sql), params)
                    return result.all() if result.returns_rows else []
            finally:
                await engine.dispose()

        return asyncio.run(run())


def make_env(url: str, smtp: bool = True):
    kakao = FakeOAuth(SocialProvider.kakao)
    sender, clock = FakeSender(), Clock()
    settings = Settings(database_url=url, jwt_secret=SECRET)
    if smtp:
        settings = Settings(database_url=url, jwt_secret=SECRET, smtp_user="op@gmail.com", smtp_password="x")
    providers = {p: FakeOAuth(p) for p in SocialProvider}
    providers[SocialProvider.kakao] = kakao
    app = create_app(settings=settings, clock=clock, oauth_providers=providers, email_sender=sender)
    c = TestClient(app, headers={"X-Device-Id": str(uuid4())})
    return c, kakao, Env(c, sender, clock, url)


@pytest.fixture
def env(email_db):
    c, kakao, e = make_env(email_db)
    with c:
        c.headers["Authorization"] = f"Bearer {sign_up(c, kakao)}"
        yield e


def test_settings_show_email_unavailable_without_smtp(email_db):
    c, kakao, e = make_env(email_db, smtp=False)
    with c:
        c.headers["Authorization"] = f"Bearer {sign_up(c, kakao)}"
        data = e.settings()
        assert data == {"weekly_report": True, "email_available": False, "email": None, "pending_email": None}
        assert e.request().status_code == 503
        assert e.verify("123456").status_code == 503
        assert c.delete(f"{URL}/email").status_code == 204  # 지우기는 발송 설정과 상관없다
    assert e.sender.sent == []


def test_code_is_mailed_and_verifies(env):
    assert env.settings()["email_available"] is True
    r = env.request()
    assert r.status_code == 204
    assert r.headers["Cache-Control"] == "private, no-cache"
    [mail] = env.sender.sent
    assert mail.to == "a@b.com"
    assert mail.subject == "퍼구린 이메일 인증 코드"
    assert env.settings()["pending_email"] == "a@b.com"
    assert env.settings()["email"] is None

    r = env.verify(env.last_code())
    assert r.status_code == 200
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert r.json()["data"]["email"] == {"address": "a@b.com", "verified": True}
    assert r.json()["data"]["pending_email"] is None
    assert env.verify(env.last_code()).status_code == 410  # 대기 행은 인증과 함께 지워졌다


def test_address_is_trimmed_and_lowercased(env):
    assert env.request(" A@B.com ").status_code == 204
    assert env.sender.sent[0].to == "a@b.com"
    assert env.verify(env.last_code()).json()["data"]["email"]["address"] == "a@b.com"


@pytest.mark.parametrize(
    "address",
    [
        "nope",
        "a@b",
        "a b@c.com",
        "a" * 250 + "@b.com",
        "",
        "a@b.com,c@d.com",
        "a@b.com;c@d.com",
        "<a@b.com>",
        'a"b@c.com',
        "(a)@b.com",
        "a[1]@b.com",
        "a\\b@c.com",
        "a@b.com\nBcc: x@y.com",
        "a\x00@b.com",
    ],
)
def test_bad_or_long_address_is_400(env, address):
    r = env.request(address)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert env.sender.sent == []


def test_address_of_254_chars_is_accepted(env):
    address = "a" * (254 - len("@b.com")) + "@b.com"
    assert len(address) == 254
    assert env.request(address).status_code == 204


def test_wrong_code_counts_down_and_fifth_wrong_is_410(env):
    env.request()
    wrong = env.wrong_code()
    for left in (4, 3, 2, 1):
        r = env.verify(wrong)
        assert r.status_code == 400
        assert r.json()["error"]["message"] == f"코드가 맞지 않아요. {left}번 더 시도할 수 있어요"
    r = env.verify(wrong)
    assert r.status_code == 410
    assert r.json()["error"]["code"] == "EXPIRED"
    assert env.verify(env.last_code()).status_code == 410  # 맞는 코드도 이미 지워졌다
    assert env.settings()["pending_email"] is None


def test_code_must_be_six_digits(env):
    env.request()
    assert env.verify("12ab").status_code == 400


def test_expired_code_is_410(env):
    env.request()
    code = env.last_code()
    env.clock.advance(minutes=10, seconds=1)
    assert env.settings()["pending_email"] is None
    r = env.verify(code)
    assert r.status_code == 410
    assert r.json()["error"]["code"] == "EXPIRED"


def test_resend_waits_60_seconds_and_5_per_day(env):
    assert env.request().status_code == 204
    env.clock.advance(seconds=59)
    assert env.request().status_code == 429
    env.clock.advance(seconds=1)
    assert env.request().status_code == 204
    for _ in range(3):
        env.clock.advance(seconds=60)
        assert env.request().status_code == 204
    assert len(env.sender.sent) == 5
    env.clock.advance(seconds=60)
    r = env.request()
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "RATE_LIMITED"
    assert len(env.sender.sent) == 5
    # 24시간이 지나면 다시 받는다(시계를 24시간 돌리면 로그인 토큰이 만료되므로 창 시작 시각을 당긴다)
    env.rows("UPDATE users SET email_code_window_start = email_code_window_start - interval '25 hours'")
    assert env.request().status_code == 204


def test_failed_send_is_503_and_leaves_no_row_but_counts(env):
    env.rows("DELETE FROM email_sends")
    env.sender.fail_on.add("a@b.com")
    r = env.request()
    assert r.status_code == 503
    assert env.settings()["pending_email"] is None  # 받지 못한 코드는 남기지 않는다
    # 실패해도 60초 대기와 하루 횟수를 쓴다(실패 요청을 되풀이해 Gmail 로그인을 끝없이 시도하지 못하게)
    assert env.request().status_code == 429
    assert env.rows("SELECT count(*) FROM email_sends WHERE kind = 'verify'")[0][0] == 1
    for _ in range(4):
        env.clock.advance(seconds=60)
        assert env.request().status_code == 503
    env.clock.advance(seconds=60)
    assert env.request().status_code == 429  # 실패 5번으로 하루 횟수를 다 썼다
    env.sender.fail_on.clear()
    env.rows("DELETE FROM email_sends")


def test_user_row_is_not_locked_while_mail_is_sent(env):
    """메일 서버를 기다리는 동안 users 행을 잠그고 있으면 탈퇴·설정 변경·리포트 배치가 같이 막힌다."""
    seen: list[str] = []
    send = env.sender.send

    async def send_and_probe(message):
        engine = make_engine(env.url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
                await conn.execute(text("SELECT 1 FROM users FOR UPDATE"))
                seen.append("free")
        finally:
            await engine.dispose()
        await send(message)

    env.sender.send = send_and_probe
    assert env.request().status_code == 204
    assert seen == ["free"]


def test_codes_have_their_own_daily_quota(env):
    """코드 메일은 24시간에 50통까지만 쓴다. 나머지 350통은 리포트 몫으로 남는다."""
    env.rows("DELETE FROM email_sends")
    env.rows(
        "INSERT INTO email_sends (kind, sent_at) SELECT 'verify', :t FROM generate_series(1, 50)",
        t=env.clock.now - timedelta(hours=1),
    )
    r = env.request()
    assert (r.status_code, r.json()["error"]["code"]) == (503, "SOURCE_UNAVAILABLE")
    assert env.sender.sent == []
    env.rows("DELETE FROM email_sends WHERE ctid IN (SELECT ctid FROM email_sends LIMIT 1)")
    assert env.request().status_code == 204  # 50통째까지는 된다
    env.rows("DELETE FROM email_sends")


def test_daily_cap_blocks_codes_with_503(env):
    env.rows("DELETE FROM email_sends")
    env.rows(
        "INSERT INTO email_sends (kind, sent_at) SELECT 'report', :t FROM generate_series(1, 400)",
        t=env.clock.now - timedelta(hours=1),
    )
    r = env.request()
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "SOURCE_UNAVAILABLE"
    assert env.sender.sent == []
    env.rows("DELETE FROM email_sends WHERE kind = 'report' AND sent_at > :t", t=env.clock.now - timedelta(hours=2))
    env.rows(
        "INSERT INTO email_sends (kind, sent_at) SELECT 'report', :t FROM generate_series(1, 399)",
        t=env.clock.now - timedelta(hours=1),
    )
    assert env.request().status_code == 204  # 코드는 400통째까지 쓸 수 있다
    assert env.rows("SELECT count(*) FROM email_sends WHERE kind = 'verify'")[0][0] >= 1
    env.rows("DELETE FROM email_sends")


def test_changing_address_keeps_old_until_verified(env):
    env.request("a@b.com")
    env.verify(env.last_code())
    env.clock.advance(seconds=60)
    assert env.request("b@b.com").status_code == 204
    data = env.settings()
    assert data["email"] == {"address": "a@b.com", "verified": True}
    assert data["pending_email"] == "b@b.com"
    env.verify(env.last_code())
    data = env.settings()
    assert data["email"] == {"address": "b@b.com", "verified": True}
    assert data["pending_email"] is None


def test_delete_forgets_address_and_pending(env):
    env.request("a@b.com")
    env.verify(env.last_code())
    env.clock.advance(seconds=60)
    env.request("b@b.com")
    r = env.c.delete(f"{URL}/email")
    assert r.status_code == 204
    assert r.headers["Cache-Control"] == "private, no-cache"
    data = env.settings()
    assert data["email"] is None
    assert data["pending_email"] is None
    assert data["weekly_report"] is True


def test_turning_weekly_off_via_settings_forgets_email(env):
    env.request("a@b.com")
    env.verify(env.last_code())
    env.clock.advance(seconds=60)
    env.request("b@b.com")
    r = env.c.put(f"{URL}/settings", json={"weekly_report": False})
    assert r.status_code == 200
    assert r.json()["data"]["email"] is None
    assert r.json()["data"]["pending_email"] is None
    assert env.settings()["email"] is None


def test_requires_login(email_db):
    c, _, _ = make_env(email_db)
    with c:
        assert c.post(f"{URL}/email", json={"email": "a@b.com"}).status_code == 401


def test_weekly_off_blocks_code_request_and_verify(env):
    env.request("a@b.com")
    code = env.last_code()
    env.c.put(f"{URL}/settings", json={"weekly_report": False})
    sent = len(env.sender.sent)
    for r in (env.request("b@b.com"), env.verify(code)):
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"
        assert r.json()["error"]["message"] == "주간 리포트 받기를 먼저 켜 주세요"
    assert len(env.sender.sent) == sent
    assert env.settings()["pending_email"] is None
    env.c.put(f"{URL}/settings", json={"weekly_report": True})
    env.clock.advance(seconds=60)
    assert env.request("b@b.com").status_code == 204  # 다시 켜면 새로 인증할 수 있다


def test_verify_racing_with_weekly_off_does_not_store_address(env):
    """요청과 인증 사이에 DB에서 수신이 꺼지면(설정 확인을 지난 뒤의 경합) 주소를 저장하지 않는다."""
    assert env.request("race@b.com").status_code == 204
    code = env.last_code()
    from app.repositories.postgres.emails import AttemptOutcome, PostgresEmailRepository
    from app.services.email_service import code_hash

    (row,) = env.rows("SELECT user_id AS id FROM email_verifications WHERE email = :e", e="race@b.com")
    env.rows("UPDATE users SET settings = jsonb_build_object('weekly_report', false) WHERE id = :i", i=row.id)

    async def run():
        engine = make_engine(env.url)
        try:
            return await PostgresEmailRepository(engine).attempt(row.id, code_hash(row.id, code), env.clock())
        finally:
            await engine.dispose()

    assert asyncio.run(run()).outcome is AttemptOutcome.WEEKLY_OFF
    assert env.rows("SELECT report_email FROM users WHERE id = :i", i=row.id)[0].report_email is None


def test_deleting_pending_does_not_reset_resend_wait(env):
    assert env.request().status_code == 204
    assert env.c.delete(f"{URL}/email").status_code == 204
    assert env.request().status_code == 429
    assert len(env.sender.sent) == 1


def test_turning_weekly_off_and_on_does_not_reset_daily_limit(env):
    for _ in range(5):
        assert env.request().status_code == 204
        env.clock.advance(seconds=60)
    env.c.put(f"{URL}/settings", json={"weekly_report": False})
    env.c.put(f"{URL}/settings", json={"weekly_report": True})
    r = env.request()
    assert r.status_code == 429
    assert len(env.sender.sent) == 5


def test_exhausting_attempts_does_not_reset_limits(env):
    env.request()
    wrong = env.wrong_code()
    for _ in range(5):
        env.verify(wrong)
    assert env.settings()["pending_email"] is None
    assert env.request().status_code == 429  # 60초가 아직 안 지났다
    assert len(env.sender.sent) == 1


def test_verified_then_removed_keeps_limits(env):
    env.request()
    env.verify(env.last_code())
    env.c.delete(f"{URL}/email")
    assert env.request().status_code == 429


def test_delete_works_without_smtp(email_db):
    c, kakao, e = make_env(email_db)
    with c:
        c.headers["Authorization"] = f"Bearer {sign_up(c, kakao)}"
        e.request("a@b.com")
        e.verify(e.last_code())
        c2, _, e2 = make_env(email_db, smtp=False)
        c2.headers["Authorization"] = c.headers["Authorization"]
        with c2:
            assert e2.settings()["email_available"] is False
            assert e2.settings()["email"]["address"] == "a@b.com"
            assert c2.delete(f"{URL}/email").status_code == 204
            assert e2.settings()["email"] is None


# --- 로그인 없는 수신 거부 ---

UNSUB = f"{API}/email/unsubscribe"
OFF_PAGE = "수신을 껐어요"


def verified_user(env: Env, email: str | None = None):
    """주소 인증까지 마친 회원의 (id, 토큰, 주소). DB를 다른 테스트와 나눠 쓰므로 주소는 테스트마다 다르다."""
    email = email or f"{uuid4().hex[:10]}@b.com"
    env.request(email)
    env.verify(env.last_code())
    (row,) = env.rows("SELECT id FROM users WHERE report_email = :e", e=email)
    return row.id, unsubscribe_token(SECRET, row.id, email), email


def link(c: TestClient, method: str, **params):
    """메일 링크 요청. X-Device-Id·Authorization 없이 보낸다(이벤트 루프를 같이 써야 해서 헤더만 잠시 뗀다)."""
    saved = {k: c.headers.pop(k) for k in ("X-Device-Id", "Authorization") if k in c.headers}
    try:
        return c.request(method, UNSUB, params=params)
    finally:
        c.headers.update(saved)


def test_unsubscribe_get_shows_confirm_without_changing(env):
    uid, token, addr = verified_user(env)
    r = link(env.c, "GET", u=str(uid), token=token)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    assert 'method="post"' in r.text
    assert OFF_PAGE not in r.text
    assert env.settings()["email"]["address"] == addr


def test_unsubscribe_post_removes_address(env):
    uid, token, addr = verified_user(env)
    r = link(env.c, "POST", u=str(uid), token=token)
    assert r.status_code == 200
    assert OFF_PAGE in r.text
    assert r.headers["cache-control"] == "no-store"
    assert env.settings()["email"] is None


def test_one_click_post_body_is_accepted(env):
    uid, token, addr = verified_user(env)
    saved = {k: env.c.headers.pop(k) for k in ("X-Device-Id", "Authorization")}
    r = env.c.post(
        UNSUB,
        params={"u": str(uid), "token": token},
        content="List-Unsubscribe=One-Click",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    env.c.headers.update(saved)
    assert r.status_code == 200
    assert OFF_PAGE in r.text
    assert env.settings()["email"] is None


def test_old_token_does_not_remove_new_address(env):
    uid, old_token, _ = verified_user(env)
    new = f"{uuid4().hex[:10]}@b.com"
    env.clock.advance(minutes=2)
    env.request(new)
    env.verify(env.last_code())
    assert env.settings()["email"]["address"] == new
    r = link(env.c, "POST", u=str(uid), token=old_token)
    assert r.status_code == 200
    assert OFF_PAGE in r.text
    assert env.settings()["email"]["address"] == new


@pytest.mark.parametrize("params", ["bad", "missing_token", "bad_uuid", "no_params", "unknown_user"])
def test_bad_token_gets_same_page(env, params):
    uid, token, addr = verified_user(env)
    query = {
        "bad": {"u": str(uid), "token": "0" * 64},
        "missing_token": {"u": str(uid)},
        "bad_uuid": {"u": "not-a-uuid", "token": token},
        "no_params": {},
        "unknown_user": {"u": str(uuid4()), "token": token},
    }[params]
    assert link(env.c, "GET", **query).status_code == 200
    r = link(env.c, "POST", **query)
    assert r.status_code == 200
    assert OFF_PAGE in r.text
    assert env.settings()["email"]["address"] == addr


def test_unsubscribe_works_without_smtp(email_db):
    c, kakao, e = make_env(email_db)
    with c:
        c.headers["Authorization"] = f"Bearer {sign_up(c, kakao)}"
        uid, token, addr = verified_user(e)
        c2, _, e2 = make_env(email_db, smtp=False)
        with c2:
            r = link(c2, "POST", u=str(uid), token=token)
            assert r.status_code == 200 and OFF_PAGE in r.text
            assert e.settings()["email"] is None
