import json

import pytest

pytest.importorskip("mcp.server.mcpserver")
from mcp.client import Client  # noqa: E402

from intersection_describer import geocode, streetview  # noqa: E402
from intersection_describer.mcp import describer, geo, opendata  # noqa: E402
from intersection_describer.mcp import streetview as sv_server  # noqa: E402

from .test_report import _result  # noqa: E402


def _json(result):
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


@pytest.mark.parametrize("module, expected", [
    (geo, {"resolve_intersection", "get_intersection_legs", "search_osm_intersections"}),
    (sv_server, {"get_pano_metadata", "find_approach_pano", "get_streetview_image"}),
    (opendata, {"query_accidents", "get_city_signal_info", "get_enforcement_devices", "get_nearby_vd",
                "get_nearby_cctv", "opendata_status"}),
    (describer, {"describe_intersection", "render_report"}),
])
async def test_tools_listed_without_ctx_param(module, expected):
    async with Client(module.server) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == expected
    for t in tools:
        assert "ctx" not in t.input_schema.get("properties", {})


async def test_missing_key_reported_and_redacted(monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    async with Client(geo.server) as client:
        result = await client.call_tool("resolve_intersection", {"name": "某路口"})
    assert result.is_error and "GOOGLE_MAPS_API_KEY" in result.content[0].text


async def test_resolve_ambiguous_returns_candidates(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "MAPSKEY")
    candidates = [geocode.Candidate(f"地點{i}", 22.6 + i / 100, 120.3, "GEOMETRIC_CENTER", types=["intersection"])
                  for i in range(3)]

    async def resolve(client, name, key, pick):
        raise geocode.AmbiguousLocationError(name, candidates, 5)

    monkeypatch.setattr(geocode, "resolve", resolve)
    async with Client(geo.server) as client:
        data = _json(await client.call_tool("resolve_intersection", {"name": "中山路與中正路口"}))
    assert data["status"] == "ambiguous" and len(data["candidates"]) == 3
    assert data["parsed"]["road_a"] == "中山路"


async def test_errors_are_redacted(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "MAPSKEY123")

    async def resolve(client, name, key, pick):
        raise geocode.LocationNotFoundError(f"failed url ?key={key}")

    monkeypatch.setattr(geocode, "resolve", resolve)
    async with Client(geo.server) as client:
        result = await client.call_tool("resolve_intersection", {"name": "x"})
    assert result.is_error and "MAPSKEY123" not in result.content[0].text


async def test_streetview_image_returned_in_memory(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "MAPSKEY")

    async def fetch_image(client, pano_id, heading, key, fov=90, pitch=0):
        return b"\xff\xd8jpeg"

    monkeypatch.setattr(streetview, "fetch_image", fetch_image)
    async with Client(sv_server.server) as client:
        result = await client.call_tool("get_streetview_image", {"pano_id": "P1", "heading": 90, "fov": 45})
    assert not result.is_error
    kinds = [c.type for c in result.content]
    assert "image" in kinds and "text" in kinds
    assert "map_action=pano" in next(c.text for c in result.content if c.type == "text")


async def test_opendata_status_without_tdx(monkeypatch):
    monkeypatch.delenv("TDX_CLIENT_ID", raising=False)
    async with Client(opendata.server) as client:
        data = _json(await client.call_tool("opendata_status", {}))
        vd = await client.call_tool("get_nearby_vd", {"city": "台北市", "lat": 25.04, "lng": 121.54})
    assert data["tdx_configured"] is False and data["accidents"] == []
    assert "臺北市" in data["city_datasets"]
    assert vd.is_error and "TDX" in vd.content[0].text


async def test_describe_intersection_writes_report(monkeypatch, tmp_path, description):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "m")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    progress_seen = []

    async def run_pipeline(name, settings, *, progress, http, **kwargs):
        await progress(1, 2, "解析路口名稱")
        await progress(2, 2, "完成")
        return _result(description)

    monkeypatch.setattr(describer, "run_pipeline", run_pipeline)

    async def on_progress(progress, total, message):
        progress_seen.append((progress, total, message))

    async with Client(describer.server) as client:
        result = await client.call_tool("describe_intersection", {"name": "某路口", "out_dir": str(tmp_path)},
                                        progress_callback=on_progress)
        data = _json(result)
        latest = await client.read_resource("result://latest")
        md = await client.call_tool("render_report", {"result_path": data["result_path"]})
    assert data["status"] == "ok" and (tmp_path / "report.md").exists()
    assert data["failed_directions"] == ["東"]
    assert [p[0] for p in progress_seen] == [1, 2]
    assert json.loads(latest.contents[0].text)["model"] == "gemini-test"
    assert "## 一、路口基本資料" in md.content[0].text


async def test_describe_rejects_bad_views(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "m")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    async with Client(describer.server) as client:
        result = await client.call_tool("describe_intersection", {"name": "x", "views": "huge"})
    assert result.is_error and "views" in result.content[0].text
