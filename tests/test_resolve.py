import re

import httpx
import pytest
import respx

from intersection_describer import config, geocode, osm


@pytest.mark.parametrize("name,expected", [
    ("高雄市四維三路與林森二路路口", ("高雄市", None, "四維三路", "林森二路")),
    ("台中市臺灣大道與文心路口", ("台中市", None, "臺灣大道", "文心路")),
    ("新北市板橋區文化路與民生路口", ("新北市", "板橋區", "文化路", "民生路")),
    ("新竹縣竹北市光明六路和自強南路交叉口", ("新竹縣", "竹北市", "光明六路", "自強南路")),
    ("中正路與民生路口", (None, None, "中正路", "民生路")),
    ("臺北市忠孝東路四段 & 復興南路一段", ("臺北市", None, "忠孝東路四段", "復興南路一段")),
])
def test_parse_intersection_name(name, expected):
    parsed = geocode.parse_intersection_name(name)
    assert (parsed.city, parsed.district, parsed.road_a, parsed.road_b) == expected


@pytest.mark.parametrize("name", ["中山路口", "台北車站", "高雄市"])
def test_parse_rejects_single_road(name):
    assert geocode.parse_intersection_name(name) is None


def test_name_regex_matches_sections_not_alleys():
    pattern = re.compile(osm._name_regex("台灣大道"))
    assert pattern.match("臺灣大道三段") and pattern.match("台灣大道")
    assert not pattern.match("臺灣大道三段11巷") and not pattern.match("臺灣大道路")


def test_search_query_uses_district_area():
    q = osm.build_search_query("台北市", "大安區", "忠孝東路", "復興南路")
    assert '"name"="臺北市"' in q and '"name"="大安區"' in q and "area.dist" in q


def test_cluster_search_result_groups_dual_carriageway_nodes():
    a = (24.1626, 120.6495)
    b = osm.destination(*a, 90, 20)
    far = osm.destination(*a, 0, 2000)
    data = {"elements": [
        {"type": "node", "id": 1, "lat": a[0], "lon": a[1]},
        {"type": "node", "id": 2, "lat": b[0], "lon": b[1]},
        {"type": "node", "id": 3, "lat": far[0], "lon": far[1]},
        {"type": "way", "id": 10, "nodes": [1, 2], "tags": {"name": "臺灣大道三段"}},
        {"type": "way", "id": 11, "nodes": [1, 3], "tags": {"name": "文心路二段"}},
    ]}
    groups = osm.cluster_search_result(data)
    assert len(groups) == 2
    assert "臺灣大道三段" in groups[0][2]


def _geo(results, status="OK"):
    return httpx.Response(200, json={"status": status, "results": results})


def _r(address, lat, lng, types, location_type="GEOMETRIC_CENTER"):
    return {"formatted_address": address, "types": types,
            "geometry": {"location": {"lat": lat, "lng": lng}, "location_type": location_type}}


@respx.mock
async def test_resolve_uses_original_intersection():
    route = respx.get(config.GEOCODE_URL).mock(return_value=_geo([_r("A & B", 22.6, 120.3, ["intersection"])]))
    async with httpx.AsyncClient() as client:
        chosen = await geocode.resolve(client, "高雄市A路與B路口", "K", None)
    assert chosen.formatted_address == "A & B" and route.call_count == 1


@respx.mock
async def test_resolve_retries_with_ampersand_format():
    route = respx.get(config.GEOCODE_URL).mock(side_effect=[
        _geo([_r("忠孝復興站", 25.04, 121.54, ["subway_station"])]),
        _geo([_r("忠孝東路 & 復興南路", 25.0417, 121.5437, ["intersection"])]),
    ])
    async with httpx.AsyncClient() as client:
        chosen = await geocode.resolve(client, "台北市忠孝東路與復興南路口", "K", None)
    assert chosen.is_intersection
    assert route.calls[1].request.url.params["address"] == "台北市忠孝東路 & 復興南路"


@respx.mock
async def test_resolve_falls_back_to_osm(monkeypatch):
    respx.get(config.GEOCODE_URL).mock(side_effect=[
        _geo([_r("臺灣大道文心路口站", 24.162, 120.650, ["transit_station"])]),
        _geo([_r("臺灣大道四段", 24.17, 120.62, ["route"])]),
    ])
    calls = []

    async def fake_search(client, city, district, a, b):
        calls.append((city, district, a, b))
        return [(24.1626, 120.6496, "文心路三段 ＆ 臺灣大道三段")]

    monkeypatch.setattr(osm, "search_intersections", fake_search)
    async with httpx.AsyncClient() as client:
        chosen = await geocode.resolve(client, "台中市臺灣大道與文心路口", "K", None)
    assert calls == [("台中市", None, "臺灣大道", "文心路")]
    assert chosen.location_type == "OSM_NODE" and "文心路三段" in chosen.formatted_address


@respx.mock
async def test_resolve_osm_multiple_requires_pick(monkeypatch):
    respx.get(config.GEOCODE_URL).mock(return_value=_geo([_r("中山路", 24.1, 120.6, ["route"])]))

    async def fake_search(*args):
        return [(24.10, 120.60, "中山路 ＆ 中正路"), (24.20, 120.70, "中山路 ＆ 中正路")]

    monkeypatch.setattr(osm, "search_intersections", fake_search)
    async with httpx.AsyncClient() as client:
        with pytest.raises(geocode.AmbiguousLocationError):
            await geocode.resolve(client, "台中市中山路與中正路口", "K", None)
        chosen = await geocode.resolve(client, "台中市中山路與中正路口", "K", 2)
    assert chosen.lat == 24.20


@respx.mock
async def test_resolve_without_city_explains(monkeypatch):
    respx.get(config.GEOCODE_URL).mock(return_value=_geo([_r("中正路", 25.0, 121.4, ["route"])]))

    async def fail(*args):
        raise AssertionError("沒有縣市時不應查 OSM")

    monkeypatch.setattr(osm, "search_intersections", fail)
    async with httpx.AsyncClient() as client:
        with pytest.raises(geocode.ImpreciseLocationError, match="加上縣市"):
            await geocode.resolve(client, "中正路與民生路口", "K", None)
