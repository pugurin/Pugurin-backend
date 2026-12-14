# API 명세서 (Pugurin Backend) — v0.5

부산 부동산 지도 서비스 백엔드 API 명세입니다.
전체 개요·단계별 범위는 [`../AGENTS.md`](../AGENTS.md), 기능 규칙은 [`FEATURE_SPEC.md`](./FEATURE_SPEC.md), 백엔드 구현 규칙은 [`../backend/AGENTS.md`](../backend/AGENTS.md) 참고.

각 섹션 제목의 **[1차]/[2차]/[보류]** 는 구현 단계입니다. 기준 기능명세서는 **v1.5**입니다.

### v0.4 → v0.5 주요 변경 (기능명세서 v1.3~v1.5 반영)
- **거래 흐름 변경:** `거래 희망자 → 소유자` 직거래. 매물(§16)·문의 채팅(§11)을 2차로 옮기고, 매물 등록·문의 응대는 **소유 확인을 마친 일반 사용자(소유자)** 가 한다
- **중개사 API(§9)와 중개사 심사·자격 서류는 보류**. 내용은 재개 대비로 남긴다
- **소유 확인 API 추가(§16.1):** 외부 휴대폰 본인인증 + 등기 조회 대행 API로 자동 대조, 서버에는 결과만 저장. 매물 연장 때 등기 재조회
- **웹 지원:** CORS 허용 목록, 웹 로그인(인가 코드 + HttpOnly 쿠키), 웹도 `X-Device-Id`를 브라우저 단위로 보냄
- 지도에 **매물 레이어**(`layer=listings`) 추가, 매물 상세에 **호가 vs 실거래 비교**·**직거래 안전 안내** 추가
- 단지 시세 추이에 **분기·동네 대체 규칙** 추가, 토지 분석을 **반경 500m → 같은 법정동** 기준으로 변경
- 채팅: 매물 소유자에게만 문의, **차단**, 메시지 **주의 표시(`warnings`)**
- 신고 사유 `not_owner` 추가, **이의제기 API** 추가
- **용어 학습 API** 추가: 로딩 팁, 오늘의 용어, 퀴즈, 내 용어장, 학습 기록. 학습 알림 수신 설정 추가

### v0.5 보충 (로그인·회원가입, docs/AUTH.md)
- §8 구현: 소셜 로그인에 **구글 추가**, **두 단계 가입**(`POST /auth/oauth/{provider}`가 처음 온 사람에게 가입 토큰을 주고 `POST /auth/signup`에서 닉네임·동의를 받음), 동의 항목 `age14` 추가, `/users/me`에 `provider` 추가, 로그아웃·탈퇴는 `204`
- 웹 refresh 쿠키를 `SameSite=Lax`로

### v0.5 보충 (DB 전환 #38)
- **가짜 데이터 폐지:** 샘플 모드를 없앴다. 실데이터가 없으면 `503 DATA_NOT_READY`, `X-Data-Mode`는 `real|none`
- 전세·월세 **갱신 계약 기본 제외** 구현: 지도·거래 목록·단지 거래 이력·통계·분석에 `include_renewals`(기본 false) 추가, 거래 필드에 `is_renewal` 추가, `meta.method`에 `, 갱신 계약 제외` 표시

- **경매·공매 조회 추가:** `GET /auctions`, `GET /auctions/{id}` (6.1장). 데이터는 DB에만 있고, 동기화 전에는 `503 DATA_NOT_READY`
- **주변 학교·병원 추가:** `GET /nearby`, `GET /complexes/{id}/nearby`, `GET /schools`, `GET /hospitals` (6.2장)
- **단지 주변 지하철역·버스정류장 추가:** `GET /complexes/{id}/stations` (6.5.2장). 지하철 1km(카카오)·버스 500m(ODsay), 최대 3개씩 직선거리순, 한쪽 실패는 `null`, 둘 다 실패는 `503`
- **초등학교 통학구역(학구도) 추가:** `GET /schools/{school_id}/zone`, 주변 요약의 `schools.assigned_elementary` (6.2장)
- **정비사업 구역 추가:** `GET /redevelopments`, `GET /redevelopments/{id}` (6.3장). 동기화 전에는 `503 DATA_NOT_READY`
- **관심 단지·경매 물건을 회원 계정으로(10장):** 관심 API는 모두 로그인(access token)이 필요하다. 기기 단위(`X-Device-Id`) 목록은 계정으로 옮기지 않고 버렸다(결정, 마이그레이션 0015)
- **같은 평형 평균가 추가:**
  - 지도 단지 마커에 `typical`(거래가 가장 많은 평형과 그 평균가, 2장) 추가. `latest`는 그대로
  - 경매 목록·상세에 `recent_trade_avg_price`(같은 평형 최근 12개월 평균가), `recent_trade_supply_area_pyeong` 추가. `sort=recent_trade_discount`는 최근 1건 대신 평균가와 비교한다 (6.1장)

### v0.4 보충 (1차 mock 구현 중 확인)
- MapLibre 줌 → 표준 줌 변환 규칙(`Math.floor(zoom + 1)`), 줌별 `level` 기본 임계치(12 / 14) 명시
- `/map/markers` 필터 조합 검증 규칙 명시, 토지의 줌 14 이상 동작 명시
- `price_per_pyeong`은 매매만 채움
- 실데이터 연동: 세대수·공급면적·전·월세 `trade_method`는 원천에 없어 `null`이 될 수 있음. 토지는 지분거래·지목 '도로'를 집계에서 제외

### v0.3 → v0.4 주요 변경 (프론트 피드백 반영)
- 지도 마커 `latest`에 `deposit`, `monthly_rent`, `supply_area_pyeong` 추가 — 전·월세 마커 빈칸 문제 해결
- 구·동 집계 마커의 대표값을 거래유형별로 정의 (`summary`)
- 면적 필드·필터 이름을 **전용면적 기준임이 드러나게** 변경 (`area_pyeong` → `exclusive_area_pyeong`)
- `zoom` 기준을 표준 웹 메르카토르 줌으로 명시
- 토지 응답에 필지 경계 `geometry`(GeoJSON) 추가
- 필지 없음(도로·바다·하천)·부산 밖 클릭을 **200 + `data: null` + `meta.unavailable_reason`** 으로 통일
- `zoning` 객체 → `zonings` 배열 (한 필지가 여러 용도지역에 걸치는 경우, 면적 비율 포함)
- `glossary_term_ids` 목록 → 필드명 기준 `glossary` 맵
- 용어 해설에 `category`, `is_popular`, `display_order` 추가
- 검색 결과에 지역 `bbox` 추가

### v0.2 → v0.3 주요 변경
- 지도 조회를 **단지·건물 단위 마커 + 줌별 집계** 단일 엔드포인트(`/map/markers`)로 통합
- **단지(Complexes)**, **검색**, **분석** API 추가
- 토지이용 캐시 키를 좌표 → **PNU**로 변경, **토지특성(공시지가 등)** 추가, 건폐율·용적률은 조례 기준 산출
- 실거래가 **해제거래·거래유형·위치정밀도·데이터 기준일** 반영, 통계는 **중위값**
- 모든 면적 응답에 **평 환산값** 추가
- 인증을 **카카오·네이버 소셜 로그인**으로 전환 (이메일/비밀번호 제거)
- 중개사 가입 순환 의존 해소: **buyer 가입 → 로그인 → 서류 업로드 → 중개사 승격 신청**, 자동 검증 우선
- 채팅: 구매자↔중개사만, WS **최초 프레임 인증**, **REST 전송 폴백 + client_message_id 멱등**, 방 중복 생성 방지
- 매물 등록에 **공인중개사법 표시·광고 명시사항** 필수화 (3차로 이동)
- 삭제: 자체 광고 API, `/glossary/related`, `/chat/rooms/{id}/report`(→ `/reports`로 통합), 서버측 최근 본 매물, 공개 헬스체크의 상세 상태
- Rate limit을 IP 기준 → **디바이스/사용자 기준**으로 변경, 한도 상향
- 관심지역 코드를 **법정동**으로 통일, 관심**단지** 추가
- 탈퇴·마케팅 수신동의를 개인정보보호법·정보통신망법 기준으로 재정의

---

## 0. 공통 규약

**Base URL**: `/api/v1`

**인증**: `Authorization: Bearer <access_token>` (JWT, exp 30분). refresh token(exp 14일) 전달 방식은 클라이언트에 따라 다르다.
- **앱**: 응답 body로 발급, 앱 보안 저장소에 보관.
- **웹**: `Set-Cookie: refresh_token=...; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=1209600`로 발급하고 body에는 넣지 않는다. access token은 메모리에만 둔다. (⚠️ `SameSite=Lax`: 웹은 같은 출처(`/api` 프록시)로 부르므로 `None`이 필요 없다)
- 클라이언트 구분은 요청 헤더 `X-Client: app|web`(기본 `app`)로 한다.

**공통 헤더**
- 응답 헤더 `X-Data-Mode: real|none` — 실거래 데이터로 응답 중이면 `real`, 아직 데이터가 없으면 `none`. 서버는 가짜 데이터를 내보내지 않는다.
- `X-Device-Id`: 앱 설치 단위 UUID (필수). **웹은 브라우저에서 만든 UUID를 로컬 저장소에 두고 같은 헤더로 보낸다.** 비로그인 rate limit·푸시 토큰 매핑에 사용.
- `X-Client`: `app|web` (선택, 기본 `app`). 로그인·토큰 갱신에서 refresh token 전달 방식을 정한다.
- `If-None-Match`: 공개 조회 API는 `ETag` 지원 → 변경 없으면 `304`.

**CORS (웹)**
- 허용 Origin은 환경변수 목록으로 관리한다. 목록 밖 Origin은 CORS 헤더를 주지 않는다.
- `Access-Control-Allow-Credentials: true` (refresh 쿠키 때문). 허용 헤더: `Authorization, Content-Type, X-Device-Id, X-Client, If-None-Match`
- 쿠키를 쓰는 `/auth/refresh`, `/auth/logout`은 `X-Client: web` 헤더가 있어야 쿠키를 읽는다(사용자 지정 헤더라 사전 요청이 생겨 CSRF를 막는다).
- 구현 현황: CORS 미들웨어는 아직 없다. 지금 웹은 Netlify `/api` 프록시로 같은 출처에서 부른다

**공통 응답 포맷 (성공)**
```json
{ "data": { }, "meta": { } }
```

**공통 에러 포맷**
```json
{ "error": { "code": "RESOURCE_NOT_FOUND", "message": "단지를 찾을 수 없습니다", "field": null } }
```

**표준 에러 코드**

| code | HTTP | 설명 |
|---|---|---|
| `VALIDATION_ERROR` | 400 | 요청 필드 검증 실패 (`field`에 실패한 필드명) |
| `UNAUTHORIZED` | 401 | 토큰 없음/만료 |
| `FORBIDDEN` | 403 | 권한 없음 (예: 남의 매물 수정, 소유 확인 없이 매물 등록, 차단한 상대에게 메시지) |
| `RESOURCE_NOT_FOUND` | 404 | 대상 없음 |
| `CONFLICT` | 409 | 중복·상태 충돌 (예: 같은 부동산·거래유형 매물 중복, 거래완료 매물에 새 문의, 같은 대상 중복 신고) |
| `RATE_LIMITED` | 429 | 요청 과다 (`Retry-After` 헤더 포함). 소유 확인 하루 시도 횟수 초과도 이 코드 |
| `SOURCE_UNAVAILABLE` | 503 | 외부 데이터 소스 장애 (토지 API는 200 + `unavailable_reason`으로 degrade, §5 참고) |
| `DATA_NOT_READY` | 503 | 실거래 데이터가 아직 없음(수집·적재 전). 지도·거래·단지·통계·검색·분석이 이 코드로 답한다. 앱은 "데이터를 준비 중이에요"를 표시 |
| `INTERNAL_ERROR` | 500 | 서버 오류 |

**페이지네이션**
- 목록형: offset 방식. 요청 `page`(기본 1), `page_size`(기본 20, 최대 100) / 응답 `meta`: `{ "page", "page_size", "total", "total_pages" }`
- 채팅 메시지: `before_id` 커서 방식(§11)
- 지도 마커(`/map/markers`): 페이지네이션 없음. 서버가 줌에 맞춰 집계 단위를 골라 개수를 제한한다.

**단위·형식 규약**
- 금액: **원 단위 정수**(int64)
- 면적: `*_m2`(㎡, 소수 2자리) + `*_pyeong`(평, 소수 1자리)을 **항상 함께** 반환
- 면적 이름 규칙: `exclusive_area_*`(전용면적), `supply_area_*`(공급면적, 아파트 평형), `land_area_*`(토지 면적). 이름 없는 `area_*`는 쓰지 않는다
- 좌표: WGS84(EPSG:4326). `bbox`는 `min_lng,min_lat,max_lng,max_lat`
- 도형: GeoJSON (`Polygon` / `MultiPolygon`, 좌표 순서 `[lng, lat]`)
- 줌: **표준 웹 메르카토르 줌 레벨(0~22, 숫자가 클수록 확대)**. 지도 SDK 레벨 체계가 다르면(예: 카카오맵 level) 앱이 변환해서 보낸다. **MapLibre 계열 SDK는 타일 512px 기준이라 줌이 1 작게 나오므로 `Math.floor(zoom + 1)`로 변환한 정수**를 보낸다
- 지역 코드: **법정동 코드**(시군구 5자리 / 법정동 10자리)
- 필지: **PNU** 19자리
- 시각: ISO8601 + 오프셋(`2026-09-29T10:00:00+09:00`), 계약일은 `YYYY-MM-DD`

**거래유형별 가격 필드 의미**

| `deal_type` | `price` | `deposit` | `monthly_rent` |
|---|---|---|---|
| `sale` (매매) | 매매가 | null | null |
| `jeonse` (전세) | null | 보증금 | null |
| `monthly` (월세) | null | 보증금 | 월세 |

- 가격 필터는 `price_*`(매매), `deposit_*`(전·월세), `rent_*`(월세)로 분리한다.
- `property_type=land`는 `deal_type=sale`만 허용 → 그 외 조합은 `VALIDATION_ERROR`.

**데이터 기준일**: 실거래가 관련 응답 `meta`에는 항상 `data_as_of`(마지막 ETL 완료 시각)와 `reporting_lag_notice: true`(최근 30일 거래는 신고 기한으로 누락 가능)를 포함한다.

