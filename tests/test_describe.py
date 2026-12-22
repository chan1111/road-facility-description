import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from intersection_describer import config
from intersection_describer.describe import (
    Describer,
    DirectionInput,
    GeminiError,
    SchemaMismatchError,
    ViewImage,
    ensure_uncertainties,
)
from intersection_describer.schemas import DirectionResult, IntersectionSummary, Uncertainty

from .conftest import sample_description_dict

SUMMARY = {
    "overview": "十字路口。", "intersection_type": "十字", "signal_control": "各方向均有號誌",
    "key_features": ["懸臂式號誌"], "confidence": "medium", "field_check_items": ["左轉專用號誌"],
    "approaches": [{"direction": "北", "road_name": "A路", "approach_lanes": "3 條（左轉、直行、直右）",
                    "exit_lanes": "2 條", "fast_slow_separation": "植栽分隔島，約 1.5 公尺（推估）",
                    "median": "中央分隔島約 4 公尺（推估）", "lane_width": "約 3.2 公尺（推估）"}],
    "inconsistencies": [{"topic": "分隔島", "directions": ["北", "南"], "description": "北有、南無"}],
}


class FakeModels:
    def __init__(self, responses, delay=0.0):
        self.responses = list(responses)
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.delay = delay

    async def generate_content(self, *, model, contents, config):
        self.calls.append((model, contents, config))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
            item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
            if isinstance(item, Exception):
                raise item
            return SimpleNamespace(text=item)
        finally:
            self.active -= 1


def _client(models):
    return SimpleNamespace(aio=SimpleNamespace(models=models))


def _input(heading=0.0, full=False):
    views = [ViewImage("center_out", b"img", heading)]
    if full:
        views += [ViewImage("approach", b"img2", heading + 180, distance_m=35),
                  ViewImage("approach_zoom", b"img3", heading + 180, fov=45, pitch=8, distance_m=35)]
    return DirectionInput(heading, "北", "A路", "2024-03", views)


async def test_describe_direction_success_and_config():
    models = FakeModels([json.dumps(sample_description_dict(), ensure_ascii=False)])
    describer = Describer(_client(models), "gemini-test")
    result = await describer.describe_direction("某路口", _input())
    assert result.signals.mounting_type.startswith("懸臂式")
    assert len(result.lanes.approach_lanes) == 3
    model, contents, cfg = models.calls[0]
    assert model == "gemini-test"
    assert cfg.response_mime_type == "application/json"
    assert cfg.media_resolution is not None
    assert "路口中心朝外" in contents[-1] and "heading 0°" in contents[-1]


async def test_multiple_views_are_labelled_in_order():
    models = FakeModels([json.dumps(sample_description_dict(), ensure_ascii=False)])
    await Describer(_client(models), "m").describe_direction("某路口", _input(full=True))
    _, contents, _ = models.calls[0]
    assert [c for c in contents if isinstance(c, str) and c.startswith("影像")] == ["影像 1", "影像 2", "影像 3"]
    prompt = contents[-1]
    assert prompt.index("路口中心朝外") < prompt.index("進場視角") < prompt.index("進場號誌特寫")
    assert "約 35 公尺" in prompt and "fov 45°" in prompt


async def test_schema_mismatch_retries_once_then_succeeds():
    models = FakeModels(['{"bad": 1}', json.dumps(sample_description_dict())])
    result = await Describer(_client(models), "m").describe_direction("x", _input())
    assert result is not None and len(models.calls) == 2


async def test_schema_mismatch_twice_raises():
    models = FakeModels(["not json", '{"bad": 1}', json.dumps(sample_description_dict())])
    with pytest.raises(SchemaMismatchError):
        await Describer(_client(models), "m").describe_direction("x", _input())
    assert len(models.calls) == config.SCHEMA_RETRIES + 1


async def test_api_429_is_retried():
    err = genai_errors.ClientError(429, {"error": {"code": 429, "message": "rate", "status": "RESOURCE_EXHAUSTED"}})
    models = FakeModels([err, err, json.dumps(sample_description_dict())])
    result = await Describer(_client(models), "m").describe_direction("x", _input())
    assert result is not None and len(models.calls) == 3


async def test_api_400_not_retried():
    err = genai_errors.ClientError(400, {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}})
    models = FakeModels([err, json.dumps(sample_description_dict())])
    with pytest.raises(GeminiError, match="400"):
        await Describer(_client(models), "m").describe_direction("x", _input())
    assert len(models.calls) == 1


async def test_describe_all_limits_concurrency_and_collects_errors():
    models = FakeModels([json.dumps(sample_description_dict())], delay=0.02)
    describer = Describer(_client(models), "m", concurrency=2)
    outcomes = await describer.describe_all("x", [_input(h) for h in (0, 90, 180, 270, 45)])
    assert len(outcomes) == 5 and not any(isinstance(o, Exception) for o in outcomes)
    assert models.max_active <= 2


async def test_aggregate_uses_only_json_and_parses():
    models = FakeModels([json.dumps(SUMMARY, ensure_ascii=False)])
    describer = Describer(_client(models), "m")
    direction = DirectionResult(heading=0, compass="北", heading_source="osm", pano_id="P", fov=90, pitch=0,
                                size="640x640", viewer_url="u")
    direction.description = (await Describer(_client(FakeModels([json.dumps(sample_description_dict())])), "m")
                             .describe_direction("x", _input()))
    summary = await describer.aggregate("x", [direction])
    assert isinstance(summary, IntersectionSummary)
    _, contents, cfg = models.calls[0]
    assert len(contents) == 1 and isinstance(contents[0], str)
    assert "懸臂式" in contents[0]


async def test_aggregate_without_descriptions_raises():
    direction = DirectionResult(heading=0, compass="北", heading_source="osm", pano_id="P", fov=90, pitch=0,
                                size="640x640", viewer_url="u")
    with pytest.raises(GeminiError):
        await Describer(_client(FakeModels(["{}"])), "m").aggregate("x", [direction])


def test_ensure_uncertainties_adds_missing(description):
    ensure_uncertainties(description)
    items = " ".join(u.item for u in description.uncertainties)
    assert "轉角圓弧" in items and "進場車道第 3 條" in items
    assert "閃光號誌" not in items  # 「不適用（靜態影像）」不算無法判讀
    assert sum("左轉專用號誌" in u.item for u in description.uncertainties) == 1
    reasons = {u.item: u.reason for u in description.uncertainties}
    assert reasons["路口幾何－轉角圓弧"] == "被車輛遮擋"
    assert reasons["車道配置－進場車道第 3 條"] == "被機車遮擋"


def test_ensure_uncertainties_dedupes_by_field_key(description):
    description.markings.no_parking_lines = "無法判讀（被植栽遮擋）"
    description.signals.pedestrian_signal = "無法判讀（逆光）"
    description.uncertainties = [
        Uncertainty(field="signals.left_turn_signal", item="左轉箭頭燈", reason="距離過遠"),
        Uncertainty(field="signals.flashing", item="閃光號誌運作", reason="靜態影像"),
        Uncertainty(field="geometry.corner_radius", item="轉角圓弧大小", reason="被車輛遮擋"),
        Uncertainty(field="markings.no_parking_lines", item="禁止臨時停車線（紅黃線）", reason="被植栽遮擋"),
    ]
    ensure_uncertainties(description)
    added = [u.field.value for u in description.uncertainties[4:]]
    assert added == ["signals.pedestrian_signal", "lanes.approach_lanes"]
