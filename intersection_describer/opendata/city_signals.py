"""縣市號誌位置與科技執法設備（各縣市開放資料，格式不一，以註冊表登錄）。"""

from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

import httpx

from .. import cache, config
from ..http_utils import ExternalAPIError, request_with_retry
from ..osm import haversine_m
from . import datagov
from .cities import normalize
from .models import CityFacilities, EnforcementDevice, SignalPoint, SourceInfo

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CitySource:
    city: str
    kind: str  # signal / enforcement
    dataset_id: str
    name: str
    provider: str
    # 標準欄位 → 原始欄位候選名稱
    fields: dict[str, tuple[str, ...]] = field(default_factory=dict)


_COMMON_ENFORCEMENT = {
    "lat": ("座標緯度", "緯度"),
    "lng": ("座標經度", "經度"),
    "items": ("取締項目",),
    "direction": ("測照行向", "取締方向"),
}

SOURCES: tuple[CitySource, ...] = (
    CitySource("臺北市", "signal", "121890", "臺北市號誌位置", "臺北市政府交通局交通管制工程處",
               {"name": ("地點",), "district": ("行政區",), "lng": ("WGS經度座標", "WGSX"),
                "lat": ("WGS緯度座標", "WGSY")}),
    CitySource("臺北市", "enforcement", "135957", "臺北市智慧管理科技執法設備資料表", "臺北市政府警察局交通警察大隊",
               {**_COMMON_ENFORCEMENT, "location": ("設置地點（路口或路段）", "設置地點"),
                "kind": ("科技執法種類",), "since": ("啟用日期",)}),
    CitySource("高雄市", "enforcement", "166873", "高雄市路口科技執法設備設置地點", "高雄市政府警察局",
               {**_COMMON_ENFORCEMENT, "location": ("設置位置",)}),
)


def sources_for(city: str | None, kind: str | None = None) -> list[CitySource]:
    city = normalize(city) if city else None
    return [s for s in SOURCES if s.city == city and (kind is None or s.kind == kind)]


def supported_cities() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in SOURCES:
        out.setdefault(s.city, []).append(s.name)
    return out


# --- 解析 ---


def decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "cp950", "big5"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _pick(row: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value.strip()
    return None


def _clean_name(text: str) -> str:
    """臺北號誌資料以多個全形空白分隔兩條道路，轉為「／」。"""
    return re.sub(r"[\u3000\s]{2,}", "／", text.strip()).replace("\u3000", "")


def parse_records(raw: bytes, source: CitySource) -> list[dict]:
    text = decode(raw)
    first_line = text.split("\n", 1)[0]
    delimiter = "\t" if first_line.count("\t") > first_line.count(",") else ","
    records = []
    for row in csv.DictReader(io.StringIO(text), delimiter=delimiter):
        row = {(k or "").strip(): v for k, v in row.items()}
        try:
            lat = float(_pick(row, source.fields["lat"]) or "")
            lng = float(_pick(row, source.fields["lng"]) or "")
        except ValueError:
            continue
        record = {"lat": lat, "lng": lng}
        for key, names in source.fields.items():
            if key not in ("lat", "lng"):
                record[key] = _pick(row, names)
        if source.kind == "signal" and record.get("name"):
            record["name"] = _clean_name(record["name"])
        records.append(record)
    return records


# --- 下載（含快取） ---


async def load_records(client: httpx.AsyncClient, source: CitySource) -> tuple[list[dict], str | None]:
    """回傳 (資料列, 資料取得時間)；下載結果快取 CITY_DATA_CACHE_TTL_S。"""
    cached = cache.get("citydata", source.dataset_id, config.CITY_DATA_CACHE_TTL_S)
    if cached is not None:
        return cached["records"], cached.get("retrieved_at")
    dataset = await datagov.get_dataset(client, source.dataset_id)
    resource = next((r for r in dataset.resources if r.format == "CSV"), None)
    if resource is None:
        raise ExternalAPIError(f"{source.name} 沒有 CSV 資源")
    response = await request_with_retry(client, "GET", resource.url, what=source.name,
                                        timeout=config.OPENDATA_TIMEOUT_S)
    records = parse_records(response.content, source)
    retrieved_at = datetime.now().astimezone().isoformat(timespec="seconds")
    log.info("%s：取得 %d 筆", source.name, len(records))
    cache.put("citydata", source.dataset_id, {"records": records, "retrieved_at": retrieved_at})
    return records, retrieved_at


def _source_info(source: CitySource, retrieved_at: str | None) -> SourceInfo:
    return SourceInfo(name=source.name, provider=source.provider, dataset_id=source.dataset_id,
                      url=f"https://data.gov.tw/dataset/{source.dataset_id}",
                      data_time=f"取得於 {retrieved_at[:10]}" if retrieved_at else None)


async def nearby(client: httpx.AsyncClient, city: str | None, lat: float, lng: float, *,
                 signal_radius_m: int = config.SIGNAL_RADIUS_M,
                 enforcement_radius_m: int = config.ENFORCEMENT_RADIUS_M) -> CityFacilities:
    result = CityFacilities(city=city, signal_radius_m=signal_radius_m, enforcement_radius_m=enforcement_radius_m)
    sources = sources_for(city)
    if not sources:
        result.note = (f"{city or '未知縣市'}尚未登錄號誌／科技執法開放資料"
                       f"（目前支援：{'、'.join(supported_cities())}）")
        return result
    for source in sources:
        records, retrieved_at = await load_records(client, source)
        result.sources.append(_source_info(source, retrieved_at))
        if source.kind == "signal":
            result.signals_available = True
            for r in records:
                d = haversine_m(lat, lng, r["lat"], r["lng"])
                if d <= signal_radius_m:
                    result.signals.append(SignalPoint(name=r.get("name") or "", district=r.get("district"),
                                                      lat=r["lat"], lng=r["lng"], distance_m=round(d, 1)))
        else:
            result.enforcement_available = True
            for r in records:
                d = haversine_m(lat, lng, r["lat"], r["lng"])
                if d <= enforcement_radius_m:
                    result.enforcement.append(EnforcementDevice(
                        location=r.get("location") or "", kind=r.get("kind"), items=r.get("items"),
                        direction=r.get("direction"), since=r.get("since"),
                        lat=r["lat"], lng=r["lng"], distance_m=round(d, 1)))
    result.signals.sort(key=lambda s: s.distance_m)
    result.enforcement.sort(key=lambda e: e.distance_m)
    missing = [k for k, ok in (("號誌位置", result.signals_available),
                               ("科技執法", result.enforcement_available)) if not ok]
    if missing:
        result.note = f"{city}未登錄{'、'.join(missing)}開放資料"
    return result
