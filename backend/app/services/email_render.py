"""리포트·인증 코드 메일 본문. payload 값을 그대로 쓰고 DB를 다시 계산하지 않는다."""

from html import escape

from app.adapters.email import OutgoingEmail
from app.services.interest_report import KIND_LABEL, RedevelopmentKind

MAX_COMPLEXES = 5
CODE_VALID_MINUTES = 10
CONTACT = "PugurinOp@gmail.com"
FOOTER_NOTE = "퍼구린에서 이메일 리포트를 켠 분께 보내는 메일이에요."

_FONT = "font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;"
_BODY = f"{_FONT}max-width:520px;margin:0 auto;padding:16px;color:#222;line-height:1.5;"
_MUTED = "color:#777;font-size:12px;"


def _kind_label(kind: str) -> str:
    try:
        return KIND_LABEL[RedevelopmentKind(kind)]
    except (ValueError, KeyError):
        return KIND_LABEL[RedevelopmentKind.other]


def _location(block: dict) -> str:
    return " ".join(p for p in (block.get("sigungu_name"), block.get("dong_name")) if p)


def _heading(block: dict) -> str:
    location = _location(block)
    return f"{block['name']} ({location})" if location else block["name"]


def _news(block: dict) -> str:
    parts = []
    if block["sales"]["count"]:
        parts.append(f"새 실거래 {block['sales']['count']}건")
    if block["auctions"]:
        parts.append(f"새 경매 {len(block['auctions'])}건")
    labels = dict.fromkeys(f"{_kind_label(d['kind'])} 단계 변경" for d in block["redevelopments"])
    parts.extend(labels)
    return " · ".join(parts)


def report_email(to: str, title: str, payload: dict, report_url: str, unsubscribe_url: str) -> OutgoingEmail:
    complexes = payload["complexes"]
    shown = complexes[:MAX_COMPLEXES]
    more = len(complexes) - len(shown)
    entries = [(_heading(b), _news(b)) for b in shown]
    sources = "출처: " + " · ".join(payload["sources"])

    text_lines = [payload["headline"], ""]
    for heading, news in entries:
        text_lines += [heading, f"  {news}"]
    if more:
        text_lines.append(f"외 {more}곳")
    text_lines += [
        "",
        f"앱에서 자세히 보기: {report_url}",
        "",
        payload["lag_notice"],
        sources,
        FOOTER_NOTE,
        f"수신 거부: {unsubscribe_url}",
        f"문의 {CONTACT}",
    ]

    items = "".join(f'<p style="margin:0 0 12px;"><strong>{escape(h)}</strong><br>{escape(n)}</p>' for h, n in entries)
    more_html = f'<p style="margin:0 0 12px;">외 {more}곳</p>' if more else ""
    html = (
        f'<div style="{_BODY}">'
        f'<h2 style="font-size:18px;margin:0 0 16px;">{escape(payload["headline"])}</h2>'
        f"{items}{more_html}"
        f'<p style="margin:20px 0;"><a href="{escape(report_url)}" '
        'style="display:inline-block;padding:10px 18px;background:#2563eb;color:#fff;'
        'text-decoration:none;border-radius:6px;font-weight:bold;">앱에서 자세히 보기</a></p>'
        f'<p style="{_MUTED}margin:0 0 4px;">{escape(payload["lag_notice"])}</p>'
        f'<p style="{_MUTED}margin:0 0 4px;">{escape(sources)}</p>'
        f'<p style="{_MUTED}margin:0 0 4px;">{escape(FOOTER_NOTE)}</p>'
        f'<p style="{_MUTED}margin:0;"><a href="{escape(unsubscribe_url)}" style="color:#777;">수신 거부</a>'
        f" · 문의 {CONTACT}</p>"
        "</div>"
    )
    return OutgoingEmail(
        to=to,
        subject=title,
        text="\n".join(text_lines),
        html=html,
        headers={
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )


def verify_email(to: str, code: str) -> OutgoingEmail:
    text = (
        f"퍼구린 이메일 인증 코드: {code}\n\n"
        f"{CODE_VALID_MINUTES}분 안에 앱에 입력해 주세요.\n"
        "요청하지 않았다면 이 메일은 무시하세요."
    )
    html = (
        f'<div style="{_BODY}">'
        '<h2 style="font-size:18px;margin:0 0 16px;">퍼구린 이메일 인증 코드</h2>'
        f'<p style="font-size:28px;letter-spacing:6px;font-weight:bold;margin:0 0 12px;">{escape(code)}</p>'
        f'<p style="margin:0 0 8px;">{CODE_VALID_MINUTES}분 안에 앱에 입력해 주세요.</p>'
        f'<p style="{_MUTED}margin:0;">요청하지 않았다면 이 메일은 무시하세요.</p>'
        "</div>"
    )
    return OutgoingEmail(to=to, subject="퍼구린 이메일 인증 코드", text=text, html=html, headers={})
