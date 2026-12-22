import httpx
import pytest
import respx

from intersection_describer import config, osm

LAT, LNG = 22.62, 120.30


class OsmBuilder:
    def __init__(self):
        self.elements = []
        self._next_node = 1
        self._next_way = 1000

    def node(self, lat, lng):
        nid = self._next_node
        self._next_node += 1
        self.elements.append({"type": "node", "id": nid, "lat": lat, "lon": lng})
        return nid

    def node_at(self, bearing, dist, origin=(LAT, LNG)):
        return self.node(*osm.destination(*origin, bearing, dist))

    def way(self, node_ids, name=None, highway="primary"):
        tags = {"highway": highway}
        if name:
            tags["name"] = name
        self.elements.append({"type": "way", "id": self._next_way, "nodes": node_ids, "tags": tags})
        self._next_way += 1

    def data(self):
        return {"elements": self.elements}


def _star(legs):
    """legs: list of (bearing, name)；同名者經過中心串成一條 way。"""
    b = OsmBuilder()
    center = b.node(LAT, LNG)
    by_name: dict = {}
    for bearing, name in legs:
        far = [b.node_at(bearing, 120), b.node_at(bearing, 60)]
        by_name.setdefault(name, []).append(far)
    for name, arms in by_name.items():
        if len(arms) == 2:
            b.way(arms[0] + [center] + list(reversed(arms[1])), name)
        else:
            for arm in arms:
                b.way(arm + [center], name)
    return b.data()


def _bearings(result):
    return [leg.bearing for leg in result.legs]


def test_four_way_cross():
    result = osm.analyze(_star([(0, "A路"), (180, "A路"), (90, "B路"), (270, "B路")]), LAT, LNG)
    assert result is not None
    assert _bearings(result) == pytest.approx([0, 90, 180, 270], abs=1)
    assert {leg.road_name for leg in result.legs} == {"A路", "B路"}


def test_t_junction():
    result = osm.analyze(_star([(10, "A路"), (190, "A路"), (100, "B路")]), LAT, LNG)
    assert _bearings(result) == pytest.approx([10, 100, 190], abs=1)


def test_five_way_skewed():
    legs = [(0, "A路"), (180, "A路"), (60, "B路"), (240, "B路"), (130, "C路")]
    result = osm.analyze(_star(legs), LAT, LNG)
    assert _bearings(result) == pytest.approx([0, 60, 130, 180, 240], abs=1)


def test_dual_carriageway_legs_are_merged():
    b = OsmBuilder()
    west_origin = osm.destination(LAT, LNG, 270, 8)
    east_origin = osm.destination(LAT, LNG, 90, 8)
    j_w, j_e = b.node(*west_origin), b.node(*east_origin)
    # 南北向雙向分離道路（兩條單行 way）
    b.way([b.node_at(0, 150, west_origin), j_w, b.node_at(180, 150, west_origin)], "A路")
    b.way([b.node_at(180, 150, east_origin), j_e, b.node_at(0, 150, east_origin)], "A路")
    # 東西向道路穿越兩個節點
    b.way([b.node_at(270, 150), j_w, j_e, b.node_at(90, 150)], "B路")
    result = osm.analyze(b.data(), LAT, LNG)
    assert len(result.legs) == 4
    assert _bearings(result) == pytest.approx([0, 90, 180, 270], abs=3)


def test_oneway_carriageways_tagged_inbound_and_outbound():
    b = OsmBuilder()
    west_origin = osm.destination(LAT, LNG, 270, 8)
    east_origin = osm.destination(LAT, LNG, 90, 8)
    j_w, j_e = b.node(*west_origin), b.node(*east_origin)
    b.way([b.node_at(0, 150, west_origin), j_w, b.node_at(180, 150, west_origin)], "A路")  # 南下
    b.way([b.node_at(180, 150, east_origin), j_e, b.node_at(0, 150, east_origin)], "A路")  # 北上
    b.way([b.node_at(270, 150), j_w, j_e, b.node_at(90, 150)], "B路")
    data = b.data()
    for e in data["elements"]:
        if e["type"] == "way" and e["tags"].get("name") == "A路":
            e["tags"].update({"oneway": "yes", "lanes": "3"})
    result = osm.analyze(data, LAT, LNG)
    north = next(leg for leg in result.legs if leg.bearing < 10 or leg.bearing > 350)
    assert sorted(w["direction"] for w in north.osm_ways) == ["出口", "進場"]
    assert "lanes=3" in north.lane_summary()


def test_nearby_side_lane_junction_not_part_of_intersection():
    b = OsmBuilder()
    center = b.node(LAT, LNG)
    lane_junction = b.node_at(180, 35)
    b.way([b.node_at(0, 150), b.node_at(0, 60), center, lane_junction, b.node_at(180, 150)], "A路")
    b.way([b.node_at(270, 150), center, b.node_at(90, 150)], "B路")
    b.way([lane_junction, b.node_at(225, 120, osm.destination(LAT, LNG, 180, 35))], "A路10巷")
    result = osm.analyze(b.data(), LAT, LNG)
    assert {leg.road_name for leg in result.legs} == {"A路", "B路"}
    assert len(result.legs) == 4


def test_no_junction_returns_none():
    b = OsmBuilder()
    b.way([b.node_at(0, 50), b.node_at(180, 50)], "A路")
    assert osm.analyze(b.data(), LAT, LNG) is None
    assert osm.analyze({"elements": []}, LAT, LNG) is None


@respx.mock
async def test_overpass_failure_returns_none(monkeypatch):
    for url in config.OVERPASS_URLS:
        respx.post(url).mock(return_value=httpx.Response(504))
    async with httpx.AsyncClient() as client:
        assert await osm.find_intersection(client, LAT, LNG) is None


@respx.mock
async def test_overpass_second_endpoint_used():
    respx.post(config.OVERPASS_URLS[0]).mock(return_value=httpx.Response(403))
    respx.post(config.OVERPASS_URLS[1]).mock(return_value=httpx.Response(
        200, json=_star([(0, "A路"), (180, "A路"), (90, "B路"), (270, "B路")])))
    async with httpx.AsyncClient() as client:
        result = await osm.find_intersection(client, LAT, LNG)
    assert result is not None and len(result.legs) == 4


def test_nearest_leg_name():
    legs = [osm.Leg(0, "A路", 0, 0), osm.Leg(90, "B路", 0, 0)]
    assert osm.nearest_leg_name(legs, 350) == "A路"
    assert osm.nearest_leg_name(legs, 45) is None


def test_geometry_helpers():
    lat2, lng2 = osm.destination(LAT, LNG, 45, 100)
    assert osm.haversine_m(LAT, LNG, lat2, lng2) == pytest.approx(100, abs=0.5)
    assert osm.bearing_deg(LAT, LNG, lat2, lng2) == pytest.approx(45, abs=0.5)
    assert osm.circular_mean([350, 10]) == pytest.approx(0, abs=1e-6) or osm.circular_mean([350, 10]) == pytest.approx(360, abs=1e-6)
