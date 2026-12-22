"""tw-road-geo：路口名稱解析與 OSM 路口方位（需 GOOGLE_MAPS_API_KEY）。

啟動：python -m intersection_describer.mcp.geo
"""

from .. import geocode, osm, streetview
from .common import Context, create_server, http_of, load, safe_tool, setup

server = create_server(
    "tw-road-geo",
    "台灣路口名稱解析（Google Geocoding＋OSM 交會點）與 OSM 路口各路段方位。"
    "名稱有多個候選或不是路口時，resolve_intersection 會回傳候選清單，請讓使用者以 pick 指定，不要自行猜測。",
)


def _candidate(c: geocode.Candidate) -> dict:
    return {**c.to_dict(), "is_intersection": c.is_intersection,
            "location_type_label": geocode.LOCATION_TYPE_LABELS.get(c.location_type, c.location_type)}


@server.tool()
@safe_tool
async def resolve_intersection(name: str, ctx: Context, pick: int | None = None) -> dict:
    """將台灣路口名稱（例：高雄市四維三路與林森二路路口）解析為座標。

    依序嘗試：原始名稱 → 「A & B」路口格式 → OSM 道路交會點。
    status＝ok：candidate 為採用結果；ambiguous／imprecise：附 message 與 candidates，請以 pick（1 起算）重新呼叫。
    """
    settings = load(["maps"])
    parsed = geocode.parse_intersection_name(name)
    parsed_dict = parsed.__dict__ if parsed else None
    try:
        chosen = await geocode.resolve(http_of(ctx), name, settings.maps_api_key, pick)
    except geocode.AmbiguousLocationError as exc:
        return {"status": "ambiguous", "message": str(exc), "parsed": parsed_dict,
                "candidates": [_candidate(c) for c in exc.candidates]}
    except geocode.ImpreciseLocationError as exc:
        return {"status": "imprecise", "message": str(exc), "parsed": parsed_dict, "candidates": []}
    return {"status": "ok", "candidate": _candidate(chosen), "parsed": parsed_dict}


@server.tool()
@safe_tool
async def get_intersection_legs(lat: float, lng: float, ctx: Context) -> dict:
    """以 OpenStreetMap 推算座標附近路口的中心與各路段（leg）方位角、道路名稱與 OSM 車道標籤。"""
    intersection = await osm.find_intersection(http_of(ctx), lat, lng)
    if intersection is None:
        return {"status": "not_found", "message": "OSM 資料中找不到附近的路口節點（或 Overpass 暫時無法連線）"}
    data = intersection.to_dict()
    for leg, item in zip(intersection.legs, data["legs"]):
        item["compass"] = streetview.heading_to_compass(leg.bearing)
        item["lane_summary"] = leg.lane_summary()
    return {"status": "ok", **data}


@server.tool()
@safe_tool
async def search_osm_intersections(city: str, road_a: str, road_b: str, ctx: Context,
                                   district: str | None = None) -> list[dict]:
    """在縣市（與行政區）範圍內，以 OSM 搜尋兩條道路的實際交會點；回傳各交會點座標與路名組合。"""
    nodes = await osm.search_intersections(http_of(ctx), city, district, road_a, road_b)
    return [{"lat": lat, "lng": lng, "names": names} for lat, lng, names in nodes]


def main() -> None:
    setup()
    server.run()


if __name__ == "__main__":
    main()
