"""公開資料查詢結果的資料模型（只記錄數值與屬性，不含評語）。"""

from __future__ import annotations

from pydantic import BaseModel

OPEN_DATA_LICENSE = "政府資料開放授權條款-第1版"


class SourceInfo(BaseModel):
    name: str
    provider: str
    url: str
    dataset_id: str | None = None
    license: str = OPEN_DATA_LICENSE
    data_time: str | None = None


class CountItem(BaseModel):
    label: str
    count: int


class AccidentStats(BaseModel):
    available: bool
    note: str | None = None
    radius_m: int = 0
    date_from: str | None = None
    date_to: str | None = None
    total: int = 0
    a1: int = 0
    a2: int = 0
    deaths: int = 0
    injuries: int = 0
    by_year: list[CountItem] = []
    by_leg: list[CountItem] = []
    by_type: list[CountItem] = []
    by_cause: list[CountItem] = []
    by_vehicle: list[CountItem] = []
    by_light: list[CountItem] = []
    by_time_band: list[CountItem] = []
    sources: list[SourceInfo] = []


class SignalPoint(BaseModel):
    name: str
    district: str | None = None
    lat: float
    lng: float
    distance_m: float


class EnforcementDevice(BaseModel):
    location: str
    kind: str | None = None
    items: str | None = None
    direction: str | None = None
    since: str | None = None
    lat: float
    lng: float
    distance_m: float


class CityFacilities(BaseModel):
    city: str | None = None
    signals_available: bool = False
    signals: list[SignalPoint] = []
    signal_radius_m: int = 0
    enforcement_available: bool = False
    enforcement: list[EnforcementDevice] = []
    enforcement_radius_m: int = 0
    sources: list[SourceInfo] = []
    note: str | None = None


class LaneLive(BaseModel):
    lane_id: int | None = None
    lane_type: str | None = None
    speed: float | None = None
    occupancy: float | None = None
    volume: int | None = None


class VDLive(BaseModel):
    collect_time: str | None = None
    status: str | None = None
    lanes: list[LaneLive] = []


class VDInfo(BaseModel):
    vd_id: str
    road_name: str | None = None
    lat: float
    lng: float
    distance_m: float
    bearing: str | None = None
    actual_lane_num: int | None = None
    location_type: str | None = None
    live: VDLive | None = None


class CCTVInfo(BaseModel):
    cctv_id: str
    road_name: str | None = None
    description: str | None = None
    lat: float
    lng: float
    distance_m: float
    stream_url: str | None = None
    image_url: str | None = None


class TrafficLive(BaseModel):
    city_code: str | None = None
    skipped: str | None = None
    retrieved_at: str | None = None
    vds: list[VDInfo] = []
    vd_radius_m: int = 0
    cctvs: list[CCTVInfo] = []
    cctv_radius_m: int = 0
    sources: list[SourceInfo] = []
    errors: list[str] = []


class OpenDataReport(BaseModel):
    city: str | None = None
    accidents: AccidentStats | None = None
    facilities: CityFacilities | None = None
    traffic: TrafficLive | None = None
    discrepancies: list[str] = []
    supplements: list[str] = []
    errors: list[str] = []
