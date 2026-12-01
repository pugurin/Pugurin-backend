"""메일 링크로 하는 수신 거부. 로그인도 `X-Device-Id`도 없다(메일 클라이언트·메일 서버가 부른다).

GET은 확인 페이지만 보여 준다. 메일 보안 검사기가 링크를 미리 열어도 꺼지지 않게 하려는 것이다.
POST는 확인 버튼과 RFC 8058 원클릭(`List-Unsubscribe=One-Click`)이 함께 쓴다. 본문은 읽지 않는다.
어떤 경우에도 같은 200 페이지를 돌려줘서 주소가 있는지 알 수 없게 한다.
"""

from html import escape
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from app.routers.deps import ContainerDep

router = APIRouter(tags=["email"])

PATH = "/email/unsubscribe"
_PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>퍼구린 이메일 수신 거부</title></head>
<body style="margin:0;padding:48px 20px;background:#f6f7f9;
 font-family:-apple-system,'Apple SD Gothic Neo',sans-serif;color:#1c2330">
<main style="max-width:420px;margin:0 auto;background:#fff;border-radius:16px;padding:32px 24px;text-align:center">
{body}
</main></body></html>"""
_CONFIRM = """<h1 style="font-size:20px;margin:0 0 12px">주간 리포트 메일을 그만 받을까요?</h1>
<p style="margin:0 0 24px;color:#5b6573">버튼을 누르면 이메일 리포트가 꺼져요. 앱의 알림함에서는 계속 볼 수 있어요.</p>
<form method="post" action="{action}">
<button type="submit" style="background:#1c2330;color:#fff;border:0;border-radius:10px;
 padding:12px 24px;font-size:16px">수신 거부</button>
</form>"""
_DONE = """<h1 style="font-size:20px;margin:0 0 12px">수신을 껐어요</h1>
<p style="margin:0;color:#5b6573">이제 주간 리포트 메일을 보내지 않아요.<br>
다시 받으려면 앱의 알림함에서 이메일을 켜 주세요.</p>"""


def _page(body: str) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), headers={"Cache-Control": "no-store"})


def _user_id(u: str | None) -> UUID | None:
    try:
        return UUID(u) if u else None
    except ValueError:
        return None


@router.get(PATH, response_class=HTMLResponse, include_in_schema=False)
async def confirm(u: str | None = Query(None), token: str | None = Query(None)) -> HTMLResponse:
    # 같은 쿼리를 그대로 POST로 보낸다(쿼리만 있는 상대 주소는 현재 경로를 가리킨다).
    pairs = [(k, v) for k, v in (("u", u), ("token", token)) if v]
    action = escape("?" + urlencode(pairs), quote=True)
    return _page(_CONFIRM.format(action=action))


@router.post(PATH, response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe(
    container: ContainerDep, u: str | None = Query(None), token: str | None = Query(None)
) -> HTMLResponse:
    user_id = _user_id(u)
    if user_id is not None and token:
        await container.email_service.unsubscribe(user_id, token)
    return _page(_DONE)
