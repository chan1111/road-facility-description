"""tw-streetview：Google 街景 metadata、進場視角 pano 與街景影像（需 GOOGLE_MAPS_API_KEY）。

影像只在記憶體中回傳，不寫入磁碟（Google Maps Platform 內容快取限制）。
啟動：python -m intersection_describer.mcp.streetview
"""

from .. import config, osm, streetview
from .common import Context, Image, create_server, http_of, load, safe_tool, setup

server = create_server(
    "tw-streetview",
    "Google 街景查詢：get_pano_metadata 找路口附近的官方街景（排除使用者上傳的室內全景），"
    "find_approach_pano 找路段上游的駕駛人進場視角，get_streetview_image 取得指定 pano／heading 的影像。",
)


def _meta(meta: streetview.PanoMetadata, center: tuple[float, float] | None = None) -> dict:
    data = {**meta.to_dict(), "official": streetview.is_official(meta)}
    if center is not None:
        data["heading_to_center"] = round(osm.bearing_deg(meta.lat, meta.lng, *center), 1)
        data["distance_to_center_m"] = round(osm.haversine_m(meta.lat, meta.lng, *center), 1)
    return data


@server.tool()
@safe_tool
async def get_pano_metadata(lat: float, lng: float, ctx: Context) -> dict:
    """查詢座標附近的 Google 官方街景（先 30m、再 50m；最近者為使用者上傳時改找附近官方街景）。"""
    settings = load(["maps"])
    meta = await streetview.get_metadata(http_of(ctx), lat, lng, settings.maps_api_key)
    return _meta(meta)


@server.tool()
@safe_tool
async def find_approach_pano(center_lat: float, center_lng: float, leg_bearing: float, ctx: Context,
                             exclude_pano_id: str = "") -> dict:
    """在路口中心沿 leg_bearing 方向的路段上游找另一個官方街景（駕駛人面向路口的視角）。

    回傳 heading_to_center（由該 pano 看向路口中心的方位角）可直接用於 get_streetview_image。
    """
    settings = load(["maps"])
    meta = await streetview.find_approach_pano(http_of(ctx), center_lat, center_lng, leg_bearing,
                                               settings.maps_api_key, exclude_pano_id)
    if meta is None:
        return {"status": "not_found", "message": f"方位 {leg_bearing:.0f}° 路段上游找不到合適的官方街景"}
    return {"status": "ok", **_meta(meta, (center_lat, center_lng))}


@server.tool()
@safe_tool
async def get_streetview_image(pano_id: str, heading: float, ctx: Context,
                               fov: int = config.FOV, pitch: int = config.PITCH) -> list:
    """取得街景影像（640x640 JPEG）；fov 10–120，pitch -90–90。同時回傳 Google 地圖街景連結。"""
    if not 10 <= fov <= 120 or not -90 <= pitch <= 90:
        raise ValueError("fov 需介於 10–120、pitch 需介於 -90–90")
    settings = load(["maps"])
    data = await streetview.fetch_image(http_of(ctx), pano_id, heading, settings.maps_api_key, fov, pitch)
    return [Image(data=data, format="jpeg"),
            f"pano_id={pano_id} heading={heading:.1f} fov={fov} pitch={pitch}；"
            f"街景連結：{streetview.maps_viewer_url(pano_id, heading, fov, pitch)}"]


def main() -> None:
    setup()
    server.run()


if __name__ == "__main__":
    main()
