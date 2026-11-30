"""알림함(회원 단위). 리포트 배치가 넣고, 알림함 API가 읽는다."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

KIND_INTEREST_REPORT = "interest_report"


@dataclass(frozen=True)
class ReportDraft:
    """넣을 리포트 한 통(회원 한 명 몫)."""

    user_id: UUID
    title: str
    summary: str
    payload: dict


@dataclass(frozen=True)
class Notification:
    id: UUID
    kind: str
    period_start: date
    title: str
    summary: str
    payload: dict
    read_at: datetime | None
    created_at: datetime


# 같은 주를 다시 돌려도 한 통만 남긴다(이미 만든 리포트는 덮지 않는다).
# 탈퇴한 회원이나 리포트 받기를 끈 회원에겐 넣지 않는다(대상 조회 뒤에 끈 경우도 여기서 거른다).
# FOR SHARE로 행을 잡아 탈퇴·설정 변경 트랜잭션과 겹쳐도 어긋나지 않게 한다.
# 여러 회원 몫을 배열로 받아 한 문장으로 넣는다(회원마다 DB를 오가지 않게). 넣은 회원 id를 돌려준다
_INSERT = text(
    """
    INSERT INTO notifications (id, user_id, kind, period_start, title, summary, payload, created_at)
    SELECT r.id, r.user_id, :kind, :period, r.title, r.summary, CAST(r.payload AS jsonb), :now
    FROM unnest(CAST(:ids AS uuid[]), CAST(:users AS uuid[]), CAST(:titles AS text[]),
                CAST(:summaries AS text[]), CAST(:payloads AS text[])) AS r(id, user_id, title, summary, payload)
    WHERE EXISTS (
        SELECT 1 FROM users
        WHERE id = r.user_id AND deleted_at IS NULL AND coalesce((settings->>'weekly_report')::boolean, true)
        FOR SHARE
    )
    ON CONFLICT (user_id, kind, period_start) DO NOTHING
    RETURNING user_id
    """
)
_COLUMNS = "id, kind, period_start, title, summary, payload, read_at, created_at"
_LIST = text(
    f"""
    SELECT {_COLUMNS} FROM notifications WHERE user_id = :user
    ORDER BY created_at DESC, id OFFSET :offset LIMIT :limit
    """
)
_COUNTS = text(
    """
    SELECT count(*) AS total, count(*) FILTER (WHERE read_at IS NULL) AS unread
    FROM notifications WHERE user_id = :user
    """
)
_GET = text(f"SELECT {_COLUMNS} FROM notifications WHERE user_id = :user AND id = :id")
# 이미 읽은 것은 읽은 시각을 그대로 둔다
_MARK_ALL = text("UPDATE notifications SET read_at = :now WHERE user_id = :user AND read_at IS NULL")
_MARK_IDS = text("UPDATE notifications SET read_at = :now WHERE user_id = :user AND read_at IS NULL AND id = ANY(:ids)")
_DELETE_OLDER = text("DELETE FROM notifications WHERE created_at < :cutoff")


def _row(r) -> Notification:
    return Notification(r.id, r.kind, r.period_start, r.title, r.summary, r.payload, r.read_at, r.created_at)


class PostgresNotificationRepository:
    def __init__(self, engine: AsyncEngine):
        self._engine = engine

    async def insert_report(
        self, user_id: UUID, period_start: date, title: str, summary: str, payload: dict, now: datetime
    ) -> bool:
        """새로 넣었으면 True, 같은 주 리포트가 이미 있거나 탈퇴했거나 리포트를 끈 회원이면 False."""
        return bool(await self.insert_reports(period_start, [ReportDraft(user_id, title, summary, payload)], now))

    async def insert_reports(self, period_start: date, drafts: list[ReportDraft], now: datetime) -> set[UUID]:
        """같은 주 리포트 여러 통을 한 트랜잭션·한 문장으로 넣는다. 새로 넣은 회원 id
        (이미 받았거나 탈퇴했거나 리포트를 끈 회원은 빠진다)."""
        if not drafts:
            return set()
        # 잠금 순서를 정해 둔다(같은 회원들을 다른 순서로 잡는 트랜잭션과 엇갈리지 않게)
        drafts = sorted(drafts, key=lambda d: d.user_id)
        params = {
            "ids": [uuid4() for _ in drafts],
            "users": [d.user_id for d in drafts],
            "titles": [d.title for d in drafts],
            "summaries": [d.summary for d in drafts],
            "payloads": [json.dumps(d.payload, ensure_ascii=False) for d in drafts],
            "kind": KIND_INTEREST_REPORT,
            "period": period_start,
            "now": now,
        }
        async with self._engine.begin() as conn:
            return set((await conn.execute(_INSERT, params)).scalars())

    async def list(self, user_id: UUID, offset: int, limit: int) -> list[Notification]:
        """최신순."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(_LIST, {"user": user_id, "offset": offset, "limit": limit})
            return [_row(r) for r in rows]

    async def counts(self, user_id: UUID) -> tuple[int, int]:
        """(전체, 안 읽은) 개수."""
        async with self._engine.connect() as conn:
            r = (await conn.execute(_COUNTS, {"user": user_id})).one()
            return r.total, r.unread

    async def unread_count(self, user_id: UUID) -> int:
        return (await self.counts(user_id))[1]

    async def get(self, user_id: UUID, notification_id: UUID) -> Notification | None:
        async with self._engine.connect() as conn:
            r = (await conn.execute(_GET, {"user": user_id, "id": notification_id})).first()
            return _row(r) if r else None

    async def mark_read(self, user_id: UUID, ids: list[UUID] | None, now: datetime) -> None:
        """ids가 None이면 전부 읽음. 남의 알림 id는 무시한다."""
        async with self._engine.begin() as conn:
            if ids is None:
                await conn.execute(_MARK_ALL, {"user": user_id, "now": now})
            else:
                await conn.execute(_MARK_IDS, {"user": user_id, "now": now, "ids": ids})

    async def delete_older_than(self, cutoff: datetime) -> int:
        """보관 기간이 지난 알림을 지운다. 지운 개수."""
        async with self._engine.begin() as conn:
            return (await conn.execute(_DELETE_OLDER, {"cutoff": cutoff})).rowcount
