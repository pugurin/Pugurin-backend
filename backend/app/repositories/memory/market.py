import statistics
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from uuid import UUID

from app.core.dates import months_ago
from app.core.geo import BBox, area_bucket, pyeong_exact
from app.core.text import normalize, search_key
from app.repositories.memory.dataset import MarketData, RegionDirectory
from app.repositories.types import (
    AreaStats,
    Complex,
    ComplexMarkerRow,
    ComplexSearchHit,
    DealType,
    Level,
    LocationPrecision,
    MonthStats,
    ParcelMarkerRow,
    PropertyType,
    RegionAggregate,
    RegionRef,
    RegionSearchHit,
    StatsMetrics,
    StatsResult,
    StatsSeries,
    TradeMethod,
    Transaction,
    TransactionFilter,
    TransactionPage,
    TypicalArea,
)

MIN_MONTH_SAMPLE = 3  # 월 표본이 이보다 적으면 중위값을 내지 않는다
BBOX_PADDING = 0.003  # 약 300m
MIN_BOX_HALF = 0.004


def match_score(query: str, name: str) -> int:
    if query == name:
        return 100
    if name.startswith(query):
        return 80
    if query in name:
        return 60
    return 0


def _padded(box: list[float]) -> tuple[float, float, float, float]:
    """단지 위치의 범위에 여백을 주고, 너무 좁으면 그 범위의 가운데를 기준으로 최소 크기를 보장한다.

    동 중심점 기준으로 다시 잡으면, 단지가 중심에서 떨어져 한곳에 모인 동(녹산동 등)은 단지가 범위 밖으로 빠진다(#81).
    단지가 없는 동은 중심점 하나만 넘어오므로 중심점 기준이 된다.
    """
    min_lng, min_lat, max_lng, max_lat = box
    min_lng, min_lat, max_lng, max_lat = (
        min_lng - BBOX_PADDING,
        min_lat - BBOX_PADDING,
        max_lng + BBOX_PADDING,
        max_lat + BBOX_PADDING,
    )
    if max_lng - min_lng < 2 * MIN_BOX_HALF:
        mid = (min_lng + max_lng) / 2
        min_lng, max_lng = mid - MIN_BOX_HALF, mid + MIN_BOX_HALF
    if max_lat - min_lat < 2 * MIN_BOX_HALF:
        mid = (min_lat + max_lat) / 2
        min_lat, max_lat = mid - MIN_BOX_HALF, mid + MIN_BOX_HALF
    return round(min_lng, 6), round(min_lat, 6), round(max_lng, 6), round(max_lat, 6)


def region_boxes(
    regions: RegionDirectory, complexes: Iterable[Complex]
) -> dict[str, tuple[float, float, float, float]]:
    """검색 결과의 지도 범위: 동은 소속 단지들을 감싸는 범위(+여백), 시군구는 소속 동 범위를 합친 것."""
    spans: dict[str, list[float]] = {}
    for c in complexes:
        box = spans.setdefault(c.region_code, [c.lng, c.lat, c.lng, c.lat])
        box[0], box[1], box[2], box[3] = (
            min(box[0], c.lng),
            min(box[1], c.lat),
            max(box[2], c.lng),
            max(box[3], c.lat),
        )
    boxes: dict[str, tuple[float, float, float, float]] = {}
    for code, ref in regions.items():
        if len(code) == 10:
            boxes[code] = _padded(spans.get(code, [ref.lng, ref.lat, ref.lng, ref.lat]))
    for code, ref in regions.items():
        if len(code) == 5:
            children = [b for c, b in boxes.items() if c.startswith(code)]
            if children:
                boxes[code] = (
                    min(b[0] for b in children),
                    min(b[1] for b in children),
                    max(b[2] for b in children),
                    max(b[3] for b in children),
                )
            else:
                boxes[code] = _padded([ref.lng, ref.lat, ref.lng, ref.lat])
    return boxes


def search_complex_hits(
    index: list[tuple[str, str, Complex]], popularity: dict[UUID, int], query: str, limit: int
) -> list[ComplexSearchHit]:
    """index: (검색 키 이름, 검색 키 주소, 단지). 이름 일치 > 접두 > 포함 > 주소 포함, 같으면 거래 많은 순.

    검색 키(search_key)는 영문을 한글 표기로 바꾼 것이라, 영문·한글 어느 쪽으로 쳐도 찾는다.
    """
    q = search_key(query)
    hits = []
    for name, address, complex_ in index:
        score = match_score(q, name) or (40 if q in address else 0)
        if score:
            hits.append(ComplexSearchHit(complex_, score, popularity.get(complex_.id, 0)))
    hits.sort(key=lambda h: (-h.score, -h.popularity, h.complex.name, str(h.complex.id)))
    return hits[:limit]