**Rate limit**
- 비로그인: `X-Device-Id` 기준 분당 300회(웹은 브라우저 UUID 기준) / 로그인: 사용자 기준 분당 600회
- IP 기준 제한은 비정상 트래픽 방어용 상한(분당 3,000회)만 둔다 (모바일 통신사 NAT로 다수 사용자가 IP 공유)
- 초과 시 `429 RATE_LIMITED` + `Retry-After`(초) + `Cache-Control: no-store`
- 1분 고정 구간으로 센다. `Retry-After`는 다음 구간이 시작될 때까지 남은 초
- `/health`는 세지 않는다. `X-Device-Id`가 없거나 UUID가 아니면 기기 한도는 건너뛰고(IP 상한만 적용) 기존대로 `400 VALIDATION_ERROR`
- 구현 현황: 기기·IP 한도 적용 완료. 로그인 사용자 한도는 인증(#16) 이후. 지금은 서버 프로세스 메모리에서 세므로 인스턴스를 여러 개 띄우면 Redis로 옮긴다(#38)

**버전 관리**: URL 프리픽스(`/api/v1`), breaking change는 `/api/v2` 신설.

---

## 1. 헬스체크 [1차]

| Method | Path | 공개 | 설명 |
|---|---|---|---|
| GET | `/health` | 공개 | liveness. `{ "status": "ok" }`만 반환 |
| GET | `/internal/health/ready` | 내부망 전용 | readiness. DB/Redis/어댑터 상태 상세 (외부 노출 금지) |

---

## 2. 지도 (Map) [1차]

지도 화면의 단일 진입점. 줌 레벨에 따라 서버가 집계 단위를 결정한다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/map/markers` | bbox + zoom + 필터 → 집계 또는 단지/필지 마커 |

**쿼리**

| 파라미터 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `bbox` | `min_lng,min_lat,max_lng,max_lat` | ✅ | 지도 뷰포트 |
| `layer` | `transactions\|listings` | - | 기본 `transactions`(실거래). `listings`는 매물 레이어 [2차] |
| `zoom` | int (0~22) | ✅ | 표준 웹 메르카토르 줌 레벨 (§0) |
| `property_type` | `apartment\|officetel\|villa\|land` | ✅ | **단일 선택** (유형 혼합 집계 방지) |
| `deal_type` | `sale\|jeonse\|monthly` | - | 기본 `sale` |
| `period_months` | int (1~60) | - | 기본 12. 최근 N개월 (상한은 기능명세서 §7 #25에서 재검토) |
| `price_min`, `price_max` / `deposit_min`, `deposit_max` / `rent_min`, `rent_max` | 원 | - | 거래유형별 가격 필터 |
| `exclusive_area_pyeong_min`, `exclusive_area_pyeong_max` | 평 | - | **전용면적** 기준 (앱에서 "전용면적" 라벨 표시). 토지는 `land_area_pyeong_min/max` |
| `exclude_direct` | bool | - | 직거래 제외 (기본 false) |
| `include_renewals` | bool | - | 전세·월세 **갱신 계약 포함** (기본 false = 신규 계약만). 매매·토지에는 영향 없음 |

**응답 — 줌에 따라 `level`이 달라진다**
```json
{
  "data": {
    "level": "sigungu | dong | complex",
    "markers": [
      {
        "kind": "region",
        "region_code": "2635010500", "name": "우동",
        "lat": 35.16, "lng": 129.16,
        "transaction_count": 128,
        "summary": { "median_price_per_pyeong": 32000000 }
      },
      {
        "kind": "complex",
        "complex_id": "uuid", "name": "해운대아이파크",
        "lat": 35.15, "lng": 129.14,
        "latest": {
          "deal_type": "sale",
          "price": 1450000000, "deposit": null, "monthly_rent": null,
          "exclusive_area_pyeong": 25.7, "supply_area_pyeong": 34.0,
          "floor": 21, "contract_date": "2026-08-14"
        },
        "typical": {
          "exclusive_area_m2": 84.97, "exclusive_area_pyeong": 25.7, "supply_area_pyeong": 34.0,
          "transaction_count": 9,
          "avg_price": 1412000000, "avg_deposit": null, "avg_monthly_rent": null
        },
        "transaction_count": 21
      },
      {
        "kind": "parcel",
        "transaction_id": "uuid", "pnu": "2635010500100010000",
        "lat": 35.17, "lng": 129.17,
        "latest": {
          "deal_type": "sale", "price": 380000000,
          "land_area_pyeong": 120.5, "contract_date": "2026-07-02"
        }
      }
    ]
  },
  "meta": { "data_as_of": "2026-09-29T04:00:00+09:00", "reporting_lag_notice": true }
}
```

**`latest` 필드 규칙**
- 가격 필드는 §0 "거래유형별 가격 필드 의미" 표를 따른다. 전세는 `deposit`, 월세는 `deposit` + `monthly_rent`가 채워지고 `price`는 null
- `supply_area_pyeong`(공급 평형, "34평")은 아파트만, 산출 불가 시 null. 앱은 `supply_area_pyeong`이 있으면 우선 표시하고 없으면 `exclusive_area_pyeong`을 "전용 25.7평"으로 표시

**`typical` (단지 마커의 대표 평형) 규칙**
- 마커와 **같은 필터**(거래유형·기간·가격·면적·직거래·갱신 조건)에 맞는 그 단지 거래를 평형(전용면적을 반올림한 ㎡, 84.5~85.49㎡는 85)으로 묶어 **거래가 가장 많은 평형**을 고른다
  - 건수가 같으면 마지막 거래일이 더 최근인 평형, 그것도 같으면 작은 평형
- `transaction_count`: 그 평형의 거래 수(마커 `transaction_count`보다 작거나 같다)
- 평균은 그 평형 거래의 산술 평균, 원 단위 반올림. 매매는 `avg_price`, 전세는 `avg_deposit`, 월세는 `avg_deposit` + `avg_monthly_rent`만 채우고 나머지는 null
- `exclusive_area_m2`: 그 평형의 대표 전용면적(단지 평형 표의 값). 평형 표에 없으면 묶음 값(예: 85.0)
- `supply_area_pyeong`: 건축물대장으로 채운 그 평형의 공급 평형. 아직 못 채운 단지는 null. 앱은 `latest`와 같은 규칙으로 공급 평형을 우선 표시하고 없으면 "전용 25.7평"
- 면적이 없는 거래만 있으면 `typical`은 null

**`summary` (구·동 집계 마커 대표값) — 요청 `deal_type`에 따라 달라진다**

| `deal_type` | `summary` 필드 | 의미 |
|---|---|---|
| `sale` | `median_price_per_pyeong` | 매매가 ÷ 전용 평 의 중위값 |
| `jeonse` | `median_deposit_per_pyeong` | 전세 보증금 ÷ 전용 평 의 중위값 |
| `monthly` | `median_deposit`, `median_monthly_rent` | 보증금·월세 각각의 **절대 금액** 중위값 (보증금 조건이 제각각이라 평당 환산하지 않음) |

- 토지(`land`)의 `median_price_per_pyeong`은 토지 면적 기준
- 해제거래는 항상 제외
- 토지 중 지번 비공개 거래(`location_precision=dong`)는 `parcel` 마커로 내리지 않고 `region` 집계에만 포함
- 서버는 한 응답의 마커 수를 최대 500개로 제한하며, 초과 시 한 단계 상위 레벨로 집계
- `level`은 서버가 줌으로 정한다. 기본 임계치는 **줌 12 미만 `sigungu` / 12~13 `dong` / 14 이상 `complex`** (설정값, 정책 #4 확정 전 기본값)
- 토지는 줌 14 이상에서도 `dong` 집계 마커를 유지하고 공개된 필지 거래만 `parcel` 마커로 더한다 (응답 `level`은 `complex`)
- 직거래 거래는 기본으로 대표값에 포함한다(`exclude_direct=false`). 기본값은 기능명세서 §7 #23에서 재검토
- 가격·면적 필터는 거래유형·매물유형에 맞는 것만 허용한다. 맞지 않으면 `400 VALIDATION_ERROR` (예: 전세에 `price_min`, 토지에 `exclusive_area_pyeong_min`, `*_min > *_max`)

**매물 레이어 (`layer=listings`) [2차]**
- 같은 엔드포인트, 같은 `level` 규칙. 대상은 게시 중(`active`, `reserved`) 매물만
- `period_months`, `exclude_direct`는 쓰지 않는다(보내면 `400`)
- 단지·필지 단계 마커는 `kind: "listing"`으로 내려가고 **호가**를 담는다. 구·동 단계는 `kind: "region"`에 `listing_count`와 호가 중위값을 담는다
```json
{
  "kind": "listing",
  "listing_id": "uuid", "complex_id": "uuid|null",
  "lat": 35.15, "lng": 129.14,
  "asking": {
    "deal_type": "sale", "price": 1500000000, "deposit": null, "monthly_rent": null,
    "exclusive_area_pyeong": 25.7, "supply_area_pyeong": 34.0
  },
  "status": "active"
}
```
- 앱은 두 레이어를 따로 조회해 겹쳐 그리고, 위쪽 토글로 켜고 끈다(기본: 실거래만)

---

## 3. 검색 (Search) [1차]

| Method | Path | 설명 |
|---|---|---|
| GET | `/search?q=&limit=` | 동네(구·법정동)·지하철역·학교·단지명·주소(도로명/지번) 통합 검색 |

- `q`는 공백을 뺀 2자 이상(아니면 `400`, `field: q`). 결과 최대 `limit`(기본 10, 1~30)
- 단지·법정동·학교는 자체 DB, 지하철역은 카카오 로컬 키워드 검색(지하철역 분류, 부산 범위), 주소는 지오코딩(카카오 로컬) 어댑터
- 부산 밖 결과는 제외
- **정렬**: **동네(구·법정동)는 항상 맨 위**다(동네끼리는 점수 순). 나머지는 검색어와 이름이 정확히 같으면 → 앞부분이 같으면 → 일부가 포함되면 → 단지 주소에만 포함되면 순이고, 점수가 같으면 역 → 학교 → 단지 → 주소 순, 단지끼리는 거래가 많은 순이다. 띄어쓰기·특수문자는 무시한다(`해운대 아이파크` = `해운대아이파크`)
- **역**: 노선마다 따로 나온다(`서면역 1호선`, `서면역 2호선`). 역 이름 끝의 "역"은 있어도 없어도 같다(`서면` = `서면역`). 카카오 REST 키가 없거나 호출이 실패하면 역 결과만 빠진다. 같은 검색어는 서버 메모리에 기억해 다시 부르지 않는다
- **학교**: 운영 중이고 위치가 있는 학교만. 이름의 띄어쓰기는 무시한다(`해운대초` → `해운대초등학교`). `school`에 `/schools`와 같은 학교 정보 전체가 들어 있어 앱이 학교 시트를 바로 연다
- 법정동은 이름뿐 아니라 `해운대구 우동`, `해운대구우동`처럼 구와 함께 써도 찾는다. 시군구 이름은 `region_level: sigungu`로 나온다
- **주소 검색은 검색어에 숫자가 있을 때만** 외부 지오코딩을 호출한다(호출 한도 절약). 카카오 REST 키가 없거나 호출이 실패하면 주소 결과만 빠지고 나머지는 정상으로 응답한다. 이미 단지로 나온 주소는 반복하지 않는다
- 주소 결과의 `pnu`는 지번을 특정하지 못하면 `null`이다

**응답**
```json
{
  "data": [
    {
      "type": "region", "region_level": "sigungu|dong",
      "region_code": "2635010500", "name": "해운대구 우동",
      "lat": 35.16, "lng": 129.16,
      "bbox": [129.145, 35.155, 129.180, 35.175]
    },
    {
      "type": "station", "station_id": "21160803", "name": "해운대역 2호선", "line": "부산도시철도 2호선",
      "address": "부산 해운대구 해운대로 지하 626", "lat": 35.1636, "lng": 129.1588
    },
    {
      "type": "school", "name": "해운대초등학교", "address": "부산광역시 해운대구 …", "lat": 35.16, "lng": 129.16,
      "school": { "id": "7241234", "name": "해운대초등학교", "level": "elementary", "…": "/schools 항목과 같음" }
    },
    { "type": "complex", "complex_id": "uuid", "name": "해운대아이파크", "address": "부산 해운대구 우동 1407", "lat": 35.15, "lng": 129.14 },
    { "type": "address", "pnu": "2635010500114070000", "address": "부산 해운대구 우동 1407", "lat": 35.15, "lng": 129.14 }
  ]
}
```

**결과를 눌렀을 때 앱 동작**

| `type` | 지도 이동 | 이후 동작 |
|---|---|---|
| `region` | `bbox`에 맞춰 fit (줌은 SDK가 계산) | 해당 영역으로 `/map/markers` 재조회 |
| `station` | `lat/lng` 중심, 동네가 보이는 줌 | 지도 이동만 |
| `school` | `lat/lng` 중심 | 학교 시트 열기(`school` 그대로 사용) |
| `complex` | `lat/lng` 중심, 단지 마커가 보이는 줌 | 단지 시트 열기 (`/complexes/{id}`) |
| `address` | `lat/lng` 중심, 필지가 보이는 줌 | 토지 정보 공급처가 생긴 뒤에만 토지 시트 열기 (`/parcels/{pnu}`). 지금은 지도 이동만 |

- `bbox`는 `[min_lng, min_lat, max_lng, max_lat]`. 법정동 경계 데이터가 없어서 **그 지역 단지 위치의 범위에 약 300m 여백을 준 근사값**이다(단지가 없거나 좁으면 중심점 기준 최소 크기). 시군구는 소속 법정동 `bbox`를 합친 값
- 점 결과(`station`, `school`, `complex`, `address`)의 줌은 지도 SDK마다 체계가 달라 서버가 정하지 않는다. 앱이 고정값을 쓴다

---

## 4. 단지·실거래가 (Complexes & Transactions) [1차]

공공데이터 기반, 읽기 전용, 로그인 불필요.

| Method | Path | 설명 |
|---|---|---|
| GET | `/complexes/{id}` | 단지/건물 정보 |
| GET | `/complexes/{id}/transactions` | 단지 거래 이력 (offset 페이지네이션) |
| GET | `/complexes/{id}/stats` | 단지 평형별 시세 추이 |
| GET | `/transactions` | 목록 화면용 거래 리스트 (bbox 또는 region_code, 페이지네이션) |
| GET | `/transactions/{id}` | 거래 단건 상세 |
| GET | `/stats/regions/{region_code}` | 구·동 단위 통계 |

**`GET /complexes/{id}` 응답**
```json
{
  "id": "uuid", "property_type": "apartment", "name": "해운대아이파크",
  "address": "부산 해운대구 우동 1407", "region_code": "2635010500", "pnu": "2635010500114070000",
  "lat": 35.15, "lng": 129.14, "build_year": 2011, "household_count": 1631,
  "area_types": [
    { "exclusive_area_m2": 84.97, "exclusive_area_pyeong": 25.7, "supply_area_pyeong": 34.0 }
  ]
}
```
- `supply_area_pyeong`(공급 평형)은 건축물대장 기반, 산출 불가 시 `null` (사용자가 흔히 말하는 "34평"은 공급면적 기준)
  - **아파트만** 채운다. 공급면적 = 전용 + 주거공용(계단·승강기·복도·벽체). 지하주차장·관리사무소 같은 기타공용은 넣지 않는다
  - 건축물대장 기준이라 분양 광고의 평형과 1평 안팎 다를 수 있다. 같은 평형에 A·B 타입이 있으면 세대가 많은 쪽 값이다
  - worker가 하루 호출 한도 안에서 나눠 채운다(부산 아파트 전체가 차는 데 약 2일). 옛 대장처럼 주거공용이 제대로 안 적힌 평형은 계속 `null`이다
- 실거래가 공공데이터에는 **세대수가 없다**. `household_count`는 지금 `null`이다(한 필지에 단지가 여럿이면 건축물대장이 필지 전체 세대수를 줘서 쓰지 않는다). 좌표를 못 찾은 단지는 `pnu`도 `null`이고, `build_year`도 원천에 없으면 `null`이다. 앱은 `null`을 처리해야 한다

**거래 1건 필드** (`/transactions`, `/complexes/{id}/transactions` 공통)

`id, property_type, deal_type, complex_id(nullable), complex_name(nullable, 단지 거래면 단지명), address, region_code, jibun(nullable), pnu(nullable), location_precision(parcel|dong), lat, lng, price, deposit, monthly_rent, exclusive_area_m2, exclusive_area_pyeong, price_per_pyeong, floor, contract_date, build_year, trade_method(broker|direct, 전·월세는 원천이 구분을 주지 않아 null), is_cancelled, cancelled_at, is_renewal`

- `is_renewal`: 전세·월세 **갱신 계약**이면 `true`(원천 `contractType='갱신'`). 매매는 항상 `false`

- `price_per_pyeong`은 매매(`sale`)만 채우고 전·월세는 null
- `/transactions`는 기본 해제거래 제외, `include_cancelled=true`일 때만 포함(해제 표시 필수)
- 정렬 `sort`: `contract_date_desc`(기본) `|price_asc|price_desc`
- `bbox`와 `region_code` 둘 다 없으면 `400 VALIDATION_ERROR`(`field: bbox`). 둘 다 주면 둘 다 만족하는 거래만 나온다
- `region_code`는 시군구 5자리 또는 법정동 10자리이며, 시군구 코드는 그 아래 모든 법정동을 포함한다. 형식이 맞지 않으면 `400`(`field: region_code`)
- **`/map/markers`와 같은 필터**를 쓴다: `property_type`(필수), `deal_type`, `period_months`(기본 12), `price_*`·`deposit_*`·`rent_*`, `exclusive_area_pyeong_*`·`land_area_pyeong_*`, `exclude_direct`, `include_renewals`. 같은 필터를 주면 **목록 `meta.total`이 지도 마커의 `transaction_count`와 같다**
- 전·월세에서 `sort=price_*`는 보증금 기준이다. `page_size`는 최대 100
- 목록 `meta`에는 `data_as_of`, `reporting_lag_notice`와 `page`, `page_size`, `total`, `total_pages`가 들어간다
- `/complexes/{id}/transactions`도 갱신 계약을 기본으로 빼고 `include_renewals=true`면 넣는다
- `GET /transactions/{id}`는 해제된 거래·갱신 계약도 조회한다(`is_cancelled: true`). 없으면 `404`, UUID 형식이 아니면 `400`(`field: transaction_id`)

**`GET /complexes/{id}/stats`, `GET /stats/regions/{region_code}` 쿼리**: `property_type`(단일, 필수), `deal_type`, `period_months`(기본 36), `exclude_direct`, `include_renewals`
```json
{
  "data": {
    "median_price_per_pyeong": 38500000,
    "transaction_count": 142,
    "trend": [ { "month": "2026-01", "median_price_per_pyeong": 37800000, "count": 11 } ]
  },
  "meta": { "data_as_of": "...", "reporting_lag_notice": true, "method": "median, 해제거래 제외" }
}
```
- 통계는 **중위값**. 월별 표본 3건 미만인 달은 `median_price_per_pyeong: null`(건수 `count`는 그대로 내린다)
- **지표 이름은 `deal_type`을 따른다**: `sale` → `median_price_per_pyeong`, `jeonse` → `median_deposit_per_pyeong`, `monthly` → `median_deposit` + `median_monthly_rent`(절대 금액). 최상위와 `trend` 각 항목에 같은 이름이 쓰인다
- `trend`는 **기간 안의 모든 달**을 오래된 달부터 하나씩 내린다(거래가 없는 달은 `count: 0`, 값 `null`). 기간은 **달 단위**이고 데이터 기준월로 끝난다(`period_months=3`, 기준월 10월 → 8·9·10월). 최상위 값과 `transaction_count`는 이 기간 전체 기준이며 월 표본 3건 미만 규칙을 적용하지 않는다
- **마지막 달은 신고 지연으로 거래가 덜 모여 값이 튈 수 있다**(`reporting_lag_notice`). 앱은 그래프에서 마지막 달을 흐리게 표시하는 것을 권한다
- `/complexes/{id}/stats` 응답에는 `area_types`가 추가된다. 단지의 **평형(전용면적)별** `exclusive_area_m2`, `exclusive_area_pyeong`, `supply_area_pyeong`, `transaction_count`, 지표, `trend`이며 기간 안에 거래가 있는 평형만 전용면적 순으로 나온다. 같은 평형은 전용면적을 반올림한 정수(㎡)로 묶는다
- `property_type`이 단지의 유형과 다르면 `400`(`field: property_type`), 토지는 `deal_type=sale`만 허용(`400`, `field: deal_type`), 모르는 단지·지역은 `404`, `region_code`는 5자리 또는 10자리 숫자가 아니면 `400`
- `meta.method`: `중위값, 해제거래 제외` (`exclude_direct=true`면 `, 직거래 제외`, 전세·월세에서 `include_renewals=false`(기본)면 `, 갱신 계약 제외` 추가). 토지는 지분거래·지목 '도로'가 이미 제외되어 있다
- **갱신 계약 (`docs/ERD.md` 3.6):** 전세·월세는 **갱신 계약을 기본 제외**(신규 계약만)하고 `include_renewals=true`로 포함한다. 인상률 5% 상한 때문에 갱신 계약은 현재 시세를 반영하지 않는다. 지도 마커·거래 목록·통계·분석에 같은 기본값을 적용한다
- **거래가 적은 단지 대체 규칙** (`/complexes/{id}/stats`만, v0.5 추가 — 미구현)
  - 기간 중 값이 있는(월 표본 3건 이상) 달이 절반 미만이면 **분기 단위**로 다시 계산한다 → `meta.granularity: "quarter"`, `trend[].month` 대신 `trend[].quarter: "2026-Q1"`. 분기에도 표본 3건 미만 규칙을 적용한다
  - 분기로도 절반 미만이면 단지 대신 **소속 법정동·같은 유형** 추이를 준다 → `meta.fallback: { "type": "region", "region_code": "2635010500", "name": "우동" }`. 앱은 "이 단지는 거래가 적어 동네 추이를 보여드려요"를 표시한다
  - 대체하지 않았으면 `meta.granularity: "month"`, `meta.fallback: null`
  - 대체는 최상위 `trend`에만 적용한다. 최상위 값·`transaction_count`·`area_types`는 단지 기준 그대로 둔다

---

## 5. 토지 (Parcels: 토지이용계획·토지특성) [1차]

> **현재 상태:** VWorld를 쓰지 않기로 해서 토지이용계획·토지특성·필지 경계·좌표 → PNU 변환의 **공급처가 없다.** 공급처가 정해지기 전까지 두 엔드포인트는 항상 `200 + data: null + unavailable_reason: source_unavailable`을 준다. 1차 토지 범위는 기능명세서 §7 #1에서 결정한다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/parcels/lookup?lat=&lng=` | 좌표 → PNU 변환 후 §5 상세와 동일 응답 |
| GET | `/parcels/{pnu}` | 필지 상세 (토지이용계획 + 토지특성) |

**응답**
```json
{
  "data": {
    "pnu": "2635010500114070000",
    "jibun_address": "부산 해운대구 우동 1407",
    "land_category": "대",
    "land_area_m2": 1520.3, "land_area_pyeong": 459.9,
    "official_land_price_per_m2": 5120000,
    "official_land_price_year": 2026,
    "road_side": "중로한면",
    "shape": "가로장방형",
    "geometry": {
      "type": "Polygon",
      "coordinates": [[[129.1401, 35.1502], [129.1409, 35.1502], [129.1409, 35.1509], [129.1401, 35.1509], [129.1401, 35.1502]]]
    },
    "zonings": [
      {
        "zone_type": "제2종일반주거지역",
        "area_ratio": 0.8,
        "inclusion": "포함",
        "max_building_coverage_ratio": 60,
        "max_floor_area_ratio": 250
      },
      {
        "zone_type": "일반상업지역",
        "area_ratio": 0.2,
        "inclusion": "저촉",
        "max_building_coverage_ratio": 80,
        "max_floor_area_ratio": 1000
      }
    ],
    "ratio_source": "부산광역시 도시계획 조례",
    "restrictions": [
      {
        "name": "가축사육제한구역",
        "plain_explanation": "소·돼지 등 가축을 키우는 시설을 지을 수 없어요.",
        "glossary_term_id": "uuid|null"
      }
    ],
    "glossary": {
      "land_category": "uuid(지목)",
      "official_land_price_per_m2": "uuid(공시지가)",
      "road_side": "uuid(도로접면)",
      "zone_type": "uuid(용도지역)",
      "max_building_coverage_ratio": "uuid(건폐율)",
      "max_floor_area_ratio": "uuid(용적률)"
    }
  },
  "meta": { "cached_at": "2026-09-20T10:00:00+09:00", "unavailable_reason": null }
}
```

**필드 규칙**
- `geometry`: 필지 경계 GeoJSON. 앱은 이 도형으로 선택한 필지를 하이라이트한다 (앱에 별도 키 불필요). 연속지적도 기준, 앱 표시용으로 단순화(오차 0.5m 이내)
- `zonings`: 한 필지가 여러 용도지역에 걸칠 수 있으므로 **배열**. `area_ratio` 내림차순 정렬, 합계 1.0
  - `area_ratio`는 필지 도형과 용도지역 도형의 교차 면적으로 서버가 계산. 계산 불가 시 null
  - `inclusion`: 토지이용계획의 `포함|저촉|접합` 구분 그대로
  - 건폐율·용적률 한도는 외부 API가 아니라 **조례 매핑 테이블**에서 용도지역별로 산출
- `glossary`: **응답 필드명 → 용어 ID** 맵. 앱은 키에 해당하는 항목 옆에 (?) 아이콘을 단다. 용어가 없는 필드는 키 자체를 생략
- `restrictions[].glossary_term_id`: 규제 항목별 용어 ID (없으면 null). `plain_explanation`은 40~50대가 이해할 수 있는 한 문장, 해설 사전은 서버가 관리
- 캐시 키 **PNU**, TTL 30일

**정보를 줄 수 없는 경우 — 모두 HTTP 200 + `data: null`**

사용자가 도로·바다를 누르는 건 정상 동작이므로 에러로 취급하지 않는다. 앱은 `unavailable_reason`에 따라 문구만 바꿔 보여준다.

| `meta.unavailable_reason` | 상황 | 앱 문구 예시 |
|---|---|---|
| `no_parcel` | 도로·바다·하천 등 필지가 없는 곳 | "이곳은 토지 정보가 없어요" |
| `out_of_service_area` | 부산 밖 | "부산 지역만 지원해요" |
| `source_unavailable` | 캐시 미스 + 외부 소스 장애, 또는 토지 정보 공급처 미구성 | "토지 정보를 잠시 불러올 수 없어요" |

- 잘못된 형식의 좌표(범위 밖 위경도, 숫자 아님)나 PNU(19자리 아님)만 `400 VALIDATION_ERROR`
- 형식은 맞지만 존재하지 않는 PNU → `200 + no_parcel`

---

## 6. 분석 (Analysis) [1차]

실거래 추이와 토지 규제를 한 화면에서 보는 요약. **투자 권유·예측 문구는 포함하지 않는다.**

| Method | Path | 설명 |
|---|---|---|
| GET | `/analysis/complexes/{id}` | 단지 시세 추이 + 소속 법정동 추이 비교 + 필지 용도지역 요약 |
| GET | `/analysis/parcels/{pnu}` | 필지 토지특성 + **같은 법정동·같은 지목** 토지 거래 중위 평단가 추이 + 규제 요약 |

- `/analysis/complexes/{id}`의 용도지역 요약(`zonings`)은 토지 정보 공급처가 없으면 `null`이고, 추이 비교만 준다
- `/analysis/parcels/{pnu}`는 공급처가 없으면 §5와 같이 `source_unavailable`. 그 경우 동 단위 토지 추이는 `/stats/regions/{region_code}?property_type=land`로 본다
- **동 단위인 이유:** 토지 거래는 지번이 100% 가려져 법정동 중심점 좌표밖에 없어 반경 기준 비교가 불가능하다

**`GET /analysis/complexes/{id}` 쿼리**: `deal_type`(기본 `sale`), `period_months`(1~60, 기본 36), `exclude_direct`(기본 false), `include_renewals`(기본 false). 매물 유형은 단지의 유형을 따른다.

**`GET /analysis/complexes/{id}` 응답**
```json
{
  "data": {
    "complex": { "id": "uuid", "name": "동신", "property_type": "apartment", "region_code": "2635010700" },
    "region": { "region_code": "2635010700", "name": "해운대구 좌동" },
    "complex_stats": {
      "transaction_count": 14, "median_price_per_pyeong": 15800000,
      "trend": [ { "month": "2026-01", "count": 2, "median_price_per_pyeong": null } ]
    },
    "region_stats": {
      "transaction_count": 1150, "median_price_per_pyeong": 15500000,
      "trend": [ { "month": "2026-01", "count": 96, "median_price_per_pyeong": 15200000 } ]
    },
    "comparison": {
      "metric": "median_price_per_pyeong",
      "complex_value": 15800000, "region_value": 15500000,
      "difference_percent": 1.9,
      "summary": "이 단지의 평당 매매가 중위값은 좌동 아파트 전체보다 2% 높아요."
    },
    "zonings": null,
    "disclaimer": "참고용 통계이며 실제 시세와 거래 조건은 공인중개사에게 확인이 필요합니다."
  },
  "meta": {
    "data_as_of": "...", "method": "중위값, 해제거래 제외",
    "zoning_unavailable_reason": "source_unavailable"
  }
}
```
- `complex_stats`·`region_stats`는 `/complexes/{id}/stats`, `/stats/regions/{region_code}`의 전체(overall) 값과 **같은 숫자**다. 거래유형별 지표 필드는 §4 통계와 같다
- `region`은 단지가 속한 **법정동**, 같은 매물 유형끼리만 비교한다
- `comparison`
  - 매매는 평당 매매가, 전세는 평당 보증금으로 비교한다
  - **월세는 `null`** — 보증금 조건이 제각각이라 한 숫자로 비교하지 않는다(추이는 제공)
  - 어느 한쪽이라도 기간 내 거래가 없거나 중위값이 없으면 `null`
  - `summary`는 차이가 1% 미만이면 "비슷해요", 아니면 "N% 높아요/낮아요". 예측·권유 문구는 쓰지 않는다
- `zonings`: 단지 필지(`pnu`)의 용도지역(§5와 같은 형식). 받을 수 없으면 `null`이고 `meta.zoning_unavailable_reason`에 이유
  - `no_pnu`(단지 필지번호 없음) / `no_parcel` / `out_of_service_area` / `source_unavailable`(토지 정보 공급처 없음 — 현재 실데이터 모드)
- 없는 단지 → `404 RESOURCE_NOT_FOUND`

**`GET /analysis/parcels/{pnu}` 응답 (요약)**
```json
{
  "data": {
    "parcel": {
      "pnu": "...", "land_category": "대", "official_land_price_per_m2": 5120000,
      "zonings": [ { "zone_type": "제2종일반주거지역", "area_ratio": 1.0, "max_building_coverage_ratio": 60, "max_floor_area_ratio": 250 } ]
    },
    "dong_land_trend": {
      "region_code": "2635010500", "region_name": "우동", "land_category": "대",
      "transaction_count": 18,
      "trend": [ { "year": 2025, "median_price_per_pyeong": 9800000, "count": 7 } ]
    },
    "buildable_summary": "대지 460평 기준 건축면적 최대 약 276평, 연면적 최대 약 1,150평 (조례 한도 기준 단순 계산)",
    "disclaimer": "참고용 정보이며 실제 건축 가능 여부는 관할 구청 확인이 필요합니다."
  },
  "meta": { "data_as_of": "..." }
}
```
- 용도지역이 여러 개면 `buildable_summary`는 `area_ratio` **가중평균**으로 단순 계산한다. 국토계획법 제84조(걸친 부분이 작을 때 과반 용도지역 적용 등) 예외는 반영하지 않으며, 이 경우 문구에 "여러 용도지역에 걸친 필지로 실제와 다를 수 있음"을 덧붙인다
- `area_ratio`가 null인 용도지역이 있으면 `buildable_summary`는 null
- `dong_land_trend`는 지분거래·지목 '도로'를 제외한다(v0.4 구현 기본값, 기능명세서 §7 #24에서 확정). 연도별 `count`를 함께 준다

---

### 6.1 경매·공매 (Auctions) [추가]

부산 법원 경매·공매 진행 물건. 원천은 경매마당 API(대법원 법원경매정보·온비드)이고 worker가 매일 04시 이후 동기화한다.
**화면에 출처 `meta.source_attribution`("대법원 법원경매정보")을 표시해야 한다.** 개인정보(당사자·임차인·응찰자 이름 등)는 저장하지도 내려보내지도 않는다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/auctions` | 목록. 지도 화면(bbox) 또는 단지(complex_id)로 거른다 |
| GET | `/auctions/{id}` | 상세. 목록 필드 + 기일 이력·매각 결과 |

**`GET /auctions` 쿼리**

| 이름 | 기본 | 설명 |
|---|---|---|
| `bbox` | - | `min_lng,min_lat,max_lng,max_lat`. 지도 화면 안의 물건 |
| `complex_id` | - | 이 단지와 **같은 필지(PNU)**의 물건. 단지 상세의 "경매 진행 중" 표시에 쓴다 |
| `source` | 둘 다 | `court`(법원 경매) / `public`(공매) |
| `property_group` | 전부 | 쉼표 구분: `apartment,officetel,villa,land,other`. 물건용도 원문을 묶은 것(단독·다가구·상가·공장 등은 `other`) |
| `include_closed` | `false` | 진행 목록에서 빠진(매각·취하 등으로 끝난) 물건도 포함 |
| `exclude_share` | `false` | 지분 매각 물건 제외 |
| `sort` | `sale_date` | `sale_date`(매각기일 빠른 순, 공매는 입찰 마감일) · `min_price_ratio`(감정가 대비 최저가 낮은 순) · `min_price`(최저가 낮은 순) · `recent_trade_discount`(같은 평형 최근 12개월 평균가 대비 많이 싼 순 = 최저가 ÷ `recent_trade_avg_price`가 작은 순, 비교 거래가 없는 물건은 뒤) |
| `page`, `page_size` | 1, 100 | `page_size` 최대 500 |

같은 값이면 `id` 순이다.

**응답 (목록 항목)**
```json
{
  "data": [{
    "id": "CA-41-2024-104630-1",
    "source": "court",
    "case_no": "2024타경104630",
    "court_name": "부산지방법원 동부지원",
    "title": null,
    "usage": "오피스텔(주거)",
    "property_group": "officetel",
    "address": "부산광역시 해운대구 해운대로 602, 9층904호 (우동,해피투모로우마린)",
    "lat": 35.16, "lng": 129.16, "location_precise": true,
    "complex_id": null,
    "appraisal_price": 334000000,
    "min_price": 9435000,
    "min_price_ratio": 3,
    "deposit": 943500,
    "fail_count": 10,
    "sale_date": "2026-10-27",
    "bid_start_at": null, "bid_end_at": null,
    "land_area_m2": 7.79, "land_area_pyeong": 2.4,
    "building_area_m2": 56.55, "building_area_pyeong": 17.1,
    "is_share": false,
    "status": "진행",
    "is_closed": false,
    "recent_trade_price": 262000000,
    "recent_trade_date": "2026-01-16",
    "recent_trade_area_m2": 56.5488,
    "recent_trade_count": 1,
    "recent_trade_avg_price": 262000000,
    "recent_trade_supply_area_pyeong": null
  }],
  "meta": {
    "data_as_of": "2026-11-02T04:30:00+09:00",
    "reporting_lag_notice": false,
    "source_attribution": "대법원 법원경매정보",
    "source_url": "https://www.courtauction.go.kr/",
    "page": 1, "page_size": 100, "total": 3856, "total_pages": 39
  }
}
```
- `min_price_ratio`: 최저가 ÷ 감정가(%, 반올림). 유찰될수록 내려간다. 감정가 대비 할인율은 `100 - min_price_ratio`
- `building_area_m2`는 **전용면적**이다(운영 데이터에서 아파트·오피스텔의 95% 이상이 단지 평형과 0.5㎡ 안에서 일치)
- `recent_trade_*`: 같은 단지·같은 평형의 최근 12개월 매매
  - `recent_trade_price`·`recent_trade_date`·`recent_trade_area_m2`: 그중 **가장 최근 1건**
  - `recent_trade_count`: 그 기간 거래 수, `recent_trade_avg_price`: 그 거래들의 **평균가**(원 단위 반올림)
  - `recent_trade_supply_area_pyeong`: 매칭된 평형의 공급 평형(건축물대장). 아직 못 채운 단지는 `null`
  - 단지: 같은 필지(PNU)에서 같은 유형(아파트·오피스텔·빌라)이고 전용면적이 ±3㎡ 안에 가장 가까운 평형이 있는 단지
  - 해제·직거래 거래는 뺀다(직거래는 가족 간 거래처럼 시세와 동떨어질 수 있다)
  - 단지에 매칭이 안 되거나(상가·토지·단독 등) 기간 안에 거래가 없으면 모두 `null`
  - 유찰이 많은 물건은 실거래 평균가보다 90% 넘게 쌀 수 있다. 이런 물건은 인수해야 할 권리(대항력 있는 임차인 등)가 있는 경우가 많은데, 그 정보는 제공하지 않는다
- `is_share`: 지분 매각. 법원 경매는 상세의 매각물건 지분 내용이 있는지로 판단한다(원문에는 이름이 섞여 있어 저장하지 않는다)
- `lat`·`lng`가 `null`이면 주소를 지도에서 못 찾은 물건이다(약 0.4%). `bbox` 검색에는 나오지 않는다
- 공매는 `title`(물건명), `bid_start_at`·`bid_end_at`(입찰 기간)이 있고 `court_name`·`deposit`이 `null`이다
- 이 경매 데이터를 다른 화면의 실거래가처럼 "시세"로 보여 주지 않는다(감정가·최저가는 거래가가 아니다)

**`GET /auctions/{id}` 응답 `data`** = 목록 항목 + 아래 두 배열 (공매는 둘 다 빈 배열)
```json
"schedule": [{ "date": "2026-09-01", "kind": "매각기일", "min_price": 500000000, "result": "유찰", "sale_price": null }],
"results":  [{ "date": "2026-09-01", "result": "유찰", "bidders": 0, "top_price": null }]
```

**오류:** 동기화가 한 번도 끝나지 않았으면 `503 DATA_NOT_READY`, 없는 id는 `404 RESOURCE_NOT_FOUND`, 잘못된 `property_group`은 `400 VALIDATION_ERROR`(field `property_group`).

### 6.2 주변 학교·병원·학원 (Facilities) [추가]

학교·학원은 나이스 교육정보 개방 포털, 병원은 건강보험심사평가원 자료다. worker가 매일 동기화한다. 거리는 모두 **직선거리(m)**다.
**학교 목록은 배정 학교(학군)가 아니다.** 직선거리로 가까운 학교다. 화면에 `meta.school_notice`를 같이 표시한다.
배정 초등학교는 따로 `schools.assigned_elementary`와 `/schools/{school_id}/zone`으로 준다(아래 "초등학교 통학구역").

| Method | Path | 설명 |
|---|---|---|
| GET | `/nearby?lat=&lng=` | 좌표 주변 학교·병원·학원 요약. 부산 밖 좌표는 400 |
| GET | `/complexes/{id}/nearby` | 단지 위치로 같은 요약. 단지 상세 화면용 |
| GET | `/schools?bbox=&level=` | 지도 화면 안의 학교(최대 500). `level`: `elementary,middle,high,special,other` |
| GET | `/schools/{school_id}/zone` | 초등학교 통학구역 경계(GeoJSON). 아래 "초등학교 통학구역" |
| GET | `/hospitals?bbox=&tier=` | 지도 화면 안의 병원(의사 많은 순 최대 500). `tier`: `general,hospital,clinic,dental,oriental,public,other` |
| GET | `/academies?bbox=&category=` | 지도 화면 안의 학원·교습소(최대 500). `category`: `tutoring,arts,language,reading_room,other` |

- 개교 전((가칭), 개교일이 미래)이거나 폐교·폐업한 곳은 빠진다
- 병원 `tier`: `general`=상급종합·종합병원, `hospital`=병원·요양병원·정신병원·한방병원·치과병원, `clinic`=의원, `dental`=치과의원, `oriental`=한의원, `public`=보건소 등
- 학원 `category`(원천 분야 `field`를 묶은 것): `tutoring`=입시.검정 및 보습, `arts`=예능(음악·미술·무용), `language`=국제화(외국어), `reading_room`=독서실, `other`=종합·직업기술·기예 등
- 학원은 교육청에 등록된 학원·교습소만 있다(개인과외교습자 없음). 휴원·폐원하면 빠진다

**`/nearby` 응답**
```json
{
  "data": {
    "schools": {
      "radius_m": 3000,
      "elementary": [{ "id": "7241023", "name": "해운대초등학교", "kind": "초등학교", "level": "elementary",
                       "foundation": "공립", "coed": "남여공학", "address": "부산광역시 해운대구 …",
                       "lat": 35.16, "lng": 129.16, "tel": "051-…", "homepage": null, "opened_on": "1920-05-01",
                       "distance_m": 274 }],
      "middle": [],
      "high": []
    },
    "hospitals": {
      "radius_m": 1000,
      "total": 120,
      "counts": { "general": 1, "hospital": 7, "clinic": 61, "dental": 29, "oriental": 22, "public": 0, "other": 0 },
      "nearest_general": { "id": "…", "name": "…병원", "class_name": "종합병원", "tier": "general",
                           "address": "…", "lat": 35.16, "lng": 129.17, "tel": "051-…", "homepage": null,
                           "doctors": 40, "distance_m": 747 },
      "nearest": []
    },
    "academies": {
      "radius_m": 1000,
      "total": 212,
      "counts": { "tutoring": 118, "arts": 51, "language": 22, "reading_room": 4, "other": 17 }
    }
  },
  "meta": {
    "data_as_of": "2026-11-02T14:13:39+09:00",
    "reporting_lag_notice": false,
    "source_attribution": ["나이스 교육정보 개방 포털", "건강보험심사평가원"],
    "school_notice": "배정 학교(학군)가 아니라 직선거리로 가까운 학교입니다"
  }
}
```
- `schools.elementary`·`middle`·`high`: 각각 반경 3km 안에서 가까운 순 최대 3곳
- `schools.assigned_elementary`: 좌표(단지)가 들어 있는 통학구역의 배정 초등학교. 학교 항목과 같은 모양(`distance_m` 포함)이다.
  통학구역 밖이면 `null`, **학구도를 아직 싣지 않았으면 키가 없다**. 공동통학구역처럼 배정 학교가 여럿이면 가장 가까운 1곳.
  배정 학교의 좌표가 없으면 `lat`·`lng`·`distance_m`이 `null`이다.
  학구도를 실었으면 `meta.source_attribution`에 `"한국교육시설안전원 학구도(기준일 2026-09-20)"`가 붙고
  `meta.zone_notice`(`"교육청 고시 통학구역 기준이며 실제 배정과 다를 수 있습니다"`)가 온다. 안 실었으면 `zone_notice`는 `null`
- `hospitals.counts`·`total`: 반경 1km 안의 수
- `nearest_general`: 반경과 상관없이 가장 가까운 종합병원급 1곳
- `nearest`: 종류와 상관없이 가장 가까운 5곳
- `academies.counts`·`total`: 반경 1km 안의 학원·교습소 수. 학원 목록은 `/academies`로 지도에 띄운다

**`/academies` 항목**
```json
{ "id": "3000020166", "name": "1등급국어교습소", "kind": "교습소", "field": "입시.검정 및 보습", "category": "tutoring",
  "course": "보습", "address": "부산광역시 강서구 명지국제8로 234, 707호 (명지동)",
  "lat": 35.09, "lng": 128.92, "tel": null }
```
- `kind`: `학원` 또는 `교습소`. `course`(교습과정)·`tel`은 없으면 `null`

**오류:** 동기화가 한 번도 끝나지 않았으면 `503 DATA_NOT_READY`, 없는 단지는 `404`, 잘못된 `level`·`tier`·`category`·좌표는 `400 VALIDATION_ERROR`.

**초등학교 통학구역 (`/schools/{school_id}/zone`)**

출처는 한국교육시설안전원 학구도(초등학교 통학구역 + 학교학구도연계정보)다. **교육청 고시 통학구역 기준이며 실제 배정과 다를 수 있다.**
내려받은 파일을 `python -m app.ingestion school-zones`로 싣는다(부산만, 파일은 git에 올리지 않는다). 학교는 연계정보의 학교명으로 나이스 학교에 맞추고, 같은 이름이 여럿이면(송정초 둘) 구역 안에 있는 학교, 없으면 구역에서 2km 안의 가장 가까운 학교로 고르고, 한 학교가 학구도의 서로 다른 학교 둘에 붙지 않게 한다. 고르지 못하면 연결하지 않는다(404).

```json
{
  "data": {
    "school_id": "7241023",
    "kind": "통학구역",
    "geometry": { "type": "Polygon", "coordinates": [[[129.158, 35.161], …]] }
  },
  "meta": {
    "data_as_of": "2026-11-13T10:00:00+09:00",
    "reporting_lag_notice": false,
    "source_attribution": ["한국교육시설안전원 학구도(기준일 2026-09-20)"],
    "zone_notice": "교육청 고시 통학구역 기준이며 실제 배정과 다를 수 있습니다"
  }
}
```
- `school_id`: 나이스 학교코드(`/schools`·`/nearby`의 `id`)
- `kind`: `통학구역` 또는 `공동통학구역`. 학교가 여러 구역에 걸치면 합친 경계이고, 하나라도 공동통학구역이면 `공동통학구역`
- `geometry`: WGS84 GeoJSON `Polygon` 또는 `MultiPolygon`(소수 6자리)
- `data_as_of`: 학구도를 실은 시각. 원천 기준일은 `source_attribution`에 있다

**오류:** 통학구역이 없는 학교(사립·국립, 중·고등학교, 학교명을 못 맞춘 학교 등)는 `404 RESOURCE_NOT_FOUND`, 학구도를 아직 싣지 않았으면 `503 DATA_NOT_READY`.

### 6.3 정비사업 구역 (Redevelopments) [추가]

부산광역시 정비사업 정보(공공데이터포털)의 재개발·재건축·가로주택·소규모재건축 등 구역과 현재 사업추진단계다. worker가 매일 동기화한다. 설계는 [`REDEVELOPMENT.md`](./REDEVELOPMENT.md).
화면에 출처 `meta.source_attribution`을 표시한다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/redevelopments` | 구역 목록. 지도(좌표 있는 구역)와 목록 화면용 |
| GET | `/redevelopments/{id}` | 구역 1건. `id`는 원천 `aCode`(예: `BARA_0000000000056`) |
| GET | `/redevelopment-zones?bbox=&zoom=` | 화면 안의 정비구역 **경계**(브이월드 정비구역 SHP). 설계는 [`REDEVELOPMENT_ZONES.md`](./REDEVELOPMENT_ZONES.md) |

**쿼리 (`/redevelopments`)**

| 이름 | 기본 | 설명 |
|---|---|---|
| `bbox` | | `min_lng,min_lat,max_lng,max_lat`. 주면 좌표가 있는 구역 중 화면 안만 |
| `kind` | 전부 | 쉼표 구분: `redevelopment`(재개발), `reconstruction`(재건축), `small_reconstruction`(소규모재건축), `small_redevelopment`(소규모재개발), `street_housing`(가로주택정비), `residential_improvement`(주거환경개선), `urban_environment`(도시환경정비), `other` |
| `stage` | 전부 | 쉼표 구분: 아래 단계 표의 값, 그리고 `unknown` |
| `include_closed` | false | 원천 목록에서 빠진 구역도 포함 |
| `page`, `page_size` | 1, 100 | `page_size` 최대 500 |

정렬은 단계가 많이 나간 순(`stage_order` 큰 순, 모르는 단계는 뒤), 같으면 구역명 순이다.

| `stage` | `stage_order` | 뜻 |
|---|---|---|
| `cancelled` | 0 | 해제·취소 |
| `planned` | 1 | 정비예정구역·기본계획 |
| `designated` | 2 | 정비계획 수립·정비구역 지정 |
| `committee` | 3 | 추진위원회 구성 |
| `association` | 4 | 조합설립인가 |
| `review` | 5 | 건축심의·통합심의 |
| `project_approved` | 6 | 사업시행계획인가 |
| `disposal_approved` | 7 | 관리처분계획 |
| `construction` | 8 | 착공·이주·철거 |
| `completed` | 9 | 준공 |
| `transferred` | 10 | 이전고시 |
| `dissolved` | 11 | 조합해산·청산 |
| `unknown` | null | 표에 없는 원문(`step_raw`를 그대로 보여 준다) |

**응답 (목록 항목 = 상세 `data`)**
```json
{
  "data": [{
    "id": "BARA_0000000000056",
    "area_name": "○○구역 재개발",
    "kind": "redevelopment",
    "step_raw": "조합설립인가",
    "stage": "association",
    "stage_order": 4,
    "location": "가야동 410번지 일원(○○초교 남측 일원)",
    "location_kind": "lot",
    "lat": 35.15, "lng": 129.04, "location_precise": true,
    "area_m2": 45123.5, "area_pyeong": 13649.8,
    "households": 1234, "buildings": 12, "union_members": 800,
    "floor_area_ratio": 299.9, "building_coverage_ratio": 19.5,
    "scale": "지하3층지상32층",
    "business_entity": "○○구역 재개발정비사업조합",
    "contractor": "○○건설", "engineer": null, "architect": null, "specialists": "○○정비",
    "tel": "051-…",
    "images": { "view": "https://dynamice.busan.go.kr/data/busi_ara/BARA_….jpg", "location": null, "panorama": null, "layout": null },
    "source_url": "https://dynamice.busan.go.kr/home/BARA_0000000000056/main.do",
    "is_closed": false
  }],
  "meta": {
    "data_as_of": "2026-11-10T04:40:00+09:00",
    "reporting_lag_notice": false,
    "source_attribution": "부산광역시 정비사업 정보(공공데이터포털)",
    "page": 1, "page_size": 100, "total": 349, "total_pages": 4
  }
}
```
- `location_kind`: 원천 위치 텍스트의 종류다. 좌표는 `lot`일 때만 있다.
  - `lot`: 구역 지번이다. 카카오로 지오코딩한다. `location_precise`가 false면 법정동 중심점이다
  - `office`: 조합 사무실 주소다(원천 위치의 약 절반). 구역 위치가 아니라서 좌표를 비운다
  - `none`: 위치가 비었거나 지번이 없다
  - 좌표가 없는 구역은 지도(`bbox`)에는 안 나오고 목록에만 나온다. 화면에서 "위치 정보 없음(사무실 주소만 있음)"처럼 안내한다
  - ⚠️ 단, 정비구역 경계와 이어진 구역은 지번 좌표가 정확하지 않으면(좌표 없음·법정동 중심점) 경계 안의 대표점을 `lat`·`lng`로 쓰고 지도에도 나온다(`position_source: "zone"`, `location_precise: false`). `bbox` 필터도 같은 점으로 본다
- `position_source` ⚠️: 위치 출처. `lot`(지번 좌표. 정확한 지번이거나, 경계와 안 이어진 구역의 법정동 중심점) / `zone`(이어진 정비구역 경계의 대표점) / `none`
- `zone_id` ⚠️: 이어진 정비구역 경계(`/redevelopment-zones`의 `zone_id`). 조각이 여럿이면 정비구역·재정비촉진을 정비예정구역보다 먼저, 그다음 가장 큰 조각이다(나머지 조각은 `/redevelopment-zones`에서 같은 `redevelopment_id`로 온다). 없으면 `null`
- 숫자 항목은 원천 값을 읽을 수 없거나 "미선정"이면 `null`이다. `engineer`·`contractor` 등 글자 항목도 "미선정"이면 `null`이다
- `images`: 조감도·위치도·전경·배치도 원본 주소(시 홈페이지, http). 없으면 `null`
- `source_url`: 부산시 정비사업 통합홈페이지의 구역 페이지. 원천에 `aCode`가 없던 구역(`NOCODE_…`)은 `null`
- 구역 경계(폴리곤)와 단계별 인가 날짜는 원천에 없다. 경계는 아래 `/redevelopment-zones`가 따로 준다

**오류:** 동기화가 한 번도 끝나지 않았으면 `503 DATA_NOT_READY`, 없는 id는 `404 RESOURCE_NOT_FOUND`, 잘못된 `kind`·`stage`·`bbox`는 `400 VALIDATION_ERROR`(field는 그 이름).

### 6.4 대중교통 길찾기 (Transit) [추가]

집→직장 대중교통 경로. ODsay LAB(`searchPubTransPathT`, `loadLane`)을 서버가 대신 부른다. 로그인 없이 `X-Device-Id`만.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/transit/routes` | - | 대중교통 경로 (소요시간 짧은 순) |

**요청 파라미터**

| 이름 | 필수 | 설명 |
|---|---|---|
| `from_lat`, `from_lng` | Y | 출발(집) WGS84. 프론트는 소수 5자리로 보낸다 |
| `to_lat`, `to_lng` | Y | 도착(직장) WGS84 |
| `limit` | N | 돌려줄 경로 수. 기본 3, 1~5 |
| `include_path` | N | `true`면 구간 좌표(`legs[].path`)도 준다. 경로마다 ODsay를 한 번 더 불러 느려지고 호출 한도를 더 쓴다. 기본 `false`(`path`는 `null`) |

`GET /transit/routes?from_lat=35.16310&from_lng=129.16360&to_lat=35.15460&to_lng=129.05990&limit=3`

**응답**
```json
{
  "data": {
    "routes": [
      {
        "total_minutes": 38,
        "transfer_count": 0,
        "fare": 1550,
        "walk_minutes": 9,
        "distance_m": 12840,
        "legs": [
          { "mode": "walk", "minutes": 5, "distance_m": 350, "line": null,
            "start_name": null, "end_name": "해운대", "stop_count": null, "path": null },
          { "mode": "subway", "minutes": 24, "distance_m": 11900,
            "line": { "name": "부산 2호선", "color": "#81BF48" },
            "start_name": "해운대", "end_name": "서면", "stop_count": 15,
            "path": null },
          { "mode": "walk", "minutes": 4, "distance_m": 290, "line": null,
            "start_name": "서면", "end_name": null, "stop_count": null, "path": null }
        ]
      }
    ],
    "unavailable_reason": null
  },
  "meta": { "data_as_of": "2026-11-17T09:00:00+09:00" }
}
```

| 필드 | ODsay | 설명 |
|---|---|---|
| `total_minutes` | `info.totalTime` | |
| `transfer_count` | `info.busTransitCount + info.subwayTransitCount - 1` | 0 미만이면 0. 도시간 경로는 `transitCount - 1` |
| `fare` | `info.payment` | 없으면 `totalPayment`, 그것도 없으면 `null`. 부산 시내버스(일반·마을, #85)·도시철도 1~4호선·부산김해경전철만 2~3번 타는 경로는 부산 환승 운임(이용수단 중 가장 높은 운임: 버스 1,550원, 도시철도·경전철 1구간 1,600원·2구간 1,800원)으로 낮춘다. 그 밖의 경로는 ODsay 값 그대로(#83) |
| `walk_minutes` | `subPath[]` 중 `trafficType=3`의 `sectionTime` 합 | |
| `distance_m` | `info.totalDistance` | 미터, 반올림 |
| `legs[].mode` | `trafficType` | 1 `subway`, 2 `bus`, 3 `walk`, 그 밖(열차·고속/시외버스·항공) `etc` |
| `legs[].minutes`, `distance_m` | `sectionTime`, `distance` | |
| `legs[].line` | 지하철 `lane[0].name`, 버스 `lane[0].busNo` | 걷기·`etc`는 `null`. `color`는 부산 도시철도(1~4호선·동해선·부산김해경전철)만 `#RRGGBB`, 버스·그 밖은 `null` |
| `legs[].start_name`, `end_name` | `startName`, `endName` | 걷기는 앞뒤 대중교통 정류장 이름(처음 걷기의 `start_name`, 마지막 걷기의 `end_name`은 `null`) |
| `legs[].stop_count` | `stationCount` | 걷기는 `null` |
| `legs[].path` | `loadLane(info.mapObj)` | `include_path=true`일 때만. 구간 좌표 `[[lng, lat], ...]`. 노선 그래픽을 같은 종류(버스·지하철) 구간에 순서대로 붙인다. 걷기·못 구하면 `null` |
| `meta.data_as_of` | | 이 결과를 ODsay에서 받은 시각 |

**경로를 줄 수 없을 때:** `200`에 `routes: []`와 `unavailable_reason`.

| `unavailable_reason` | 언제 |
|---|---|
| `too_close` | 출발·도착 700m 이내 (ODsay `-98`) |
| `no_route` | 대중교통 경로 없음 (ODsay `-99`, `3`·`4`·`5` 정류장 없음, `6` 서비스 지역 아님, `-8`·`-9` 입력 오류, 결과 0건), 한국 밖 좌표(ODsay를 부르지 않는다). 다시 시도해도 같은 결과다 |
| `source_unavailable` | ODsay 장애(`500` 등)·호출 한도·키 오류, 서버에 키(`ODSAY_API_KEY`)가 없음. 로그만 남기고 `500`을 주지 않는다. 잠시 뒤 다시 시도할 수 있다 |

- 좌표가 숫자가 아니거나 범위(위도 ±90, 경도 ±180)를 벗어나면, 또는 `limit`이 1~5가 아니면 `400 VALIDATION_ERROR`(`field`에 이름). 다른 API와 같은 오류 코드를 쓴다
- **캐시:** 같은 출발·도착(소수 5자리)은 24시간 서버 메모리에 캐시한다. 프론트가 좌표를 소수 3자리(약 100m)로 줄여 보내므로 사실상 3자리 단위로 맞는다. 같은 출발·도착을 동시에 물으면 ODsay는 한 번만 부른다. 노선 그래픽(`include_path=true`)은 요청한 `limit`만큼만 부르고 같이 캐시한다. `source_unavailable`은 캐시하지 않는다(다음 요청에서 다시 시도). 서버를 다시 띄우면 캐시는 비워진다
- **개인 위치:** 집·직장 좌표는 로그·DB에 남기지 않는다. 서버 접근 로그에서 이 경로의 쿼리(`?from_lat=…`)를 지우고 경로만 남긴다. 캐시는 서버 메모리에만 24시간 둔다
- 키: ODsay 콘솔의 **Server 플랫폼** 키, 허용 IP에 배포 서버(34.64.207.41) 등록. 서버 `.env`의 `ODSAY_API_KEY`

**`GET /redevelopment-zones?bbox=&zoom=` ⚠️(추가)**

- 브이월드 용도지역지구정보의 "도시및주거환경정비/정비구역"(필수)·"도시재정비/재정비촉진지구"·"정비예정구역" 경계 중 부산 것(구역 안의 도로·통로 같은 시설, 1,000㎡ 미만 조각, 같은 종류의 더 큰 구역 안에 든 조각은 뺌. 종류가 다르면 겹쳐도 둘 다 둔다. 같은 경계가 두 벌이면 이름 있는 쪽 하나만 둠). 파일을 받아 `python -m app.ingestion redevelopment-zones`로 싣는다
- `bbox` 필수. `zoom`(앱 줌)에 맞춰 화면 1px보다 작은 굴곡을 줄여 보낸다. `zoom`이 없으면 앱 줌 12(1px ≈ 8m)로 줄인다. 큰 구역부터 최대 300개
- 우리 정비사업 구역과 이어지면(지번 좌표가 경계 안(정비예정구역보다 정비구역·재정비촉진 먼저) → 핵심 이름이 같고 같은 시군구 → 조합 사무실이 경계 안이고 동네 이름이 맞음 순. 경계 하나는 우리 구역 하나에만 붙지만, 구 경계 등으로 나뉜 구역은 조각 여럿이 같은 `redevelopment_id`를 가진다. 좌표로 이은 조각과 이름·종류가 같은 조각, 다른 구라도 맞닿은 같은 이름 조각도 함께 붙는다) `redevelopment_id`·`area_name`·`kind`·`stage`가 채워진다. 누르면 `/redevelopments/{redevelopment_id}`로 상세를 연다
- 화면에 출처 `meta.source_attribution`("브이월드 용도지역지구정보")을 표시한다

```json
{
  "data": [
    {
      "zone_id": "62600002620020160415UDT1000001000",
      "layer": "zone",
      "name": "괴정3재건축정비구역",
      "notice": null,
      "designated_on": "2016-12-21",
      "geometry": { "type": "MultiPolygon", "coordinates": [[[[129.0, 35.1], [129.01, 35.1], [129.01, 35.11], [129.0, 35.1]]]] },
      "redevelopment_id": "BARA_0000000000056", "area_name": "괴정3 재건축",
      "kind": "reconstruction", "stage": "construction"
    }
  ],
  "meta": { "data_as_of": "2026-11-22T21:00:00+09:00", "source_attribution": "브이월드 용도지역지구정보" }
}
```
- `layer`: `zone`(정비구역) / `promotion`(재정비촉진구역) / `planned`(정비예정구역)
- `name`: 원천 이름. 비었거나 안내 문구("별도문의")면 `null`. `notice`: 이름 칸에 고시 번호만 있을 때(예: "부산광역시 고시 제2016-415호")
- 경계 파일을 한 번도 안 실었으면 `503 DATA_NOT_READY`. 실었는데 걸러서 0건이면 `200`과 빈 배열(`meta.data_as_of`는 적재 시각). `bbox`가 없거나 잘못되면 `400`

### 6.5 단지 주변 놀거리 (Leisure) [추가]

단지 반경 1km 안의 PC방·노래방·보드게임카페·방탈출카페·당구장·볼링장 수. 카카오 로컬 키워드 검색을 서버가 대신 부른다. 로그인 없이 `X-Device-Id`만.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/complexes/{complex_id}/leisure` | - | 단지 주변 업종별 개수 |

```json
{
  "data": {
    "radius_m": 1000,
    "counts": { "pc_room": 6, "karaoke": 15, "board_game": 1, "escape_room": 1, "billiards": 6, "bowling": 0 },
    "capped": [],
    "unavailable_reason": null
  },
  "meta": { "data_as_of": "2026-11-30T15:00:00+09:00", "source_attribution": "카카오 로컬" }
}
```

| 업종(`counts` 키) | 검색어 | 카카오 분류(`category_name`)에 들어 있어야 하는 말 |
|---|---|---|
| `pc_room` | PC방 | PC방 (`게임방,PC방`) |
| `karaoke` | 노래방 | 노래방 (유흥주점·펜션은 빠진다) |
| `board_game` | 보드카페 | 보드카페 |
| `escape_room` | 방탈출카페 | 방탈출카페 |
| `billiards` | 당구장 | 당구장 (`당구장,포켓볼`) |
| `bowling` | 볼링장 | 볼링장 |

- 키워드 검색만으로 세면 다른 업종이 섞인다(예: "노래방"에 유흥주점·펜션). 그래서 분류의 대분류 아래 단계 중 하나에 위 말이 들어 있는 곳만 센다
- 카카오는 검색어 하나에 45개(15개 × 3쪽)까지만 준다. 분류로 거르기 *전* 검색 결과가 45개를 넘으면 그 업종이 `capped`에 들어간다. 거른 뒤 개수는 45보다 작을 수 있으므로(예: 30), 프론트는 "그 개수 이상"(예: "30곳 이상", "30+")으로 보여 준다
- 한 업종을 못 받으면(카카오 장애·한도·키 오류) 그 업종만 `null`. 전부 못 받거나 서버에 카카오 키(`KAKAO_REST_KEY`)가 없으면 모두 `null`이고 `unavailable_reason: "source_unavailable"`. 로그만 남기고 `500`을 주지 않는다
- **캐시:** 같은 좌표(소수 5자리)는 24시간 서버 메모리에 둔다. 한 업종이라도 실패한 결과는 캐시하지 않는다. 서버를 다시 띄우면 비워진다
- 카카오 보호 규칙(업종당 10초, `4xx`는 실패, `429` 뒤 5분 멈춤, 분당 600번)은 아래 6.5.1과 같이 쓴다
- 없는 단지는 `404`. 실거래 데이터가 아직 없으면 다른 단지 API처럼 `503 DATA_NOT_READY`
- 화면에 출처 `meta.source_attribution`("카카오 로컬")을 표시한다

#### 6.5.1 지도 화면 안 놀거리 목록 (볼거리 탐색)

지도에 보이는 범위 안의 놀거리 가게를 사진과 함께, 화면 가운데에서 가까운 순으로 준다. 업종·거름 방법은 위 표와 같다.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/leisure/places?bbox=min_lng,min_lat,max_lng,max_lat&kind=karaoke,pc_room&offset=0&limit=20` | - | 범위 안 놀거리 목록 |

- `bbox` 필수. 가로·세로가 0.2도를 넘으면 `400`(field `bbox`, "지도를 더 확대해 주세요"). 넓이가 0이거나 부산 범위(`busan_bbox`)와 겹치지 않으면 `400`. 부산 밖으로 걸친 부분은 잘라서 찾는다
- 카카오 한도 보호로 **기기당 분당 30번**(`PUGURIN_RATE_LIMIT_LEISURE_PLACES_PER_MINUTE`)까지 받는다. 넘으면 `429 RATE_LIMITED`(전체 API 한도와 따로)
- `kind` 쉼표 구분, 없으면 6가지 전부. 모르는 값은 `400`(field `kind`)
- `offset`(0~500, 기본 0), `limit`(1~30, 기본 20). `offset + items 수 < total`이면 더 있다

```json
{
  "data": {
    "items": [
      {
        "id": "12345678", "kind": "karaoke", "name": "럭키코인노래방", "category": "코인노래방",
        "address": "부산 해운대구 구남로 1", "phone": "051-000-0000", "lat": 35.161, "lng": 129.16,
        "place_url": "http://place.map.kakao.com/12345678",
        "image": {
          "url": "https://search1.kakaocdn.net/argon/656x0_80_wr/...",
          "thumbnail_url": "https://search1.kakaocdn.net/argon/130x130_85_c/...",
          "source_url": "https://blog.naver.com/..."
        }
      }
    ],
    "total": 37, "offset": 0,
    "capped": ["karaoke"], "unavailable_kinds": [], "unavailable_reason": null
  },
  "meta": { "data_as_of": "2026-12-01T15:00:00+09:00", "source_attribution": "카카오 로컬 · 사진: 카카오 이미지 검색" }
}
```

- `category`: 카카오 분류의 마지막 단계. 마지막 단계가 체인 상호(예: `보드카페 > 홈즈앤루팡`)면 한 단계 위(`보드카페`). `address`: 도로명이 있으면 도로명, 없으면 지번
- **사진:** 이번 쪽(`offset`~`offset+limit`) 장소만 카카오 이미지 검색(`가게 이름 + 구`, 정확도순 첫 장, https 썸네일만)으로 찾는다. 블로그 사진이라 다른 가게 사진일 수 있다. `url`은 카카오 CDN의 가로 656 사진, `thumbnail_url`은 130×130(앱은 `url`이 안 열리면 대신 쓴다). 원본 주소(대개 네이버 블로그)는 다른 사이트에서 부르면 403이라 주지 않는다. 못 찾으면 `image: null`(앱은 업종 그림을 보여 준다). `source_url`은 사진이 실린 문서로, 앱은 사진 출처로 연결한다
- `capped`: 그 업종의 거르기 전 검색 결과가 45개를 넘어 일부만 들어 있다(개수는 "그 수 이상"). `unavailable_kinds`: 카카오에서 못 받은 업종. 고른 업종을 전부 못 받거나 키가 없으면 `unavailable_reason: "source_unavailable"`이고 `items`는 빈 배열(`200`)
- **캐시:** 카카오에는 범위를 0.005도(약 500m) 격자로 바깥쪽으로 넓혀 묻고, 그 격자 범위·업종을 1시간 둔다. 지도를 조금 움직여도 같은 캐시를 쓰고, 응답은 요청 범위 안 가게만 남긴다. 장소별 사진(못 찾은 것 포함)은 7일. 실패한 업종은 60초 동안 다시 부르지 않고(쪽 넘김 사이 결과가 바뀌지 않게), 실패한 사진은 기억하지 않는다
- **카카오 보호:** 같은 키를 주소·역 검색도 쓰므로 놀거리 쪽에서 막는다. 업종 하나(최대 3쪽)는 10초 안에 끝나지 않으면 실패로 본다(한 쪽 5초, 재시도 1번). 카카오가 `429`를 주면 5분 동안 놀거리는 카카오를 부르지 않는다. 놀거리 전체가 분당 600번 넘게 부르지 않는다. 카카오 `4xx`·JSON이 아닌 응답은 빈 결과가 아니라 실패로 본다(0곳으로 캐시되지 않는다)
- `place_url`·`image.source_url`은 `http(s)`일 때만 주고 아니면 `null`. 가로 656 사진 경로는 카카오가 문서화하지 않은 CDN 경로라 막힐 수 있어, 앱은 `thumbnail_url`로 대신한다
- 실거래 데이터와 상관없이 동작한다(`DATA_NOT_READY` 없음)

### 6.5.2 단지 주변 지하철역·버스정류장 (Stations) [추가]

단지 좌표에서 가까운 지하철역(카카오)과 버스정류장(ODsay)을 거리순으로 준다. 관심 단지 비교 화면과 단지 시트가 쓴다. 로그인 없이 `X-Device-Id`만.
외부 API가 느리거나 실패해도 학교·병원 응답이 막히지 않게 `/complexes/{id}/nearby`와 따로 둔다.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/complexes/{complex_id}/stations` | - | 단지에서 가까운 지하철역·버스정류장 |

```json
{
  "data": {
    "subway": {
      "radius_m": 1000,
      "stations": [
        { "id": "kakao:21160615", "name": "해운대역", "line": "부산도시철도 2호선", "lat": 35.1631, "lng": 129.1586, "distance_m": 420 }
      ]
    },
    "bus": {
      "radius_m": 500,
      "stops": [
        { "id": "odsay:123456", "name": "해운대구청", "ars_id": "09-123", "lat": 35.1630, "lng": 129.1631, "distance_m": 180 }
      ]
    }
  },
  "meta": { "source_attribution": "지하철역: 카카오 · 버스정류장: ODsay", "as_of": "2026-11-23" }
}
```

- 반경: 지하철 1,000m, 버스 500m. 반경 안에서 가까운 순으로 **최대 3개**. `distance_m`은 단지 좌표에서의 **직선거리**(m, 정수)이고 도보 경로 거리가 아니다(프론트는 "직선 350m"처럼 표시)
- 반경 안에 하나도 없으면 빈 배열(`[]`, "반경 안에 없음"). 한쪽 외부 API가 실패하거나(장애·한도·키 오류·10초 초과) 서버에 그쪽 키가 없으면 그쪽만 `null`("불러오지 못함"). **둘 다 `null`이면 `503 SOURCE_UNAVAILABLE`**
- **지하철역:** 카카오 카테고리 검색(`category_group_code=SW8`, `x`=경도, `y`=위도, `radius=1000`, `sort=distance`, 15건). `distance_m`은 카카오 `distance`(없으면 하버사인). `line`은 `category_name`의 마지막 단계(예: `교통,수송 > 지하철,전철 > 부산도시철도 2호선` → `부산도시철도 2호선`), 노선 단계가 없으면 `null`
  - **환승역 합치기:** 카카오는 노선마다 한 건씩 준다(`서면역 1호선`, `서면역 2호선`). `place_name`에서 "역"으로 끝나는 첫 단어(`서면역`)가 같으면 한 줄로 합치고, `line`은 노선 이름을 가나다순으로 쉼표로 잇는다(예: `"부산도시철도 1호선, 부산도시철도 2호선"`). `id`·`lat`·`lng`·`distance_m`은 가장 가까운 노선 쪽 값
  - 키: `PUGURIN_KAKAO_REST_KEY`(주소·역 검색·놀거리와 같은 키)
- **버스정류장:** ODsay `pointSearch`(`x`=경도, `y`=위도, `radius=500`, `stationClass=1`). ODsay는 거리를 주지 않아 서버가 하버사인으로 계산해 정렬한다. 같은 이름의 방향별 정류장은 둘 다 주고 `ars_id`(정류장 번호, 없으면 `null`)로 구분한다. 결과 없음(`-99`)은 `[]`
  - 키: `ODSAY_API_KEY`(대중교통 길찾기와 같은 키)
- 두 외부 API는 동시에 부르고 각각 10초 안에 끝나지 않으면 그쪽만 실패로 본다
- **캐시:** 같은 좌표(소수 5자리)·같은 쪽마다 성공한 결과를 24시간 서버 메모리에 둔다(ODsay 무료 할당량 보호). 실패는 캐시하지 않는다. `meta.as_of`는 받은 날짜(두 쪽이 다르면 이른 쪽). 서버를 다시 띄우면 비워진다
- 없는 단지는 `404`. 실거래 데이터가 아직 없으면 다른 단지 API처럼 `503 DATA_NOT_READY`
- 화면에 출처 `meta.source_attribution`을 표시한다

### 6.6 매물 추천 채팅 (AI Agent) [추가]

사용자가 "해운대에 5억 이하 30평대 아파트 사고 싶어"처럼 말하면 최근 실거래가 있는 **단지**와 진행 중인 **경매·공매 물건**을 골라 추천한다. 백엔드가 서버 키로 Gemini(`PUGURIN_GEMINI_MODEL`, 기본 `gemini-3.5-flash-lite`)를 부르고, 함수 호출로 기존 조회를 도구로 쓴다. 로그인 없이 `X-Device-Id`만 보낸다.

| Method | Path | 인증 | 설명 |
|---|---|---|---|
| POST | `/agent/chat` | - | 메시지 하나에 답과 추천 카드(0~6개) |

```json
{ "conversation_id": null, "message": "해운대에 5억 이하 30평대 아파트" }
```
- `conversation_id`: 이어지는 대화면 앞 응답의 값. 첫 메시지는 `null` 또는 생략. 30분이 지났거나 다른 기기의 대화면 새 대화로 시작한다(새 `conversation_id`)
- `message`: 앞뒤 공백을 뺀 1~500자. 아니면 `400 VALIDATION_ERROR`

```json
{
  "data": {
    "conversation_id": "7d0c5e0a-…",
    "reply": "해운대구에서 최근 1년 매매가 5억 이하인 30평대 아파트 3곳을 찾았어요.",
    "recommendations": [
      {
        "kind": "complex", "complex_id": "uuid", "name": "OO아파트", "lat": 35.163, "lng": 129.164,
        "reason": "최근 매매 4.7억 (34평형, 2026-10)",
        "latest": { "deal_type": "sale", "price": 470000000, "deposit": null, "monthly_rent": null,
                    "exclusive_area_pyeong": 25.7, "supply_area_pyeong": 34.0, "floor": 12, "contract_date": "2026-10-14" }
      },
      {
        "kind": "auction", "auction_id": "문자열 ID", "title": "OO아파트 101동 1203호", "address": "부산 해운대구 …",
        "lat": 35.17, "lng": 129.17, "reason": "최저가 3.1억, 감정가의 64%",
        "property_group": "apartment", "min_price": 310000000, "appraisal_price": 484000000,
        "min_price_ratio": 64, "sale_date": "2026-12-18"
      }
    ],
    "needs_more_info": false,
    "applied_conditions": {
      "region": "해운대구", "property_type": "apartment", "deal_type": "sale",
      "price_min": null, "price_max": 500000000, "deposit_min": null, "deposit_max": null,
      "monthly_rent_min": null, "monthly_rent_max": null,
      "exclusive_area_pyeong_min": 23.0, "exclusive_area_pyeong_max": 31.0,
      "build_year_min": null, "build_year_max": null, "household_min": null,
      "station_within_m": null, "elementary_within_m": null, "assigned_elementary": null,
      "general_hospital_within_m": null, "sort": null,
      "near_place": null, "commute_mode": null, "commute_minutes_max": null
    },
    "place": null
  },
  "meta": { "data_as_of": "2026-12-01T04:00:00+09:00", "reporting_lag_notice": true }
}
```
- 금액은 원 단위 정수. 단지 카드 `latest`는 `/map/markers` 단지 마커의 `latest`와 같다. 경매 카드 칸은 `AuctionOut`과 같은 이름·의미(`lat`·`lng`·`title`은 `null`일 수 있다). 카드를 누르면 단지 시트(`complex_id`)나 경매 상세(`/auctions/{auction_id}`)를 연다
- 카드 내용은 백엔드 원본 데이터다. 모델에게서는 ID와 `reason` 한 줄만 받고, **이번 대화에서 도구가 실제로 돌려준 ID만** 넣는다(나머지는 버린다)
- `reply`·`reason`은 모델이 쓴 글이라 ID(UUID 형태)는 지우고 `reply`는 600자, `reason`은 100자로 자른다. 다음 요청에 넘기는 대화 기록에도 추천은 번호와 이름만 적는다(ID는 서버에 두고 모델은 순번으로 다시 가리킨다)
- `reply`가 개수를 말하면(예: "3곳을 찾았어요") `recommendations` 개수와 맞춘다. 모델이 검색 결과에 없거나 겹치거나 6개를 넘게 추천해 빠진 게 있으면 남은 개수로 다시 쓰게 하고(Gemini 1번 더), 그래도 개수가 다르면 "찾은 결과 N개를 정리했어요…"로 바꾼다. 카드가 0개면 찾았다고 말하지 않는다
- 기준 장소(직장 등): "부산소마고에서 대중교통 30분" 같은 말이면 모델이 `near_place`(줄임말은 정식 이름으로 풀어서, 서버도 `소마고`→`소프트웨어마이스터고` 같은 흔한 줄임말을 한 번 더 푼다)·`commute_mode`(`transit`·`walk`)·`commute_minutes_max`로 찾는다. 장소는 카카오 키워드 검색(부산 범위)으로 찾고, 지역(`area`)을 말하지 않았으면 장소 주변(대중교통은 분당 400m, 최대 15km / 걷기는 분당 67m)에서 찾는다
  - 걸리는 시간: 대중교통은 가까운 단지 **15곳까지만** ODsay(`/transit/routes`와 같은 24시간 캐시)로 묻고(요청 하나에 최대 30회), 걷기는 직선거리 ×1.3 ÷ 분당 67m로 어림한다. ODsay가 700m 안이라 경로를 안 주면 걷기로 센다. ODsay가 모두 안 되거나 호출 상한을 다 쓰면, 시간 조건이 없을 땐 가까운 순으로, 'N분 안'이면 걸어서 N분 안인 곳만 찾고 그렇다고 답한다. 이번 요청에서 'N분 안'으로 찾았으면 `recommend`는 그 장소까지 N분 안인 단지 카드만 받는다(시간 조건 없이 찾은 단지·다른 장소 기준 단지는 뺀다)
  - 단지 카드에 `commute`(`place_name`·`place_lat`·`place_lng`·`mode`·`minutes`·`transfer_count`(걷기는 `null`))가 붙고, 응답의 `place`(`name`·`lat`·`lng`)에 이번 답의 기준 장소가 온다. 기준 장소가 없으면 둘 다 `null`. 시간 조건이 있으면 가까운(빠른) 순으로 정렬한다
  - 지역 없이 장소만으로 찾으면 `applied_conditions.region`에는 장소 이름이 온다
- 조건에 맞는 거래가 없으면 넓혀서 다시 찾는다: 기간 → 36개월, 그래도 없으면 가격(매매가·보증금·월세) 범위 위아래 30%, 그래도 없으면 역 거리 ×2(최대 2km). 넓혀 찾은 단지 카드는 `note`에 "이 조건 거래 없음 · 가격 범위를 30% 넓혀 찾았어요"처럼 적고, 모델이 그렇게 답한다. 넓혀도 없으면 처음 조건 그대로 "없음"이다. 앱에는 지금 나와 있는 매물(호가) 데이터가 없어서 '거래 없음'은 실거래 기준이다
- `needs_more_info`: 지역(또는 기준 장소)·예산·거래 종류(매매·전세·월세) 중 빠진 게 있어 되물었으면 `true`이고 `recommendations`는 빈 배열, `applied_conditions`는 `null`
- `applied_conditions`: 실제 검색에 쓴 조건(단지 검색이 있으면 그 조건, 경매만 찾았으면 경매 조건으로 `deal_type: null`, `property_type`은 경매 용도이거나 전부면 `null`). 검색을 안 했으면 `null`. 면적은 **전용 평**이다. 사용자가 말한 "30평대"(보통 공급 평형)는 모델이 전용(약 ×0.77)으로 바꿔 넣는다
- 복잡한 조건(단지 검색만): 준공연도(`build_year_min/max`, "신축"은 최근 5년), 세대수(`household_min`, "대단지"는 1000), 가장 가까운 지하철역·초등학교·종합병원까지 직선거리(`station_within_m`·`elementary_within_m`·`general_hospital_within_m`, m), 초등학교 통학구역(학구도) 안(`assigned_elementary`, 실제로 찾은 학교 이름), 정렬(`sort`: `price_asc`·`price_desc`·`newest_build`·`households_desc`·`station_near`, 최근 거래순이면 `null`). 쓰지 않은 조건은 `null`
  - 역은 카카오 카테고리 검색(지하철역)으로 부산 전체를 하루 한 번 받아 메모리에 두고(동시 요청은 한 번만 받고, 실패하면 5분 동안 다시 묻지 않으며, 3초 안에 안 오면 역 조건을 뺀다), 학교·병원·학구도는 DB에서 읽는다. 원천이 없거나 준비 전이면 그 조건은 빼고 찾고(`applied_conditions`에서도 `null`), 모델이 그렇다고 답한다. 답 글이 대체 글로 바뀌어도 이 안내는 붙는다
- 토지는 아직 추천하지 않는다("토지 추천은 아직 준비 중이에요" 안내). 부산 밖 지역은 "데이터 없음"으로 답한다. 가격 전망·투자 권유는 하지 않는다
- 한 요청에서 도구 호출 반복은 최대 6회(한 번에 부르는 도구는 4개까지), 넘으면 그때까지 찾은 결과로 답한다. 전체 25초 안에 못 끝나면 `503`. 보통 질문은 Gemini 호출 2번(검색 → `recommend`가 최종 답까지)으로 끝난다
- 한도(넘으면 `429 RATE_LIMITED`와 `Retry-After`, 공통 분당 한도와 별개, 0이면 끔):
  - 기기당 **분당 5회, 하루 30회**(KST 자정 기준, `PUGURIN_AGENT_PER_MINUTE`·`PUGURIN_AGENT_PER_DAY`)
  - IP당 **분당 20회, 하루 200회**(`PUGURIN_AGENT_IP_PER_MINUTE`·`PUGURIN_AGENT_IP_PER_DAY`). 기기 ID를 바꿔 가며 보내도 걸린다. 프록시 뒤라면 uvicorn `--forwarded-allow-ips`로 실제 IP를 받아야 한다
  - 서비스 전체 **하루 400회**(`PUGURIN_AGENT_GLOBAL_PER_DAY`). 메시지 "오늘 AI 도우미 질문이 많아 …"
  - 답을 못 준 요청(Gemini 장애·할당량 초과·시간 초과, 동시 요청 `409`)은 하루 횟수에서 빼 준다. 분당 횟수는 그대로 센다
- Gemini 자체 할당량 초과(429 `RESOURCE_EXHAUSTED`)는 `429 RATE_LIMITED`로 바꿔 준다. `Retry-After`는 Gemini가 준 `RetryInfo.retryDelay`(없으면 60초), 메시지는 "AI 사용량이 많아 잠시 쉬고 있어요. N분 뒤 다시 시도해 주세요". 로그에는 한도 종류(RPM·TPM·RPD)만 남긴다
- 안전 필터로 답이 막히면 `200`에 `reply` "이 질문에는 답할 수 없어요. …", 추천 없음
- 대화 기록은 Redis에 마지막 메시지 기준 30분 보관(대화당 사용자 메시지 최근 20개까지 모델에 넘긴다). 메시지 원문은 로그에 남기지 않고 토큰 사용량만 남긴다

| 상황 | 응답 |
|---|---|
| `message`가 비었거나 500자 초과 | `400 VALIDATION_ERROR` |
| 같은 대화의 앞 질문에 아직 답하는 중 | `409 CONFLICT` |
| 채팅 한도 초과(기기·IP·서비스 전체), Gemini 할당량 초과 | `429 RATE_LIMITED` (`Retry-After`) |
| Gemini 키 없음, Gemini 장애·시간 초과 | `503 SOURCE_UNAVAILABLE` |
| 실거래 데이터가 아직 없음 | `503 DATA_NOT_READY` |

> 운영: 무료 등급은 요청 한도가 낮고 입력이 Google 모델 개선에 쓰일 수 있다. 실서비스 전에 유료 등급 전환을 팀이 정한다.

## 7. 용어 해설 (Glossary) [1차]

| Method | Path | 설명 |
|---|---|---|
| GET | `/glossary` | 전체 목록 (페이지네이션 없음, `ETag`로 캐시). `q` 검색, `category` 필터 선택 |
| GET | `/glossary/{term_id}` | 단일 용어 |

**용어 1건**
```json
{
  "id": "uuid",
  "term": "용적률",
  "category": "trade|land|building|tax",
  "is_popular": true,
  "display_order": 10,
  "short_definition": "툴팁용 쉬운 1줄 설명",
  "long_definition": "상세 화면용",
  "example": "string"
}
```

| `category` | 분류 칩 | 예시 용어 |
|---|---|---|
| `trade` | 거래 | 실거래가, 전세, 직거래, 해제거래 |
| `land` | 토지 | 지목, 용도지역, 공시지가, 도로접면 |
| `building` | 건물 | 건폐율, 용적률, 전용면적, 공급면적 |
| `tax` | 세금 | 취득세, 양도소득세, 재산세 |

- 기본 정렬: `display_order` 오름차순 → `term` 가나다순
- "자주 찾는 용어"는 `is_popular=true`인 용어 (`GET /glossary?popular=true`)
- 관련 용어 추천 API는 두지 않는다. 필지·단지 응답의 `glossary` 맵(필드명 → 용어 ID)으로 연결한다.

### 7.1 용어 학습 [1차: 팁·오늘의 용어 / 2차: 나머지]

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/glossary/tips` | - | 로딩 중 용어 팁 전체 (페이지네이션 없음, `ETag`) [1차] |
| GET | `/glossary/today` | - | 오늘의 용어 [1차] |
| GET | `/glossary/quiz?count=&category=&term_ids=` | - | 퀴즈 문항 (기본 3개) [2차] |
| POST | `/glossary/quiz/answers` | 필요 | 퀴즈 결과 기록(학습 기록 동기화) [2차] |
| PUT | `/glossary/bookmarks/{term_id}` | 필요 | 내 용어장에 추가 (멱등) [2차] |
| DELETE | `/glossary/bookmarks/{term_id}` | 필요 | 내 용어장에서 삭제 [2차] |
| GET | `/glossary/bookmarks` | 필요 | 내 용어장 목록 [2차] |
| GET | `/users/me/glossary-progress` | 필요 | 학습 기록 [2차] |
| PUT | `/users/me/glossary-progress` | 필요 | 기기에 쌓인 학습 기록 합치기 [2차] |

**`GET /glossary/tips` 응답**
```json
{
  "data": [
    {
      "id": "uuid",
      "text": "전용면적은 현관문 안쪽, 우리 집만 쓰는 넓이예요.",
      "term_id": "uuid",
      "contexts": ["complex", "listing"],
      "as_of": "2026-01-01|null"
    }
  ]
}
```
- 앱은 목록 전체를 저장해 두고 `ETag`로 바뀐 경우에만 다시 받는다. **화면 전환 로딩 때 서버에 요청하지 않는다**
- `contexts`: 이 팁을 보여줄 화면 `tab|complex|parcel|listing|analysis`. 앱은 이동하는 화면과 맞는 팁을 먼저 고른다
- `as_of`: 세율·한도처럼 기준일이 필요한 팁만 채운다
- `text`는 2줄 이내(한 줄 약 25자). 관리자가 검수한 팁만 내려간다
- 최소 표시 시간(기본 1.5초)·빈도 제한(3분에 한 번)·건너뛰기·끄기는 **앱 표시 정책**이다(기능명세서 F-GLOS-03). 서버는 관여하지 않는다

**`GET /glossary/today` 응답**
```json
{ "data": { "date": "2026-10-07", "term": { "...용어 1건": "..." } } }
```
- 모든 사용자에게 같은 날 같은 용어. 관리자가 정한 순서 → 없으면 `is_popular` 용어 순환
- `Cache-Control`은 그날 자정(KST)까지

**`GET /glossary/quiz` 응답**
```json
{
  "data": [
    {
      "id": "uuid", "term_id": "uuid", "type": "ox|choice",
      "question": "용적률은 땅 넓이 대비 건물 바닥면적을 모두 더한 비율이다",
      "choices": null,
      "answer": "o",
      "explanation": "맞아요. 층마다 바닥면적을 모두 더해 땅 넓이로 나눈 값이에요."
    }
  ]
}
```
- `type=choice`면 `choices`는 4개, `answer`는 정답 인덱스(0~3)
- 채점은 앱이 한다(정답·해설을 함께 내려줌). 비로그인 사용자도 풀 수 있고 기록은 기기에 남는다
- `term_ids`를 주면 그 용어로만 낸다(내 용어장 퀴즈, 틀린 용어 복습). 없으면 앱이 넘긴 복습 대상이 없을 때 무작위
- **간격 반복은 앱이 계산**한다(틀림 → 1일 뒤, 맞힘 → 간격을 늘림). 로그인 사용자는 결과를 서버에 올려 기기 간에 맞춘다

**`POST /glossary/quiz/answers` 요청**
```json
{ "answers": [ { "question_id": "uuid", "term_id": "uuid", "correct": true, "answered_at": "iso8601" } ] }
```
- 같은 `question_id` + `answered_at` 재전송은 한 번만 반영(멱등)

**학습 기록 (`/users/me/glossary-progress`)**
```json
{
  "seen_term_ids": ["uuid"],
  "terms": [ { "term_id": "uuid", "correct_streak": 2, "next_review_on": "2026-10-10" } ],
  "learned_term_count": 12,
  "learned_by_category": { "trade": 5, "land": 4, "building": 2, "tax": 1 },
  "study_dates": ["2026-10-06", "2026-10-07"],
  "current_streak_days": 2,
  "badges": [ { "code": "land_10", "earned_at": "iso8601" } ]
}
```
- "익힌 용어" = `correct_streak >= 2`
- `PUT`은 로그인 직후 기기 기록을 서버에 **합친다**: `seen_term_ids`·`study_dates`는 합집합, 용어별 상태는 `answered_at`이 더 최근인 쪽을 쓴다. `learned_*`, `current_streak_days`, `badges`는 서버가 다시 계산한다(요청에 넣어도 무시)
- `study_dates`는 최근 400일까지만 보관

---

## 8. 인증 / 계정 (Auth & Users) [2차]

모든 사용자는 소셜 계정으로 가입한다. role: `buyer`(기본, 소유 확인을 마치면 소유자로 매물 등록 가능), `admin`(내부 지정), `agent`(보류). 설계: [`AUTH.md`](./AUTH.md)

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/auth/oauth/{provider}` | - | ⚠️ `provider: naver\|kakao\|google`. 로그인. 처음 온 사람은 가입 토큰을 받는다. 네이버는 웹 인가 코드만 |
| POST | `/auth/signup` | - (가입 토큰) | ⚠️ 가입 마무리(닉네임·약관 동의) |
| POST | `/auth/refresh` | - (refresh token) | access 재발급 + refresh **rotation** |
| POST | `/auth/logout` | - (refresh token) | ⚠️ 그 refresh token 폐기(웹은 쿠키도 지움). access token은 필요 없다. 푸시 토큰 해제는 푸시가 생기면 붙인다 |
| GET | `/users/me` | 필요 | 내 정보 |
| PATCH | `/users/me` | 필요 | 닉네임·설정 수정 |
| PUT | `/users/me/consents` | 필요 | 수신동의·알림 설정 변경 (§12) — **미구현(다음 PR)** |
| DELETE | `/users/me` | 필요 | 회원 탈퇴 |

- 모두 `X-Device-Id`가 필요하다(§0). 토큰이 담긴 응답과 `/users/me`는 `Cache-Control: no-store`
- 인증이 필요한 API는 `Authorization: Bearer <access token>`. 없거나 틀리거나 만료됐거나 탈퇴한 사용자면 `401 UNAUTHORIZED`
- access token: JWT(HS256), 30분, `sub`(사용자 ID)·`role`·`iat`·`exp`. refresh token: 임의 문자열, 14일. 가입 토큰: 임의 문자열, 10분, 1회용. 서버에는 해시만 저장
- 서버 설정이 없으면 `503 SOURCE_UNAVAILABLE`: 서명 키(`PUGURIN_JWT_SECRET`, 32바이트 이상)나 DB가 없으면 이 절의 모든 API, 제공자 키가 없으면 그 제공자 로그인. 소셜 서버 장애도 `503`

**`POST /auth/oauth/{provider}` 요청**
```json
// 앱: 소셜 SDK가 준 토큰(카카오·구글만). 구글은 ID 토큰(JWT)이나 access token
{ "access_token": "소셜 SDK가 준 토큰" }
// 웹 (X-Client: web): 리다이렉트로 받은 인가 코드
{ "code": "인가 코드", "redirect_uri": "https://허용된-웹-주소/auth/callback", "state": "string", "code_verifier": "PKCE, 선택" }
```
- 앱: 서버가 **토큰이 우리 앱에 발급된 것인지** 확인한 뒤 사용자 정보를 얻는다. 다른 앱 토큰이면 `401`
  - 카카오: 토큰 정보 `app_id` = `PUGURIN_KAKAO_APP_ID`(설정이 없으면 카카오 앱 로그인 `503`), 그다음 `/v2/user/me`
  - 구글: ID 토큰은 공개키로 서명·`iss`·만료·`aud`, access token은 tokeninfo의 `aud`·`azp`. 받는 클라이언트 ID = 웹 클라이언트 ID + `PUGURIN_GOOGLE_CLIENT_IDS`(앱 클라이언트). 구글 `name`은 실명이라 `profile.nickname`은 항상 `null`
  - ⚠️ 네이버: 앱 토큰은 받지 않는다(우리 앱 것인지 확인할 공식 방법이 없음) → `400 VALIDATION_ERROR`, `field: "access_token"`. 앱도 웹 인가 코드 흐름으로 로그인한다
- 웹: `code`·`redirect_uri`·`state` 필수(없으면 `400`, `field`에 이름). ⚠️ 구글은 `code_verifier`도 필수(PKCE). 허용 목록은 https 주소만이고, 비어 있으면 웹 로그인 `503`. `redirect_uri`는 서버 허용 목록(`PUGURIN_AUTH_REDIRECT_URIS`)과 정확히 같아야 한다(아니면 `400`, `field: "redirect_uri"`). `state`는 웹이 만들어 콜백에서 확인한다. 서버는 네이버 토큰 API가 요구해서 네이버에만 넘긴다. `code_verifier`(43~128자)는 PKCE를 지원하는 카카오·구글에만 넘긴다
- 소셜 토큰·인가 코드가 틀리거나 이미 쓴 것 → `401 UNAUTHORIZED`
- 알 수 없는 `provider`, `X-Client`가 `app|web`이 아님 → `400 VALIDATION_ERROR`

**응답 — 가입한 사람**
```json
// 앱
{ "data": { "is_new_user": false, "access_token": "jwt", "refresh_token": "opaque", "user": { /* GET /users/me와 같음 */ } }, "meta": {} }
// 웹: refresh_token은 body에 없고 Set-Cookie로만 내려감
{ "data": { "is_new_user": false, "access_token": "jwt", "user": { } }, "meta": {} }
```

**응답 — 처음 온 사람 ⚠️** (토큰 대신 가입 토큰. 사용자는 아직 만들지 않는다)
```json
{ "data": { "is_new_user": true, "signup_token": "opaque, 10분, 1회용", "profile": { "nickname": "소셜 프로필 이름 또는 null" } }, "meta": {} }
```

**`POST /auth/signup` ⚠️** (명세의 "로그인 때 `agreements`를 같이 받음"을 이 단계로 옮겼다)
```json
{ "signup_token": "string", "nickname": "부산사람", "agreements": { "terms": true, "privacy": true, "age14": true, "marketing": false } }
```
- 응답은 위 "가입한 사람" 응답과 같다(`is_new_user: false`, 웹은 쿠키)
- `terms`·`privacy`·`age14` ⚠️(만 14세 이상) 중 하나라도 false거나 빠지면 `400 VALIDATION_ERROR`, `field`에 그 이름(`"age14"` 등). `marketing`은 선택(기본 false), `consents.marketing_push`·`marketing_consented_at`에 저장
- 닉네임: 앞뒤 공백을 지운 뒤 2~12자, 완성형 한글·영문·숫자만(`^[가-힣a-zA-Z0-9]+$`). 어기면 `400`, `field: "nickname"`. **중복은 허용**한다
- 가입 토큰이 없거나 만료됐거나 이미 쓴 것 → `401 UNAUTHORIZED`. 요청 값 오류(`400`)로는 가입 토큰이 소모되지 않는다
- 같은 소셜 계정이 그 사이 이미 가입했으면 새로 만들지 않고 그 계정으로 로그인한다

**`POST /auth/refresh`**
```json
// 앱 요청
{ "refresh_token": "opaque" }
// 응답 (앱)
{ "data": { "access_token": "jwt", "refresh_token": "새 opaque" }, "meta": {} }
// 응답 (웹, X-Client: web): 요청 body 없이 쿠키로 보내고, 새 refresh token도 Set-Cookie로만 받는다
{ "data": { "access_token": "jwt" }, "meta": {} }
```
- 앱이 `refresh_token`을 안 보내면 `400 VALIDATION_ERROR`. 웹은 쿠키만 읽는다(body의 토큰은 무시, 쿠키 없으면 `401`). `X-Client: web`이 없으면 쿠키를 읽지 않는다
- 매번 새 refresh token을 발급하고 이전 것은 폐기한다. 없거나 만료된 토큰 → `401`
- 폐기된 refresh token(갱신·로그아웃으로 폐기된 것) 재사용이 감지되면 해당 사용자의 모든 refresh token을 폐기하고 `401`
- ⚠️ 유예: 갱신으로 폐기된 지 30초(`PUGURIN_REFRESH_REUSE_GRACE_SECONDS`) 안이고 새 토큰이 아직 안 쓰였으면 전체 폐기 없이 `401`만(동시 갱신). 클라이언트는 갱신을 한 번에 하나만 보낸다
- 웹이 `401`을 받으면 refresh 쿠키도 지워진다(없음·만료·재사용). 단 유예 안의 동시 갱신으로 진 쪽 `401`은 쿠키를 건드리지 않는다(먼저 끝난 갱신의 새 쿠키를 지키려고)

**`POST /auth/logout`** → `204 No Content`
- 앱은 body `{ "refresh_token": "..." }`, 웹은 쿠키(`X-Client: web`). 그 토큰만 폐기한다. 모르는 토큰이거나 토큰이 없어도 `204`
- 웹은 `Set-Cookie: refresh_token=""; Max-Age=0; Path=/api/v1/auth`로 쿠키를 지운다

**`GET /users/me` 응답**
```json
{
  "id": "uuid", "nickname": "string", "role": "buyer|admin",
  "provider": "naver|kakao|google",
  "verified_ownership_count": 0,
  "active_listing_count": 0,
  "consents": {
    "chat_push": true, "interest_alert_push": true,
    "study_push": false, "study_push_time": "20:00",
    "marketing_push": false, "marketing_night_push": false,
    "marketing_consented_at": null, "marketing_reconfirm_due": null
  },
  "settings": { "loading_tips": true, "unseen_term_dots": true },
  "created_at": "2026-11-13T10:00:00+09:00"
}
```
- ⚠️ `provider` 추가(가입한 소셜)
- ⚠️ 지금은 `verified_ownership_count`·`active_listing_count`가 항상 0이다(소유 확인·매물 표가 아직 없음). `consents`는 `marketing_push`·`marketing_consented_at`만 저장값이고 나머지는 위 기본값이다(`PUT /users/me/consents`가 생기면 저장). `marketing_reconfirm_due`는 `marketing_consented_at` + 2년
- `settings`는 로그인 사용자의 기기 간 동기화용. 비로그인은 앱이 기기에 저장한다

**`PATCH /users/me`**
```json
{ "nickname": "해운대", "settings": { "loading_tips": false } }
```
- 둘 다 선택. 준 항목만 바꾼다(`settings`는 준 키만). 닉네임 규칙은 가입과 같다. `settings`에 모르는 키나 bool이 아닌 값 → `400`(`field`에 키 이름)
- 응답은 `GET /users/me`와 같다

**회원 탈퇴 (`DELETE /users/me`)** → `204 No Content` (웹은 refresh 쿠키도 지운다)
- 개인정보(닉네임, 소셜 식별자, 연락처 등)는 **즉시 파기(익명화)**. 법정 보관 대상만 분리 보관 테이블로 이동
  - 구현: 한 트랜잭션에서 소셜 연결 삭제, 닉네임 "탈퇴한 사용자", 마케팅 동의·설정 비움, `deleted_at` 기록, refresh token 행 삭제. 탈퇴 직후 access token도 바로 `401`. 커밋 뒤 카카오는 연결 끊기(어드민 키, 실패해도 탈퇴는 완료), 네이버·구글은 서버에서 끊지 않는다
- **소유 확인 결과 기록을 즉시 파기**하고, 올린 매물은 즉시 비노출 (해당 기능이 생기면 붙인다)
- 채팅 메시지는 상대방 화면에 "탈퇴한 사용자"로 표시, 보관 기간 정책(미정) 경과 후 삭제
- 같은 소셜 계정으로 **재가입 가능** (기존 계정과 연결하지 않음, 새 사용자). 재가입 제재 우회 방지(본인인증 CI 해시 보관)는 기능명세서 §7 #16에서 결정

---

## 9. 중개사 (Agents) [보류]

> **보류:** 거래 흐름이 `거래 희망자 → 소유자`로 바뀌어 중개사 API는 구현하지 않는다. 아래는 재개할 때 참고하도록 v0.4 내용을 그대로 남긴다. 보류 중에는 라우트를 등록하지 않는다.

### 9.1 중개사 승격 신청
`buyer`로 가입·로그인한 뒤 신청한다 (업로드 인증 문제 해소).

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/agents/me/application` | 필요(buyer) | 중개사 승격 신청 |
| GET | `/agents/me/application` | 필요 | 신청 상태·반려 사유 조회 |
| PATCH | `/agents/me/profile` | 중개사(승인) | 사무소 소개, 사진, 취급 지역 수정 |

**`POST /agents/me/application` 요청**
```json
{
  "office_name": "string",
  "representative_name": "string",
  "business_registration_no": "string(10자리)",
  "brokerage_registration_no": "string(중개사무소 등록번호)",
  "office_address": "string",
  "office_phone": "string",
  "license_doc_file_id": "uuid(선택, 자동 검증 실패 시 필수)"
}
```
- 사무소 좌표는 서버가 `office_address`를 지오코딩해 산출 (클라이언트 좌표 미수신)
- **검증:** 국세청 사업자 상태조회(계속사업자 여부). 중개업자 등록번호·상호·대표자 일치 확인은 조회 공급처가 없어 **관리자 수동 심사**로 한다(공급처가 생기면 `auto_verified` 자동 승인)
- 불일치/조회 실패 시 `pending` → 관리자 수동 심사(§15). 이때 `license_doc_file_id` 필수
- 이미 `pending`인 신청이 있으면 `409 CONFLICT`
- 승인/반려 시 푸시 알림(`agent_application_result`)

### 9.2 중개사 조회 (공개)

| Method | Path | 설명 |
|---|---|---|
| GET | `/agents?lat=&lng=&radius_m=` | 주변 승인 중개사 목록 (`radius_m` 기본 1000, 최대 5000) |
| GET | `/agents/{id}` | 프로필 |

**`GET /agents/{id}` 응답**
```json
{
  "id": "uuid", "office_name": "string", "representative_name": "string",
  "brokerage_registration_no": "string", "office_address": "string",
  "office_phone": "string", "lat": 0.0, "lng": 0.0,
  "intro": "string", "photo_url": "string",
  "chat_response_rate": 0.92, "median_response_minutes": 14
}
```
- `office_phone`은 앱에서 **바로 전화 걸기** 버튼으로 사용. 공인중개사법상 공개 대상 정보
- 승인되지 않은 중개사는 목록·상세 모두 `404`
- 라우트는 `/agents/me/...`를 `/agents/{id}`보다 먼저 등록

---

## 10. 관심 단지·경매 물건·매물 찜 (Interests)

**관심 단지·관심 경매 물건은 로그인한 회원만 쓴다.** access token(`Authorization: Bearer`)으로 회원 계정에 저장하므로 기기를 바꿔도 목록이 따라간다. 토큰이 없거나 틀리거나 만료됐으면 `401 UNAUTHORIZED`(앱은 로그인 안내 창을 띄운다). 주간 리포트는 관심 단지 기준이다([`INTEREST_COMPLEX_REPORT.md`](./INTEREST_COMPLEX_REPORT.md)). 관심 지역은 두지 않는다. 매물 찜은 3차.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/interests` | 필요 | 내 관심 id 목록 (별 표시용, 최근 등록 순). `complexes`·`auctions` |
| PUT | `/interests/complexes/{complex_id}` | 필요 | 관심 단지 등록 (멱등) |
| DELETE | `/interests/complexes/{complex_id}` | 필요 | 해제 (멱등, `204`) |
| GET | `/interests/complexes` | 필요 | 목록 (단지별 최신 매매 포함) |
| PUT | `/interests/auctions/{auction_id}` | 필요 | 관심 경매·공매 물건 등록 (멱등) |
| DELETE | `/interests/auctions/{auction_id}` | 필요 | 해제 (멱등, `204`) |
| GET | `/interests/auctions` | 필요 | 목록 (끝난 물건 포함) |
| GET | `/notifications` | 필요 | 알림함 (§12, 주간 리포트가 여기 쌓인다) |
| PUT | `/interests/listings/{listing_id}` | 필요 | 매물 찜 [3차] |
| DELETE | `/interests/listings/{listing_id}` | 필요 | 찜 해제 [3차] |
| GET | `/interests/listings` | 필요 | 찜 목록 [3차] |

- 등록은 `PUT`으로 멱등 처리. 다시 넣어도 처음 등록 시각이 그대로 온다.
- 단지·경매는 회원당 종류별 **최대 200개**. 넘으면 `409 CONFLICT`. 이미 있는 대상을 다시 넣는 건 한도와 상관없이 `200`.
- 없는 단지·물건은 `404`. 서버에 DB가 없으면 `503 DATA_NOT_READY`.
- 응답은 회원마다 달라서 `Cache-Control: private, no-cache`로 내린다(ETag 재검증은 된다).
- 최근 본 매물·단지는 **앱 로컬 저장** (서버 API 없음)
- 예전 기기 단위 목록(`X-Device-Id`, 마이그레이션 0012)은 계정으로 옮기지 않고 0015에서 버렸다(결정). 0015 뒤로는 회원만 넣을 수 있어 버려진 것은 그 전에 쌓인 기기 목록뿐이다

**`PUT /interests/complexes/{complex_id}` · `PUT /interests/auctions/{auction_id}` 응답**
```json
{ "data": { "target_id": "6f1d2a8e-...", "added_at": "2026-11-16T14:02:11+09:00" } }
```

**`GET /interests` 응답**
```json
{ "data": { "complexes": ["6f1d2a8e-..."], "auctions": ["CA-41-2025-1001-1"] } }
```

**`GET /interests/complexes` 응답**
```json
{
  "data": [
    {
      "complex": { "...": "GET /complexes/{id}의 data와 같음" },
      "latest_sale": { "...": "TransactionOut, 해제 제외 가장 최근 매매. 없으면 null" },
      "added_at": "2026-11-16T14:02:11+09:00"
    }
  ],
  "meta": { "total": 1, "max_items": 200 }
}
```
- 실거래 데이터에서 사라진 단지는 목록에서 빠진다.

**`GET /interests/auctions` 응답**
```json
{
  "data": [ { "auction": { "...": "GET /auctions 목록 항목과 같음" }, "added_at": "..." } ],
  "meta": { "total": 1, "max_items": 200, "source_attribution": "대법원 법원경매정보", "source_url": "https://www.courtauction.go.kr/" }
}
```
- 매각·취하로 끝난 물건도 `auction.is_closed = true`로 남는다. 원천에서 지워진 물건만 빠진다.

---

## 11. 채팅 (Chat) [2차]

**매물 문의 전용.** 문의자 ↔ 그 매물을 올린 소유자만 대화한다. 매물과 무관한 사용자 간 채팅은 제공하지 않는다.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/chat/rooms` | 필요 | 매물 문의 채팅방 생성 또는 기존 방 반환 |
| GET | `/chat/rooms?role=` | 필요 | 내 채팅방 목록. `role=inquirer`(내가 문의한 방) `\|owner`(내 매물로 들어온 문의), 없으면 전체 |
| GET | `/chat/rooms/{room_id}` | 필요(참여자) | 방 정보 (상대 닉네임, 내 역할, 매물 요약) |
| GET | `/chat/rooms/{room_id}/messages` | 필요(참여자) | 히스토리 (`before_id` 커서, 기본 30개) |
| POST | `/chat/rooms/{room_id}/messages` | 필요(참여자) | **REST 전송 폴백** (WS 불가 시) |
| POST | `/chat/rooms/{room_id}/read` | 필요(참여자) | 읽음 처리 `{ "last_read_message_id": "uuid" }` |
| POST | `/chat/rooms/{room_id}/leave` | 필요(참여자) | 방 나가기 (내 목록에서 숨김) |
| PUT | `/users/me/blocks/{user_id}` | 필요 | 상대 차단 (멱등) |
| DELETE | `/users/me/blocks/{user_id}` | 필요 | 차단 해제 |
| GET | `/users/me/blocks` | 필요 | 차단 목록 |
| WS | `/ws/chat` | 최초 프레임 | 실시간 송수신 (한 연결로 내 모든 방 수신) |

**`POST /chat/rooms` 요청**
```json
{ "listing_id": "uuid" }
```
- 같은 (문의자, 매물) 조합이 있으면 **새로 만들지 않고 기존 방을 `200`으로 반환** (신규는 `201`)
- 소유자는 방을 먼저 만들 수 없다(문의로만 시작 — 스팸 방지). 자기 매물에 문의 → `403`
- 숨김·만료·삭제된 매물, 탈퇴한 소유자 → `404`
- 거래완료(`sold`) 매물 → `409` (기존 방은 그대로 쓸 수 있음)
- 소유자가 나를 차단했으면 → `403` (차단 사실은 알리지 않고 "문의할 수 없는 매물이에요"로 표시)
- 소유자 연락처는 응답에 넣지 않는다

**`GET /chat/rooms/{room_id}` 응답**
```json
{
  "id": "uuid",
  "my_role": "inquirer|owner",
  "counterpart": { "user_id": "uuid", "nickname": "string", "is_withdrawn": false },
  "listing": { "id": "uuid", "title": "string", "status": "active|reserved|sold|hidden|expired", "asking_summary": "매매 15억 · 34평" },
  "can_send": true
}
```
- `can_send`: 차단(어느 쪽이든)·상대 탈퇴 시 `false`. 앱은 \"메시지를 보낼 수 없어요\"만 표시한다(누가 차단했는지 알리지 않음)

**`POST /chat/rooms/{room_id}/messages` 요청 (REST·WS 공통 필드)**
```json
{ "client_message_id": "uuid(앱 생성)", "content": "string(1~1000자)" }
```
- 같은 `client_message_id` 재전송 시 **기존 메시지를 그대로 반환** (중복 저장 없음)
- **텍스트만** 보낼 수 있다(사진 전송은 기능명세서 §7 #18에서 결정)

**메시지 주의 표시 (`warnings`)**
- 서버가 저장할 때 내용을 검사해 메시지 객체에 `warnings` 배열을 붙인다. 메시지는 막지 않는다
- 값: `account_number`(계좌번호 형식) `|external_messenger`(카카오톡 아이디·오픈채팅 등) `|external_link`(URL)
- 앱은 `warnings`가 있으면 보낸 쪽·받은 쪽 모두에게 주의 문구를 붙인다. 채팅방 상단 고정 안전 안내 문구는 앱이 가진다
- 감지 규칙은 기능명세서 §7 #18에서 확정

**WS 프로토콜**
```json
// 1) 연결 직후 클라→서버 (5초 내 미전송 시 4401 close)
{ "type": "auth", "token": "access_token" }
// 서버→클라
{ "type": "auth_ok" }

// 전송 클라→서버
{ "type": "message", "room_id": "uuid", "client_message_id": "uuid", "content": "string" }
// 서버→클라 (본인에게는 ack 겸용)
{ "type": "message", "id": "uuid", "room_id": "uuid", "client_message_id": "uuid", "sender_id": "uuid", "content": "string", "warnings": [], "sent_at": "iso8601" }
{ "type": "read_receipt", "room_id": "uuid", "reader_id": "uuid", "last_read_message_id": "uuid" }
{ "type": "error", "code": "ROOM_NOT_FOUND|FORBIDDEN|CANNOT_SEND|RATE_LIMITED", "client_message_id": "uuid|null" }
// 연결 유지
{ "type": "ping" } / { "type": "pong" }
```
- 토큰은 **쿼리 파라미터로 받지 않는다** (프록시/서버 로그 유출 방지)
- 참여자가 아닌 방으로 전송 → `error: FORBIDDEN` (연결은 유지). 차단·상대 탈퇴 → `error: CANNOT_SEND`
- 메시지는 DB 저장 후 Redis pub/sub으로 전 인스턴스에 브로드캐스트
- 수신자 미접속 시 푸시(`chat_message`, 수신동의 `chat_push` 기준)
- 전송 제한: 사용자당 초당 5건
- 신고는 `/reports`(`target_type: chat_room`)로 통합 (§13)

---

## 12. 알림 (Notifications) [2차]

**알림함(`/notifications`)은 구현됐다.** 지금 담기는 건 관심 단지 주간 리포트(`kind = interest_report`) 하나다. 나머지 트리거는 아래 목록대로 2차.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/notifications` | 필요 | 알림 목록 (최신순, `page`·`page_size`≤50). `meta.unread_count` 포함 (구현됨) |
| GET | `/notifications/{id}` | 필요 | 한 통 (`payload` 포함). 남의 알림·없는 id는 `404` (구현됨) |
| POST | `/notifications/read` | 필요 | 읽음 처리 `{ "ids": ["uuid"] }` 또는 `{ "all": true }` (`204`, 구현됨) |
| GET | `/notifications/settings` | 필요 | 주간 리포트 받기 설정 (키가 없으면 true, 구현됨). 아래 응답 |
| PUT | `/notifications/settings` | 필요 | 켜고 끄기 `{ "weekly_report": false }` → GET과 같은 모양으로 응답. 다른 키는 `422` (구현됨). 끄면 저장된 이메일 주소와 인증 대기도 지운다 |
| POST | `/notifications/email` | 필요 | 이메일 인증 코드 보내기 `{ "email": "a@b.com" }` → `204` |
| POST | `/notifications/email/verify` | 필요 | 코드 확인 `{ "code": "123456" }` → `200`(GET settings와 같은 모양) |
| DELETE | `/notifications/email` | 필요 | 저장된 주소와 인증 대기를 지움 → `204`. 메일 발송 설정이 꺼져 있어도 DB만 있으면 동작한다 |
| GET | `/email/unsubscribe?u={user_id}&token={token}` | 불필요 | 수신 거부 확인 HTML 페이지(버튼이 같은 주소로 POST). 아무것도 바꾸지 않는다. `Cache-Control: no-store`. `X-Device-Id`도 필요 없다 |
| POST | `/email/unsubscribe?u={user_id}&token={token}` | 불필요 | 수신을 끄고 "수신을 껐어요" 페이지(200)를 돌려준다. 확인 버튼과 RFC 8058 원클릭(`List-Unsubscribe=One-Click`, 본문은 무시)이 같이 쓴다. 토큰이 지금 저장된 주소의 것일 때만 지우고, 틀리거나 주소가 없어도 같은 200 페이지다. 메일 발송 설정이 꺼져 있어도 동작한다 |
| PUT | `/devices/{device_id}` | 필요 | 푸시 토큰 등록/갱신 `{ "push_token": "string", "platform": "ios\|android" }` |
| DELETE | `/devices/{device_id}` | 필요 | 푸시 토큰 해제 |

- 이메일 리포트 ([`EMAIL_REPORT.md`](./EMAIL_REPORT.md)). 세 이메일 경로 모두 `Cache-Control: private, no-cache`
  ```json
  { "data": { "weekly_report": true, "email_available": true,
              "email": { "address": "a@b.com", "verified": true },
              "pending_email": null } }
  ```
  - `email_available`: 서버에 메일 발송 계정(`PUGURIN_SMTP_USER`·`PUGURIN_SMTP_PASSWORD`)이 있는지. 없으면 코드 보내기·확인은 `503 SOURCE_UNAVAILABLE`(지우기는 예외)
  - `email`: 인증을 마친 주소(리포트를 받는 곳). `pending_email`: 코드를 보냈지만 인증 전인 주소(10분 안). 새 주소로 다시 인증해도 마치기 전까지는 원래 주소로 받는다
  - 주소는 앞뒤 공백을 떼고 소문자로 저장한다. 형식이 틀리거나 254자를 넘으면 `400`
  - 코드는 6자리 숫자, 10분 유효. 다시 받기는 60초 뒤부터, 회원당 하루 5번까지이며 넘으면 `429 RATE_LIMITED`. 서버 하루 발송 상한(400통)에 걸리거나 메일을 못 보내면 `503`
  - 코드가 틀리면 `400`(남은 횟수가 메시지에 있다). 만료됐거나 5번 틀려 대기가 지워졌거나 대기가 없으면 `410 EXPIRED`
- 알림 목록 항목: `id`, `kind`, `period_start`(리포트 주의 월요일), `title`, `summary`, `read_at`, `created_at`. 상세는 여기에 `payload`가 붙는다. 응답은 `Cache-Control: private, no-cache`
- 주간 리포트는 매주 월요일 08:00 KST에 worker가 만든다. 지난주(월~일)에 끝난 수집까지 들어가며, 월요일 04:00 수집은 다음 주 것이라 반영되지 않는다(마지막 반영 수집은 일요일 04:00). 관심 단지가 있고 `weekly_report`를 끄지 않은 회원에게만, 같은 주·회원은 한 통만, 90일 지나면 지운다 ([`INTEREST_COMPLEX_REPORT.md`](./INTEREST_COMPLEX_REPORT.md))
- 푸시 토큰은 경로가 아니라 **body**로 받는다 (경로는 `X-Device-Id`와 같은 device_id)
- 웹 푸시는 범위 밖이다. 웹 사용자는 `/notifications`(알림함)로 확인한다
- 트리거:
  - `chat_message` — 새 채팅 (수신자 오프라인 시)
  - `interest_complex_new_transaction` — 관심 단지 신규 **적재** 거래 (ETL 후 1회 묶음 발송)
  - `listing_status_changed` — 찜한 매물 `sold` 전환
  - `ownership_revoked` — 소유권 변동·관리자 조치로 소유 확인이 해제되고 매물이 숨겨짐 (사유 포함)
  - `sanction_applied` — 매물 숨김·사용자 정지 등 제재 (사유, 이의제기용 `sanction_id` 포함)
  - `appeal_result` — 이의제기 결과
  - `study_reminder` — 학습 알림 (오늘의 용어, `study_push` 켠 사용자만, 21~08시 발송 안 함)
  - ~~`agent_application_result`~~ — 중개사 보류
- "신규 거래"는 **새로 적재된 거래**를 뜻한다 (계약일은 최대 30일 이전일 수 있음). 알림 문구에 계약일을 명시
- **학습 알림**: `PUT /users/me/consents`의 `study_push`(기본 false), `study_push_time`(`HH:MM`, 기본 `20:00`, 08:00~20:59만 허용). 정보성 알림이라 `(광고)`를 붙이지 않는다. 광고·이벤트 내용을 섞으면 광고성 규칙을 따른다
- **광고성 푸시 수신동의 (정보통신망법)**
  - `PUT /users/me/consents`로 `marketing_push`, `marketing_night_push`(21~08시) 별도 관리
  - 동의·철회 일시를 기록, 동의 후 **2년마다 재동의** 요청 (`marketing_reconfirm_due`)
  - 광고성 메시지 제목에 `(광고)` 표기는 발송 서비스에서 강제

---

## 13. 신고·이의제기 (Reports & Appeals) [2차]

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/reports` | 필요 | 신고 생성 `{ "target_type": "listing\|chat_room\|user", "target_id", "reason", "detail" }` |
| GET | `/reports/me` | 필요 | 내 신고 처리 상태 |
| POST | `/appeals` | 필요 | 제재 이의제기 `{ "sanction_id": "uuid", "content": "string(10~1000자)" }` |
| GET | `/appeals/me` | 필요 | 내 이의제기 상태·결과 |

- `reason`: `fake_listing|not_owner|wrong_price|spam|abuse|illegal_brokerage|etc`
  - `not_owner`: 소유자 아님 의심 / `illegal_brokerage`: 소유자를 가장한 중개 영업
- 같은 사용자의 같은 대상 중복 신고는 `409 CONFLICT`
- **자동 비노출은 신고 건수가 아니라 신뢰도 가중 점수로 판단한다** (경쟁 업체 신고 악용 방지)
  - 신고자 가중치: 가입 기간, 과거 신고 인용률, 동일 기기·동일 IP 대량 가입 여부
  - 점수가 임계치(정책 미정) 이상이면 관리자 큐에 **우선순위 상향**. 비노출은 원칙적으로 관리자 판단
  - 예외: `fake_listing`·`not_owner`가 고신뢰 신고자 다수에게서 접수되면 **임시 비노출** 후 관리자 확정
- 이의제기는 제재(`sanction_id`, `sanction_applied` 알림에 포함) 하나당 한 번. 두 번째는 `409`
- 소유권 변동으로 자동 해제된 소유 확인은 이의제기 대상이 아니다. 소유 확인(§16.1)을 다시 받으면 된다

---

## 14. 파일 업로드 (Uploads) [2차]

presigned URL 방식으로 확정.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/uploads` | 필요 | 업로드 준비 → `file_id` + presigned PUT URL 발급 |
| POST | `/uploads/{file_id}/complete` | 필요(업로더) | 업로드 완료 확인 (크기·MIME 검증, 이미지 썸네일 생성 트리거) |
| GET | `/uploads/{file_id}` | 용도별 | 조회용 URL 반환 |

**`POST /uploads` 요청**
```json
{ "purpose": "listing_image|profile_image", "content_type": "image/jpeg", "size_bytes": 1048576 }
```
- 이미지 → `public/` prefix, 공개 CDN URL
- 허용: 이미지 jpeg/png/webp 최대 10MB
- **소유 확인 서류는 받지 않는다**(§16.1은 외부 확인). `agent_license_doc`(중개사 자격 서류)는 보류
- `complete`되지 않았거나 24시간 내 어떤 엔티티에도 연결되지 않은 파일은 배치로 삭제

---

## 15. 관리자 (Admin) [2차] — 내부용, `role=admin` 전용

| Method | Path | 설명 |
|---|---|---|
| GET | `/admin/reports?status=open` | 신고 큐 (신뢰도 점수 내림차순) |
| POST | `/admin/reports/{id}/resolve` | 처리 `{ "action": "dismiss\|hide_target\|restore_target\|ban_user\|revoke_ownership", "reason": "string" }` |
| GET | `/admin/ownerships?user_id=&listing_id=` | 소유 확인 **결과 기록** 조회 (실명·등기 내용은 저장하지 않으므로 없음) |
| POST | `/admin/ownerships/{id}/revoke` | 소유 확인 해제 + 관련 매물 숨김 `{ "reason": "string" }` |
| GET | `/admin/appeals?status=open` | 이의제기 큐 |
| POST | `/admin/appeals/{id}/resolve` | `{ "decision": "uphold\|withdraw", "reason": "string" }` (유지/철회) |
| GET | `/admin/audit-logs` | 관리자 조치 이력 |
| PUT | `/admin/glossary/{term_id}` | 용어 해설 등록/수정 |
| GET/POST | `/admin/glossary/tips` | 로딩 팁 목록·추가 |
| PATCH/DELETE | `/admin/glossary/tips/{id}` | 팁 수정(`status: draft\|reviewed` 포함)·삭제 |
| GET/POST | `/admin/glossary/quiz` | 퀴즈 문항 목록·추가 |
| PATCH/DELETE | `/admin/glossary/quiz/{id}` | 문항 수정(`status` 포함)·삭제 |
| PUT | `/admin/glossary/today-schedule` | 오늘의 용어 순서 `{ "items": [ { "date": "2026-10-08", "term_id": "uuid" } ] }` |
| ~~GET/POST~~ | ~~`/admin/agent-applications...`~~ | 중개사 수동 심사 — 보류 |

- 모든 관리자 조치는 감사 로그(누가·언제·무엇을·사유)에 기록. `revoke_ownership`, `ban_user`, `hide_target`은 `sanction_applied` 알림을 보낸다
- 팁·퀴즈는 `status=reviewed`만 공개 API(§7.1)에 나간다. 팁 `text`는 2줄(약 50자) 이내 검증

---

## 16. 매물 (Listings) [2차] — 소유자가 직접 등록하는 현재 판매 중 매물

실거래가(과거 확정 거래)와 별개. 등록자는 **소유 확인(§16.1)을 통과한 일반 사용자**다. 공인중개사법 제18조의2 표시·광고 명시사항을 소유자 매물에도 자체 기준으로 적용한다.

| Method | Path | Auth | 설명 |
|---|---|---|---|
| GET | `/listings` | - | 매물 목록 (필터, 페이지네이션) |
| GET | `/listings/{id}` | - | 매물 상세 (실거래 비교·안전 안내 포함) |
| POST | `/listings` | 필요(소유 확인) | 매물 등록 |
| PATCH | `/listings/{id}` | 필요(본인) | 매물 수정 |
| DELETE | `/listings/{id}` | 필요(본인) | 매물 삭제 (soft delete) |
| PATCH | `/listings/{id}/status` | 필요(본인) | `active\|reserved\|sold` |
| POST | `/listings/{id}/renew` | 필요(본인) | 노출 기간 연장 + **등기 재조회** |
| GET | `/users/me/listings` | 필요 | 내 매물 목록 (숨김·만료 포함) |

**`GET /listings` 쿼리**

| 파라미터 | 설명 |
|---|---|
| `bbox` 또는 `region_code` | 둘 중 하나 필수 (둘 다 없으면 `400`) |
| `property_type` | 단일, 필수 |
| `deal_type` | `sale\|jeonse\|monthly`, 기본 `sale` |
| `price_*` / `deposit_*` / `rent_*` | 거래유형별 가격 필터 (§0 규칙) |
| `exclusive_area_pyeong_min/max` / `land_area_pyeong_min/max` | 면적 필터 |
| `sort` | `created_desc`(기본) `\|price_asc\|price_desc` |

**`POST /listings` 요청**
```json
{
  "ownership_id": "uuid(§16.1에서 참으로 확인된 결과)",
  "property_type": "apartment|officetel|villa|land",
  "deal_type": "sale|jeonse|monthly",
  "price": 0, "deposit": 0, "monthly_rent": 0,
  "exclusive_area_m2": 0.0, "supply_area_m2": 0.0,
  "floor": 0, "total_floors": 0,
  "approval_date": "YYYY-MM-DD(사용승인일)",
  "direction": "south|southeast|...", "direction_basis": "거실|안방 등 방향 기준",
  "room_count": 0, "bathroom_count": 0,
  "move_in_date": "YYYY-MM-DD|immediate|negotiable",
  "parking_count": 0,
  "maintenance_fee": { "monthly_total": 0, "includes": ["common", "water", "electricity", "gas", "internet", "tv"] },
  "land_category": "string(토지 전용: 지목)",
  "title": "string", "description": "string",
  "image_file_ids": ["uuid"],
  "options": { "elevator": true }
}
```
- **소재지는 따로 받지 않는다.** `ownership_id`의 확인된 소재지(동·호수 포함)를 쓴다. 남의 `ownership_id`, 결과가 거짓이거나 해제된 `ownership_id` → `403`
- 같은 부동산·같은 거래유형으로 게시 중인 매물이 있으면 `409`
- **필수 항목**: 면적, 가격, 종류, 거래 형태 / 건축물: 총층수, 사용승인일, 방향(기준 포함), 방·욕실 수, 입주가능일, 주차대수, 관리비 / 토지: 지목. 누락 → `400 VALIDATION_ERROR (field: 누락 항목)`
- 좌표는 서버가 소재지 지오코딩으로 산출. 동·호수는 공개 응답에 포함하지 않음
- 거래유형별 가격 필드 규칙은 §0 표를 따른다
- 등록 후 **30일이 지나면 자동 만료**(비노출). `renew`로 재확인해야 연장 (허위·방치 매물 방지)
- 본인 매물이 아니면 `403 FORBIDDEN`

**`GET /listings/{id}` 응답**
```json
{
  "...매물 필드": "...",
  "owner": { "nickname": "string", "ownership_verified": true, "co_owned": false, "registered_by": "owner" },
  "market_comparison": {
    "basis": "same_complex_area|same_dong_land_category",
    "period_months": 12,
    "median_price": 1420000000, "median_deposit": null, "median_monthly_rent": null,
    "transaction_count": 6,
    "data_as_of": "iso8601"
  },
  "safety": {
    "checklist": ["registry_check", "id_match", "owner_account", "move_in_report"],
    "jeonse_ratio_reference": { "ratio": 0.68, "basis": "same_complex_area", "sale_transaction_count": 6 },
    "notice": "서비스는 근저당·압류를 확인해 주지 않아요. 계약 전 등기부등본을 직접 발급해 확인하세요."
  },
  "status": "active", "expires_at": "iso8601", "view_count": 0, "created_at": "iso8601"
}
```
- `owner`에 연락처·실명은 없다. 문의는 채팅(§11)으로만 한다
- `market_comparison`: 아파트·오피스텔·빌라는 같은 단지·같은 평형, 토지는 같은 법정동·같은 지목의 최근 12개월 실거래 중위값. 해제 거래 제외. 표본이 없으면 `null`. **평가 문구는 내리지 않는다**(숫자만)
- `safety.checklist`: 앱이 문구로 바꿔 보여주는 체크리스트 코드. 모든 매물에 내려간다
- `safety.jeonse_ratio_reference`: **전세 매물만**. 보증금 ÷ 비교 기준 매매 중위값. 매매 표본이 없으면 `null`(앱은 \"비교할 매매 거래가 부족해요\")
- `view_count`는 Redis 카운터 기반(근사치), 동일 디바이스 24시간 내 중복 조회는 1회로 집계

**`POST /listings/{id}/renew` 응답**
```json
{ "data": { "expires_at": "iso8601", "ownership_status": "verified|revoked|recheck_pending" } }
```
- 연장할 때 **등기를 한 번 다시 조회**해 소유권 최종 변동 기준값만 비교한다(개인정보 불필요)
- 값이 바뀌었으면 `revoked`: 연장하지 않고 매물을 숨기며 `ownership_revoked` 알림
- 외부 장애면 `recheck_pending`: 연장은 해 주고 다음 날 배치로 다시 조회

### 16.1 소유 확인 (Ownership Verifications) [2차]

외부 휴대폰 본인인증 결과를 등기 조회 대행 API의 현재 소유자와 대조한다. **서버는 결과(참/거짓)만 저장**하고, 실명·생년월일·등기 내용은 대조 직후 폐기한다(DB·로그 모두).

| Method | Path | Auth | 설명 |
|---|---|---|---|
| POST | `/ownership-verifications` | 필요 | 확인 시작 → 외부 본인인증 URL 발급 |
| POST | `/ownership-verifications/{id}/complete` | 필요(시작한 본인) | 본인인증 결과 수신 → 등기 대조 → 결과 |
| GET | `/users/me/ownerships` | 필요 | 내 소유 확인 결과 목록 |

**흐름**
```
앱/웹 ── POST /ownership-verifications ──▶ 서버 (확인 건 생성, 본인인증 URL 발급)
앱/웹 ── 외부 본인인증 화면 (앱: 인앱 브라우저, 웹: 새 창·리다이렉트) ──▶ 본인인증사
본인인증사 ── return_url로 복귀 (identity_tx_id) ──▶ 앱/웹
앱/웹 ── POST /ownership-verifications/{id}/complete ──▶ 서버
서버 ── 본인인증사에 서버 간 조회 (서명 검증) → 실명·생년월일
서버 ── 등기 조회 대행 API → 현재 소유자 이름·생년월일 앞 6자리, 소유권 최종 변동 접수번호
서버 ── 대조 → 결과 저장 → 실명·생년월일·등기 내용 폐기
```

**`POST /ownership-verifications` 요청 / 응답**
```json
// 요청
{
  "address": "부산 해운대구 우동 1407",
  "unit_detail": "101동 1203호",
  "agreements": { "identity_and_registry_processing": true },
  "return_url": "pugrin://ownership/callback | https://허용된-웹-주소/ownership/callback"
}
// 응답 201
{ "data": { "id": "uuid", "identity_verification_url": "https://본인인증사/...", "expires_at": "iso8601(15분)", "remaining_attempts_today": 2 } }
```
- 처리 위탁 동의(`agreements.identity_and_registry_processing`)가 없으면 `400`
- `return_url`은 서버 허용 목록과 같아야 한다
- 소재지를 특정할 수 없으면(동·호수 누락, 등기에 없는 주소) `400 VALIDATION_ERROR`
- **사용자당 하루 3회**(KST 자정 초기화). 초과 → `429` + `Retry-After`. 외부 장애로 끝난 시도는 횟수에서 빼 준다

**`POST /ownership-verifications/{id}/complete` 요청 / 응답**
```json
// 요청
{ "identity_tx_id": "본인인증사가 돌려준 거래 ID" }
// 응답 200
{
  "data": {
    "result": "verified|not_owner|unsupported_owner_type|cancelled",
    "ownership": {
      "id": "uuid", "address": "부산 해운대구 우동 1407", "unit_detail": "101동 1203호",
      "co_owned": false, "verified_at": "iso8601", "status": "verified"
    }
  }
}
```
- `verified`: 등기 현재 소유자(공유자 포함) 중 한 명과 이름·생년월일이 모두 같음. 공유자 중 한 명이면 `co_owned: true` (공동소유 허용 여부는 기능명세서 §7 #14)
- `not_owner`: 일치하는 소유자 없음. `ownership`은 `null`, 결과 기록(거짓)만 남긴다
- `unsupported_owner_type`: 법인 소유·신탁 등기 등 개인 소유자가 없어 자동 확인 불가. 등록 불가
- `cancelled`: 사용자가 본인인증을 취소·실패. 아무것도 저장하지 않고 시도 횟수도 세지 않는다
- 본인인증사·등기 조회 대행사 장애 → `503 SOURCE_UNAVAILABLE` (시도 횟수에서 빼 줌)
- 이미 끝난 확인 건을 다시 `complete` → 처음 결과를 그대로 반환(멱등)

**저장하는 결과 기록** (`ownerships`)

| 필드 | 설명 |
|---|---|
| `user_id` | 확인받은 사용자 |
| `registry_unique_no`, `address`, `unit_detail` | 부동산 식별값 |
| `result` | `verified\|not_owner\|unsupported_owner_type` |
| `co_owned` | 공유자 중 한 명으로 확인됐는지 |
| `ownership_change_ref` | 갑구 마지막 소유권 등기 접수번호 (연장 시 재조회 비교용) |
| `status` | `verified\|revoked` (+ `revoked_reason: ownership_changed\|admin`) |
| `providers` | 사용한 본인인증사·등기 조회 대행사 |
| `verified_at`, `revoked_at` | 시각 |

- 이 조합도 \"이 사람이 이 집 소유자\"라는 재산 정보이므로 **본인과 관리자만** 조회한다. 공개 응답에는 `ownership_verified`, `co_owned`만 나간다
- 탈퇴 시 즉시 파기. 관련 매물이 모두 내려간 뒤의 보관 기간은 법률 검토 후 확정(기능명세서 §7 #4)

---

## 확정 필요한 정책

전체 목록과 우선순위는 [기능명세서 §7](./FEATURE_SPEC.md)을 따른다. API 형태에 직접 영향을 주는 항목만 적는다.

1. 신고 신뢰도 점수 산식과 임계치 (§13) — 기능명세서 §7 #17
2. 채팅 메시지 보관 기간 (§11, §8 탈퇴) — #21
3. 줌 레벨별 집계 단위 경계값 (§2) — #26
4. 매물 `sold` 전환 시 실거래가 자동 매칭 여부 (§16) — #31
5. 토지 정보 공급처와 1차 토지 범위 (§5, §6) — #1
6. 외부 본인인증사·등기 조회 대행사 선정: 소유자 생년월일·소유권 변동 접수번호 제공 여부에 따라 §16.1 대조 방식이 바뀜 — #13
7. 공동소유·법인·신탁 처리 (§16.1 `co_owned`, `unsupported_owner_type`) — #14, #15
8. 본인인증 CI 해시 보관 여부 (§8 탈퇴·재가입, §16.1 시도 횟수) — #16
9. 채팅 주의 표시 감지 규칙, 사진 전송 허용 여부 (§11) — #18
10. 직거래 대표값 기본 포함 여부 (§2 `exclude_direct` 기본값) — #23
11. 조회 기간 상한 (§2 `period_months`) — #25
