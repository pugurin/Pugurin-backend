"""알림함. 로그인한 회원만 쓴다(access token, 없거나 틀리면 401).

회원마다 응답이 달라서 공용 캐시에 남지 않게 `Cache-Control: private, no-cache`를 붙인다.
"""

import math
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from app.repositories.types import Account
from app.routers.deps import ContainerDep, CurrentUser
from app.schemas.notification import (
    EmailAddress,
    EmailIn,
    EmailVerifyIn,
    NotificationDetailOut,
    NotificationListMeta,
    NotificationOut,
    NotificationReadIn,
    NotificationResponse,
    NotificationsResponse,
    ReportSettingsIn,
    ReportSettingsOut,
    ReportSettingsResponse,
)
from app.wiring import Container

router = APIRouter(tags=["notifications"])

PRIVATE = "private, no-cache"


@router.get("/notifications", response_model=NotificationsResponse, summary="알림함 (최신순)")
async def list_notifications(
    user: CurrentUser,
    container: ContainerDep,
    response: Response,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> NotificationsResponse:
    response.headers["Cache-Control"] = PRIVATE
    result = await container.notification_service.list(user.id, page, page_size)
    return NotificationsResponse(
        data=[NotificationOut.from_domain(n) for n in result.items],
        meta=NotificationListMeta(
            page=page,
            page_size=page_size,
            total=result.total,
            total_pages=math.ceil(result.total / page_size),
            unread_count=result.unread_count,
        ),
    )


# 고정 경로라 `/notifications/{notification_id}`보다 먼저 둔다
@router.post("/notifications/read", status_code=status.HTTP_204_NO_CONTENT, summary="알림 읽음 처리 (ids 또는 all)")
async def read_notifications(
    body: NotificationReadIn, user: CurrentUser, container: ContainerDep, response: Response
) -> None:
    response.headers["Cache-Control"] = PRIVATE
    await container.notification_service.mark_read(user.id, body.ids, body.all)


async def _settings_response(user: Account, container: Container) -> ReportSettingsResponse:
    email = await container.email_service.status(user.id)
    return ReportSettingsResponse(
        data=ReportSettingsOut(
            # 설정 키가 없는 옛 회원은 기본값(받음)
            weekly_report=user.settings.get("weekly_report", True),
            email_available=container.email_service.available,
            email=EmailAddress(address=email.address, verified=email.verified) if email.address else None,
            pending_email=email.pending_email,
        )
    )


@router.get("/notifications/settings", response_model=ReportSettingsResponse, summary="주간 리포트 받기 설정")
async def get_report_settings(user: CurrentUser, container: ContainerDep, response: Response) -> ReportSettingsResponse:
    response.headers["Cache-Control"] = PRIVATE
    return await _settings_response(user, container)


@router.put("/notifications/settings", response_model=ReportSettingsResponse, summary="주간 리포트 받기 켜고 끄기")
async def put_report_settings(
    body: ReportSettingsIn, user: CurrentUser, container: ContainerDep, response: Response
) -> ReportSettingsResponse:
    response.headers["Cache-Control"] = PRIVATE
    # users.settings jsonb에 저장한다(PATCH /users/me와 같은 경로). 끄면 주소와 인증 대기도 함께 지워진다
    updated = await container.auth_service.update_me(user, None, {"weekly_report": body.weekly_report})
    return await _settings_response(updated, container)


@router.post("/notifications/email", status_code=status.HTTP_204_NO_CONTENT, summary="이메일 인증 코드 보내기")
async def request_email_code(body: EmailIn, user: CurrentUser, container: ContainerDep, response: Response) -> None:
    response.headers["Cache-Control"] = PRIVATE
    await container.email_service.request_code(
        user.id, body.email, weekly_report=user.settings.get("weekly_report", True)
    )


@router.post("/notifications/email/verify", response_model=ReportSettingsResponse, summary="이메일 인증 코드 확인")
async def verify_email_code(
    body: EmailVerifyIn, user: CurrentUser, container: ContainerDep, response: Response
) -> ReportSettingsResponse:
    response.headers["Cache-Control"] = PRIVATE
    await container.email_service.verify(user.id, body.code, weekly_report=user.settings.get("weekly_report", True))
    return await _settings_response(user, container)


@router.delete("/notifications/email", status_code=status.HTTP_204_NO_CONTENT, summary="리포트 이메일 지우기")
async def delete_email(user: CurrentUser, container: ContainerDep, response: Response) -> None:
    response.headers["Cache-Control"] = PRIVATE
    await container.email_service.forget(user.id)


@router.get(
    "/notifications/{notification_id}", response_model=NotificationResponse, summary="알림 한 통 (payload 포함)"
)
async def get_notification(
    notification_id: UUID, user: CurrentUser, container: ContainerDep, response: Response
) -> NotificationResponse:
    response.headers["Cache-Control"] = PRIVATE
    found = await container.notification_service.get(user.id, notification_id)
    return NotificationResponse(data=NotificationDetailOut.from_domain(found))
