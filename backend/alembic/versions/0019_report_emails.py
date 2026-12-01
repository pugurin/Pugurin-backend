"""이메일 리포트: 인증된 받는 주소, 인증 코드 대기 행, 알림 발송 표시, 발송 기록

- users.report_email / report_email_verified_at: 인증을 마친 리포트 받는 주소(탈퇴·리포트 끄기 때 지운다)
- email_verifications: 회원당 한 건의 대기 중인 인증 코드(해시만 저장).
- users.email_code_sends / email_code_window_start / email_code_sent_at: 회원당 인증 코드 발송 횟수(하루 5번)와
  마지막 발송 시각(60초 대기). 대기 행을 지워도(삭제·리포트 끄기·오답 소진·인증 성공) 제한이 풀리지 않게 users에 둔다
- notifications.emailed_at: 리포트 메일을 보낸 시각(NULL이면 아직 안 보냄) + 보낼 것만 훑는 부분 인덱스
- email_sends: 메일 한 통마다 한 행. 지난 24시간 행 수로 하루 발송 상한을 센다

Revision ID: 0019
Revises: 0018
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN report_email text, ADD COLUMN report_email_verified_at timestamptz")
    op.execute(
        """
        ALTER TABLE users ADD COLUMN email_code_sends int NOT NULL DEFAULT 0,
                          ADD COLUMN email_code_window_start timestamptz,
                          ADD COLUMN email_code_sent_at timestamptz
        """
    )
    op.execute(
        """
        CREATE TABLE email_verifications (
            user_id            uuid PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
            email              text NOT NULL,
            code_hash          text NOT NULL,
            expires_at         timestamptz NOT NULL,
            attempts           int NOT NULL DEFAULT 0,
            sent_at            timestamptz NOT NULL
        )
        """
    )
    op.execute("ALTER TABLE notifications ADD COLUMN emailed_at timestamptz")
    op.execute("CREATE INDEX notifications_email_pending_idx ON notifications (created_at) WHERE emailed_at IS NULL")
    op.execute(
        """
        CREATE TABLE email_sends (
            id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind    text NOT NULL CHECK (kind IN ('verify', 'report')),
            sent_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX email_sends_sent_at_idx ON email_sends (sent_at)")


def downgrade() -> None:
    op.execute("DROP TABLE email_sends")
    op.execute("DROP INDEX notifications_email_pending_idx")
    op.execute("ALTER TABLE notifications DROP COLUMN emailed_at")
    op.execute("DROP TABLE email_verifications")
    op.execute(
        """
        ALTER TABLE users DROP COLUMN email_code_sent_at, DROP COLUMN email_code_window_start,
                          DROP COLUMN email_code_sends, DROP COLUMN report_email_verified_at,
                          DROP COLUMN report_email
        """
    )
