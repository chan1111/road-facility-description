"""TDX 運輸資料流通服務：車輛偵測器（VD）與 CCTV。

- 驗證採 OIDC client_credentials；access token 快取於記憶體與磁碟，過期前才換新
  （token endpoint 限制每個 IP 每分鐘 20 次）。
- TDX 縣市 VD／CCTV API 不支援空間過濾，改抓全市清單（快取 1 天）再在本地依距離過濾。
- CCTV 只回傳連結，不抓取或儲存影像。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .. import cache, config
from ..http_utils import request_with_retry
from ..osm import haversine_m
from .models import CCTVInfo, LaneLive, SourceInfo, TrafficLive, VDInfo, VDLive

log = logging.getLogger(__name__)

SKIPPED_NO_KEY = "未設定 TDX 金鑰（TDX_CLIENT_ID／TDX_CLIENT_SECRET）"

VD_CITIES = {"HsinchuCounty", "NantouCounty", "YunlinCounty", "ChiayiCounty", "PingtungCounty",
             "TaitungCounty", "HualienCounty", "Keelung", "Taipei", "Kaohsiung", "Taichung", "Tainan",
             "Taoyuan", "KinmenCounty"}
CCTV_CITIES = {"YilanCounty", "HsinchuCounty", "ChanghuaCounty", "NantouCounty", "YunlinCounty",
               "PingtungCounty", "TaitungCounty", "Keelung", "Hsinchu", "Chiayi", "Taipei", "Kaohsiung",
               "NewTaipei", "Taichung", "Tainan", "Taoyuan", "KinmenCounty"}

LANE_TYPES = {1: "一般車道", 2: "快車道", 3: "慢車道", 4: "機車道"}
VD_STATUS = {0: "正常", 1: "通訊異常", 2: "停用或施工中", 3: "設備故障"}
LOCATION_TYPES = {1: "路側", 2: "道路中央分隔島", 3: "快慢分隔島"}
BEARINGS = {"E": "東", "W": "西", "S": "南", "N": "北", "NE": "東北", "NW": "西北", "SE": "東南", "SW": "西南"}

SOURCE_VD = SourceInfo(name="TDX 車輛偵測器（VD）", provider="交通部 TDX 運輸資料流通服務",
                       url="https://tdx.transportdata.tw/", license="TDX 資料服務條款")
SOURCE_CCTV = SourceInfo(name="TDX 閉路電視攝影機（CCTV）", provider="交通部 TDX 運輸資料流通服務",
                         url="https://tdx.transportdata.tw/", license="TDX 資料服務條款")


class TDXClient:
    def __init__(self, http: httpx.AsyncClient, client_id: str, client_secret: str,
                 token_file: Path | None = None) -> None:
        self._http = http
        self._client_id = client_id
        self._client_secret = client_secret
        digest = hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:16]
        self._token_file = token_file or (cache.directory() / "tdx" / f"token_{digest}.json")
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    def _load_disk_token(self) -> None:
        try:
            data = json.loads(self._token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._token, self._expires_at = data.get("access_token"), float(data.get("expires_at", 0))

    def _save_disk_token(self) -> None:
        try:
            self._token_file.parent.mkdir(parents=True, exist_ok=True)
            self._token_file.write_text(json.dumps({"access_token": self._token, "expires_at": self._expires_at}),
                                        encoding="utf-8")
        except OSError as exc:
            log.debug("無法寫入 TDX token 快取：%s", exc)

    def _valid(self) -> bool:
        return bool(self._token) and time.time() < self._expires_at - config.TDX_TOKEN_REFRESH_MARGIN_S

    async def token(self) -> str:
        async with self._lock:
            if not self._valid():
                self._load_disk_token()
            if not self._valid():
                log.info("取得 TDX access token")
                response = await request_with_retry(
                    self._http, "POST", config.TDX_TOKEN_URL, what="TDX token",
                    data={"grant_type": "client_credentials", "client_id": self._client_id,
                          "client_secret": self._client_secret},
                )
                payload = response.json()
                self._token = payload["access_token"]
                self._expires_at = time.time() + float(payload.get("expires_in", 86400))
                self._save_disk_token()
            assert self._token is not None
            return self._token

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = await self.token()
        response = await request_with_retry(
            self._http, "GET", config.TDX_API_BASE + path, what=f"TDX {path}",
            params={"$format": "JSON", **(params or {})},
            headers={"authorization": f"Bearer {token}"},
            timeout=config.OPENDATA_TIMEOUT_S,
        )
        return response.json()


def items(payload: Any) -> list[dict]:
    """TDX 回應可能是清單，或包在 {"VDs": [...]}／{"CCTVs": [...]} 等物件內。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for value in payload.values():
            if isinstance(value, list) and (not value or isinstance(value[0], dict)):
                return value
    return []


async def _city_list(tdx: TDXClient, kind: str, city_code: str) -> list[dict]:
    key = [kind, city_code]
    if (cached := cache.get("tdx", key, config.TDX_LIST_CACHE_TTL_S)) is not None:
        return cached
    data = items(await tdx.get(f"/v2/Road/Traffic/{kind}/City/{city_code}"))
    cache.put("tdx", key, data)
    return data


