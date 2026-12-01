# DB 스키마 초안 (ERD, 이슈 #4)

PostgreSQL 16 + PostGIS 기준 **초안**입니다. 근거가 되는 실제 응답 조사는 [`API_RESEARCH.md`](./API_RESEARCH.md), API 계약은 [`API_SPEC.md`](./API_SPEC.md)를 봅니다.
1차(실거래가·토지·용어)는 DDL까지, 2·3차는 테이블 윤곽만 적었습니다. 확정 후 Alembic 마이그레이션으로 옮깁니다.

## 1. 원칙

1. 지역은 **법정동 코드**로 통일한다 (시군구 5자리 / 법정동 10자리).
2. 금액은 **원(bigint)**, 면적은 **㎡**로 저장한다. 원천의 만원·평 단위는 적재할 때 바꾼다.
3. 좌표는 `geometry(Point, 4326)` + GiST. **거리 조회는 `geography` 캐스팅**으로 미터 단위로 한다.
4. 거래는 `source_key`로 **멱등 upsert**한다. 원천에 삭제 신호가 없으므로 재수집에서 사라진 행은 **삭제 표시(`deleted_at`)** 한다.
5. 좌표는 서버가 지오코딩으로 만든다. 지번이 가려진 거래는 법정동 중심점에 두고 `location_precision='dong'`으로 표시한다.
6. 원천 응답의 의미를 바꾸는 가공(예: 갱신 계약·지분거래 제외)은 **저장 단계가 아니라 조회·집계 단계**에서 한다. 원천 값은 그대로 남긴다.

## 2. 1차 ERD

```mermaid
erDiagram
    regions ||--o{ regions : "상위 지역"
    regions ||--o{ complexes : "소재 법정동"
    regions ||--o{ transactions : "거래 법정동"
    complexes ||--o{ complex_area_types : "평형"
    complexes ||--o{ transactions : "단지"
    etl_runs ||--o{ transactions : "최초·최종 확인"
    etl_runs ||--o{ source_fetch_log : "수집 기록"
    glossary_terms ||--o{ restriction_explanations : "용어 연결"

    regions {
        varchar code PK "법정동 10자리, 시군구 5자리"
        text level "sigungu | dong"
        varchar parent_code FK
        text name "읍면 리 포함 표기"
        geometry centroid "Point 4326"
        geometry boundary "MultiPolygon, 선택"
    }
    complexes {
        uuid id PK
        text property_type "apartment | officetel | villa"
        text name
        text name_key "매칭용 정규화 이름"
        text source_seq UK "aptSeq, 아파트만"
        varchar region_code FK
        text jibun
        char pnu "19자리"
        geometry location "Point 4326"
        text location_source "geocode | centroid"
        smallint build_year
        int household_count "건축물대장, 선택"
    }
    complex_area_types {
        bigint id PK
        uuid complex_id FK
        smallint area_bucket "전용면적 반올림"
        numeric exclusive_area_m2
        numeric supply_area_pyeong "건축물대장, 아파트만, NULL 가능"
        text supply_source "building_register"
    }
    transactions {
        uuid id PK "uuid5 of source_key"
        char source_key UK "sha1 40자리"
        text source_kind "7종"
        text property_type
        text deal_type "sale | jeonse | monthly"
        uuid complex_id FK "NULL 가능"
        varchar region_code FK
        text jibun
        char pnu
        geometry location "Point 4326"
        text location_precision "parcel | dong"
        bigint price
        bigint deposit
        bigint monthly_rent
        numeric exclusive_area_m2
        numeric land_area_m2
        date contract_date
        text trade_method "broker | direct"
        boolean is_cancelled
        date cancelled_at
        boolean is_share_deal
        text contract_type "신규 | 갱신"
        bigint first_seen_run_id FK
        bigint last_seen_run_id FK
        timestamptz deleted_at "재수집에서 사라짐"
    }
    etl_runs {
        bigint id PK
        text job "collect | backfill | aggregate"
        text status
        jsonb params
        int calls_made
        timestamptz started_at
        timestamptz finished_at
        timestamptz data_as_of "성공한 collect만"
    }
    source_fetch_log {
        text source_kind PK
        char sgg_cd PK
        char deal_ym PK
        bigint run_id FK
        int total_count
        timestamptz fetched_at
    }
    geocode_cache {
        text address_key PK "정규화한 지번 주소"
        text status "ok | not_found | error"
        text provider
        geometry location
        char pnu
        smallint attempts
        timestamptz retry_after
    }
    parcels_cache {
        char pnu PK
        geometry geometry "표시용 단순화"
        jsonb zonings
        jsonb restrictions
        timestamptz expires_at "TTL 30일"
    }
    zoning_rules {
        text zone_type PK
        smallint max_building_coverage_ratio
        smallint max_floor_area_ratio
        text source "근거 조례"
    }
    glossary_terms {
        uuid id PK
        text term UK
        text category "trade | land | building | tax"
    }
    restriction_explanations {
        text name PK
        text plain_explanation
        uuid glossary_term_id FK
    }
```

`geocode_cache`, `parcels_cache`, `zoning_rules`는 다른 테이블과 외래키로 묶이지 않는 독립 테이블이다.

