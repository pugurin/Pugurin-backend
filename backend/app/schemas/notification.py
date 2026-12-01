from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.repositories.postgres.notifications import Notification


class NotificationOut(BaseModel):
    id: UUID
    kind: str
    period_start: date
    title: str
    summary: str
    read_at: datetime | None
    created_at: datetime

    @classmethod
    def from_domain(cls, n: Notification) -> "NotificationOut":
        return cls(
            id=n.id,
            kind=n.kind,
            period_start=n.period_start,
            title=n.title,
            summary=n.summary,
            read_at=n.read_at,
            created_at=n.created_at,
        )


class NotificationDetailOut(NotificationOut):
    payload: dict

    @classmethod
    def from_domain(cls, n: Notification) -> "NotificationDetailOut":
        return cls(**NotificationOut.from_domain(n).model_dump(), payload=n.payload)


class NotificationListMeta(BaseModel):
    page: int
    page_size: int
    total: int
    total_pages: int
    unread_count: int


class NotificationsResponse(BaseModel):
    data: list[NotificationOut]
    meta: NotificationListMeta


class NotificationResponse(BaseModel):
    data: NotificationDetailOut


class NotificationReadIn(BaseModel):
    ids: list[UUID] | None = Field(default=None, max_length=100)  # 이 알림들만 읽음
    all: bool = False  # 전부 읽음


class ReportSettings(BaseModel):
    weekly_report: bool


class ReportSettingsIn(ReportSettings):
    model_config = ConfigDict(extra="forbid")  # 다른 설정 키는 PATCH /users/me로만 바꾼다


class EmailAddress(BaseModel):
    address: str
    verified: bool


class ReportSettingsOut(ReportSettings):
    email_available: bool  # 서버에 메일 발송 설정이 있는가
    email: EmailAddress | None  # 인증을 마친 주소(리포트를 받는 곳)
    pending_email: str | None  # 코드를 보냈지만 아직 인증 전인 주소


class ReportSettingsResponse(BaseModel):
    data: ReportSettingsOut


class EmailIn(BaseModel):
    email: str = Field(max_length=1000)  # 형식·254자는 서비스가 검사한다


class EmailVerifyIn(BaseModel):
    code: str = Field(pattern=r"^\s*\d{6}\s*$")
