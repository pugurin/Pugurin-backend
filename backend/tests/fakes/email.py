"""메일을 실제로 보내지 않고 모아 두는 가짜 발송기."""

from app.adapters.email import EmailSendError, OutgoingEmail


class FakeSender:
    def __init__(self, sent: list[OutgoingEmail] | None = None, fail_on: set[str] | None = None) -> None:
        self.sent: list[OutgoingEmail] = sent if sent is not None else []
        self.fail_on = fail_on or set()

    async def send(self, message: OutgoingEmail) -> None:
        if message.to in self.fail_on:
            raise EmailSendError(f"보내지 못했습니다: {message.to}")
        self.sent.append(message)
