"""리포트·인증 메일 본문, 수신 거부 토큰, 이메일 설정."""

from html import escape
from uuid import UUID

import pytest

from app.adapters.email import EmailAuthError, EmailSendError, GmailSmtpSender, OutgoingEmail
from app.core.config import Settings
from app.core.email_token import token_matches, unsubscribe_token
from app.services.email_render import report_email, verify_email

UID = UUID("11111111-1111-1111-1111-111111111111")
OTHER = UUID("22222222-2222-2222-2222-222222222222")
REPORT_URL = "https://pugurin.vercel.app/?report=abc"
UNSUB_URL = "https://pugurin.vercel.app/api/v1/email/unsubscribe?u=1&token=t"


def _block(name, sigungu="남구", dong="대연동", sales=0, auctions=0, kinds=()):
    """interest_report._complex_block이 만드는 단지 블록 모양."""
    return {
        "id": f"id-{name}",
        "name": name,
        "sigungu_name": sigungu,
        "dong_name": dong,
        "lat": 35.1,
        "lng": 129.0,
        "lines": [],
        "sales": {"count": sales, "areas": [], "more_areas": 0},
        "auctions": [{"case_no": f"{i}"} for i in range(auctions)],
        "redevelopments": [{"kind": k, "stage": "committee", "previous_stage": None} for k in kinds],
    }


def _payload(blocks, total=None):
    return {
        "period": {"start": "2026-11-16", "end": "2026-11-22"},
        "headline": f"관심 단지 {total or len(blocks)}곳 중 {len(blocks)}곳에 새 소식이 있어요",
        "total": total or len(blocks),
        "with_news": len(blocks),
        "complexes": blocks,
        "quiet": [],
        "sources": ["국토교통부 실거래가 공개시스템", "대법원 법원경매정보·온비드"],
        "lag_notice": "최근 30일 거래는 아직 신고되지 않았을 수 있어요",
    }


PAYLOAD = _payload(
    [
        _block("가람단지", sales=5, auctions=1),
        _block("나래단지", sigungu="해운대구", dong="우동", kinds=["reconstruction"]),
    ],
    total=4,
)


def test_report_email_lists_each_complex_news_and_links():
    m = report_email("a@b.com", "관심 단지 주간 리포트 · 11/16~11/22", PAYLOAD, REPORT_URL, UNSUB_URL)
    assert m.to == "a@b.com"
    assert m.subject == "관심 단지 주간 리포트 · 11/16~11/22"
    assert "관심 단지 4곳 중 2곳에 새 소식이 있어요" in m.text
    assert "가람단지 (남구 대연동)\n  새 실거래 5건 · 새 경매 1건" in m.text
    assert "나래단지 (해운대구 우동)\n  재건축 단계 변경" in m.text
    assert PAYLOAD["lag_notice"] in m.text
    assert "국토교통부 실거래가 공개시스템" in m.text
    assert REPORT_URL in m.text and REPORT_URL in m.html
    # href 속성 안에서는 &가 &amp;로 이스케이프된다
    assert UNSUB_URL in m.text and escape(UNSUB_URL) in m.html
    assert m.headers["List-Unsubscribe"] == f"<{UNSUB_URL}>"
    assert m.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "<img" not in m.html and "<script" not in m.html


def test_report_email_shows_at_most_five_complexes():
    payload = _payload([_block(f"단지{i}", sales=i + 1) for i in range(7)])
    m = report_email("a@b.com", "제목", payload, REPORT_URL, UNSUB_URL)
    assert "단지4 (" in m.text and "단지5 (" not in m.text
    assert "외 2곳" in m.text and "외 2곳" in m.html


def test_report_email_omits_missing_location_parts():
    payload = _payload(
        [_block("가", sigungu=None, dong="우동", sales=1), _block("나", sigungu=None, dong=None, sales=2)]
    )
    m = report_email("a@b.com", "제목", payload, REPORT_URL, UNSUB_URL)
    assert "가 (우동)\n" in m.text
    assert "나\n  새 실거래 2건" in m.text


def test_report_email_escapes_complex_names_in_html():
    payload = _payload([_block("<b>단지", sales=1)])
    m = report_email("a@b.com", "제목", payload, REPORT_URL, UNSUB_URL)
    assert "&lt;b&gt;단지" in m.html
    assert "<b>단지" not in m.html


