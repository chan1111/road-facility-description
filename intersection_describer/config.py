"""集中管理參數、環境變數與 logging 設定。"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# --- Google Maps Platform ---
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
STREETVIEW_METADATA_URL = "https://maps.googleapis.com/maps/api/streetview/metadata"
STREETVIEW_IMAGE_URL = "https://maps.googleapis.com/maps/api/streetview"
GEOCODE_REGION = "tw"
GEOCODE_LANGUAGE = "zh-TW"
MAX_CANDIDATES_SHOWN = 3

# --- Street View Static API 影像參數 ---
IMAGE_SIZE = "640x640"
FOV = 90
PITCH = 0
STREETVIEW_RADII = (30, 50)
STREETVIEW_SOURCE = "outdoor"

# 進場視角：在各路段上游找另一個 pano，朝路口方向拍攝（駕駛人視角）
APPROACH_DISTANCES_M = (35, 50, 25)
APPROACH_RADII = (15, 30)
# 最近的 pano 為使用者上傳時，在周圍這些距離的 8 個方位查詢官方街景
OFFICIAL_SEARCH_DISTANCES_M = (12, 25)
OFFICIAL_SEARCH_RADIUS_M = 15
APPROACH_MIN_DISTANCE_M = 15
APPROACH_MAX_BEARING_DEV_DEG = 35
# 號誌特寫：同一進場 pano、較窄視角並略為仰視
ZOOM_FOV = 45
ZOOM_PITCH = 8
# detail 模式：同一進場 pano 再取兩張更窄的仰拍特寫（號誌燈頭、倒數計時器、行人號誌）
DETAIL_FOV = 25
DETAIL_PITCH = 12
DETAIL_HEADING_OFFSETS_DEG = (-10, 10)
VIEW_MODES = ("full", "center", "detail")

# 台灣本島、離島（含澎湖、金門、馬祖、蘭嶼）的概略經緯度範圍
TW_BOUNDS = {"lat_min": 21.8, "lat_max": 26.5, "lng_min": 118.0, "lng_max": 122.2}

# --- OpenStreetMap / Overpass ---
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OVERPASS_TIMEOUT_S = 60.0
OSM_SEARCH_RADIUS_M = 80
OSM_SEARCH_CLUSTER_M = 120
OSM_MAX_JUNCTION_DISTANCE_M = 80
OSM_JUNCTION_CLUSTER_M = 40
OSM_MIN_LEG_RADIUS_M = 25
OSM_SAME_NAME_MERGE_DEG = 50
OSM_UNNAMED_MERGE_DEG = 25
OSM_FIXED_HEADING_NAME_TOLERANCE_DEG = 30
LEG_TARGET_DISTANCE_M = 40
OSM_HIGHWAY_TYPES = (
    "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
    "living_street", "trunk_link", "primary_link", "secondary_link", "tertiary_link",
)
FALLBACK_HEADINGS = {"4": (0, 90, 180, 270), "8": (0, 45, 90, 135, 180, 225, 270, 315)}

# --- 重試與並行 ---
HTTP_TIMEOUT_S = 30.0
MAX_RETRIES = 3
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 20.0
SCHEMA_RETRIES = 1
GEMINI_CONCURRENCY = 4
USER_AGENT = "intersection-describer/0.1 (traffic engineering research tool)"

# --- Gemini ---
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
GEMINI_MEDIA_RESOLUTION = "MEDIA_RESOLUTION_HIGH"

OSM_LANE_TAGS = (
    "highway", "oneway", "lanes", "lanes:forward", "lanes:backward", "turn:lanes",
    "turn:lanes:forward", "turn:lanes:backward", "width", "maxspeed", "busway", "cycleway",
    "bridge", "tunnel", "layer",
)

UNREADABLE = "無法判讀"

# --- 本機資料與快取 ---
DATA_DIR = Path(os.environ.get("INTERSECTION_DESCRIBER_DATA_DIR", "data"))
GEOCODE_CACHE_TTL_S = 30 * 86400   # Google Maps Platform 條款：座標最多快取 30 天
OVERPASS_CACHE_TTL_S = 7 * 86400
CITY_DATA_CACHE_TTL_S = 7 * 86400
TDX_LIST_CACHE_TTL_S = 86400

# --- 開放資料 ---
DATA_GOV_DATASET_API = "https://data.gov.tw/api/v2/rest/dataset/{dataset_id}"
OPENDATA_TIMEOUT_S = 180.0
ACCIDENT_RADIUS_M = 50
ACCIDENT_IN_JUNCTION_M = 15
ACCIDENT_LEG_MAX_DEV_DEG = 45
SIGNAL_RADIUS_M = 40
ENFORCEMENT_RADIUS_M = 60
VD_RADIUS_M = 300
CCTV_RADIUS_M = 300
TDX_TOKEN_URL = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
TDX_API_BASE = "https://tdx.transportdata.tw/api/basic"
TDX_TOKEN_REFRESH_MARGIN_S = 60


class DescriberError(Exception):
    """可預期、需以友善訊息回報給使用者的錯誤。"""


class ConfigError(DescriberError):
    pass


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = field(default="", repr=False)
    maps_api_key: str = field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    tdx_client_id: str = field(default="", repr=False)
    tdx_client_secret: str = field(default="", repr=False)

    @property
    def has_tdx(self) -> bool:
        return bool(self.tdx_client_id and self.tdx_client_secret)

    @property
    def secrets(self) -> tuple[str, ...]:
        return tuple(s for s in (self.gemini_api_key, self.maps_api_key,
                                 self.tdx_client_id, self.tdx_client_secret) if s)


_ENV_GROUPS = {
    "gemini": {"GEMINI_API_KEY": "Gemini API 金鑰（Google AI Studio 取得）"},
    "maps": {"GOOGLE_MAPS_API_KEY": "Google Maps Platform 金鑰（需啟用 Geocoding API 與 Street View Static API）"},
    "tdx": {
        "TDX_CLIENT_ID": "TDX 運輸資料流通服務 Client Id（TDX 會員中心取得）",
        "TDX_CLIENT_SECRET": "TDX 運輸資料流通服務 Client Secret",
    },
}


def load_settings(env: Mapping[str, str] | None = None,
                  require: Iterable[str] = ("maps", "gemini")) -> Settings:
    """讀取環境變數；只檢查 require 列出的群組（gemini／maps／tdx），其餘金鑰有設定才帶入。"""
    env = os.environ if env is None else env
    required = {name: desc for group in ("gemini", "maps", "tdx") if group in set(require)
                for name, desc in _ENV_GROUPS[group].items()}
    missing = [name for name in required if not env.get(name, "").strip()]
    if missing:
        lines = [f"  - {name}：{required[name]}" for name in missing]
        raise ConfigError(
            "缺少必要環境變數，請先設定：\n" + "\n".join(lines)
            + f"\n例如（PowerShell）：$env:{missing[0]} = \"...\""
        )
    settings = Settings(
        gemini_api_key=env.get("GEMINI_API_KEY", "").strip(),
        maps_api_key=env.get("GOOGLE_MAPS_API_KEY", "").strip(),
        gemini_model=env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL,
        tdx_client_id=env.get("TDX_CLIENT_ID", "").strip(),
        tdx_client_secret=env.get("TDX_CLIENT_SECRET", "").strip(),
    )
    global _tdx_notice_logged
    if not settings.has_tdx and not _tdx_notice_logged:
        _tdx_notice_logged = True
        logging.getLogger(__name__).info("未設定 TDX_CLIENT_ID／TDX_CLIENT_SECRET，TDX 車輛偵測器與 CCTV 查詢將略過")
    return settings


_tdx_notice_logged = False


_KEY_PARAM_RE = re.compile(r"((?:api[_-]?)?key=)[^&\s'\"]+", re.IGNORECASE)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return _KEY_PARAM_RE.sub(r"\1***", text)


class RedactingFormatter(logging.Formatter):
    """在輸出前遮蔽 API 金鑰（含 traceback 內容）。"""

    def __init__(self, fmt: str, secrets: Iterable[str] = ()) -> None:
        super().__init__(fmt)
        self.secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), self.secrets)


LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(verbose: bool = False, secrets: Iterable[str] = (), log_file: Path | None = None) -> None:
    secrets = tuple(secrets)
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(RedactingFormatter(LOG_FORMAT, secrets))
    root.addHandler(console)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(RedactingFormatter(LOG_FORMAT, secrets))
        root.addHandler(file_handler)

    for noisy in ("httpx", "httpcore", "google_genai", "google.genai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
