"""以 Google Geocoding API 解析路口名稱。"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field

import httpx

from . import cache, config, osm
from .http_utils import ExternalAPIError, request_with_retry

log = logging.getLogger(__name__)

LOCATION_TYPE_LABELS = {
    "ROOFTOP": "精確（ROOFTOP）",
    "RANGE_INTERPOLATED": "內插（RANGE_INTERPOLATED）",
    "GEOMETRIC_CENTER": "幾何中心（GEOMETRIC_CENTER）",
    "APPROXIMATE": "概略（APPROXIMATE）",
    "OSM_NODE": "OSM 道路交會點",
}


@dataclass
class Candidate:
    formatted_address: str
    lat: float
    lng: float
    location_type: str
    place_id: str = ""
    types: list[str] = field(default_factory=list)
    partial_match: bool = False

    @property
    def is_intersection(self) -> bool:
        return "intersection" in self.types

    def describe(self) -> str:
        return f"{self.formatted_address}（{self.lat:.6f}, {self.lng:.6f}，{self.location_type}）"

    def to_dict(self) -> dict:
        return asdict(self)


class LocationNotFoundError(config.DescriberError):
    pass


class AmbiguousLocationError(config.DescriberError):
    def __init__(self, query: str, candidates: list[Candidate], total: int) -> None:
        self.candidates = candidates
        lines = [f"  [{i}] {c.describe()}" for i, c in enumerate(candidates, start=1)]
        more = f"（共 {total} 筆，僅列前 {len(candidates)} 筆）" if total > len(candidates) else ""
        super().__init__(
            f"「{query}」對應到多個地點{more}，請以 --pick N 指定：\n" + "\n".join(lines)
        )


class ImpreciseLocationError(config.DescriberError):
    pass


class OutOfTaiwanError(config.DescriberError):
    pass


@dataclass
class ParsedName:
    city: str | None
    district: str | None
    road_a: str
    road_b: str

    @property
    def prefix(self) -> str:
        return f"{self.city or ''}{self.district or ''}"


_SEPARATOR_RE = re.compile(r"\s*(?:與|和|及|跟|、|&|＆)\s*")


def parse_intersection_name(name: str) -> ParsedName | None:
    """拆解「縣市＋行政區＋A路與B路口」；無法拆成兩條道路時回傳 None。"""
    s = re.sub(r"\s+", "", name.strip())
    city = district = None
    if m := re.match(r"^(.{2}[市縣])", s):
        city = m.group(1)
        s = s[len(city):]
        district_suffix = "區鄉鎮市" if city.endswith("縣") else "區鄉鎮"
        if (m := re.match(rf"^(.{{1,3}}?[{district_suffix}])(?=.{{2,}})", s)) and not _SEPARATOR_RE.search(m.group(1)):
            district = m.group(1)
            s = s[len(district):]
    if s.endswith("交叉口"):
        s = s[:-3]
    elif s.endswith("口"):
        s = s[:-1]
    parts = [p for p in _SEPARATOR_RE.split(s) if p]
    if len(parts) != 2:
        return None
    road_a, road_b = parts
    if road_b.endswith("路路"):
        road_b = road_b[:-1]
    return ParsedName(city, district, road_a, road_b)


def in_taiwan(lat: float, lng: float) -> bool:
    b = config.TW_BOUNDS
    return b["lat_min"] <= lat <= b["lat_max"] and b["lng_min"] <= lng <= b["lng_max"]


async def geocode(client: httpx.AsyncClient, name: str, api_key: str) -> list[Candidate]:
    cache_key = [name, config.GEOCODE_REGION, config.GEOCODE_LANGUAGE]
    payload = cache.get("geocode", cache_key, config.GEOCODE_CACHE_TTL_S)
    if payload is None:
        log.info("Geocoding：%s", name)
        response = await request_with_retry(
            client, "GET", config.GEOCODE_URL, what="Geocoding API",
            params={"address": name, "region": config.GEOCODE_REGION,
                    "language": config.GEOCODE_LANGUAGE, "key": api_key},
        )
        payload = response.json()
        if payload.get("status") in ("OK", "ZERO_RESULTS"):
            cache.put("geocode", cache_key, {"status": payload["status"], "results": payload.get("results", [])})
    else:
        log.info("Geocoding（快取）：%s", name)
    status = payload.get("status")
    if status == "ZERO_RESULTS":
        raise LocationNotFoundError(f"查無「{name}」，請確認路口名稱（例：高雄市四維三路與林森二路路口）。")
    if status != "OK":
        raise ExternalAPIError(f"Geocoding API 錯誤：{status} {payload.get('error_message', '')}".strip())

    candidates = []
    for item in payload.get("results", []):
        geometry = item.get("geometry", {})
        location = geometry.get("location", {})
        candidates.append(Candidate(
            formatted_address=item.get("formatted_address", ""),
            lat=float(location["lat"]),
            lng=float(location["lng"]),
            location_type=geometry.get("location_type", ""),
            place_id=item.get("place_id", ""),
            types=list(item.get("types", [])),
            partial_match=bool(item.get("partial_match", False)),
        ))
    log.info("Geocoding 取得 %d 筆候選", len(candidates))
    return candidates


def select_candidate(query: str, candidates: list[Candidate], pick: int | None) -> Candidate:
    """選擇候選地點；非路口或概略位置的結果須由使用者以 --pick 明確確認，不自行猜測。"""
    if not candidates:
        raise LocationNotFoundError(f"查無「{query}」。")
    if pick is None:
        if len(candidates) > 1:
            raise AmbiguousLocationError(query, candidates[: config.MAX_CANDIDATES_SHOWN], len(candidates))
        chosen = candidates[0]
    else:
        limit = min(len(candidates), config.MAX_CANDIDATES_SHOWN)
        if not 1 <= pick <= limit:
            raise config.DescriberError(f"--pick {pick} 超出範圍，可選 1～{limit}。")
        chosen = candidates[pick - 1]

    if not in_taiwan(chosen.lat, chosen.lng):
        raise OutOfTaiwanError(f"「{chosen.formatted_address}」座標（{chosen.lat}, {chosen.lng}）不在台灣範圍內。")

    if pick is None and (chosen.location_type == "APPROXIMATE" or not chosen.is_intersection):
        reason = ("只解析到概略位置（APPROXIMATE）" if chosen.location_type == "APPROXIMATE"
                  else f"解析結果不是路口（類型：{'、'.join(chosen.types) or '未知'}）")
        raise ImpreciseLocationError(
            f"「{query}」{reason}：\n  [1] {chosen.describe()}\n"
            "名稱可能太模糊（例如缺少縣市或第二條道路），座標可能不在目標路口上。\n"
            "請提供更完整的名稱（例：高雄市四維三路與林森二路路口），或確認上列地點無誤後加上 --pick 1。"
        )

    label = LOCATION_TYPE_LABELS.get(chosen.location_type, chosen.location_type)
    log.info("採用：%s；精確度：%s%s", chosen.formatted_address, label,
             "；部分比對（partial_match）" if chosen.partial_match else "")
    if not chosen.is_intersection:
        log.warning("Geocoding 結果類型為 %s，不是 intersection，依 --pick 指定採用。", chosen.types)
    return chosen


async def _geocode_or_empty(client: httpx.AsyncClient, query: str, api_key: str) -> list[Candidate]:
    try:
        return await geocode(client, query, api_key)
    except LocationNotFoundError:
        return []


def _intersections(candidates: list[Candidate]) -> list[Candidate]:
    return [c for c in candidates if c.is_intersection and c.location_type != "APPROXIMATE"]


async def resolve(client: httpx.AsyncClient, name: str, api_key: str, pick: int | None) -> Candidate:
    """依序嘗試：原始名稱 → 「A & B」路口格式 → OSM 道路交會點；都找不到路口時才回報錯誤。"""
    candidates = await _geocode_or_empty(client, name, api_key)
    if found := _intersections(candidates):
        return select_candidate(name, found, pick)

    parsed = parse_intersection_name(name)
    if parsed is None:
        if not candidates:
            raise LocationNotFoundError(f"查無「{name}」，請確認路口名稱（例：高雄市四維三路與林森二路路口）。")
        return select_candidate(name, candidates, pick)

    retry_query = f"{parsed.prefix}{parsed.road_a} & {parsed.road_b}"
    log.info("原始名稱未解析為路口，改以「%s」查詢", retry_query)
    if found := _intersections(await _geocode_or_empty(client, retry_query, api_key)):
        return select_candidate(name, found, pick)

    if parsed.city:
        try:
            nodes = await osm.search_intersections(client, parsed.city, parsed.district,
                                                   parsed.road_a, parsed.road_b)
        except ExternalAPIError as exc:
            log.warning("OSM 交會點搜尋失敗：%s", exc)
            nodes = []
        osm_candidates = [
            Candidate(f"{parsed.prefix} {names or parsed.road_a + ' ＆ ' + parsed.road_b}（OSM 交會點）",
                      lat, lng, "OSM_NODE", types=["intersection"])
            for lat, lng, names in nodes
        ]
        if osm_candidates:
            if candidates:
                ref = candidates[0]
                osm_candidates.sort(key=lambda c: osm.haversine_m(ref.lat, ref.lng, c.lat, c.lng))
            log.info("OSM 找到 %d 處交會點", len(osm_candidates))
            return select_candidate(name, osm_candidates, pick)
        log.info("OSM 在%s找不到「%s」與「%s」的交會點", parsed.prefix, parsed.road_a, parsed.road_b)

    if not candidates:
        raise LocationNotFoundError(
            f"查無「{name}」的路口：Google 與 OSM 都找不到「{parsed.road_a}」與「{parsed.road_b}」的交會點。"
            + ("" if parsed.city else "請在名稱前加上縣市（例：臺中市）。")
        )
    try:
        return select_candidate(name, candidates, pick)
    except ImpreciseLocationError as exc:
        hint = "" if parsed.city else "\n提示：名稱未包含縣市，無法以 OSM 搜尋交會點，請加上縣市。"
        raise ImpreciseLocationError(f"{exc}\nGoogle 與 OSM 都未找到兩條道路的交會點。{hint}") from None