def test_verify_email_has_code_and_expiry():
    m = verify_email("a@b.com", "123456")
    assert m.to == "a@b.com"
    assert m.subject == "퍼구린 이메일 인증 코드"
    assert "123456" in m.text and "10분" in m.text
    assert "123456" in m.html
    assert m.headers == {}


def test_unsubscribe_token_matches_only_same_user_and_email():
    t = unsubscribe_token("s" * 32, UID, "a@b.com")
    import hashlib
    import hmac

    key = hmac.new(b"s" * 32, b"unsubscribe", hashlib.sha256).digest()  # 용도별 키(JWT 비밀을 그대로 쓰지 않는다)
    assert t == hmac.new(key, f"{UID}:a@b.com".encode(), hashlib.sha256).hexdigest()
    assert token_matches("s" * 32, UID, "a@b.com", t)
    assert not token_matches("s" * 32, UID, "c@d.com", t)
    assert not token_matches("s" * 32, OTHER, "a@b.com", t)
    assert not token_matches("x" * 32, UID, "a@b.com", t)
    assert not token_matches("s" * 32, UID, "a@b.com", "")


def test_email_enabled_needs_both_smtp_values():
    base = {"_env_file": None}
    assert not Settings(**base).email_enabled
    assert not Settings(smtp_user="u@gmail.com", **base).email_enabled
    assert not Settings(smtp_password="pw", **base).email_enabled
    assert Settings(smtp_user="u@gmail.com", smtp_password="pw", **base).email_enabled
    assert Settings(**base).public_web_url == "https://pugurin.vercel.app"


class _FakeSmtp:
    """smtplib.SMTP 대신 쓰는 가짜. login/connect에서 지정한 예외를 낸다."""

    login_error: Exception | None = None
    connect_error: Exception | None = None
    sent: list = []

    def __init__(self, host, port, timeout=None):
        if self.connect_error:
            raise self.connect_error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        if self.login_error:
            raise self.login_error

    def send_message(self, mail):
        self.sent.append(mail)


@pytest.fixture
def fake_smtp(monkeypatch):
    import smtplib

    _FakeSmtp.login_error = _FakeSmtp.connect_error = None
    _FakeSmtp.sent = []
    monkeypatch.setattr(smtplib, "SMTP", _FakeSmtp)
    return _FakeSmtp


MESSAGE = OutgoingEmail("a@b.com", "제목", "본문", "<p>본문</p>", {"List-Unsubscribe": "<https://x>"})


@pytest.mark.anyio
async def test_gmail_sender_builds_multipart_with_from_and_headers(fake_smtp):
    await GmailSmtpSender("op@gmail.com", "pw").send(MESSAGE)
    (mail,) = fake_smtp.sent
    assert "퍼구린" in str(mail["From"]) and "op@gmail.com" in str(mail["From"])
    assert mail["To"] == "a@b.com" and mail["List-Unsubscribe"] == "<https://x>"
    assert mail.is_multipart()
    assert mail.get_body(("plain",)).get_content().strip() == "본문"
    assert "<p>본문</p>" in mail.get_body(("html",)).get_content()


@pytest.mark.anyio
async def test_gmail_sender_maps_errors(fake_smtp):
    import smtplib

    sender = GmailSmtpSender("op@gmail.com", "pw")
    fake_smtp.login_error = smtplib.SMTPAuthenticationError(535, b"bad")
    with pytest.raises(EmailAuthError):
        await sender.send(MESSAGE)
    fake_smtp.login_error = smtplib.SMTPRecipientsRefused({})
    with pytest.raises(EmailSendError) as e:
        await sender.send(MESSAGE)
    assert not isinstance(e.value, EmailAuthError)
    fake_smtp.login_error = None
    fake_smtp.connect_error = OSError("down")
    with pytest.raises(EmailSendError):
        await sender.send(MESSAGE)


@pytest.mark.anyio
async def test_gmail_sender_maps_bad_header_value_to_send_error(fake_smtp):
    bad = OutgoingEmail("a@b.com", "제목", "본문", "<p>본문</p>", {"List-Unsubscribe": "<x>\r\nBcc: z@z.com"})
    with pytest.raises(EmailSendError):
        await GmailSmtpSender("op@gmail.com", "pw").send(bad)
    assert fake_smtp.sent == []