def _vd_info(item: dict, lat: float, lng: float) -> VDInfo:
    links = item.get("DetectionLinks") or []
    first = links[0] if links else {}
    return VDInfo(
        vd_id=item.get("VDID", ""), road_name=item.get("RoadName"),
        lat=item["PositionLat"], lng=item["PositionLon"],
        distance_m=round(haversine_m(lat, lng, item["PositionLat"], item["PositionLon"]), 1),
        bearing="、".join(BEARINGS.get(link.get("Bearing", ""), link.get("Bearing", "")) for link in links) or None,
        actual_lane_num=first.get("ActualLaneNum"),
        location_type=LOCATION_TYPES.get(item.get("LocationType"), None),
    )


def _vd_live(item: dict) -> VDLive:
    lanes = []
    for link in item.get("LinkFlows") or []:
        for lane in link.get("Lanes") or []:
            volume = sum(v.get("Volume", 0) or 0 for v in lane.get("Vehicles") or [])
            speed = lane.get("Speed")
            lanes.append(LaneLive(lane_id=lane.get("LaneID"),
                                  lane_type=LANE_TYPES.get(lane.get("LaneType"), f"類型 {lane.get('LaneType')}"),
                                  speed=None if speed is None or speed < 0 else speed,
                                  occupancy=lane.get("Occupancy"), volume=volume))
    return VDLive(collect_time=item.get("DataCollectTime"),
                  status=VD_STATUS.get(item.get("Status"), str(item.get("Status"))), lanes=lanes)


def _nearby(items_: list[dict], lat: float, lng: float, radius_m: int) -> list[dict]:
    out = [i for i in items_ if i.get("PositionLat") and i.get("PositionLon")
           and haversine_m(lat, lng, i["PositionLat"], i["PositionLon"]) <= radius_m]
    return sorted(out, key=lambda i: haversine_m(lat, lng, i["PositionLat"], i["PositionLon"]))


async def nearby_vds(tdx: TDXClient, city_code: str, lat: float, lng: float,
                     radius_m: int = config.VD_RADIUS_M, with_live: bool = True) -> list[VDInfo]:
    if city_code not in VD_CITIES:
        return []
    vds = [_vd_info(i, lat, lng) for i in _nearby(await _city_list(tdx, "VD", city_code), lat, lng, radius_m)]
    if vds and with_live:
        flt = " or ".join(f"VDID eq '{v.vd_id}'" for v in vds[:20])
        live = {i.get("VDID"): _vd_live(i)
                for i in items(await tdx.get(f"/v2/Road/Traffic/Live/VD/City/{city_code}", {"$filter": flt}))}
        for v in vds:
            v.live = live.get(v.vd_id)
    return vds


async def nearby_cctvs(tdx: TDXClient, city_code: str, lat: float, lng: float,
                       radius_m: int = config.CCTV_RADIUS_M) -> list[CCTVInfo]:
    if city_code not in CCTV_CITIES:
        return []
    return [
        CCTVInfo(cctv_id=i.get("CCTVID", ""), road_name=i.get("RoadName"),
                 description=i.get("SurveillanceDescription"), lat=i["PositionLat"], lng=i["PositionLon"],
                 distance_m=round(haversine_m(lat, lng, i["PositionLat"], i["PositionLon"]), 1),
                 stream_url=i.get("VideoStreamURL"), image_url=i.get("VideoImageURL"))
        for i in _nearby(await _city_list(tdx, "CCTV", city_code), lat, lng, radius_m)
    ]


async def collect(http: httpx.AsyncClient, client_id: str, client_secret: str, city_code: str | None,
                  lat: float, lng: float, *, vd_radius_m: int = config.VD_RADIUS_M,
                  cctv_radius_m: int = config.CCTV_RADIUS_M) -> TrafficLive:
    result = TrafficLive(city_code=city_code, vd_radius_m=vd_radius_m, cctv_radius_m=cctv_radius_m)
    if not (client_id and client_secret):
        result.skipped = SKIPPED_NO_KEY
        return result
    if city_code is None:
        result.skipped = "無法判定縣市，略過 TDX 查詢"
        return result
    tdx = TDXClient(http, client_id, client_secret)
    vds, cctvs = await asyncio.gather(nearby_vds(tdx, city_code, lat, lng, vd_radius_m),
                                      nearby_cctvs(tdx, city_code, lat, lng, cctv_radius_m),
                                      return_exceptions=True)
    if isinstance(vds, Exception):
        result.errors.append(f"VD 查詢失敗：{vds}")
    else:
        result.vds = vds
    if isinstance(cctvs, Exception):
        result.errors.append(f"CCTV 查詢失敗：{cctvs}")
    else:
        result.cctvs = cctvs
    result.retrieved_at = datetime.now().astimezone().isoformat(timespec="seconds")
    result.sources = [SOURCE_VD.model_copy(update={"data_time": result.retrieved_at}),
                      SOURCE_CCTV.model_copy(update={"data_time": result.retrieved_at})]
    if city_code not in VD_CITIES:
        result.errors.append(f"TDX 未提供 {city_code} 的縣市 VD 資料")
    if city_code not in CCTV_CITIES:
        result.errors.append(f"TDX 未提供 {city_code} 的縣市 CCTV 資料")
    return result
