import httpx
import respx

from intersection_describer import config
from intersection_describer.opendata import tdx

LAT, LNG = 25.0418, 121.5437
VD_LIST = {"UpdateTime": "x", "VDs": [
    {"VDID": "VD-NEAR", "RoadName": "忠孝東路", "PositionLat": 25.0419, "PositionLon": 121.5440, "LocationType": 3,
     "DetectionLinks": [{"Bearing": "E", "ActualLaneNum": 3}, {"Bearing": "W", "ActualLaneNum": 3}]},
    {"VDID": "VD-FAR", "RoadName": "遠處", "PositionLat": 25.10, "PositionLon": 121.60},
]}
VD_LIVE = {"VDLives": [{"VDID": "VD-NEAR", "Status": 0, "DataCollectTime": "2026-11-23T10:00:00+08:00",
                        "LinkFlows": [{"Lanes": [{"LaneID": 0, "LaneType": 2, "Speed": 42.0, "Occupancy": 12.0,
                                                  "Vehicles": [{"Volume": 5}, {"Volume": 2}]},
                                                 {"LaneID": 1, "LaneType": 3, "Speed": -99, "Occupancy": 0,
                                                  "Vehicles": []}]}]}]}
CCTV_LIST = {"CCTVs": [{"CCTVID": "CCTV-1", "RoadName": "復興南路", "SurveillanceDescription": "忠孝復興路口",
                        "PositionLat": 25.0417, "PositionLon": 121.5436, "VideoStreamURL": "https://cctv.test/1"}]}


def _mock_all():
    token = respx.post(config.TDX_TOKEN_URL).mock(
        return_value=httpx.Response(200, json={"access_token": "TOKEN123", "expires_in": 86400}))
    vd = respx.get(f"{config.TDX_API_BASE}/v2/Road/Traffic/VD/City/Taipei").mock(
        return_value=httpx.Response(200, json=VD_LIST))
    live = respx.get(f"{config.TDX_API_BASE}/v2/Road/Traffic/Live/VD/City/Taipei").mock(
        return_value=httpx.Response(200, json=VD_LIVE))
    cctv = respx.get(f"{config.TDX_API_BASE}/v2/Road/Traffic/CCTV/City/Taipei").mock(
        return_value=httpx.Response(200, json=CCTV_LIST))
    return token, vd, live, cctv


async def test_skipped_without_key():
    async with httpx.AsyncClient() as client:
        result = await tdx.collect(client, "", "", "Taipei", LAT, LNG)
    assert result.skipped == tdx.SKIPPED_NO_KEY and not result.vds


@respx.mock
async def test_collect_nearby_vd_and_cctv():
    token, vd, live, cctv = _mock_all()
    async with httpx.AsyncClient() as client:
        result = await tdx.collect(client, "id", "secret", "Taipei", LAT, LNG)
    assert result.skipped is None and not result.errors
    assert [v.vd_id for v in result.vds] == ["VD-NEAR"]
    v = result.vds[0]
    assert v.bearing == "東、西" and v.location_type == "快慢分隔島" and v.actual_lane_num == 3
    assert v.live.status == "正常"
    assert v.live.lanes[0].volume == 7 and v.live.lanes[0].lane_type == "快車道"
    assert v.live.lanes[1].speed is None  # -99＝資料異常
    assert result.cctvs[0].stream_url == "https://cctv.test/1"
    assert token.call_count == 1
    assert vd.calls[0].request.headers["authorization"] == "Bearer TOKEN123"
    assert live.calls[0].request.url.params["$filter"] == "VDID eq 'VD-NEAR'"


@respx.mock
async def test_token_reused_from_disk(tmp_path):
    token, *_ = _mock_all()
    async with httpx.AsyncClient() as client:
        first = tdx.TDXClient(client, "id", "secret", token_file=tmp_path / "t.json")
        await first.token()
        second = tdx.TDXClient(client, "id", "secret", token_file=tmp_path / "t.json")
        assert await second.token() == "TOKEN123"
    assert token.call_count == 1


async def test_city_without_vd_feed():
    async with httpx.AsyncClient() as client:
        result = await tdx.collect(client, "id", "secret", "PenghuCounty", LAT, LNG)
    assert any("PenghuCounty" in e for e in result.errors)


def test_items_unwraps_variants():
    assert tdx.items([{"a": 1}]) == [{"a": 1}]
    assert tdx.items({"UpdateTime": "x", "CCTVs": [{"a": 1}]}) == [{"a": 1}]
    assert tdx.items({"x": 1}) == []
