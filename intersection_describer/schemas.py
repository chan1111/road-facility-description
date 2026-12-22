"""Gemini 結構化輸出 schema 與整體輸出資料模型。

送給 Gemini 的模型（DirectionDescription、IntersectionSummary 及其子模型）不設預設值，
避免 response_schema 轉換時出現不支援的欄位。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from .opendata.models import OpenDataReport


class Confidence(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"


class ViewQualityRating(str, Enum):
    clear = "clear"
    partial = "partial"
    poor = "poor"


def _f(desc: str) -> Any:
    return Field(description=desc)


_CONF = "此欄位整體判讀信心：high / medium / low"


class ViewQuality(BaseModel):
    rating: ViewQualityRating = _f("clear=路口清楚可見；partial=部分可見或部分遮擋；poor=幾乎看不到路口")
    description: str = _f("說明可見程度與原因（如角度偏離、被車輛遮擋、逆光、解析度不足）")
    confidence: Confidence = _f(_CONF)


class Signals(BaseModel):
    present: str = _f("本方向是否可見號誌：有／無／無法判讀（附原因）")
    mounting_type: str = _f("型式：懸臂式／柱式／吊掛式等，含位置")
    signal_heads: str = _f("燈面數量與位置（例：懸臂上 2 組三色燈面）")
    pedestrian_signal: str = _f("行人專用號誌有無與位置")
    countdown: str = _f("行人或行車倒數計時顯示器有無")
    left_turn_signal: str = _f("左轉專用號誌（箭頭燈）有無")
    flashing: str = _f("僅在可見專用閃光號誌燈具或相關標誌時描述；否則填 不適用（靜態影像無法判斷運作狀態），不列入 uncertainties")
    confidence: Confidence = _f(_CONF)


class Markings(BaseModel):
    stop_line: str = _f("停止線有無與位置")
    crosswalk: str = _f("行人穿越道線（斑馬紋或枕木紋）有無與位置")
    lane_lines: str = _f("車道線、分向線、分向限制線（雙黃線）、車道邊線等")
    arrows: str = _f("導向箭頭：各車道由左至右的箭頭種類")
    channelization: str = _f("槽化線有無與位置")
    motorcycle_waiting_area: str = _f("機車待轉區、機車停等區有無與位置")
    no_parking_lines: str = _f("禁止臨時停車線（紅線）、禁止停車線（黃線）")
    road_text: str = _f("路面文字（如 慢、公車專用、機慢車優先）")
    confidence: Confidence = _f(_CONF)


class SignItem(BaseModel):
    category: str = _f("警告／禁制／指示／輔助／其他")
    content: str = _f("標誌內容，例：速限 50、禁止左轉、指向標誌（往 X 路）；看不清楚的文字填 無法判讀")
    position: str = _f("位置，例：右側路邊柱上、懸臂上方")


class Signs(BaseModel):
    items: list[SignItem] = _f("可見的標誌清單；看不到任何標誌時為空清單")
    notes: str = _f("補充說明；無則填 無")
    confidence: Confidence = _f(_CONF)


class LaneItem(BaseModel):
    position: str = _f("以進場駕駛人視角由左至右第幾條，例：第 1 條（最內側）")
    lane_type: str = _f("快車道／慢車道／混合車道／機慢車優先道／公車專用道／機車專用道等")
    movements: str = _f("依導向箭頭的允許動線，例：左轉、直行、直行＋右轉；路面無箭頭時寫 未見導向箭頭")
    width_estimate: str = _f("車道寬推估，例：約 3.0–3.5 公尺（推估）；無參考物時填 無法判讀")


class Lanes(BaseModel):
    approach_lane_count: str = _f("進場方向（停止線前）車道總數，含快慢車道，例：快車道 3＋慢車道 1，共 4 條")
    approach_lanes: list[LaneItem] = _f("進場車道逐條配置（由左至右）；看不到進場車道時為空清單並於 approach_lane_count 填 無法判讀")
    exit_lane_count: str = _f("出口（離開路口）車道數，含快慢車道")
    exit_lanes: str = _f("出口車道配置說明")
    fast_slow_separation: str = _f("快慢車道分隔方式：實體分隔島（植栽、緣石）／標線分隔／無；進場側與出口側分別說明")
    fast_slow_island_width: str = _f("快慢車道分隔島寬度推估，例：約 1.5–2 公尺（推估）；無分隔島填 不適用")
    lane_width_estimate: str = _f("一般車道寬度推估與依據，例：約 3.2 公尺（以車道線段長 4 公尺比例推估）")
    road_width_estimate: str = _f("本方向路段總寬推估（含分隔島與人行道以外的車行範圍），或 無法判讀")
    bus_lane: str = _f("公車專用道有無")
    bike_lane: str = _f("自行車道、機慢車優先道有無")
    roadside_parking: str = _f("路邊停車格或路邊停車情形")
    confidence: Confidence = _f(_CONF)


class Geometry(BaseModel):
    intersection_type: str = _f("本方向所見路口型態：十字、T 字、Y 字、多岔、斜交等")
    median: str = _f("分隔島／中央分隔設施（實體分隔島、分向限制線等）")
    median_width_estimate: str = _f("中央分隔島寬度推估；無實體分隔島填 不適用")
    sidewalk: str = _f("人行道有無與型式")
    pedestrian_refuge: str = _f("行人庇護島有無")
    corner_radius: str = _f("轉角圓弧大小的定性描述，或 無法判讀")
    confidence: Confidence = _f(_CONF)


class Other(BaseModel):
    street_lights: str = _f("路燈")
    guardrails: str = _f("護欄、防撞設施、反光柱")
    speed_camera: str = _f("測速照相、闖紅燈照相、科技執法設備")
    bus_stop: str = _f("公車站牌或候車亭")
    construction: str = _f("施工、交維設施")
    queued_vehicles: str = _f("停等或行駛中車輛與行人概況")
    others: str = _f("其他相關設施；無則填 無")
    confidence: Confidence = _f(_CONF)


def _field_keys() -> dict[str, str]:
    keys = {"view_quality": "view_quality"}
    for section_name, model in (("signals", Signals), ("markings", Markings), ("signs", Signs),
                                ("lanes", Lanes), ("geometry", Geometry), ("other", Other)):
        for name in model.model_fields:
            if name != "confidence":
                keys[f"{section_name}__{name}"] = f"{section_name}.{name}"
    return keys


UncertaintyField = Enum("UncertaintyField", _field_keys(), type=str)


class Uncertainty(BaseModel):
    field: UncertaintyField = _f("對應的欄位代碼，例：signals.left_turn_signal；標誌內容用 signs.items")
    item: str = _f("無法判讀的項目，例：左轉專用號誌")
    reason: str = _f("原因，例：被大型車遮擋、逆光、距離過遠")


class Summary(BaseModel):
    text: str = _f("該方向 3–5 句繁體中文現況描述，不含評論與建議")
    confidence: Confidence = _f(_CONF)


class DirectionDescription(BaseModel):
    view_quality: ViewQuality
    signals: Signals
    markings: Markings
    signs: Signs
    lanes: Lanes
    geometry: Geometry
    other: Other
    uncertainties: list[Uncertainty] = _f("所有填寫 無法判讀 的項目與原因")
    summary: Summary


class Inconsistency(BaseModel):
    topic: str = _f("不一致的主題，例：路口型態、號誌型式")
    directions: list[str] = _f("涉及的方向，例：北、東南")
    description: str = _f("各方向結果分別為何")


class ApproachSummary(BaseModel):
    direction: str = _f("方位，例：北")
    road_name: str = _f("道路名稱，未知時填 未知")
    approach_lanes: str = _f("進場車道數與由左至右配置")
    exit_lanes: str = _f("出口車道數")
    fast_slow_separation: str = _f("快慢車道分隔方式與分隔島寬度推估")
    median: str = _f("中央分隔方式與寬度推估")
    lane_width: str = _f("車道寬度推估")


class IntersectionSummary(BaseModel):
    overview: str = _f("路口整體現況描述（繁體中文 4–8 句），僅能根據各方向結構化結果")
    approaches: list[ApproachSummary] = _f("各方向進出車道一覽，每個方向一筆，依輸入順序")
    intersection_type: str = _f("綜合各方向的路口型態；各方向不一致時說明")
    signal_control: str = _f("整體號誌設置概況")
    key_features: list[str] = _f("各方向結果中出現的主要設施重點")
    inconsistencies: list[Inconsistency] = _f("各方向間互相矛盾或無法對應之處；無則為空清單")
    field_check_items: list[str] = _f("需現地確認的事項（來自無法判讀與不一致項目）")
    confidence: Confidence = _f(_CONF)


SECTION_LABELS = {
    "signals": "號誌",
    "markings": "標線",
    "signs": "標誌",
    "lanes": "車道配置",
    "geometry": "路口幾何",
    "other": "其他設施",
}

FIELD_LABELS = {
    "present": "號誌有無",
    "mounting_type": "號誌型式",
    "signal_heads": "燈面數量與位置",
    "pedestrian_signal": "行人專用號誌",
    "countdown": "倒數計時",
    "left_turn_signal": "左轉專用號誌",
    "flashing": "閃光號誌",
    "stop_line": "停止線",
    "crosswalk": "行人穿越道線",
    "lane_lines": "車道線／分向線",
    "arrows": "導向箭頭",
    "channelization": "槽化線",
    "motorcycle_waiting_area": "機車待轉區",
    "no_parking_lines": "禁停線（紅／黃線）",
    "road_text": "路面文字",
    "notes": "補充說明",
    "approach_lane_count": "進場車道數",
    "approach_lanes": "進場車道配置",
    "exit_lane_count": "出口車道數",
    "exit_lanes": "出口車道配置",
    "fast_slow_separation": "快慢車道分隔",
    "fast_slow_island_width": "快慢分隔島寬度（推估）",
    "lane_width_estimate": "車道寬度（推估）",
    "road_width_estimate": "路段總寬（推估）",
    "median_width_estimate": "中央分隔島寬度（推估）",
    "bus_lane": "公車專用道",
    "bike_lane": "自行車道／機慢車優先道",
    "roadside_parking": "路邊停車",
    "intersection_type": "路口型態",
    "median": "分隔島／中央分隔",
    "sidewalk": "人行道",
    "pedestrian_refuge": "行人庇護島",
    "corner_radius": "轉角圓弧",
    "street_lights": "路燈",
    "guardrails": "護欄／防撞設施",
    "speed_camera": "測速照相／科技執法",
    "bus_stop": "公車站",
    "construction": "施工",
    "queued_vehicles": "停等車輛",
    "others": "其他",
}

CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低"}
VIEW_QUALITY_LABELS = {"clear": "清楚", "partial": "部分可見", "poor": "不佳"}


# --- 程式內部的整體輸出 ---


class GeocodeInfo(BaseModel):
    query: str
    formatted_address: str
    lat: float
    lng: float
    location_type: str
    types: list[str] = []
    partial_match: bool = False


class StreetViewInfo(BaseModel):
    pano_id: str
    date: str | None = None
    lat: float
    lng: float
    radius_used: int
    copyright: str = ""


VIEW_KIND_LABELS = {
    "center_out": "路口中心朝外",
    "approach": "進場視角",
    "approach_zoom": "進場號誌特寫",
    "detail_left": "號誌細部特寫（左）",
    "detail_right": "號誌細部特寫（右）",
}


class ViewInfo(BaseModel):
    kind: str
    pano_id: str
    pano_date: str | None = None
    lat: float
    lng: float
    heading: float
    fov: int
    pitch: int
    size: str
    viewer_url: str
    image_file: str | None = None


class DirectionResult(BaseModel):
    heading: float
    compass: str
    road_name: str | None = None
    osm_bearing: float | None = None
    osm_lanes: str | None = None
    heading_source: str
    pano_id: str
    pano_date: str | None = None
    fov: int
    pitch: int
    size: str
    viewer_url: str
    image_file: str | None = None
    views: list[ViewInfo] = []
    description: DirectionDescription | None = None
    error: str | None = None


class RunResult(BaseModel):
    generated_at: str
    model: str
    headings_mode: str
    views_mode: str = "full"
    geocode: GeocodeInfo
    osm_intersection: dict | None = None
    streetview: StreetViewInfo
    directions: list[DirectionResult]
    summary: IntersectionSummary | None = None
    summary_error: str | None = None
    opendata: OpenDataReport | None = None
    warnings: list[str] = []
    timings_s: dict[str, float] = {}
    token_usage: dict[str, int] = {}