def search_region_hits(
    regions: RegionDirectory, boxes: dict[str, tuple[float, float, float, float]], query: str, limit: int
) -> list[RegionSearchHit]:
    q = normalize(query)
    hits = []
    for code, ref in regions.items():
        name = normalize(ref.name)
        score = match_score(q, name)
        full_name = ref.name
        if len(code) == 10:
            sigungu = regions.get(code[:5])
            if sigungu:
                full_name = f"{sigungu.name} {ref.name}"
                prefix = normalize(sigungu.name)
                if q.startswith(prefix) and len(q) > len(prefix):
                    score = max(score, match_score(q[len(prefix) :], name))
        if score:
            hits.append(
                RegionSearchHit(
                    code, "dong" if len(code) == 10 else "sigungu", full_name, ref.lat, ref.lng, boxes[code], score
                )
            )
    hits.sort(key=lambda h: (-h.score, h.level != "sigungu", h.name))
    return hits[:limit]


def _median_int(values: list[float]) -> int | None:
    return int(round(statistics.median(values))) if values else None


def _metrics(deal_type: DealType, txs: list[Transaction]) -> StatsMetrics:
    if not txs:
        return StatsMetrics()
    if deal_type == DealType.sale:
        return StatsMetrics(
            median_price_per_pyeong=_median_int([t.price / pyeong_exact(t.basis_area_m2) for t in txs if t.price])
        )
    if deal_type == DealType.jeonse:
        return StatsMetrics(
            median_deposit_per_pyeong=_median_int(
                [t.deposit / pyeong_exact(t.basis_area_m2) for t in txs if t.deposit is not None]
            )
        )
    return StatsMetrics(
        median_deposit=_median_int([t.deposit for t in txs if t.deposit is not None]),
        median_monthly_rent=_median_int([t.monthly_rent for t in txs if t.monthly_rent is not None]),
    )


def _series(deal_type: DealType, txs: list[Transaction], months: list[date]) -> StatsSeries:
    by_month: dict[tuple[int, int], list[Transaction]] = defaultdict(list)
    for t in txs:
        by_month[(t.contract_date.year, t.contract_date.month)].append(t)
    trend = []
    for first in months:
        bucket = by_month.get((first.year, first.month), [])
        metrics = _metrics(deal_type, bucket) if len(bucket) >= MIN_MONTH_SAMPLE else StatsMetrics()
        trend.append(MonthStats(first.strftime("%Y-%m"), len(bucket), metrics))
    return StatsSeries(len(txs), _metrics(deal_type, txs), tuple(trend))


def _avg_int(values: list[int]) -> int | None:
    """정수 평균을 원 단위로 사사오입한다. DB의 round(avg(x))와 같은 값이다(값은 0 이상)."""
    return (2 * sum(values) + len(values)) // (2 * len(values)) if values else None


def typical_area(
    complex_: Complex,
    deal_type: DealType,
    bucket: int,
    count: int,
    avg_price: int | None,
    avg_deposit: int | None,
    avg_monthly_rent: int | None,
) -> TypicalArea:
    """대표 평형 묶음과 그 평균으로 TypicalArea를 만든다. 면적·공급 평형은 단지 평형 표에서 찾는다."""
    area = next((a for a in complex_.area_types if area_bucket(a.exclusive_area_m2) == bucket), None)
    sale, monthly = deal_type == DealType.sale, deal_type == DealType.monthly
    return TypicalArea(
        exclusive_area_m2=area.exclusive_area_m2 if area else float(bucket),
        supply_area_pyeong=area.supply_area_pyeong if area else None,
        transaction_count=count,
        avg_price=avg_price if sale else None,
        avg_deposit=None if sale else avg_deposit,
        avg_monthly_rent=avg_monthly_rent if monthly else None,
    )


def _typical(complex_: Complex, deal_type: DealType, txs: list[Transaction]) -> TypicalArea | None:
    by_bucket: dict[int, list[Transaction]] = defaultdict(list)
    for t in txs:
        if t.exclusive_area_m2 is not None:
            by_bucket[area_bucket(t.exclusive_area_m2)].append(t)
    if not by_bucket:
        return None
    # 건수 많은 순 → 마지막 거래일 최근 순 → 작은 평형
    bucket, inside = min(
        by_bucket.items(), key=lambda kv: (-len(kv[1]), -max(t.contract_date for t in kv[1]).toordinal(), kv[0])
    )
    return typical_area(
        complex_,
        deal_type,
        bucket,
        len(inside),
        _avg_int([t.price for t in inside if t.price is not None]),
        _avg_int([t.deposit for t in inside if t.deposit is not None]),
        _avg_int([t.monthly_rent for t in inside if t.monthly_rent is not None]),
    )


