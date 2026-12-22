import pytest

from intersection_describer import cache, config
from intersection_describer.schemas import DirectionDescription

UNREADABLE = config.UNREADABLE


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    monkeypatch.setattr(config, "BACKOFF_BASE_S", 0)
    monkeypatch.setattr(config, "BACKOFF_MAX_S", 0)


@pytest.fixture(autouse=True)
def isolated_data(monkeypatch, tmp_path):
    """測試不讀寫真實資料目錄；磁碟快取預設關閉。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(cache, "_enabled", False)
    monkeypatch.setattr(cache, "_directory", None)


def sample_description_dict(**overrides) -> dict:
    data = {
        "view_quality": {"rating": "partial", "description": "右側被公車遮擋", "confidence": "medium"},
        "signals": {
            "present": "有", "mounting_type": "懸臂式，位於右側", "signal_heads": "懸臂上 2 組三色燈面",
            "pedestrian_signal": "有，位於右側轉角", "countdown": "有行人倒數",
            "left_turn_signal": f"{UNREADABLE}（距離過遠）", "flashing": "不適用（靜態影像）",
            "confidence": "medium",
        },
        "markings": {
            "stop_line": "有", "crosswalk": "有，斑馬紋", "lane_lines": "車道線、分向限制線",
            "arrows": "由左至右：左轉、直行、直行", "channelization": "無",
            "motorcycle_waiting_area": "有，位於右側", "no_parking_lines": "右側紅線",
            "road_text": "無", "confidence": "high",
        },
        "signs": {
            "items": [{"category": "禁制", "content": "速限 50", "position": "右側路邊柱上"}],
            "notes": "無", "confidence": "medium",
        },
        "lanes": {
            "approach_lane_count": "快車道 2＋慢車道 1，共 3 條",
            "approach_lanes": [
                {"position": "第 1 條", "lane_type": "快車道", "movements": "左轉", "width_estimate": "約 3.2 公尺（推估）"},
                {"position": "第 2 條", "lane_type": "快車道", "movements": "直行", "width_estimate": "約 3.2 公尺（推估）"},
                {"position": "第 3 條", "lane_type": "慢車道", "movements": "直行＋右轉",
                 "width_estimate": f"{UNREADABLE}（被機車遮擋）"},
            ],
            "exit_lane_count": "約 2 條", "exit_lanes": "快車道 2 條",
            "fast_slow_separation": "進場側為實體植栽分隔島", "fast_slow_island_width": "約 1.5 公尺（推估）",
            "lane_width_estimate": "約 3.2 公尺（以車道線段長 4 公尺推估）", "road_width_estimate": "約 25 公尺（推估）",
            "bus_lane": "無", "bike_lane": "無", "roadside_parking": "無", "confidence": "medium",
        },
        "geometry": {
            "intersection_type": "十字", "median": "中央分隔島", "median_width_estimate": "約 4 公尺（推估）",
            "sidewalk": "有",
            "pedestrian_refuge": "無", "corner_radius": f"{UNREADABLE}（被車輛遮擋）", "confidence": "medium",
        },
        "other": {
            "street_lights": "有", "guardrails": "無", "speed_camera": "無", "bus_stop": "有",
            "construction": "無", "queued_vehicles": "停等機車數輛", "others": "無", "confidence": "high",
        },
        "uncertainties": [{"field": "signals.left_turn_signal", "item": "左轉專用號誌", "reason": "距離過遠"}],
        "summary": {"text": "本方向為三車道進場。設有懸臂式號誌。", "confidence": "medium"},
    }
    data.update(overrides)
    return data


@pytest.fixture
def description() -> DirectionDescription:
    return DirectionDescription.model_validate(sample_description_dict())
