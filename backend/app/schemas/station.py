from datetime import date

from pydantic import BaseModel

from app.services.station_service import SOURCE_ATTRIBUTION, NearbyStations


class StationOut(BaseModel):
    id: str  # "kakao:{카카오 장소 ID}"
    name: str  # 예: "서면역"
    line: str | None  # 환승역은 쉼표로 잇는다. 카카오가 노선을 주지 않으면 null
    lat: float
    lng: float
    distance_m: int  # 단지 좌표에서 직선거리(도보 경로 아님)


class SubwayOut(BaseModel):
    radius_m: int
    stations: list[StationOut]  # 가까운 순 최대 3개. 반경 안에 없으면 []


class BusStopOut(BaseModel):
    id: str  # "odsay:{ODsay stationID}"
    name: str
    ars_id: str | None  # 정류장 번호. 같은 이름의 방향별 정류장을 가른다
    lat: float
    lng: float
    distance_m: int  # 단지 좌표에서 직선거리(도보 경로 아님)


class BusOut(BaseModel):
    radius_m: int
    stops: list[BusStopOut]  # 가까운 순 최대 3개. 반경 안에 없으면 []


class StationsOut(BaseModel):
    subway: SubwayOut | None  # 카카오에서 못 받았거나 키가 없으면 null
    bus: BusOut | None  # ODsay에서 못 받았거나 키가 없으면 null


class StationsMeta(BaseModel):
    source_attribution: str = SOURCE_ATTRIBUTION
    as_of: date  # 받은 날짜(24시간 캐시). 두 쪽 날짜가 다르면 이른 쪽


class StationsResponse(BaseModel):
    data: StationsOut
    meta: StationsMeta

    @classmethod
    def from_result(cls, r: NearbyStations) -> "StationsResponse":
        fetched = [x.fetched_at for x in (r.subway, r.bus) if x is not None]
        return cls(
            data=StationsOut(
                subway=SubwayOut(
                    radius_m=r.subway.radius_m,
                    stations=[StationOut(**vars(s)) for s in r.subway.stations],
                )
                if r.subway
                else None,
                bus=BusOut(radius_m=r.bus.radius_m, stops=[BusStopOut(**vars(s)) for s in r.bus.stops])
                if r.bus
                else None,
            ),
            meta=StationsMeta(as_of=min(fetched).date()),
        )