class InMemoryMarketRepository:
    """수집 캐시(.cache)로 만든 실데이터를 메모리에서 집계한다. DB가 없을 때 쓰고, DB 저장소와 같은 결과를 낸다."""

    def __init__(self, as_of: datetime, market: MarketData, regions: RegionDirectory):
        self._as_of = as_of
        self._market = market
        self._regions = regions
        self._complexes = {c.id: c for c in self._market.complexes}
        self._by_kind: dict[tuple[PropertyType, DealType], list[Transaction]] = defaultdict(list)
        self._by_complex: dict[UUID, list[Transaction]] = defaultdict(list)
        transactions = [
            replace(tx, complex_name=self._complexes[tx.complex_id].name) if tx.complex_id in self._complexes else tx
            for tx in self._market.transactions
        ]
        for tx in transactions:
            self._by_kind[(tx.property_type, tx.deal_type)].append(tx)
            if tx.complex_id:
                self._by_complex[tx.complex_id].append(tx)
        self._by_id = {t.id: t for t in transactions}
        self._popularity = {cid: sum(1 for t in txs if not t.is_cancelled) for cid, txs in self._by_complex.items()}
        self._search_index = [(search_key(c.name), search_key(c.address), c) for c in self._market.complexes]
        self._region_boxes = self._build_region_boxes()

    @property
    def data_as_of(self) -> datetime:
        return self._as_of

    @property
    def has_data(self) -> bool:
        return bool(self._market.transactions)

    def _build_region_boxes(self) -> dict[str, tuple[float, float, float, float]]:
        return region_boxes(self._regions, self._market.complexes)

    def _stats_window(self, period_months: int) -> list[date]:
        """데이터 기준월로 끝나는 period_months개월(달 단위)의 첫째 날 목록, 오래된 달이 먼저다."""
        last = self._as_of.date().replace(day=1)
        return [months_ago(last, n) for n in range(period_months - 1, -1, -1)]

    @staticmethod
    def _stats_filter(
        txs, deal_type: DealType, exclude_direct: bool, start: date, include_renewals: bool
    ) -> list[Transaction]:
        return [
            t
            for t in txs
            if t.deal_type == deal_type
            and not t.is_cancelled
            and t.contract_date >= start
            and not (exclude_direct and t.trade_method == TradeMethod.direct)
            and (include_renewals or not t.is_renewal)
        ]

    async def get_region(self, region_code: str) -> RegionRef | None:
        return self._regions.get(region_code)

    async def region_stats(
        self,
        region_code: str,
        property_type: PropertyType,
        deal_type: DealType,
        period_months: int,
        exclude_direct: bool,
        *,
        include_renewals: bool = False,
    ) -> StatsResult | None:
        if region_code not in self._regions:
            return None
        months = self._stats_window(period_months)
        candidates = (t for t in self._by_kind[(property_type, deal_type)] if t.region_code.startswith(region_code))
        txs = self._stats_filter(candidates, deal_type, exclude_direct, months[0], include_renewals)
        return StatsResult(_series(deal_type, txs, months))

    async def complex_stats(
        self,
        complex_id: UUID,
        deal_type: DealType,
        period_months: int,
        exclude_direct: bool,
        *,
        include_renewals: bool = False,
    ) -> StatsResult | None:
        found = self._complexes.get(complex_id)
        if found is None:
            return None
        months = self._stats_window(period_months)
        txs = self._stats_filter(
            self._by_complex.get(complex_id, []), deal_type, exclude_direct, months[0], include_renewals
        )
        by_area = []
        for area in sorted(found.area_types, key=lambda a: a.exclusive_area_m2):
            bucket = area_bucket(area.exclusive_area_m2)
            inside = [t for t in txs if t.exclusive_area_m2 is not None and area_bucket(t.exclusive_area_m2) == bucket]
            if inside:
                by_area.append(AreaStats(area, _series(deal_type, inside, months)))
        return StatsResult(_series(deal_type, txs, months), tuple(by_area))

    async def search_complexes(self, query: str, limit: int) -> list[ComplexSearchHit]:
        return search_complex_hits(self._search_index, self._popularity, query, limit)

    async def search_regions(self, query: str, limit: int) -> list[RegionSearchHit]:
        return search_region_hits(self._regions, self._region_boxes, query, limit)

    def _matching(self, flt: TransactionFilter, include_cancelled: bool = False) -> list[Transaction]:
        cutoff = months_ago(self._as_of.date(), flt.period_months)
        out = []
        for tx in self._by_kind[(flt.property_type, flt.deal_type)]:
            if (tx.is_cancelled and not include_cancelled) or tx.contract_date < cutoff:
                continue
            if flt.exclude_direct and tx.trade_method == TradeMethod.direct:
                continue
            if tx.is_renewal and not flt.include_renewals:
                continue
            if not (
                flt.price.accepts(tx.price) and flt.deposit.accepts(tx.deposit) and flt.rent.accepts(tx.monthly_rent)
            ):
                continue
            area_pyeong = pyeong_exact(tx.basis_area_m2)
            area_range = flt.land_area_pyeong if flt.property_type == PropertyType.land else flt.exclusive_area_pyeong
            if not area_range.accepts(area_pyeong):
                continue
            out.append(tx)
        return out

    async def aggregate_regions(self, level: Level, bbox: BBox, flt: TransactionFilter) -> list[RegionAggregate]:
        groups: dict[str, list[Transaction]] = defaultdict(list)
        for tx in self._matching(flt):
            groups[tx.region_code if level == Level.dong else tx.region_code[:5]].append(tx)

        out = []
        for code, txs in groups.items():
            region = self._regions[code]
            if not bbox.contains(region.lat, region.lng):
                continue
            m = _metrics(flt.deal_type, txs)
            out.append(
                RegionAggregate(
                    region=region,
                    transaction_count=len(txs),
                    median_price_per_pyeong=m.median_price_per_pyeong,
                    median_deposit_per_pyeong=m.median_deposit_per_pyeong,
                    median_deposit=m.median_deposit,
                    median_monthly_rent=m.median_monthly_rent,
                )
            )
        return sorted(out, key=lambda a: a.region.code)

    async def complex_markers(self, bbox: BBox, flt: TransactionFilter) -> list[ComplexMarkerRow]:
        groups: dict[UUID, list[Transaction]] = defaultdict(list)
        for tx in self._matching(flt):
            if tx.complex_id and bbox.contains(tx.lat, tx.lng):
                groups[tx.complex_id].append(tx)
        rows = [
            ComplexMarkerRow(
                self._complexes[cid],
                len(txs),
                max(txs, key=lambda t: (t.contract_date, str(t.id))),
                _typical(self._complexes[cid], flt.deal_type, txs),
            )
            for cid, txs in groups.items()
        ]
        return sorted(rows, key=lambda r: (-r.transaction_count, r.complex.name, str(r.complex.id)))

    async def parcel_markers(self, bbox: BBox, flt: TransactionFilter) -> list[ParcelMarkerRow]:
        latest: dict[str, Transaction] = {}
        for tx in self._matching(flt):
            if tx.location_precision != LocationPrecision.parcel or tx.pnu is None or not bbox.contains(tx.lat, tx.lng):
                continue
            current = latest.get(tx.pnu)
            if current is None or (tx.contract_date, str(tx.id)) > (current.contract_date, str(current.id)):
                latest[tx.pnu] = tx
        return [ParcelMarkerRow(tx) for tx in sorted(latest.values(), key=lambda t: t.pnu or "")]

    async def get_complex(self, complex_id: UUID) -> Complex | None:
        return self._complexes.get(complex_id)

    async def list_transactions(
        self,
        flt: TransactionFilter,
        *,
        bbox: BBox | None,
        region_code: str | None,
        include_cancelled: bool,
        sort: str,
        offset: int,
        limit: int,
    ) -> TransactionPage:
        items = [
            t
            for t in self._matching(flt, include_cancelled)
            if (region_code is None or t.region_code.startswith(region_code))
            and (bbox is None or bbox.contains(t.lat, t.lng))
        ]
        self._sort(items, sort)
        return TransactionPage(items[offset : offset + limit], len(items))

    async def get_transaction(self, transaction_id: UUID) -> Transaction | None:
        return self._by_id.get(transaction_id)

    @staticmethod
    def _sort(items: list[Transaction], sort: str) -> None:
        def effective_price(t: Transaction) -> int:
            return t.price if t.price is not None else (t.deposit or 0)

        if sort == "price_asc":
            items.sort(key=lambda t: (effective_price(t), str(t.id)))
        elif sort == "price_desc":
            items.sort(key=lambda t: (-effective_price(t), str(t.id)))
        else:
            items.sort(key=lambda t: (t.contract_date, str(t.id)), reverse=True)

    async def complex_transactions(
        self,
        complex_id: UUID,
        *,
        deal_type: DealType | None,
        exclude_direct: bool,
        include_cancelled: bool,
        sort: str,
        offset: int,
        limit: int,
        include_renewals: bool = False,
    ) -> TransactionPage:
        items = [
            tx
            for tx in self._by_complex.get(complex_id, [])
            if (deal_type is None or tx.deal_type == deal_type)
            and (include_cancelled or not tx.is_cancelled)
            and not (exclude_direct and tx.trade_method == TradeMethod.direct)
            and (include_renewals or not tx.is_renewal)
        ]
        self._sort(items, sort)
        return TransactionPage(items[offset : offset + limit], len(items))