## 3. 핵심 설계 결정

### 3.1 거래 자연키 `source_key`
원천에 거래 고유 ID가 없다. 아래 값을 `|`로 이어 SHA-1(40자리)로 만든다. 구현은 `RawTrade.source_key`(`backend/app/adapters/molit/types.py`).

| 구성 | 값 |
|---|---|
| 공통 | 종류, 시군구 코드, 법정동명, 지번, 건물명, 단지 식별자, 동, 층, 면적(전용 없으면 대지/거래), 계약일, 매매가, 보증금, 월세 |
| 마지막 | **순번** — 같은 응답 안에서 위 값이 완전히 같은 행(같은 날 같은 층 같은 금액)을 0, 1, 2…로 구분 |

- **넣지 않는 값**: 해제 여부·해제일, 등기일, 중개/직거래, 지목·용도지역. 나중에 바뀌므로 넣으면 같은 거래가 다른 키가 된다. (실제 응답으로 확인: 해제는 같은 행에 표시만 붙는다.)
- 키가 `transactions.id`(uuid5)의 원천이라 **다시 적재해도 같은 거래는 같은 id**다.
- 한계: 금액·면적 정정은 키가 바뀐다 → 3.2의 삭제 표시가 처리한다. 아파트 `aptDong`처럼 일부만 채워지는 필드는 그대로 키에 들어간다.

### 3.2 재수집과 삭제 표시
`source_fetch_log`는 (종류, 시군구, 계약월)마다 **마지막으로 끝까지 수집한 기록**이다. 이 단위로 다음을 한다.

1. 한 단위를 끝까지(모든 페이지) 받으면, 그 단위의 행을 upsert하면서 `last_seen_run_id = 이번 실행`으로 올린다.
2. 같은 단위에서 `last_seen_run_id`가 이번 실행이 아닌 행은 `deleted_at`을 채운다(정정으로 키가 바뀌었거나 원천에서 사라진 행).
3. 도중에 실패하거나 한도 초과로 끊기면 **그 단위는 2번을 하지 않는다**(일부만 받은 상태로 삭제 표시하면 안 된다).
4. 백필·한도 이월은 `source_fetch_log`에 없는 (종류, 시군구, 계약월)부터 이어서 한다.
5. 조회는 항상 `deleted_at IS NULL`이고, 기본은 `NOT is_cancelled`다.

구현은 `app/ingestion/load.py`다. 단위마다 한 트랜잭션으로 커밋하고, `source_fetch_log.fetched_at`보다 새로 받은 단위만 다시 적재한다. 다시 와도 값이 그대로인 행은 `updated_at`을 올리지 않아 `etl_runs.rows_updated`가 실제 변경 건수가 된다. 거래·단지 id는 파일 캐시 빌드와 같은 uuid5라 조회를 DB로 옮겨도 바뀌지 않는다.

### 3.3 단지 매칭
- 아파트: `aptSeq`(100%) → `complexes.source_seq`.
- 오피스텔·연립다세대: (시군구 → 법정동, 지번, **정규화한 건물명**) → `complexes`. 정규화는 공백·특수문자 제거 정도로 시작하고, 같은 지번에서 이름이 달라 갈라진 단지의 병합은 수동 보정 대상으로 둔다.
- 토지는 단지가 없다(`complex_id` NULL).
- 평형은 거래의 전용면적을 **반올림한 정수(㎡)** 로 묶는다(84.842와 84.97이 같은 평형). 공급 평형은 건축물대장이 확인될 때까지 NULL이다.

### 3.4 법정동 매핑
원천은 법정동명만 주고(코드는 아파트 매매만), 기장군은 리 단위(`기장읍 교리`)까지 온다. `regions`에 법정동 코드 마스터가 있어야 (시군구, 이름) → 코드를 찾을 수 있다.

**결정 (열린 질문 1):**
- **출처:** 행정안전부 **법정동 코드 전체자료**(행정표준코드관리시스템 code.go.kr, 공공데이터포털에도 같은 자료). 부산(`26`으로 시작)·**현존 코드만** 잘라 레포에 시드 CSV로 커밋하고, 마이그레이션·적재 때 `regions`에 넣는다.
- 법정동 코드 10자리는 읍면동 + **리**까지 담으므로 기장군 `기장읍 교리`도 그대로 매칭된다. 읍면 자체(리=00)와 리는 각각 행으로 둔다.
- **카카오는 중심점 좌표(`centroid`)용**으로만 쓰고, 매핑에 실패한 이름을 찾는 검증 보조로 둔다. 코드 매핑이 카카오 키·약관(결과 저장 가능 여부 미확인)에 의존하지 않게 하기 위해서다.
- **갱신:** 법정동은 거의 바뀌지 않으므로 연 1회 수동으로 CSV를 갱신한다. 적재 때 매핑 실패 이름이 나오면 `etl_runs`에 남겨 갱신 시점을 알린다.

### 3.5 위치 정밀도
- 단지가 있는 거래: 단지 좌표를 쓰고 `location_precision='parcel'`.
- **토지: 지번이 100% 가려지므로 법정동 중심점 + `'dong'`**, `pnu`는 NULL이다.
- 지오코딩에 실패한 단지는 법정동 중심점으로 두고 `location_source='centroid'`, `geocode_cache`에 실패를 기록해 재시도한다.

