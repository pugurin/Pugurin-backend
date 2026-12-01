"""리포트 받을 이메일 주소 인증. 6자리 코드를 메일로 보내고, 맞게 입력하면 주소를 저장한다."""

from __future__ import annotations

import hashlib
import re
import secrets
from uuid import UUID

from app.adapters.email import EmailSender, EmailSendError
from app.core.dates import Clock
from app.core.email_token import token_matches
from app.core.errors import AppError, ErrorCode, source_unavailable, validation_error
from app.repositories.postgres.emails import (
    MAX_CODES_PER_DAY,
    AttemptOutcome,
    EmailStatus,
    PostgresEmailRepository,
    StartResult,
)
from app.services.email_render import verify_email

DAILY_CAP = 400  # 지난 24시간 발송 총량
CODE_QUOTA = 50  # 그중 인증 코드 몫. 나머지 350통은 리포트 몫(report_email.send_report_emails의 report_quota)
ADDRESS_MAX = 254
# 헤더 주입·다중 수신자가 될 수 있는 문자(, ; < > " ( ) [ ] \)와 공백·제어 문자는 주소에 허용하지 않는다
_BAD = r"@\s,;<>\"()\[\]\\\x00-\x1f\x7f"
ADDRESS_PATTERN = re.compile(rf"^[^{_BAD}]+@[^{_BAD}]+\.[^{_BAD}]+$")

UNAVAILABLE = "이메일 리포트는 아직 쓸 수 없어요"
BUSY = "잠시 후 다시 시도해 주세요"
TURN_ON_FIRST = "주간 리포트 받기를 먼저 켜 주세요"
EXPIRED = "코드가 만료됐어요. 새 코드를 받아 주세요"


def code_hash(user_id: UUID, code: str) -> str:
    return hashlib.sha256(f"{user_id}:{code}".encode()).hexdigest()


class EmailService:
    def __init__(
        self,
        repo: PostgresEmailRepository | None,
        sender: EmailSender | None,
        clock: Clock,
        secret: str,
        public_web_url: str,
    ):
        self._repo = repo
        self._sender = sender
        self._clock = clock
        self._secret = secret
        self._public_web_url = public_web_url

    @property
    def available(self) -> bool:
        return self._repo is not None and self._sender is not None

    def _ready(self) -> tuple[PostgresEmailRepository, EmailSender]:
        if self._repo is None or self._sender is None:
            raise source_unavailable(UNAVAILABLE)
        return self._repo, self._sender

    async def status(self, user_id: UUID) -> EmailStatus:
        if self._repo is None:
            return EmailStatus(None, False, None)
        return await self._repo.status(user_id, self._clock())

    async def request_code(self, user_id: UUID, email: str, *, weekly_report: bool) -> None:
        repo, sender = self._ready()
        if not weekly_report:  # 받지 않는 회원의 주소는 갖고 있지 않는다
            raise validation_error("weekly_report", TURN_ON_FIRST)
        address = email.strip().lower()
        if len(address) > ADDRESS_MAX or not ADDRESS_PATTERN.match(address):
            raise validation_error("email", "이메일 주소를 확인해 주세요")
        now = self._clock()
        codes = await repo.sends_last_24h_of_kind("verify", now)
        if codes >= CODE_QUOTA or await repo.sends_last_24h(now) >= DAILY_CAP:
            raise source_unavailable(BUSY)
        code = f"{secrets.randbelow(10**6):06d}"
        hashed = code_hash(user_id, code)
        result = await repo.start_verification(user_id, address, hashed, now)
        if result is StartResult.TOO_SOON:
            raise AppError(ErrorCode.RATE_LIMITED, "코드는 60초 뒤에 다시 받을 수 있어요")
        if result is StartResult.DAILY_LIMIT:
            raise AppError(ErrorCode.RATE_LIMITED, f"인증 코드는 하루 {MAX_CODES_PER_DAY}번까지 받을 수 있어요")
        try:
            await sender.send(verify_email(address, code))
        except EmailSendError as e:
            await repo.drop_pending(user_id, hashed)  # 받지 못한 코드는 남기지 않는다
            raise source_unavailable("메일을 보내지 못했어요. 잠시 후 다시 시도해 주세요") from e

    async def verify(self, user_id: UUID, code: str, *, weekly_report: bool) -> EmailStatus:
        repo, _ = self._ready()
        if not weekly_report:
            raise validation_error("weekly_report", TURN_ON_FIRST)
        now = self._clock()
        result = await repo.attempt(user_id, code_hash(user_id, code.strip()), now)
        if result.outcome is AttemptOutcome.EXPIRED:
            raise AppError(ErrorCode.EXPIRED, EXPIRED)
        if result.outcome is AttemptOutcome.WEEKLY_OFF:
            raise validation_error("weekly_report", TURN_ON_FIRST)
        if result.outcome is AttemptOutcome.WRONG:
            raise validation_error("code", f"코드가 맞지 않아요. {result.remaining}번 더 시도할 수 있어요")
        return await repo.status(user_id, now)

    async def forget(self, user_id: UUID) -> None:
        # 개인정보 삭제는 메일 발송 설정과 상관없이(DB만 있으면) 허용한다
        if self._repo is None:
            raise source_unavailable(UNAVAILABLE)
        await self._repo.forget(user_id)

    async def unsubscribe(self, user_id: UUID, token: str) -> None:
        """메일 링크로 수신을 끈다. 지금 저장된 주소에 대한 토큰일 때만 지운다.

        토큰이 틀리거나 회원·주소가 없어도 예외를 내지 않는다(주소 존재 여부를 드러내지 않으려는 것).
        DB만 있으면 되고 SMTP 설정은 필요 없다.
        """
        if self._repo is None:
            return
        address = (await self._repo.status(user_id, self._clock())).address
        if address is None or not token_matches(self._secret, user_id, address, token):
            return
        await self._repo.remove_if_matches(user_id, address)  # 그 사이 주소가 바뀌었으면 지우지 않는다
