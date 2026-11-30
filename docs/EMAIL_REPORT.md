# 관심 단지 주간 리포트 이메일

상태: 설계(2026-11-30). 발송 배치(`send_report_emails`)·worker 연결·`report-emails` 명령 구현됨. 리포트 본체는 [INTEREST_COMPLEX_REPORT.md](INTEREST_COMPLEX_REPORT.md)(#71·#72·#73)를 따른다.

## 1. 왜

알림함에 쌓이는 관심 단지 주간 리포트를 이메일로도 보낸다. 목적은 **사용자가 앱을 다시 열게 하는 것**이다.
메일만 보고 판단을 끝내게 하는 게 아니므로, 메일은 짧은 요약과 "앱에서 자세히 보기" 링크면 된다.

## 2. 목표 · 비목표 · 반목표

목표

- 원하는 회원만 알림 설정에서 이메일 주소를 넣고 인증 코드로 확인한다.
- 매주 리포트를 만든 뒤, 인증된 주소가 있는 회원에게 요약 메일을 한 통 보낸다.
- 메일의 링크는 앱에서 그 리포트를 바로 연다.
- 로그인하지 않아도 메일의 링크 한 번으로 수신을 끌 수 있다.

비목표(이번에 하지 않음)

- 그래프 이미지. 앱으로 돌아오게 하는 데 필요하지 않고, 서버에서 이미지를 그리는 비용이 크다.
- 소셜 로그인(카카오·네이버)에서 이메일 받기.
- 자체 도메인과 발송 서비스(Resend·SES). §9의 후속 작업.
- 광고성 내용. 정보성 메일로만 보낸다(광고가 섞이면 별도 수신 동의가 필요하다).

반목표(이렇게 되면 실패)

- 인증하지 않은 주소로 리포트를 보낸다.
- 하루 발송 상한을 넘겨 Gmail 계정이 제한된다.
- 같은 리포트를 두 번 보낸다.
- 수신을 끄거나 탈퇴한 뒤에도 주소가 남거나 메일이 간다.

## 3. 제약

- **발송은 운영 Gmail 계정(PugurinOp@gmail.com)의 SMTP로 한다.** 사용자가 고른 방식(B)이다. 자체 도메인이 없어서 발송 인증(SPF·DKIM)을 직접 걸 수 없기 때문이다.
  - 개인 Gmail은 하루 약 500명에게만 보낼 수 있다. 여유를 두고 **하루 400통**(인증 코드 포함)을 상한으로 둔다.
  - Google 앱 비밀번호는 사용자가 `.env`에 직접 넣는다. 채팅이나 커밋에는 넣지 않는다.
  - 환경 변수는 `PUGURIN_SMTP_USER`, `PUGURIN_SMTP_PASSWORD`다. 둘 중 하나라도 비어 있으면 이메일 기능 전체가 꺼진다. 설정 API가 `email_available: false`를 돌려주고 프론트는 이메일 칸을 숨긴다. 그래서 코드는 비밀번호보다 먼저 배포할 수 있다.
- 새 의존성은 넣지 않는다. 표준 라이브러리 `smtplib`(STARTTLS, smtp.gmail.com:587)와 `email.message`를 `asyncio.to_thread`로 감싸 쓴다.
- **개인정보 처리방침(프론트 `public/privacy.html`)을 같이 고친다.**
  - 항목: 이메일 주소(선택)
  - 목적: 주간 리포트 이메일 발송
  - 보유 기간: 수신을 끄거나 탈퇴하면 바로 지운다.
  - 처리 위탁과 국외 이전: Google LLC(Gmail 발송)
- 정보통신망법상 정보성 메일로 본다. 근거는 회원이 직접 켠 리포트이고 광고가 없다는 점이다. 그래도 바닥글에 수신 거부 링크와 문의처를 넣는다.

## 4. 접근

| 방식                                    | 내용                                                                                       | 결과                |
| --------------------------------------- | ------------------------------------------------------------------------------------------ | ------------------- |
| A. 도메인 구입 + 발송 서비스(Resend 등) | 스팸함에 덜 가고 원클릭 수신 거부가 정석으로 된다. 도메인과 DNS를 팀이 준비해야 한다       | **나중에 확장**(§9) |
| B. 운영 Gmail SMTP                      | 비용 0, 바로 시작할 수 있다. 하루 500통 상한과 스팸 판정 위험이 있다                       | **채택**            |
| 소셜 로그인 이메일                      | 주소는 많이 모이지만 카카오 비즈 앱 심사, 기존 회원 재동의, 불필요한 주소 보관 문제가 있다 | 버림                |

발송부는 `EmailSender` 인터페이스(`send(message) -> None`) 뒤에 둔다. 그래서 A로 바꿀 때 발송 구현만 갈아 끼우면 된다.

## 5. 데이터 (마이그레이션 0019)

- `users`
  - `report_email text NULL`: **인증을 마친** 주소만 저장한다. 수신을 끄면 NULL로 바꾼다. 수신 끄기는 이메일 끄기, 수신 거부 링크, 그리고 "주간 리포트 받기" 스위치 끄기(`weekly_report: false`)를 모두 말한다. 스위치를 끌 때 대기 중인 인증도 함께 지운다. 다시 켜면 주소를 새로 넣고 인증해야 한다. 리포트를 받지 않는 회원의 주소는 갖고 있지 않는다.
  - `report_email_verified_at timestamptz NULL`
  - `email_code_sends int NOT NULL DEFAULT 0`, `email_code_window_start timestamptz NULL`, `email_code_sent_at timestamptz NULL`: 회원당 인증 코드 발송 횟수(하루 5번)와 마지막 발송 시각(60초 대기)을 센다. 대기 행을 지워도(주소 지우기, 리포트 끄기, 오답 5번, 인증 성공) 제한이 풀리지 않게 대기 행이 아니라 `users`에 둔다.
- `email_verifications` 새 표. 회원당 한 행이다.
  - `user_id uuid PK REFERENCES users ON DELETE CASCADE`
  - `email text NOT NULL`
  - `code_hash text NOT NULL`: 6자리 코드의 SHA-256이다.
  - `expires_at timestamptz NOT NULL`: 10분 뒤다.
  - `attempts int NOT NULL DEFAULT 0`: 5번 틀리면 행을 지운다.
  - `sent_at timestamptz NOT NULL`
- `notifications`
  - `emailed_at timestamptz NULL`: 보낸 리포트에 시각을 찍는다.
- `email_sends` 새 표. 하루 상한을 세는 기록이다.
  - `id bigint identity PK`
  - `kind text CHECK (kind IN ('verify', 'report'))`
  - `sent_at timestamptz NOT NULL`
  - 사용자 id나 주소는 남기지 않는다. 7일 지난 행은 배치가 지운다.
- 탈퇴: 익명화 UPDATE에서 `report_email`과 `report_email_verified_at`도 NULL로, 코드 발송 횟수·시각 세 열은 0·NULL로 바꾼다. `email_verifications`도 지운다. 사용자 행이 남으므로 CASCADE가 걸리지 않아서 직접 지워야 한다.

## 6. API

모두 로그인한 회원 전용이다. 예외는 수신 거부다.

- `GET /notifications/settings`가 돌려주는 값을 넓힌다.
  ```json
  {"weekly_report": true, "email_available": true,
   "email": {"address": "a@b.com", "verified": true} | null,
   "pending_email": "a@b.com" | null}
  ```
- `POST /notifications/email` `{email}`: 인증 코드 메일을 보낸다.
  - 주소 형식을 검사하고 길이는 254자 이하로 받는다.
  - 다시 보내기는 60초 뒤부터, 회원당 하루 5번까지다. 넘으면 429.
  - 하루 발송 상한에 걸리면 503 "잠시 후 다시 시도". 400통 중 50통은 인증 코드 몫으로 남겨 둔다. 리포트는 하루 350통까지만 보낸다. 그래서 월요일 아침 발송이 상한을 다 써도 그날 인증은 된다.
  - 이미 인증된 주소가 있어도 새 주소로 인증을 다시 시작할 수 있다. 인증을 마치기 전까지는 원래 주소로 계속 받는다.
- `POST /notifications/email/verify` `{code}`: 코드가 맞으면 `report_email`을 저장하고 대기 행을 지운다.
  - 코드가 틀리면 400이고 남은 횟수를 알려 준다.
  - 만료됐거나 5번 틀렸으면 410(`EXPIRED`, 새 오류 코드)이다.
- `DELETE /notifications/email`: 주소와 대기 행을 지운다. 수신 끄기다.
- `GET /email/unsubscribe?token=…`: 확인 버튼이 있는 HTML 페이지를 돌려준다. 메일 보안 검사기가 링크를 미리 열어도 바로 꺼지지 않게 하려는 것이다.
- 두 수신 거부 경로는 `X-Device-Id`를 요구하는 `public` 라우터(`require_device_id`) 밖에 둔다. 메일 링크와 메일 서버의 원클릭 POST는 그 헤더를 보낼 수 없기 때문이다. 레이트 리밋은 IP 기준만 건다.
- `POST /email/unsubscribe?token=…`: 수신을 끈다. 페이지의 확인 버튼과 메일 헤더의 원클릭 수신 거부(RFC 8058)가 둘 다 이 경로를 쓴다.
  - 링크는 `?u={user_id}&token={token}`이고, 토큰은 `key = HMAC-SHA256(jwt_secret, "unsubscribe")`로 용도별 키를 파생한 뒤 `HMAC-SHA256(key, user_id + ":" + email)`의 hex다. `PUGURIN_JWT_SECRET`을 바꾸면 이미 보낸 메일의 수신 거부 링크는 더 이상 맞지 않는다. 토큰의 주소가 지금 저장된 주소와 같을 때만 지운다. 주소를 바꾼 뒤 옛 메일의 링크로는 지워지지 않는다.
  - 결과는 같은 페이지다("수신을 껐어요").
- 공개 링크는 웹 주소 `https://pugurin.vercel.app/api/v1/...`를 쓴다. Vercel이 `/api`를 백엔드로 넘긴다. 이 주소는 설정 값 `PUGURIN_PUBLIC_WEB_URL`로 둔다.

## 7. 발송

- **언제:** 주간 작업(`_weekly_job`, 월 08:00 KST)에서 리포트를 다 넣은 뒤에 `send_report_emails`를 부른다. 일일 작업에서도 한 번 더 불러서, 실패했거나 상한 때문에 밀린 메일을 보낸다.
- **누구에게:** 아래를 모두 만족하는 리포트다.
  - `notifications.kind = 'interest_report'`이고 `emailed_at IS NULL`이다.
  - `created_at`이 7일 안이다. 지난주 리포트를 늦게 보내지 않는다.
  - 회원이 탈퇴하지 않았고, `weekly_report`가 켜져 있고, `report_email`이 있다.
  - 오래된 것부터 보내고, 리포트 몫(하루 350통) 중 남은 만큼만 보낸다. 넘치는 리포트는 다음 날 일일 작업에서 보낸다. 7일이 지나면 보내지 않는다.
- **한 번만:** 보내기 전에 `UPDATE … SET emailed_at = now() WHERE id = :id AND emailed_at IS NULL RETURNING`으로 그 리포트를 잡는다.
  - 발송이 예외로 실패하면 `emailed_at`을 NULL로 되돌려 다음 실행에서 다시 보낸다.
  - 보내는 도중에 프로세스가 죽으면 그 한 통은 빠질 수 있다. 같은 메일을 두 번 보내는 것보다 낫고, 리포트는 알림함에 남는다.
- **기록:** 한 통 보낼 때마다 `email_sends`에 한 행을 남긴다. 상한은 지난 24시간 행 수로 센다.
- **상한 초과·SMTP 인증 실패:** 그 실행을 멈추고 경고 로그를 남긴다. 다음 실행에서 다시 한다.

### 메일 내용

```
보낸 사람: 퍼구린 <PugurinOp@gmail.com>
제목: 관심 단지 주간 리포트 · 11/16~11/22      ← notifications.title 그대로

관심 단지 4곳 중 2곳에 새 소식이 있어요           ← payload.headline

가람단지 (남구 대연동)
  새 실거래 5건 · 새 경매 1건
나래단지 (해운대구 우동)
  재건축 단계 변경

[앱에서 자세히 보기]  → {PUBLIC_WEB_URL}/?report={notification id}

최근 30일 거래는 아직 신고되지 않았을 수 있어요   ← payload.lag_notice
출처: 국토교통부 실거래가 공개시스템 · …          ← payload.sources
퍼구린에서 이메일 리포트를 켠 분께 보내는 메일이에요.
수신 거부 · 문의 PugurinOp@gmail.com
```

- 단지마다 한 줄씩 쓴다. 내용은 소식 종류(새 실거래 N건, 새 경매 N건, {종류} 단계 변경)를 `·`로 이은 것이다.
- 단지가 6곳 이상이면 5곳까지만 쓰고 "외 N곳"을 붙인다.
- 순서와 값은 `payload.complexes`를 그대로 쓴다. 메일을 만들 때 DB를 다시 계산하지 않는다.
- HTML과 일반 텍스트를 둘 다 넣는다. HTML은 인라인 스타일만 쓰고 이미지는 넣지 않는다.
- 헤더에 `List-Unsubscribe: <https://…/email/unsubscribe?token=…>`와 `List-Unsubscribe-Post: List-Unsubscribe=One-Click`을 넣는다.
- 인증 코드 메일
  - 제목: "퍼구린 이메일 인증 코드"
  - 본문: 6자리 코드, 10분 유효, "요청하지 않았다면 무시하세요"

## 8. 프론트

- **알림함 맨 위 설정**: 지금의 "주간 리포트 받기" 스위치 아래에 "이메일로도 받기"를 둔다. `email_available`이 false면 숨긴다.
  - 꺼진 상태: 주소 입력과 "인증 코드 받기" 버튼
  - 코드 대기: 6자리 입력, "다시 받기"(60초 뒤), 주소 바꾸기
  - 켜진 상태: 주소 표시, "끄기"
- **리포트 링크 열기(웹)**: 주소에 `?report=<id>`가 있으면 알림함의 그 리포트 화면으로 바로 간다.
  - 로그인이 안 돼 있으면 로그인 시트를 띄우고, 로그인한 뒤 그 리포트로 간다. 웹 로그인은 소셜 제공자로 나갔다가 `/auth/callback`으로 돌아오는 전체 페이지 이동이다. 돌아올 때 `finish()`가 주소를 `/`로 지우므로, 나가기 전에 리포트 id를 `sessionStorage`에 넣어 두고 돌아와서 꺼낸다.
  - 연 뒤에는 주소창에서 쿼리를 지운다.
  - 남의 리포트이거나 없는 리포트면(404) 알림함 목록으로 간다.
- `public/privacy.html`: §3의 내용을 2·3·5절에 더한다. 12절 시행일도 바꾼다.

## 9. 후속: 자체 도메인과 발송 서비스(A)

도메인을 사면 이렇게 옮긴다.

1. 도메인에 SPF·DKIM·DMARC를 건다.
2. `EmailSender`를 Resend(또는 SES) 구현으로 바꾼다.
3. 보내는 주소를 `report@도메인`으로 바꾼다.
4. 하루 상한을 그 서비스의 한도에 맞춘다.
5. 백엔드를 `api.도메인`으로 옮기면 공개 링크도 바꾼다.

데이터와 API는 그대로 쓴다.

## 10. 설계자가 정한 것

사용자와 따로 논의하지 않고 설계에서 정한 값이다. 바꾸려면 여기부터 고친다.

- "주간 리포트 받기" 스위치를 끄면 이메일 주소도 지운다(§5).
- 하루 400통 중 50통은 인증 코드 몫으로 남긴다(§6·§7).
- 인증은 링크가 아니라 6자리 코드로 한다. 메일 링크를 앱 안으로 받는 화면이 따로 필요 없다.
- 보내다 죽으면 한 통이 빠질 수 있게 둔다. 두 번 보내는 것보다 낫다고 봤다(§7).

## 11. 만드는 사람에게 맡기는 것

- 문구와 HTML 모양. 앱의 색과 글꼴 느낌을 따른다.
- 주소 형식 검사의 세부 규칙(간단한 정규식이면 충분하다).
- 일일 작업에서 다시 보내는 시각.
