"""계정 저장소(마이그레이션 0013). 토큰은 SHA-256 해시만 다룬다. 설계: docs/AUTH.md"""

import json
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.repositories.types import Account, RotateOutcome, SignupClaim, SocialProvider

WITHDRAWN_NICKNAME = "탈퇴한 사용자"

_COLS = "id, nickname, role, provider, marketing_push, marketing_consented_at, settings, created_at"
_USER_COLS = ", ".join(f"u.{c.strip()}" for c in _COLS.split(","))


class _AlreadyLinked(Exception):
    """같은 소셜 계정이 먼저 가입했다. 방금 넣은 사용자 행을 되돌리려고 던진다."""


def _account(row) -> Account:
    return Account(
        id=row["id"],
        nickname=row["nickname"],
        role=row["role"],
        provider=SocialProvider(row["provider"]),
        marketing_push=row["marketing_push"],
        marketing_consented_at=row["marketing_consented_at"],
        settings=dict(row["settings"] or {}),
        created_at=row["created_at"],
    )


class PostgresAccountRepository:
    def __init__(self, engine: AsyncEngine):
        self._engine = engine

    async def _one(self, conn: AsyncConnection, sql: str, **params):
        return (await conn.execute(text(sql), params)).mappings().first()

    async def find_by_identity(self, provider: SocialProvider, provider_user_id: str) -> Account | None:
        async with self._engine.connect() as conn:
            row = await self._one(
                conn,
                f"""
                SELECT {_USER_COLS}
                FROM user_identities i JOIN users u ON u.id = i.user_id
                WHERE i.provider = :provider AND i.provider_user_id = :puid AND u.deleted_at IS NULL
                """,
                provider=provider.value,
                puid=provider_user_id,
            )
        return _account(row) if row else None

    async def get(self, user_id: UUID) -> Account | None:
        async with self._engine.connect() as conn:
            row = await self._one(conn, f"SELECT {_COLS} FROM users WHERE id = :id AND deleted_at IS NULL", id=user_id)
        return _account(row) if row else None

    async def create(self, claim: SignupClaim, nickname: str, *, marketing: bool, now: datetime) -> Account:
        try:
            async with self._engine.begin() as conn:
                row = await self._one(
                    conn,
                    f"""
                    INSERT INTO users (id, nickname, provider, marketing_push, marketing_consented_at, agreed_at,
                                       created_at)
                    VALUES (:id, :nickname, :provider, :marketing, :consented_at, :now, :now)
                    RETURNING {_COLS}
                    """,
                    id=uuid4(),
                    nickname=nickname,
                    provider=claim.provider.value,
                    marketing=marketing,
                    consented_at=now if marketing else None,
                    now=now,
                )
                # 동시에 같은 소셜 계정이 가입하면 먼저 커밋한 쪽을 기다렸다가 아무것도 넣지 않는다
                linked = await self._one(
                    conn,
                    """
                    INSERT INTO user_identities (provider, provider_user_id, user_id, created_at)
                    VALUES (:provider, :puid, :user_id, :now)
                    ON CONFLICT (provider, provider_user_id) DO NOTHING
                    RETURNING user_id
                    """,
                    provider=claim.provider.value,
                    puid=claim.provider_user_id,
                    user_id=row["id"],
                    now=now,
                )
                if linked is None:
                    raise _AlreadyLinked
                return _account(row)
        except _AlreadyLinked:
            existing = await self.find_by_identity(claim.provider, claim.provider_user_id)
            if existing is None:  # 그 사이 탈퇴까지 했다면 다시 만든다
                return await self.create(claim, nickname, marketing=marketing, now=now)
            return existing

    async def update(self, user_id: UUID, *, nickname: str | None, settings: dict[str, bool] | None) -> Account | None:
        async with self._engine.begin() as conn:
            row = await self._one(
                conn,
                f"""
                UPDATE users SET nickname = COALESCE(:nickname, nickname),
                                 settings = settings || CAST(:settings AS jsonb)
                WHERE id = :id AND deleted_at IS NULL
                RETURNING {_COLS}
                """,
                id=user_id,
                nickname=nickname,
                settings=json.dumps(settings or {}),
            )
            # 주간 리포트를 끄면 받는 주소와 인증 대기 행을 같은 트랜잭션에서 지운다.
            # 다시 켜도 주소는 돌아오지 않는다(새로 인증해야 한다)
            if row and settings and settings.get("weekly_report") is False:
                await conn.execute(
                    text("UPDATE users SET report_email = NULL, report_email_verified_at = NULL WHERE id = :id"),
                    {"id": user_id},
                )
                await conn.execute(text("DELETE FROM email_verifications WHERE user_id = :id"), {"id": user_id})
        return _account(row) if row else None

    async def withdraw(self, user_id: UUID, *, now: datetime) -> list[tuple[SocialProvider, str]]:
        async with self._engine.begin() as conn:
            # 사용자 행부터 잠근다. 커밋 전인 관심 등록(_ADD가 FOR SHARE로 잠금)이 있으면 끝나기를 기다린 뒤
            # 아래에서 그 행까지 지운다. 늦게 온 등록은 이 잠금을 기다렸다가 deleted_at을 보고 넣지 않는다.
            # FOR UPDATE가 아니라 FOR NO KEY UPDATE: 토큰 갱신의 INSERT가 FK 확인으로 거는 FOR KEY SHARE와는
            # 부딪치지 않아야 교착(갱신은 토큰 행→사용자 행, 탈퇴는 사용자 행→토큰 행)이 생기지 않는다
            await conn.execute(text("SELECT 1 FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": user_id})
            # 바로 익명화한다. 위 잠금과 함께, 리포트 배치의 insert_reports(EXISTS … FOR SHARE)가
            # 탈퇴 뒤 알림을 남기지 않게 한다
            await conn.execute(
                text(
                    """
                    UPDATE users SET nickname = :withdrawn, provider = NULL, marketing_push = false,
                                     marketing_consented_at = NULL, settings = '{}', deleted_at = :now,
                                     report_email = NULL, report_email_verified_at = NULL,
                                     email_code_sends = 0, email_code_window_start = NULL,
                                     email_code_sent_at = NULL
                    WHERE id = :id AND deleted_at IS NULL
                    """
                ),
                {"id": user_id, "now": now, "withdrawn": WITHDRAWN_NICKNAME},
            )
            # 제공자 연결 끊기(커밋 뒤)에 쓰려고 지우기 전에 읽어 둔다
            identities = (
                await conn.execute(
                    text("SELECT provider, provider_user_id FROM user_identities WHERE user_id = :id"), {"id": user_id}
                )
            ).all()
            await conn.execute(
                text(
                    """
                    DELETE FROM signup_tokens s USING user_identities i
                    WHERE i.user_id = :id AND s.provider = i.provider AND s.provider_user_id = i.provider_user_id
                    """
                ),
                {"id": user_id},
            )
            await conn.execute(text("DELETE FROM user_identities WHERE user_id = :id"), {"id": user_id})
            # 사용자 행은 익명화만 하고 남기므로(ON DELETE CASCADE가 안 걸린다) 관심 목록은 직접 지운다
            await conn.execute(text("DELETE FROM user_interests WHERE user_id = :id"), {"id": user_id})
            # 인증 대기 중인 주소도 남기지 않는다(같은 이유로 ON DELETE CASCADE가 안 걸린다)
            await conn.execute(text("DELETE FROM email_verifications WHERE user_id = :id"), {"id": user_id})
            await conn.execute(text("DELETE FROM notifications WHERE user_id = :id"), {"id": user_id})
            # 탈퇴하면 refresh token은 폐기 표시가 아니라 행을 지운다(기기 ID 등도 남기지 않는다)
            await conn.execute(text("DELETE FROM refresh_tokens WHERE user_id = :id"), {"id": user_id})
        return [(SocialProvider(p), puid) for p, puid in identities]

    async def save_signup_token(
        self, token_hash: str, claim: SignupClaim, *, expires_at: datetime, now: datetime
    ) -> None:
        async with self._engine.begin() as conn:
            # 쓰지 않고 만료된 가입 토큰(소셜 식별자)은 여기서 함께 지운다
            await conn.execute(text("DELETE FROM signup_tokens WHERE expires_at <= :now"), {"now": now})
            await conn.execute(
                text(
                    """
                    INSERT INTO signup_tokens (token_hash, provider, provider_user_id, profile_nickname, expires_at)
                    VALUES (:hash, :provider, :puid, :nickname, :expires_at)
                    """
                ),
                {
                    "hash": token_hash,
                    "provider": claim.provider.value,
                    "puid": claim.provider_user_id,
                    "nickname": claim.profile_nickname,
                    "expires_at": expires_at,
                },
            )

    async def take_signup_token(self, token_hash: str, *, now: datetime) -> SignupClaim | None:
        async with self._engine.begin() as conn:
            row = await self._one(
                conn,
                """
                DELETE FROM signup_tokens WHERE token_hash = :hash
                RETURNING provider, provider_user_id, profile_nickname, expires_at
                """,
                hash=token_hash,
            )
        if row is None or row["expires_at"] <= now:
            return None
        return SignupClaim(SocialProvider(row["provider"]), row["provider_user_id"], row["profile_nickname"])

    async def add_refresh_token(
        self,
        user_id: UUID,
        family_id: UUID,
        token_hash: str,
        device_id: UUID | None,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        async with self._engine.begin() as conn:
            await self._insert_refresh(conn, user_id, family_id, token_hash, device_id, now, expires_at)

    async def rotate_refresh_token(
        self,
        old_hash: str,
        new_hash: str,
        device_id: UUID | None,
        *,
        now: datetime,
        expires_at: datetime,
        grace: timedelta = timedelta(0),
    ) -> tuple[RotateOutcome, UUID | None]:
        async with self._engine.begin() as conn:
            # 같은 토큰으로 동시에 갱신하면 행 잠금으로 한쪽만 rotated, 다른 쪽은 잠금이 풀린 뒤 폐기된 행을 본다
            row = await self._one(
                conn,
                """
                SELECT t.id, t.user_id, t.family_id, t.expires_at, t.revoked_at, t.replaced_by,
                       n.revoked_at AS successor_revoked_at
                FROM refresh_tokens t LEFT JOIN refresh_tokens n ON n.id = t.replaced_by
                WHERE t.token_hash = :hash FOR UPDATE OF t
                """,
                hash=old_hash,
            )
            if row is None:
                return RotateOutcome.unknown, None
            if row["revoked_at"] is not None:
                just_rotated = (
                    row["replaced_by"] is not None
                    and row["successor_revoked_at"] is None
                    and now - row["revoked_at"] < grace
                )
                if just_rotated:
                    return RotateOutcome.concurrent, row["user_id"]
                await self._revoke_all(conn, row["user_id"], now)
                return RotateOutcome.reused, row["user_id"]
            if row["expires_at"] <= now:
                return RotateOutcome.unknown, None
            new_id = await self._insert_refresh(
                conn, row["user_id"], row["family_id"], new_hash, device_id, now, expires_at
            )
            await conn.execute(
                text("UPDATE refresh_tokens SET revoked_at = :now, replaced_by = :new_id WHERE id = :id"),
                {"now": now, "id": row["id"], "new_id": new_id},
            )
            return RotateOutcome.rotated, row["user_id"]

    async def revoke_refresh_token(self, token_hash: str, *, now: datetime) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                text("UPDATE refresh_tokens SET revoked_at = :now WHERE token_hash = :hash AND revoked_at IS NULL"),
                {"now": now, "hash": token_hash},
            )

    @staticmethod
    async def _insert_refresh(conn, user_id, family_id, token_hash, device_id, now, expires_at) -> int:
        result = await conn.execute(
            text(
                """
                INSERT INTO refresh_tokens (user_id, family_id, token_hash, device_id, created_at, expires_at)
                VALUES (:user_id, :family_id, :hash, :device_id, :now, :expires_at)
                RETURNING id
                """
            ),
            {
                "user_id": user_id,
                "family_id": family_id,
                "hash": token_hash,
                "device_id": device_id,
                "now": now,
                "expires_at": expires_at,
            },
        )
        return result.scalar_one()

    @staticmethod
    async def _revoke_all(conn: AsyncConnection, user_id: UUID, now: datetime) -> None:
        await conn.execute(
            text("UPDATE refresh_tokens SET revoked_at = :now WHERE user_id = :id AND revoked_at IS NULL"),
            {"now": now, "id": user_id},
        )
