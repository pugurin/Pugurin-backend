"""메일 발송. 운영 Gmail 계정의 SMTP(STARTTLS)로 보낸다."""

import asyncio
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str
    headers: dict[str, str] = field(default_factory=dict)


class EmailSendError(Exception):
    """한 통을 보내지 못했다."""


class EmailAuthError(EmailSendError):
    """SMTP 로그인 실패. 다른 메일도 모두 실패하므로 이번 실행을 멈춘다."""


class EmailSender(Protocol):
    async def send(self, message: OutgoingEmail) -> None: ...


class GmailSmtpSender:
    def __init__(self, user: str, password: str) -> None:
        self._user = user
        self._password = password

    def _build(self, message: OutgoingEmail) -> EmailMessage:
        mail = EmailMessage()
        mail["From"] = f"퍼구린 <{self._user}>"
        mail["To"] = message.to
        mail["Subject"] = message.subject
        for name, value in message.headers.items():
            mail[name] = value
        mail.set_content(message.text)
        mail.add_alternative(message.html, subtype="html")
        return mail

    def _send_blocking(self, mail: EmailMessage) -> None:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
            smtp.starttls()
            smtp.login(self._user, self._password)
            smtp.send_message(mail)

    async def send(self, message: OutgoingEmail) -> None:
        try:
            mail = self._build(message)  # 잘못된 헤더 값은 ValueError를 낸다
            await asyncio.to_thread(self._send_blocking, mail)
        except ValueError as e:
            raise EmailSendError("메일 헤더 값이 올바르지 않습니다") from e
        except smtplib.SMTPAuthenticationError as e:
            raise EmailAuthError("SMTP 로그인에 실패했습니다") from e
        except (smtplib.SMTPException, OSError) as e:
            raise EmailSendError(f"메일을 보내지 못했습니다: {type(e).__name__}") from e
