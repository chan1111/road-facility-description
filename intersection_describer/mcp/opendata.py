"""tw-traffic-opendata：台灣公開交通資料（TDX 金鑰選用）。

- 警政署 A1／A2 事故（需先 python -m intersection_describer.opendata sync accidents 匯入本機）
- 縣市號誌位置、科技執法設備（查詢時自動下載並快取）
- TDX 車輛偵測器（VD）即時資料與 CCTV（需 TDX_CLIENT_ID／TDX_CLIENT_SECRET，未設定時略過）

結果只呈現資料內容與數字，不含評估。
啟動：python -m intersection_describer.mcp.opendata
"""

import asyncio

from .. import cache, config
from ..opendata import accidents, city_signals, tdx
from ..opendata.cities import CITY_CODES, detect_city, normalize, tdx_code
from .common import Context, ToolError, create_server, http_of, load, safe_tool, setup

server = create_server(
    "tw-traffic-opendata",
    "台灣公開交通資料查詢：路口周邊 A1/A2 事故統計、縣市號誌位置與科技執法設備、TDX 車輛偵測器即時資料與 CCTV 連結。"
    "city 參數用縣市全名（如 臺北市、高雄市；台／臺皆可）。結果僅為資料彙整，請勿據以評斷路口好壞。",
)


def _city(city: str) -> str:
    found = detect_city(city) or (normalize(city) if normalize(city) in CITY_CODES else None)
    if found is None:
        raise ToolError(f"無法辨識縣市「{city}」，請使用縣市全名，例如：臺北市、新北市、高雄市")
    return found


@server.tool()
@safe_tool
async def query_accidents(lat: float, lng: float, radius_m: int = config.ACCIDENT_RADIUS_M,
                          years: list[int] | None = None, leg_bearings: list[float] | None = None) -> dict:
    """統計座標半徑內的 A1／A2 事故：件數、死傷、年度、事故類型、車種、時段、光線、主要肇因。

    years 為西元年；leg_bearings 為路口各路段方位角（可由 tw-road-geo 的 get_intersection_legs 取得），
    提供時會依事故點方位分配到各路段。
    """
    from ..streetview import heading_to_compass
    legs = [(b, f"{heading_to_compass(b)}側（{b:.0f}°）") for b in (leg_bearings or [])]
    stats = await asyncio.to_thread(accidents.query, lat, lng, radius_m=radius_m, years=years, legs=legs)
    return stats.model_dump()


@server.tool()
@safe_tool
async def get_city_signal_info(city: str, lat: float, lng: float, ctx: Context,
                               radius_m: int = config.SIGNAL_RADIUS_M) -> dict:
    """查詢縣市號誌位置開放資料中，座標半徑內的號誌點（目前支援臺北市）。"""
    fac = await city_signals.nearby(http_of(ctx), _city(city), lat, lng, signal_radius_m=radius_m,
                                    enforcement_radius_m=0)
    return {"city": fac.city, "available": fac.signals_available, "radius_m": radius_m,
            "signals": [s.model_dump() for s in fac.signals], "note": fac.note,
            "sources": [s.model_dump() for s in fac.sources if "號誌" in s.name]}


@server.tool()
@safe_tool
async def get_enforcement_devices(city: str, lat: float, lng: float, ctx: Context,
                                  radius_m: int = config.ENFORCEMENT_RADIUS_M) -> dict:
    """查詢縣市科技執法設備開放資料中，座標半徑內的設備（取締項目、測照行向；目前支援臺北市、高雄市）。"""
    fac = await city_signals.nearby(http_of(ctx), _city(city), lat, lng, signal_radius_m=0,
                                    enforcement_radius_m=radius_m)
    return {"city": fac.city, "available": fac.enforcement_available, "radius_m": radius_m,
            "devices": [e.model_dump() for e in fac.enforcement], "note": fac.note,
            "sources": [s.model_dump() for s in fac.sources if "執法" in s.name]}


async def _tdx_client(ctx: Context) -> tdx.TDXClient:
    settings = load([])
    if not settings.has_tdx:
        raise ToolError(tdx.SKIPPED_NO_KEY + "；請至 https://tdx.transportdata.tw/ 註冊會員並於會員中心取得 API 金鑰")
    return tdx.TDXClient(http_of(ctx), settings.tdx_client_id, settings.tdx_client_secret)


@server.tool()
@safe_tool
async def get_nearby_vd(city: str, lat: float, lng: float, ctx: Context,
                        radius_m: int = config.VD_RADIUS_M, with_live: bool = True) -> dict:
    """查詢座標半徑內的 TDX 車輛偵測器（VD）與即時車速、佔有率、流量（需 TDX 金鑰）。"""
    code = tdx_code(_city(city))
    client = await _tdx_client(ctx)
    vds = await tdx.nearby_vds(client, code, lat, lng, radius_m, with_live)
    note = None if code in tdx.VD_CITIES else f"TDX 未提供 {code} 的縣市 VD 資料"
    return {"city_code": code, "radius_m": radius_m, "vds": [v.model_dump() for v in vds], "note": note}


@server.tool()
@safe_tool
async def get_nearby_cctv(city: str, lat: float, lng: float, ctx: Context,
                          radius_m: int = config.CCTV_RADIUS_M) -> dict:
    """查詢座標半徑內的 TDX CCTV 位置與串流／快照連結（需 TDX 金鑰；不擷取影像）。"""
    code = tdx_code(_city(city))
    client = await _tdx_client(ctx)
    cctvs = await tdx.nearby_cctvs(client, code, lat, lng, radius_m)
    note = None if code in tdx.CCTV_CITIES else f"TDX 未提供 {code} 的縣市 CCTV 資料"
    return {"city_code": code, "radius_m": radius_m, "cctvs": [c.model_dump() for c in cctvs], "note": note}


@server.tool()
@safe_tool
async def opendata_status() -> dict:
    """顯示已匯入的事故資料集與期間、支援號誌／科技執法資料的縣市、TDX 金鑰是否已設定。"""
    synced = await asyncio.to_thread(accidents.status)
    settings = load([])
    return {
        "accidents": synced,
        "accidents_hint": None if synced else "尚未匯入，請執行：python -m intersection_describer.opendata sync accidents",
        "city_datasets": city_signals.supported_cities(),
        "tdx_configured": settings.has_tdx,
        "tdx_vd_cities": sorted(tdx.VD_CITIES),
        "tdx_cctv_cities": sorted(tdx.CCTV_CITIES),
        "cache_dir": str(cache.directory()),
        "data_dir": str(config.DATA_DIR),
    }


def main() -> None:
    setup()
    server.run()


if __name__ == "__main__":
    main()
