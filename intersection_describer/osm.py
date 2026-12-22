"""從 OpenStreetMap（Overpass API）推算路口各路段（leg）的方位角。"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field

import httpx

from . import cache, config
from .http_utils import ExternalAPIError, request_with_retry

log = logging.getLogger(__name__)

EARTH_RADIUS_M = 6_371_000.0


@dataclass
class Leg:
    bearing: float
    road_name: str | None
    lat: float
    lng: float
    osm_ways: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def lane_summary(self) -> str:
        """OSM 車道標籤摘要（僅供參考，非影像判讀結果）。"""
        parts = []
        for way in self.osm_ways:
            tags = way["tags"]
            items = [f"{k}={v}" for k, v in tags.items() if k != "highway"]
            parts.append(f"{way['direction']}（{tags.get('highway', '?')}）"
                         + (f"：{'、'.join(items)}" if items else "：無車道標籤"))
        return "；".join(parts) if parts else "無資料"


@dataclass
class Intersection:
    center_lat: float
    center_lng: float
    legs: list[Leg]
    junction_node_ids: list[int]

    def to_dict(self) -> dict:
        return {
            "center_lat": self.center_lat,
            "center_lng": self.center_lng,
            "junction_node_ids": self.junction_node_ids,
            "legs": [leg.to_dict() for leg in self.legs],
        }


# --- 幾何工具 ---

def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(x, y)) % 360


def destination(lat: float, lng: float, bearing: float, distance_m: float) -> tuple[float, float]:
    p1, l1 = math.radians(lat), math.radians(lng)
    theta, delta = math.radians(bearing), distance_m / EARTH_RADIUS_M
    p2 = math.asin(math.sin(p1) * math.cos(delta) + math.cos(p1) * math.sin(delta) * math.cos(theta))
    l2 = l1 + math.atan2(math.sin(theta) * math.sin(delta) * math.cos(p1),
                         math.cos(delta) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def angle_diff(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def circular_mean(angles: list[float]) -> float:
    s = sum(math.sin(math.radians(a)) for a in angles)
    c = sum(math.cos(math.radians(a)) for a in angles)
    return math.degrees(math.atan2(s, c)) % 360


class _LocalFrame:
    """以路口中心為原點的平面座標（公尺），在百公尺尺度內誤差可忽略。"""

    def __init__(self, lat0: float, lng0: float) -> None:
        self.lat0, self.lng0 = lat0, lng0
        self.kx = 111_320.0 * math.cos(math.radians(lat0))
        self.ky = 110_540.0

    def to_xy(self, lat: float, lng: float) -> tuple[float, float]:
        return (lng - self.lng0) * self.kx, (lat - self.lat0) * self.ky

    def to_latlng(self, x: float, y: float) -> tuple[float, float]:
        return self.lat0 + y / self.ky, self.lng0 + x / self.kx


# --- Overpass ---

def build_query(lat: float, lng: float, radius_m: int = config.OSM_SEARCH_RADIUS_M) -> str:
    types = "|".join(config.OSM_HIGHWAY_TYPES)
    return (
        "[out:json][timeout:50];"
        f'way(around:{radius_m},{lat:.7f},{lng:.7f})["highway"~"^({types})$"];'
        "(._;>;);out body;"
    )


async def overpass(client: httpx.AsyncClient, query: str) -> dict:
    """依序嘗試各 Overpass 端點；成功的回應快取 OVERPASS_CACHE_TTL_S。"""
    if (cached := cache.get("overpass", query, config.OVERPASS_CACHE_TTL_S)) is not None:
        log.info("Overpass（快取）")
        return cached
    last_error: Exception | None = None
    for url in config.OVERPASS_URLS:
        try:
            log.info("查詢 Overpass：%s", url)
            response = await request_with_retry(client, "POST", url, what="Overpass API", data={"data": query},
                                                timeout=config.OVERPASS_TIMEOUT_S)
            data = response.json()
        except (ExternalAPIError, ValueError) as exc:
            log.warning("Overpass 端點 %s 失敗：%s", url, exc)
            last_error = exc
            continue
        cache.put("overpass", query, data)
        return data
    raise ExternalAPIError(f"所有 Overpass 端點皆失敗：{last_error}")


async def fetch_osm(client: httpx.AsyncClient, lat: float, lng: float) -> dict:
    return await overpass(client, build_query(lat, lng))


def _road_name(tags: dict) -> str | None:
    return tags.get("name") or tags.get("ref") or None


def analyze(osm: dict, lat: float, lng: float) -> Intersection | None:
    """找出最接近 (lat, lng) 的路口節點群，並計算各連出路段的方位角。"""
    nodes = {e["id"]: (e["lat"], e["lon"]) for e in osm.get("elements", []) if e.get("type") == "node"}
    ways = [e for e in osm.get("elements", []) if e.get("type") == "way" and e.get("nodes")]
    if not ways:
        return None

    usage: Counter[int] = Counter()
    names_at: dict[int, set[str]] = {}
    for way in ways:
        for node_id in set(way["nodes"]):
            usage[node_id] += 1
            names_at.setdefault(node_id, set()).add(_road_name(way.get("tags", {})) or f"#{way['id']}")

    junctions = [n for n, count in usage.items() if count >= 2 and n in nodes]
    if not junctions:
        return None

    def dist(node_id: int) -> float:
        return haversine_m(lat, lng, *nodes[node_id])

    def real_names(node_id: int) -> set[str]:
        return {x for x in names_at[node_id] if not x.startswith("#")}

    named = [n for n in junctions if len(real_names(n)) >= 2]
    pool = [n for n in (named or junctions) if dist(n) <= config.OSM_MAX_JUNCTION_DISTANCE_M]
    if not pool:
        return None
    seed = min(pool, key=dist)
    seed_names = real_names(seed)
    cluster = [n for n in junctions
               if haversine_m(*nodes[seed], *nodes[n]) <= config.OSM_JUNCTION_CLUSTER_M
               # 分隔道路會在路口形成多個交會點；只納入同一組道路的交會點，排除旁邊巷弄的 T 字
               and (len(seed_names) < 2 or len(real_names(n) & seed_names) >= 2)]
    center_lat = sum(nodes[n][0] for n in cluster) / len(cluster)
    center_lng = sum(nodes[n][1] for n in cluster) / len(cluster)

    frame = _LocalFrame(center_lat, center_lng)
    spread = max(math.hypot(*frame.to_xy(*nodes[n])) for n in cluster)
    radius = max(config.OSM_MIN_LEG_RADIUS_M, spread + 15)

    cluster_set = set(cluster)
    crossings: list[_Crossing] = []
    for way in ways:
        if not cluster_set.intersection(way["nodes"]):
            continue
        tags = way.get("tags", {})
        name = _road_name(tags)
        points = [frame.to_xy(*nodes[n]) for n in way["nodes"] if n in nodes]
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            hit = _circle_exit(x1, y1, x2, y2, radius)
            if hit is not None:
                x, y = hit
                inward = math.hypot(x2, y2) < math.hypot(x1, y1)
                crossings.append(_Crossing(math.degrees(math.atan2(x, y)) % 360, name, *frame.to_latlng(x, y),
                                           way_info=_way_info(way["id"], tags, inward)))

    legs = _merge_crossings(crossings)
    if len(legs) < 2:
        return None
    legs.sort(key=lambda leg: leg.bearing)
    log.info("OSM 路口中心 (%.6f, %.6f)，%d 個路段：%s", center_lat, center_lng, len(legs),
             "、".join(f"{leg.road_name or '未命名'} {leg.bearing:.0f}°" for leg in legs))
    return Intersection(center_lat, center_lng, legs, sorted(cluster))


def _circle_exit(x1: float, y1: float, x2: float, y2: float, r: float) -> tuple[float, float] | None:
    """線段若一端在圓內、一端在圓外，回傳與圓的交點。"""
    in1, in2 = math.hypot(x1, y1) < r, math.hypot(x2, y2) < r
    if in1 == in2:
        return None
    dx, dy = x2 - x1, y2 - y1
    a = dx * dx + dy * dy
    b = 2 * (x1 * dx + y1 * dy)
    c = x1 * x1 + y1 * y1 - r * r
    disc = b * b - 4 * a * c
    if a == 0 or disc < 0:
        return None
    sq = math.sqrt(disc)
    for t in ((-b + sq) / (2 * a), (-b - sq) / (2 * a)):
        if 0 <= t <= 1:
            return x1 + t * dx, y1 + t * dy
    return None


@dataclass
class _Crossing:
    bearing: float
    name: str | None
    lat: float
    lng: float
    way_info: dict


def _way_info(way_id: int, tags: dict, inward: bool) -> dict:
    """記錄 OSM 車道相關標籤；單行道依繪製方向判斷是進場或出口。"""
    oneway = tags.get("oneway")
    if oneway in ("yes", "true", "1"):
        direction = "進場" if inward else "出口"
    elif oneway == "-1":
        direction = "出口" if inward else "進場"
    else:
        direction = "雙向"
    return {"way_id": way_id, "direction": direction,
            "tags": {k: tags[k] for k in config.OSM_LANE_TAGS if k in tags}}


def _merge_crossings(crossings: list[_Crossing]) -> list[Leg]:
    groups: list[list[_Crossing]] = []
    for crossing in sorted(crossings, key=lambda c: c.bearing):
        tolerance = config.OSM_SAME_NAME_MERGE_DEG if crossing.name else config.OSM_UNNAMED_MERGE_DEG
        for group in groups:
            mean = circular_mean([c.bearing for c in group])
            if group[0].name == crossing.name and angle_diff(mean, crossing.bearing) <= tolerance:
                group.append(crossing)
                break
        else:
            groups.append([crossing])

    legs = []
    for group in groups:
        ways = []
        for c in group:
            if c.way_info not in ways:
                ways.append(c.way_info)
        legs.append(Leg(
            bearing=round(circular_mean([c.bearing for c in group]), 1) % 360,
            road_name=group[0].name,
            lat=sum(c.lat for c in group) / len(group),
            lng=sum(c.lng for c in group) / len(group),
            osm_ways=ways,
        ))
    return legs


async def find_intersection(client: httpx.AsyncClient, lat: float, lng: float) -> Intersection | None:
    try:
        data = await fetch_osm(client, lat, lng)
    except ExternalAPIError as exc:
        log.warning("無法取得 OSM 資料：%s", exc)
        return None
    result = analyze(data, lat, lng)
    if result is None:
        log.warning("OSM 資料中找不到附近的路口節點")
    return result


def _name_regex(road: str) -> str:
    """道路名稱可接「X段」，但不含巷、弄；「台」「臺」視為相同。"""
    escaped = re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", road)
    return "^" + re.sub("[台臺]", "[台臺]", escaped) + "([一二三四五六七八九十]+段)?$"


def _area_name(name: str) -> str:
    return name.replace("台", "臺")


def build_search_query(city: str, district: str | None, road_a: str, road_b: str) -> str:
    area = f'area["name"="{_area_name(city)}"]["boundary"="administrative"]->.city;'
    scope = "area.city"
    if district:
        area += (f'rel(area.city)["name"="{_area_name(district)}"]["boundary"="administrative"];'
                 "map_to_area->.dist;")
        scope = "area.dist"
    return (
        "[out:json][timeout:60];" + area
        + f'way({scope})["highway"]["name"~"{_name_regex(road_a)}"]->.a;'
        + f'way({scope})["highway"]["name"~"{_name_regex(road_b)}"]->.b;'
        + "node(w.a)(w.b)->.n;"
        + "(way.a(bn.n);way.b(bn.n);)->.w;"
        + ".n out skel;.w out body;"
    )


async def search_intersections(client: httpx.AsyncClient, city: str, district: str | None,
                               road_a: str, road_b: str) -> list[tuple[float, float, str]]:
    """在縣市（與行政區）範圍內找兩條道路的實際交會點；回傳 (lat, lng, 路名組合)，依交會點群聚。"""
    log.info("以 OSM 搜尋「%s」與「%s」的交會點（%s%s）", road_a, road_b, city, district or "")
    data = await overpass(client, build_search_query(city, district, road_a, road_b))
    return cluster_search_result(data)


def cluster_search_result(data: dict) -> list[tuple[float, float, str]]:
    nodes = {e["id"]: (e["lat"], e["lon"]) for e in data.get("elements", []) if e.get("type") == "node"}
    names_at: dict[int, set[str]] = {}
    for way in (e for e in data.get("elements", []) if e.get("type") == "way"):
        name = way.get("tags", {}).get("name")
        for node_id in way.get("nodes", []):
            if node_id in nodes and name:
                names_at.setdefault(node_id, set()).add(name)

    groups: list[list[int]] = []
    for node_id in nodes:
        for group in groups:
            if haversine_m(*nodes[node_id], *nodes[group[0]]) <= config.OSM_SEARCH_CLUSTER_M:
                group.append(node_id)
                break
        else:
            groups.append([node_id])

    results = []
    for group in groups:
        lat = sum(nodes[n][0] for n in group) / len(group)
        lng = sum(nodes[n][1] for n in group) / len(group)
        names = sorted(set().union(*(names_at.get(n, set()) for n in group)))
        results.append((lat, lng, " ＆ ".join(names)))
    return results


def nearest_leg_name(legs: list[Leg], heading: float,
                     tolerance: float = config.OSM_FIXED_HEADING_NAME_TOLERANCE_DEG) -> str | None:
    best = min(legs, key=lambda leg: angle_diff(leg.bearing, heading), default=None)
    if best is not None and angle_diff(best.bearing, heading) <= tolerance:
        return best.road_name
    return None