### 3.6 통계에서 제외할 거래
저장은 하되 집계에서 거른다(원칙 6). 근거는 `API_RESEARCH.md` 4.2. **결정 (열린 질문 2):** 아래 기본값을 쓴다.

| 대상 | 컬럼 | 기본 집계 |
|---|---|---|
| 해제거래 | `is_cancelled` | **제외** (명세 확정) |
| 토지 지분거래 | `is_share_deal` | **제외** — 땅 일부의 가격이라 평당가가 왜곡된다(해운대·수영 1개월 45건 중 28건) |
| 토지 지목 '도로' | `jimok` | **제외** — 도로 부지 평당가가 동네 시세를 끌어내린다 |
| 갱신 계약(전월세) | `contract_type='갱신'` | **제외 (신규만)**, 요청 옵션으로 포함 — 인상률 5% 상한 때문에 현재 시세를 반영하지 않는다(비중 6~15%) |
| 직거래 | `trade_method='direct'` | **포함**, 요청 옵션(`exclude_direct`)으로 제외 |

- **표본 수는 항상 함께 내린다.** 월 표본 3건 미만은 중위값을 `null`로 둔다. 거르고 나면 토지 표본이 크게 줄어들기 때문이다.
- DB 적재(`app/ingestion/load.py`)는 지분거래·도로·갱신 계약을 **원천 그대로 저장**하고, 월별 통계 뷰가 집계 단계에서 뺀다. 파일 캐시 구현은 아직 데이터셋을 만들 때 지분거래·도로를 빼며, 조회를 DB로 옮길 때(#38 3단계) 함께 정리한다.

## 4. 1차 DDL 초안

```sql
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE regions (
    code        varchar(10) PRIMARY KEY,
    level       text NOT NULL CHECK (level IN ('sigungu', 'dong')),
    parent_code varchar(10) REFERENCES regions (code),
    name        text NOT NULL,
    centroid    geometry(Point, 4326),
    boundary    geometry(MultiPolygon, 4326),
    CHECK ((level = 'sigungu' AND length(code) = 5) OR (level = 'dong' AND length(code) = 10)),
    UNIQUE (parent_code, name)
);
CREATE INDEX regions_centroid ON regions USING gist (centroid);

CREATE TABLE etl_runs (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job           text NOT NULL CHECK (job IN ('collect', 'backfill', 'aggregate')),
    status        text NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed', 'quota_exceeded')),
    params        jsonb NOT NULL DEFAULT '{}',
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    calls_made    int NOT NULL DEFAULT 0,
    rows_fetched  int NOT NULL DEFAULT 0,
    rows_inserted int NOT NULL DEFAULT 0,
    rows_updated  int NOT NULL DEFAULT 0,
    rows_cancelled int NOT NULL DEFAULT 0,
    rows_deleted  int NOT NULL DEFAULT 0,
    error         text,
    data_as_of    timestamptz,
    report        jsonb NOT NULL DEFAULT '{}'  -- 법정동을 못 찾은 이름, 실패한 단위 등 (마이그레이션 0003)
);

CREATE TABLE source_fetch_log (
    source_kind text NOT NULL,
    sgg_cd      char(5) NOT NULL,
    deal_ym     char(6) NOT NULL,
    run_id      bigint NOT NULL REFERENCES etl_runs (id),
    total_count int NOT NULL,
    fetched_at  timestamptz NOT NULL,
    PRIMARY KEY (source_kind, sgg_cd, deal_ym)
);

CREATE TABLE complexes (
    id               uuid PRIMARY KEY,
    property_type    text NOT NULL CHECK (property_type IN ('apartment', 'officetel', 'villa')),
    name             text NOT NULL,
    name_key         text NOT NULL,
    source_seq       text UNIQUE,
    region_code      varchar(10) NOT NULL REFERENCES regions (code),
    jibun            text NOT NULL,
    pnu              char(19),
    location         geometry(Point, 4326) NOT NULL,
    location_source  text NOT NULL CHECK (location_source IN ('geocode', 'centroid')),
    build_year       smallint,
    household_count  int,
    supply_checked_at timestamptz,  -- 건축물대장으로 공급면적을 마지막으로 본 시각 (마이그레이션 0009)
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK (source_seq IS NULL OR property_type = 'apartment')
);
CREATE UNIQUE INDEX complexes_natural_key ON complexes (property_type, region_code, jibun, name_key)
    WHERE source_seq IS NULL;
CREATE INDEX complexes_location ON complexes USING gist (location);
CREATE INDEX complexes_region ON complexes (region_code);

CREATE TABLE complex_area_types (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    complex_id         uuid NOT NULL REFERENCES complexes (id) ON DELETE CASCADE,
    area_bucket        smallint NOT NULL,
    exclusive_area_m2  numeric(9, 3) NOT NULL,
    supply_area_pyeong numeric(6, 1),
    supply_source      text,
    UNIQUE (complex_id, area_bucket)
);

CREATE TABLE transactions (
    id                 uuid PRIMARY KEY,
    source_key         char(40) NOT NULL UNIQUE,
    source_kind        text NOT NULL CHECK (source_kind IN
                         ('apt_trade', 'apt_rent', 'offi_trade', 'offi_rent', 'rh_trade', 'rh_rent', 'land_trade')),
    property_type      text NOT NULL CHECK (property_type IN ('apartment', 'officetel', 'villa', 'land')),
    deal_type          text NOT NULL CHECK (deal_type IN ('sale', 'jeonse', 'monthly')),
    complex_id         uuid REFERENCES complexes (id),
    region_code        varchar(10) NOT NULL REFERENCES regions (code),
    jibun              text,
    pnu                char(19),
    location           geometry(Point, 4326) NOT NULL,
    location_precision text NOT NULL CHECK (location_precision IN ('parcel', 'dong')),
    price              bigint,
    deposit            bigint,
    monthly_rent       bigint,
    exclusive_area_m2  numeric(9, 3),
    land_area_m2       numeric(12, 2),
    basis_area_m2      numeric GENERATED ALWAYS AS (coalesce(exclusive_area_m2, land_area_m2)) STORED,
    floor              smallint,
    build_year         smallint,
    contract_date      date NOT NULL,
    trade_method       text CHECK (trade_method IN ('broker', 'direct')),
    is_cancelled       boolean NOT NULL DEFAULT false,
    cancelled_at       date,
    registered_date    date,
    is_share_deal      boolean NOT NULL DEFAULT false,
    jimok              text,
    land_use           text,
    house_type         text,
    contract_type      text,
    contract_term      text,
    use_renewal_right  boolean,
    first_seen_run_id  bigint NOT NULL REFERENCES etl_runs (id),
    last_seen_run_id   bigint NOT NULL REFERENCES etl_runs (id),
    deleted_at         timestamptz,
    updated_at         timestamptz NOT NULL DEFAULT now(),
    -- 전세는 원천의 월세 0을 NULL로 바꿔 넣는다
    CHECK ((deal_type = 'sale' AND price IS NOT NULL AND deposit IS NULL AND monthly_rent IS NULL)
        OR (deal_type = 'jeonse' AND price IS NULL AND deposit IS NOT NULL AND monthly_rent IS NULL)
        OR (deal_type = 'monthly' AND price IS NULL AND deposit IS NOT NULL AND monthly_rent IS NOT NULL)),
    CHECK (property_type <> 'land' OR deal_type = 'sale'),
    CHECK ((property_type = 'land') = (exclusive_area_m2 IS NULL)),
    CHECK (location_precision = 'parcel' OR pnu IS NULL)
);
CREATE INDEX transactions_map ON transactions (property_type, deal_type, contract_date DESC)
    WHERE deleted_at IS NULL AND NOT is_cancelled;
CREATE INDEX transactions_region ON transactions (region_code, property_type, deal_type, contract_date DESC)
    WHERE deleted_at IS NULL AND NOT is_cancelled;
CREATE INDEX transactions_complex ON transactions (complex_id, contract_date DESC)
    WHERE complex_id IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX transactions_parcel_location ON transactions USING gist (location)
    WHERE location_precision = 'parcel' AND deleted_at IS NULL;
CREATE INDEX transactions_window ON transactions (source_kind, left(region_code, 5), contract_date)
    WHERE deleted_at IS NULL;

CREATE TABLE geocode_cache (
    address_key text PRIMARY KEY,
    status      text NOT NULL CHECK (status IN ('ok', 'not_found', 'error')),
    provider    text NOT NULL,
    location    geometry(Point, 4326),
    pnu         char(19),
    attempts    smallint NOT NULL DEFAULT 1,
    last_error  text,
    retry_after timestamptz,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE parcels_cache (
    pnu                        char(19) PRIMARY KEY,
    jibun_address              text NOT NULL,
    land_category              text,
    land_area_m2               numeric(12, 2),
    official_land_price_per_m2 int,
    official_land_price_year   smallint,
    road_side                  text,
    shape                      text,
    geometry                   geometry(MultiPolygon, 4326) NOT NULL,
    zonings                    jsonb NOT NULL,
    restrictions               jsonb NOT NULL DEFAULT '[]',
    fetched_at                 timestamptz NOT NULL,
    expires_at                 timestamptz NOT NULL
);
CREATE INDEX parcels_cache_geometry ON parcels_cache USING gist (geometry);
CREATE INDEX parcels_cache_expiry ON parcels_cache (expires_at);

CREATE TABLE zoning_rules (
    zone_type                   text PRIMARY KEY,
    max_building_coverage_ratio smallint NOT NULL,
    max_floor_area_ratio        smallint NOT NULL,
    source                      text NOT NULL,
    effective_from              date NOT NULL,
    plain_explanation           text
);

CREATE TABLE glossary_terms (
    id               uuid PRIMARY KEY,
    term             text NOT NULL UNIQUE,
    category         text NOT NULL CHECK (category IN ('trade', 'land', 'building', 'tax')),
    is_popular       boolean NOT NULL DEFAULT false,
    display_order    int NOT NULL,
    short_definition text NOT NULL,
    long_definition  text NOT NULL,
    example          text NOT NULL,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE restriction_explanations (
    name              text PRIMARY KEY,
    plain_explanation text NOT NULL,
    glossary_term_id  uuid REFERENCES glossary_terms (id)
);

-- 월별 통계(추이 그래프용). 지도 마커의 "최근 N개월" 중위값은 기간 중위값이라 월별 값으로 합칠 수 없어 transactions에서 직접 계산한다.
CREATE MATERIALIZED VIEW mv_monthly_stats AS
WITH base AS (
    SELECT t.*, date_trunc('month', t.contract_date)::date AS month
    FROM transactions t
    WHERE t.deleted_at IS NULL AND NOT t.is_cancelled
      AND NOT t.is_share_deal AND coalesce(t.jimok, '') <> '도로'
), scoped AS (
    SELECT 'dong' AS scope_level, region_code::text AS scope_id, * FROM base
    UNION ALL
    SELECT 'sigungu', left(region_code, 5), * FROM base
    UNION ALL
    SELECT 'complex', complex_id::text, * FROM base WHERE complex_id IS NOT NULL
)
SELECT s.scope_level, s.scope_id, s.property_type, s.deal_type, s.month, d.include_direct, r.include_renewals,
       count(*) AS n,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (s.price / (s.basis_area_m2 / 3.3058))::double precision)
           FILTER (WHERE s.deal_type = 'sale') AS median_price_per_pyeong,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (s.deposit / (s.basis_area_m2 / 3.3058))::double precision)
           FILTER (WHERE s.deal_type = 'jeonse') AS median_deposit_per_pyeong,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.deposit::double precision)
           FILTER (WHERE s.deal_type = 'monthly') AS median_deposit,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.monthly_rent::double precision)
           FILTER (WHERE s.deal_type = 'monthly') AS median_monthly_rent
FROM scoped s
CROSS JOIN LATERAL (VALUES (true), (false)) AS d(include_direct)
CROSS JOIN LATERAL (VALUES (true), (false)) AS r(include_renewals)
WHERE (d.include_direct OR s.trade_method IS DISTINCT FROM 'direct')
  AND (r.include_renewals OR s.contract_type IS DISTINCT FROM '갱신')
GROUP BY s.scope_level, s.scope_id, s.property_type, s.deal_type, s.month, d.include_direct, r.include_renewals;
CREATE UNIQUE INDEX mv_monthly_stats_key
    ON mv_monthly_stats (scope_level, scope_id, property_type, deal_type, month, include_direct, include_renewals);
```

**집계 갱신:** ETL 끝에 `REFRESH MATERIALIZED VIEW CONCURRENTLY mv_monthly_stats`를 실행한다(`data_as_of` 갱신 직전). 월 표본이 3건 미만이면 API가 `null`로 내린다(`n` 컬럼으로 판단).

**규모 추정:** 월 약 1.3만 행, 5년 약 80만 행. 행당 인덱스 포함 1KB 안팎이면 1GB 이하라 **파티셔닝은 필요 없다**.

**보존 기간 (열린 질문 6, 결정):** **5년(60개월) 백필 후 자르지 않고 계속 쌓는다.**
- 통계 API의 `period_months` 최대값이 60이라 5년이면 API가 보여줄 수 있는 범위를 채운다.
- 5년 백필은 약 6,800회 호출로, API마다 개발계정 일 10,000회 한도 안이라 하루면 끝난다. 이후 매일 최근 3개월 재수집은 약 340회다.
- 용량이 작고(1GB 이하) 공개 데이터라 개인정보 보존 기한도 없으므로 지울 이유가 없다. 더 긴 추이가 필요하면 백필 기간만 늘린다.

### 4.1 경매·공매 `auctions` (마이그레이션 0005)

경매마당 API(원천: 대법원 법원경매정보·온비드)에서 부산 진행 물건을 매일 받는다. 코드는 `app/ingestion/auctions.py`, 실행은 `python -m app.ingestion auctions`(worker는 실거래가 다음에 자동 실행).

| 컬럼 | 내용 |
|---|---|
| `id` | 경매마당 `product_id`(`CA-…` 법원 경매, `GO-…` 공매) |
| `source` | `court` / `public` |
| `case_no`, `court_name`, `title`, `usage` | 사건번호·공매관리번호, 법원, 공매 물건명, 물건용도 원문 |
| `address`, `jibun_address` | 대표 소재지(호수 포함), 지번 주소(경매는 상세에서) |
| `region_code`, `pnu`, `location`, `location_precise` | 카카오 지오코딩 결과. `pnu`로 `complexes.pnu`와 잇는다 |
| `appraisal_price`, `min_price`, `deposit`, `fail_count` | 감정가, 최저가, 입찰보증금, 유찰횟수 |
| `sale_date`, `bid_start_at`, `bid_end_at` | 매각기일(공매는 입찰 마감일), 공매 입찰 기간 |
| `land_area_m2`, `building_area_m2`, `is_share` | 면적(㎡), 지분 매각 여부 |
| `schedule`, `results` | 기일 이력(날짜·종류·최저가·결과·낙찰가), 매각 결과(응찰자 수·최고가) |
| `list_hash`, `detail_fetched_at` | 목록 값 지문. 바뀐 물건만 상세를 다시 받는다(상세 한도 월 10만 회) |
| `first_seen_at`, `last_seen_at`, `closed_at` | 진행 목록에서 빠지면 지우지 않고 `closed_at`을 채운다. 다시 나타나면 비운다 |

**개인정보는 저장하지 않는다.** 원천 응답에는 당사자·임차인·응찰자 이름, 점유조사 메모, 등기 권리자, 청구액이 섞여 온다. 어댑터(`app/adapters/madangs.py`)가 허용한 칸만 옮기고 나머지는 버리며, 테스트가 DB 전체에서 이름이 나오지 않는지 확인한다.

### 4.2 학교 `schools`·병원 `hospitals`·학원 `academies` (마이그레이션 0007·0008)

단지 주변 생활 시설. `python -m app.ingestion facilities`(worker는 경매 다음에 자동 실행)로 하루 한 번 맞춘다(호출 약 17회).

| 테이블 | 원천 | 핵심 컬럼 |
|---|---|---|
| `schools` | 나이스 교육정보 개방 포털 `schoolInfo`(부산광역시교육청 C10, 약 670곳) | `id`(표준 학교코드, (가칭) 학교는 `TMP-…`), `kind`(초·중·고·특수 …), `foundation`(공립·사립), `coed`, `address`, `location`(주소를 카카오로 지오코딩), `opened_on`(미래면 개교 전) |
| `hospitals` | 건강보험심사평가원 병원정보서비스(부산 sidoCd 210000, 약 5,600곳) | `id`(ykiho), `class_name`(상급종합·종합병원·병원·의원·치과의원·한의원 …), `location`(원천 좌표), `doctors`, `opened_on` |
| `academies` | 나이스 `acaInsTiInfo`(부산광역시교육청 C10, 개원 중 약 9,100곳) | `id`(학원지정번호), `kind`(학원·교습소), `field`(분야), `course`(교습과정), `address`(도로명+상세), `location`(도로명 주소를 카카오로 지오코딩) |

- 원천 목록에서 빠지면 지우지 않고 `closed_at`을 채운다(폐교·폐업). 받기에 실패한 쪽은 손대지 않는다.
- **학군(배정 학교)은 아니다.** 나이스는 학교 위치·정보만 주고 통학구역(학구도)은 주지 않는다. 지금은 "가까운 학교"까지만 보여 줄 수 있다.

### 4.3 정비사업 구역 `redevelopments` (마이그레이션 0010)

부산광역시 정비사업 정보(공공데이터포털)에서 부산 재개발·재건축 등 구역과 사업추진단계를 매일 받는다(350건 안팎, 호출 약 4회). 코드는 `app/ingestion/redevelopment.py`, 실행은 `python -m app.ingestion redevelopments`(worker는 학교·병원 다음에 자동 실행). 설계는 [`REDEVELOPMENT.md`](./REDEVELOPMENT.md).

| 컬럼 | 설명 |
|---|---|
| `id` | 원천 `aCode`(예: `BARA_0000000000056`, 시 홈페이지 구역 페이지 주소). 비었으면 `NOCODE_` + 구역명 해시 |
| `area_name`, `kind` | 구역명, 구역명에서 읽은 사업 유형(`redevelopment`·`reconstruction`·`small_reconstruction`·`small_redevelopment`·`street_housing`·`residential_improvement`·`urban_environment`·`other`) |
| `step_raw`, `stage`, `stage_order` | 단계 원문, 맞춘 단계(`cancelled` 0 … `dissolved` 11, 모르면 `unknown`/NULL) |
| `location`, `location_kind` | 위치 원문과 종류(`lot` 지번 / `office` 조합 사무실 주소 / `none`). `lot`만 지오코딩한다 |
| `lat`, `lng`, `geom`, `location_precise` | 카카오 지오코딩 결과. `geom`은 GiST 인덱스 |
| `area_m2`, `households`, `buildings`, `union_members`, `floor_area_ratio`, `building_coverage_ratio`, `scale` | 구역 면적·세대수·동수·조합원수·용적률·건폐율·규모. 못 읽으면 NULL |
| `business_entity`, `contractor`, `engineer`, `architect`, `specialists`, `tel` | 사업주체·시공자·감리자·설계자·정비사업전문관리업체·전화(`telNo`). `phone`은 개인 휴대전화일 수 있어 저장하지 않는다 |
| `images` | `{view, location, panorama, layout}` 원본 주소, 있는 것만 |
| `first_seen_at`, `last_seen_at`, `closed_at` | 원천 목록에서 빠지면 지우지 않고 `closed_at`을 채운다. 다시 나타나면 비운다 |

- **수집이 실패하거나 0건이면 아무것도 닫지 않는다.** 그 실행은 `etl_runs.status = 'failed'`라 `data_as_of`도 그대로다.
- 구역명에 "테스트"가 들어간 원천 시험 행은 저장하지 않는다. 버린 건수, 중복 ID, 모르는 단계, 위치 종류별 건수는 `etl_runs.report`에 남는다.
- `etl_runs.job`에 `'redevelopment'`를 더했다(0010).

### 4.4 관심 목록 `user_interests` (마이그레이션 0015)

관심 단지·관심 경매 물건을 **회원 계정**에 저장한다. 로그인해야 쓴다. 처음엔 앱 설치 단위(`device_interests`, 0012)였지만 0015에서 지웠다(기기에 쌓인 목록은 옮기지 않고 버렸다).

| 컬럼 | 설명 |
|---|---|
| `user_id uuid` | `users.id` (ON DELETE CASCADE). 탈퇴는 사용자 행을 익명화만 하므로 탈퇴 트랜잭션에서 직접 지운다 |
| `kind text` | `complex`·`auction` (CHECK) |
| `target_id text` | 단지 UUID 또는 경매 물건 id |
| `created_at` | 등록 시각. 목록은 최근 것부터 |

- **PK `(user_id, kind, target_id)`** 라 다시 넣어도 한 행(멱등). 종류별 회원당 최대 200개.
- 대상이 닫히거나 지워져도 행은 남긴다(외래키 없음). 끝난 경매는 목록에 `is_closed=true`로 보이고, 실거래 데이터에서 사라진 단지·원천에서 지워진 물건은 목록에서 빠진다.

### 4.5 알림 `notifications`과 정비사업 단계 변화 컬럼 (마이그레이션 0017)

- **관심 단지 기준:** 리포트는 4.4의 관심 단지(`user_interests.kind='complex'`)로 만든다. 관심 지역(`kind='region'`)은 두지 않는다.
- **정비사업 새 컬럼 2개:** `redevelopments.previous_stage`(바뀌기 전 단계), `stage_changed_at`(단계가 바뀐 시각, 리포트의 "이번 주 단계 변화"). `redevelopments.region_code`는 두지 않는다.
- **`notifications`:** 회원에게 보낸 알림. 지금은 주간 리포트(`kind='interest_report'`)만 담는다. 받을지 말지는 `users.settings`의 `weekly_report`(기본 true, 바꾼 값만 저장)가 정한다. 설계는 [`INTEREST_COMPLEX_REPORT.md`](./INTEREST_COMPLEX_REPORT.md).

| 컬럼 | 설명 |
|---|---|
| `id uuid` | PK |
| `user_id uuid` | `users.id` (ON DELETE CASCADE). 탈퇴는 사용자 행을 익명화만 하므로 탈퇴 트랜잭션에서 직접 지운다 |
| `kind text` | `interest_report` (CHECK) |
| `period_start date` | 리포트 주의 월요일(KST) |
| `title`, `summary` | 목록에 보이는 제목·한 줄 요약 |
| `payload jsonb` | 리포트 내용(관심 단지별 새 거래·직전 거래·경매·정비사업 단계 변화) |
| `created_at`, `read_at` | 만든 시각, 읽은 시각(NULL이면 안 읽음) |

- **`UNIQUE (user_id, kind, period_start)`** 라 같은 주를 다시 돌려도 덮지 않는다(멱등). 인덱스 `(user_id, created_at DESC)`.

### 4.6 이메일 리포트 (마이그레이션 0019)

설계는 [`EMAIL_REPORT.md`](./EMAIL_REPORT.md).

- **`users.report_email`, `report_email_verified_at`:** 인증을 마친 리포트 받는 주소와 인증 시각(둘 다 NULL 가능). 탈퇴하거나 `weekly_report`를 끄면 두 열을 NULL로 하고 대기 행도 지운다. 다시 켜도 주소는 돌아오지 않는다.
- **`users.email_code_sends`, `email_code_window_start`, `email_code_sent_at`:** 회원당 인증 코드 하루 5번·60초 대기 제한을 센다. 대기 행을 지워도 제한이 남게 `users`에 둔다. 탈퇴하면 0·NULL로 되돌린다.
- **`email_verifications`:** 회원당 최대 1행(`user_id` PK, ON DELETE CASCADE). `email`, `code_hash`(코드 해시), `expires_at`, `attempts`, `sent_at`. 탈퇴는 사용자 행을 익명화만 하므로 탈퇴 트랜잭션에서 직접 지운다.
- **`notifications.emailed_at`:** 리포트 메일을 보낸 시각(NULL이면 아직 안 보냄). 부분 인덱스 `notifications_email_pending_idx (created_at) WHERE emailed_at IS NULL`.
- **`email_sends`:** 메일 한 통마다 한 행(`id` identity PK, `kind` `verify`/`report`, `sent_at`). 지난 24시간 행 수로 하루 상한을 센다. 인덱스 `email_sends_sent_at_idx (sent_at)`.
- 90일이 지난 알림은 지우고, 관심 단지를 해제해도 받은 리포트는 남긴다.

## 5. 2·3차 테이블 윤곽

```mermaid
erDiagram
    users ||--o{ user_identities : "소셜 연결"
    users ||--o{ refresh_tokens : ""
    users ||--o| consents : ""
    users ||--o{ agent_applications : ""
    users ||--o| agents : ""
    users ||--o{ user_interests : ""
    users ||--o{ devices : ""
    users ||--o{ notifications : ""
    users ||--o{ reports : "신고자"
    agents ||--o{ chat_rooms : ""
    users ||--o{ chat_rooms : "구매자"
    chat_rooms ||--o{ chat_messages : ""
    agents ||--o{ listings : ""
    uploads ||--o{ agent_applications : "서류"
```

| 테이블 | 단계 | 핵심 컬럼·제약 |
|---|---|---|
| `users` | 2 | **구현(0013)** `id uuid`, `nickname`(중복 허용), `role`(buyer/admin), `provider`(가입한 소셜, 탈퇴 시 NULL), `marketing_push`, `marketing_consented_at`, `settings jsonb`(바꾼 값만), `agreed_at`(필수 동의 일시), `created_at`, `deleted_at`. 탈퇴하면 닉네임 "탈퇴한 사용자", 마케팅 동의·설정 비움. **0019** `report_email`, `report_email_verified_at`(탈퇴·리포트 끄기 때 NULL), `email_code_sends`·`email_code_window_start`·`email_code_sent_at`(인증 코드 발송 제한) |
| `user_identities` | 2 | **구현(0013)** `(provider, provider_user_id)` PK(**UNIQUE**), `user_id`. 탈퇴하면 행을 지워 같은 소셜 계정으로 재가입하면 새 사용자 |
| `refresh_tokens` | 2 | **구현(0013)** `token_hash`(SHA-256, UNIQUE), `family_id`(첫 로그인부터 갱신으로 이어진 묶음), `device_id`, `created_at`, `expires_at`, `revoked_at`, `replaced_by`(갱신으로 바뀐 새 토큰). 갱신마다 새 행·이전 행 폐기. 폐기된 토큰 재사용 시 **그 사용자의 refresh token 전체** 폐기(갱신 직후 30초 유예 안의 중복 갱신은 401만). 탈퇴하면 행 삭제 |
| `signup_tokens` | 2 | **구현(0013)** 두 단계 가입용 `token_hash` PK, `provider`, `provider_user_id`, `profile_nickname`, `expires_at`(10분). 쓰면 지우고, 만료된 것은 새 가입 토큰을 만들 때 지운다 |
| `consents` | 2 | (미구현. 마케팅 동의는 지금 `users`에 있다) 약관·개인정보 동의, 광고성 푸시 동의·야간 동의·`consented_at`·`reconfirm_due`(2년) |
| `withdrawn_retention` | 2 | 탈퇴 후 **법정 보관 대상만** 분리 보관(개인정보 분리) |
| `agent_applications` | 2 | `status`(none/pending/auto_verified/approved/rejected), 사업자번호·등록번호, `verification_result jsonb`, `license_upload_id`, 반려 사유 |
| `agents` | 2 | `user_id` UNIQUE, 사무소명·대표자·등록번호·전화, `location`(서버 지오코딩), `intro`, 승인 시각 |
| `user_interests` | 2 | PK `(user_id, kind, target_id)`, `kind`는 관심 단지(`complex`)·관심 경매(`auction`), 종류별 최대 200 (마이그레이션 0015) |
| `chat_rooms` | 2 | `buyer_id`, `agent_id`, `context_type`+`context_id`, **UNIQUE(buyer, agent, context)**, 읽음 위치·숨김 여부를 참여자별로 |
| `chat_messages` | 2 | `id uuid`, `room_id`, `sender_id`, `client_message_id`(**UNIQUE(room, sender, client_message_id)** 로 재전송 멱등), `content`, `sent_at` |
| `notifications` | 2 | `user_id`, `type`, `payload jsonb`, `read_at`. 관심 거래 알림은 ETL 후 묶음 1건 |
| `devices` | 2 | `device_id`(=`X-Device-Id`), `user_id`, `push_token`, `platform` |
| `uploads` | 2 | `purpose`, `prefix`(public/private), `status`, `size_bytes`, `uploader_id`, 연결 여부(24시간 미연결 파일 삭제 대상) |
| `reports` | 2 | `reporter_id`, `target_type`/`target_id`, `reason`, `weight`(신뢰도 점수), `status`, **UNIQUE(reporter, target)** |
| `audit_logs` | 2 | 관리자 조치(누가·언제·무엇을·사유) |
| `listings` | 3 | 공인중개사법 표시 필수 항목, 서버 지오코딩 좌표, `status`, `expires_at`(30일), 동·호는 비공개 컬럼 |

## 6. 열린 질문

**결정됨**
- ~~1. 법정동 코드 마스터 출처와 갱신 방법~~ → 행안부 법정동 코드 파일(부산·현존)을 시드 CSV로, 연 1회 갱신 (3.4)
- ~~2. 통계 제외 기준의 기본값~~ → 해제·지분·도로·갱신 제외, 직거래는 옵션, 표본 수 항상 표시 (3.6)
- ~~6. 보존 기간~~ → 5년 백필 후 무기한 보존 (4. 규모 추정 아래)

**남은 질문** (DB 전환 #38을 하면서 정한다)

3. 토지 **필지 마커** 폐기 여부 — 실거래 지번이 가려져 나오지 않는다.
4. 오피스텔·연립다세대 단지 이름 정규화 규칙과, 갈라진 단지의 병합 방식.
5. 공급 평형의 출처(건축물대장 API 확인 전까지 NULL).
7. 일일 호출 한도 — 백필 일정이 달라진다(`API_RESEARCH.md` 5).
