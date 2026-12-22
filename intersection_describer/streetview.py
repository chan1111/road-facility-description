"""Street View Metadata 與 Static API。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass

import httpx

from . import config
from .http_utils import ExternalAPIError, request_with_retry
from .osm import angle_diff, bearing_deg, destination, haversine_m

log = logging.getLogger(__name__)

COMPASS_8 = ("北", "東北", "東", "東南", "南", "西南", "西", "西北")


@dataclass
class PanoMetadata:
    pano_id: str
    date: str | None
    lat: float
    lng: float
    radius_used: int
    copyright: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class NoStreetViewError(config.DescriberError):
    pass


def heading_to_compass(heading: float) -> str:
    return COMPASS_8[int(((heading % 360) + 22.5) // 45) % 8]


async def _query_metadata(client: httpx.AsyncClient, lat: float, lng: float, radius: int,
                          api_key: str) -> PanoMetadata | None:
    log.info("查詢街景 metadata：(%.6f, %.6f) radius=%dm", lat, lng, radius)
    response = await request_with_retry(
        client, "GET", config.STREETVIEW_METADATA_URL, what="Street View Metadata API",
        params={"location": f"{lat:.7f},{lng:.7f}", "radius": radius,
                "source": config.STREETVIEW_SOURCE, "key": api_key},
    )
    payload = response.json()
    status = payload.get("status")
    if status == "OK":
        location = payload.get("location", {})
        return PanoMetadata(
            pano_id=payload["pano_id"],
            date=payload.get("date"),
            lat=float(location.get("lat", lat)),
            lng=float(location.get("lng", lng)),
            radius_used=radius,
            copyright=payload.get("copyright", ""),
        )
    if status not in ("ZERO_RESULTS", "NOT_FOUND"):
        raise ExternalAPIError(f"Street View Metadata API 錯誤：{status} {payload.get('error_message', '')}".strip())
    log.info("radius=%dm 查無街景（%s）", radius, status)
    return None


def is_official(meta: PanoMetadata) -> bool:
    """Google 街景車拍攝的 pano 版權為「© YYYY Google」；使用者上傳者（常為室內、車站）不採用。"""
    return "Google" in meta.copyright


async def _nearby_official(client: httpx.AsyncClient, lat: float, lng: float, api_key: str,
                           exclude: set[str]) -> PanoMetadata | None:
    points = [destination(lat, lng, b, d) for d in config.OFFICIAL_SEARCH_DISTANCES_M for b in range(0, 360, 45)]
    metas = await asyncio.gather(*[
        _query_metadata(client, *p, config.OFFICIAL_SEARCH_RADIUS_M, api_key) for p in points
    ])
    official = [m for m in metas if m is not None and is_official(m) and m.pano_id not in exclude]
    return min(official, key=lambda m: haversine_m(lat, lng, m.lat, m.lng), default=None)


async def get_metadata(client: httpx.AsyncClient, lat: float, lng: float, api_key: str) -> PanoMetadata:
    skipped: list[str] = []
    for radius in config.STREETVIEW_RADII:
        meta = await _query_metadata(client, lat, lng, radius, api_key)
        if meta is None:
            continue
        if is_official(meta):
            log.info("取得街景 pano_id=%s，拍攝日期 %s，距查詢點 %dm 內",
                     meta.pano_id, meta.date or "未知", radius)
            return meta
        log.info("最近的街景為使用者上傳（%s），改找附近的 Google 官方街景", meta.copyright)
        skipped.append(meta.pano_id)
        break

    if skipped:
        meta = await _nearby_official(client, lat, lng, api_key, set(skipped))
        if meta is not None:
            log.info("取得附近官方街景 pano_id=%s（距查詢點 %.0fm），拍攝日期 %s",
                     meta.pano_id, haversine_m(lat, lng, meta.lat, meta.lng), meta.date or "未知")
            return meta
        raise NoStreetViewError(
            f"座標（{lat:.6f}, {lng:.6f}）附近只有使用者上傳的街景（多為室內或車站），查無 Google 官方街景。"
        )
    raise NoStreetViewError(
        f"座標（{lat:.6f}, {lng:.6f}）半徑 {max(config.STREETVIEW_RADII)}m 內查無戶外街景"
        f"（{', '.join(f'{r}m:ZERO_RESULTS' for r in config.STREETVIEW_RADII)}）。"
        "請確認路口名稱，或該路口可能沒有 Google 街景覆蓋。"
    )


async def find_approach_pano(client: httpx.AsyncClient, center_lat: float, center_lng: float,
                             leg_bearing: float, api_key: str, exclude_pano: str) -> PanoMetadata | None:
    """在路段上游找另一個 pano（駕駛人進場視角）；找不到合適者回傳 None。"""
    for target_distance in config.APPROACH_DISTANCES_M:
        target = destination(center_lat, center_lng, leg_bearing, target_distance)
        for radius in config.APPROACH_RADII:
            meta = await _query_metadata(client, *target, radius, api_key)
            if meta is None or meta.pano_id == exclude_pano:
                continue
            if not is_official(meta):
                log.info("路段 %.0f° 候選 pano 為使用者上傳（%s），略過", leg_bearing, meta.copyright)
                continue
            distance = haversine_m(center_lat, center_lng, meta.lat, meta.lng)
            deviation = angle_diff(bearing_deg(center_lat, center_lng, meta.lat, meta.lng), leg_bearing)
            if distance >= config.APPROACH_MIN_DISTANCE_M and deviation <= config.APPROACH_MAX_BEARING_DEV_DEG:
                log.info("路段 %.0f° 進場視角 pano=%s（距路口 %.0fm）", leg_bearing, meta.pano_id, distance)
                return meta
            log.info("路段 %.0f° 候選 pano 不在路段上游（距離 %.0fm、偏角 %.0f°），略過",
                     leg_bearing, distance, deviation)
    log.info("路段 %.0f° 找不到進場視角 pano", leg_bearing)
    return None


def image_params(pano_id: str, heading: float, fov: int = config.FOV, pitch: int = config.PITCH) -> dict:
    return {"pano": pano_id, "heading": round(heading, 1), "fov": fov,
            "pitch": pitch, "size": config.IMAGE_SIZE}


def maps_viewer_url(pano_id: str, heading: float, fov: int = config.FOV, pitch: int = config.PITCH) -> str:
    return (f"https://www.google.com/maps/@?api=1&map_action=pano&pano={pano_id}"
            f"&heading={round(heading, 1)}&pitch={pitch}&fov={fov}")


async def fetch_image(client: httpx.AsyncClient, pano_id: str, heading: float, api_key: str,
                      fov: int = config.FOV, pitch: int = config.PITCH) -> bytes:
    log.info("下載街景影像 pano=%s heading=%.1f fov=%d pitch=%d", pano_id, heading, fov, pitch)
    response = await request_with_retry(
        client, "GET", config.STREETVIEW_IMAGE_URL, what="Street View Static API",
        params={**image_params(pano_id, heading, fov, pitch), "return_error_code": "true", "key": api_key},
    )
    content_type = response.headers.get("content-type", "")
    if not content_type.startswith("image/"):
        raise ExternalAPIError(f"Street View Static API 回傳非影像內容（{content_type}）")
    return response.content
