"""수신 거부 링크 토큰. 주소가 바뀌면 옛 메일의 토큰은 맞지 않는다."""

import hashlib
import hmac
from uuid import UUID


def unsubscribe_token(secret: str, user_id: UUID, email: str) -> str:
    # JWT 비밀을 그대로 쓰지 않고 용도별 키를 파생한다
    key = hmac.new(secret.encode(), b"unsubscribe", hashlib.sha256).digest()
    return hmac.new(key, f"{user_id}:{email}".encode(), hashlib.sha256).hexdigest()


def token_matches(secret: str, user_id: UUID, email: str, token: str) -> bool:
    return hmac.compare_digest(unsubscribe_token(secret, user_id, email), token)
