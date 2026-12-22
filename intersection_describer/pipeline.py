"""路口描述主流程：名稱解析 → OSM 方位 → 街景 → 公開資料 → Gemini 判讀與彙整。

CLI 與 MCP server 共用；以 progress 回呼回報進度。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from . import config, geocode, osm, streetview
from .describe import Describer, DirectionInput, ViewImage
from .http_utils import make_client
from .opendata.cities import detect_city
from .opendata.collect import collect as collect_opendata
from .opendata.collect import compare_with_descriptions, supplement_unreadable
from .schemas import DirectionResult, GeocodeInfo, RunResult, StreetViewInfo, ViewInfo

log = logging.getLogger("intersection_describer")

ProgressCallback = Callable[[int, int, str], Awaitable[None] | None]
TOTAL_STEPS = 7


@dataclass
class PlannedDirection:
    heading: float
    road_name: str | None
    osm_bearing: float | None
    source: str  # osm / fixed / fallback
    osm_lanes: str | None = None

    @property
    def leg_bearing(self) -> float:
        return self.osm_bearing if self.osm_bearing is not None else self.heading


@dataclass
class PlannedView:
    kind: str
    meta: streetview.PanoMetadata
    heading: float
    fov: int
    pitch: int
    distance_m: float = 0.0


def plan_directions(mode: str, intersection: osm.Intersection | None,
                    pano_lat: float, pano_lng: float) -> list[PlannedDirection]:
    if mode == "auto":
        if intersection is not None:
            planned = []
            for leg in intersection.legs:
                # 以街景實際位置為起點，指向路段上距路口中心固定距離的點
                target = osm.destination(intersection.center_lat, intersection.center_lng,
                                         leg.bearing, config.LEG_TARGET_DISTANCE_M)
                heading = osm.bearing_deg(pano_lat, pano_lng, *target)
                planned.append(PlannedDirection(round(heading, 1) % 360, leg.road_name, leg.bearing, "osm",
                                                leg.lane_summary()))
            return planned
        log.warning("無法取得 OSM 路口方位，改用 0/90/180/270 四方位")
        return [PlannedDirection(h, None, None, "fallback") for h in config.FALLBACK_HEADINGS["4"]]

    legs = intersection.legs if intersection else []
    return [PlannedDirection(h, osm.nearest_leg_name(legs, h), None, "fixed")
            for h in config.FALLBACK_HEADINGS[mode]]


def plan_approach_views(views: str, approach: streetview.PanoMetadata,
                        center: tuple[float, float]) -> list[PlannedView]:
    """上游進場 pano 的視角：進場視角、號誌特寫；detail 模式再加左右兩張細部特寫。"""
    heading_in = round(osm.bearing_deg(approach.lat, approach.lng, *center), 1)
    distance = osm.haversine_m(approach.lat, approach.lng, *center)
    plans = [
        PlannedView("approach", approach, heading_in, config.FOV, config.PITCH, distance),
        PlannedView("approach_zoom", approach, heading_in, config.ZOOM_FOV, config.ZOOM_PITCH, distance),
    ]
    if views == "detail":
        for kind, offset in zip(("detail_left", "detail_right"), config.DETAIL_HEADING_OFFSETS_DEG):
            plans.append(PlannedView(kind, approach, round((heading_in + offset) % 360, 1),
                                     config.DETAIL_FOV, config.DETAIL_PITCH, distance))
    return plans


class _Progress:
    def __init__(self, callback: ProgressCallback | None) -> None:
        self._callback = callback
        self.step = 0
        self.timings: dict[str, float] = {}
        self._started = time.perf_counter()
        self._label: str | None = None

    async def __call__(self, message: str) -> None:
        now = time.perf_counter()
        if self._label is not None:
            self.timings[self._label] = round(now - self._started, 2)
        self._started, self._label = now, message
        self.step += 1
        log.info("[%d/%d] %s", self.step, TOTAL_STEPS, message)
        if self._callback is not None:
            result = self._callback(self.step, TOTAL_STEPS, message)
            if inspect.isawaitable(result):
                await result

    def finish(self) -> None:
        if self._label is not None:
            self.timings[self._label] = round(time.perf_counter() - self._started, 2)
            self._label = None


async def run_pipeline(
    name: str,
    settings: config.Settings,
    *,
    pick: int | None = None,
    headings: str = "auto",
    views: str = "full",
    save_images_dir: Path | None = None,
    include_opendata: bool = True,
    progress: ProgressCallback | None = None,
    http: httpx.AsyncClient | None = None,
    genai_client=None,
) -> RunResult:
    """save_images_dir 有值時，街景影像存到其下的 images/（預設不存）。"""
    if http is None:
        async with make_client() as client:
            return await run_pipeline(name, settings, pick=pick, headings=headings, views=views,
                                      save_images_dir=save_images_dir, include_opendata=include_opendata,
                                      progress=progress, http=client, genai_client=genai_client)

    report = _Progress(progress)
    warnings: list[str] = []

    # 1. 路口名稱 → 座標
    await report("解析路口名稱")
    chosen = await geocode.resolve(http, name, settings.maps_api_key, pick)
    if not chosen.is_intersection:
        warnings.append(f"Geocoding 結果類型為 {'、'.join(chosen.types) or '未知'}，非 intersection")

    # 2. OSM 路口方位
    await report("查詢 OpenStreetMap 路口方位")
    intersection = await osm.find_intersection(http, chosen.lat, chosen.lng)
    if intersection is None:
        warnings.append("未取得 OSM 路口資料，方向改用固定方位")

    # 3. 街景 metadata（優先以 OSM 路口中心查詢）與各方向視角
    await report("查詢街景位置與各方向視角")
    query_points = [(chosen.lat, chosen.lng)]
    if intersection is not None:
        query_points.insert(0, (intersection.center_lat, intersection.center_lng))
    meta = None
    for i, (lat, lng) in enumerate(query_points):
        try:
            meta = await streetview.get_metadata(http, lat, lng, settings.maps_api_key)
            break
        except streetview.NoStreetViewError:
            if i == len(query_points) - 1:
                raise
            log.info("OSM 路口中心查無街景，改以 Geocoding 座標查詢")
    assert meta is not None

    planned = plan_directions(headings, intersection, meta.lat, meta.lng)
    log.info("共 %d 個方向：%s", len(planned),
             "、".join(f"{streetview.heading_to_compass(p.heading)} {p.heading:.0f}°" for p in planned))

    center = ((intersection.center_lat, intersection.center_lng) if intersection else (meta.lat, meta.lng))
    view_plans: list[list[PlannedView]] = [
        [PlannedView("center_out", meta, p.heading, config.FOV, config.PITCH)] for p in planned
    ]
    if views in ("full", "detail"):
        approaches = await asyncio.gather(*[
            streetview.find_approach_pano(http, *center, p.leg_bearing, settings.maps_api_key, meta.pano_id)
            for p in planned
        ])
        for p, plans, approach in zip(planned, view_plans, approaches):
            if approach is None:
                warnings.append(f"方向 {streetview.heading_to_compass(p.heading)}（{p.heading:.0f}°）"
                                "找不到上游進場視角街景，僅使用路口中心影像")
                continue
            plans += plan_approach_views(views, approach, center)

    # 4. 取得街景影像，同時查詢公開資料
    await report("取得街景影像與公開資料")
    flat = [v for plans in view_plans for v in plans]
    city = detect_city(name, chosen.formatted_address)
    legs = [(p.leg_bearing, f"{streetview.heading_to_compass(p.leg_bearing)}側"
             + (f"（{p.road_name}）" if p.road_name else "")) for p in planned]

    async def _opendata():
        if not include_opendata:
            return None
        return await collect_opendata(http, settings, city=city, lat=center[0], lng=center[1], legs=legs)

    flat_images, opendata = await asyncio.gather(
        asyncio.gather(*[
            streetview.fetch_image(http, v.meta.pano_id, v.heading, settings.maps_api_key, v.fov, v.pitch)
            for v in flat
        ]),
        _opendata(),
    )
    image_of = {id(v): img for v, img in zip(flat, flat_images)}

    directions: list[DirectionResult] = []
    inputs: list[DirectionInput] = []
    for p, plans in zip(planned, view_plans):
        compass = streetview.heading_to_compass(p.heading)
        view_infos: list[ViewInfo] = []
        for v in plans:
            image_file = None
            if save_images_dir is not None:
                image_path = save_images_dir / "images" / f"{int(round(p.heading)):03d}_{compass}_{v.kind}.jpg"
                image_path.parent.mkdir(parents=True, exist_ok=True)
                image_path.write_bytes(image_of[id(v)])
                image_file = str(image_path.relative_to(save_images_dir))
            view_infos.append(ViewInfo(
                kind=v.kind, pano_id=v.meta.pano_id, pano_date=v.meta.date, lat=v.meta.lat, lng=v.meta.lng,
                heading=v.heading, fov=v.fov, pitch=v.pitch, size=config.IMAGE_SIZE,
                viewer_url=streetview.maps_viewer_url(v.meta.pano_id, v.heading, v.fov, v.pitch),
                image_file=image_file,
            ))
        directions.append(DirectionResult(
            heading=p.heading, compass=compass, road_name=p.road_name, osm_bearing=p.osm_bearing,
            osm_lanes=p.osm_lanes, heading_source=p.source, pano_id=meta.pano_id, pano_date=meta.date,
            fov=config.FOV, pitch=config.PITCH, size=config.IMAGE_SIZE,
            viewer_url=view_infos[0].viewer_url, image_file=view_infos[0].image_file, views=view_infos,
        ))
        inputs.append(DirectionInput(
            p.heading, compass, p.road_name, meta.date,
            [ViewImage(v.kind, image_of[id(v)], v.heading, v.fov, v.pitch, v.distance_m) for v in plans],
        ))

    # 5. Gemini 逐方向判讀
    await report(f"Gemini 判讀 {len(inputs)} 個方向")
    if genai_client is None:
        from google import genai
        genai_client = genai.Client(api_key=settings.gemini_api_key)
    describer = Describer(genai_client, settings.gemini_model)
    outcomes = await describer.describe_all(name, inputs)
    for d, outcome in zip(directions, outcomes):
        if isinstance(outcome, Exception):
            log.error("方向 %s 判讀失敗：%s", d.compass, outcome)
            d.error = str(outcome)
            warnings.append(f"方向 {d.compass}（{d.heading:.0f}°）判讀失敗")
        else:
            d.description = outcome

    # 6. 彙整
    await report("彙整路口整體描述")
    summary, summary_error = None, None
    try:
        summary = await describer.aggregate(name, directions)
    except config.DescriberError as exc:
        log.error("彙整失敗：%s", exc)
        summary_error = str(exc)

    # 7. 與公開資料比對
    await report("比對影像判讀與公開資料")
    if opendata is not None:
        opendata.discrepancies = compare_with_descriptions(opendata, directions)
        opendata.supplements = supplement_unreadable(opendata, directions)
    report.finish()

    return RunResult(
        generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        model=settings.gemini_model,
        headings_mode=headings,
        views_mode=views,
        geocode=GeocodeInfo(query=name, formatted_address=chosen.formatted_address, lat=chosen.lat,
                            lng=chosen.lng, location_type=chosen.location_type, types=chosen.types,
                            partial_match=chosen.partial_match),
        osm_intersection=intersection.to_dict() if intersection else None,
        streetview=StreetViewInfo(**meta.to_dict()),
        directions=directions,
        summary=summary,
        summary_error=summary_error,
        opendata=opendata,
        warnings=warnings,
        timings_s=report.timings,
        token_usage=dict(describer.usage),
    )
