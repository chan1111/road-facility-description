"""彙集路口周邊公開資料，並與影像判讀結果比對差異（只列差異，不做評論）。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

import httpx

from .. import config
from . import accidents, city_signals, tdx
from .cities import tdx_code
from .models import OpenDataReport

if TYPE_CHECKING:
    from ..schemas import DirectionResult

log = logging.getLogger(__name__)


async def collect(http: httpx.AsyncClient, settings: config.Settings, *, city: str | None,
                  lat: float, lng: float, legs: Sequence[tuple[float, str]] = (),
                  include_traffic: bool = True) -> OpenDataReport:
    """各來源獨立查詢，單一來源失敗只記入 errors，不中斷流程。"""
    report = OpenDataReport(city=city)
    log.info("查詢公開資料（%s）", city or "縣市未知")

    async def _accidents():
        return await asyncio.to_thread(accidents.query, lat, lng, legs=legs)

    async def _traffic():
        if not include_traffic:
            return None
        return await tdx.collect(http, settings.tdx_client_id, settings.tdx_client_secret, tdx_code(city), lat, lng)

    acc, fac, traffic = await asyncio.gather(
        _accidents(), city_signals.nearby(http, city, lat, lng), _traffic(), return_exceptions=True)
    for name, value, attr in (("事故資料", acc, "accidents"), ("縣市號誌／科技執法", fac, "facilities"),
                              ("TDX 即時路況", traffic, "traffic")):
        if isinstance(value, Exception):
            log.warning("%s查詢失敗：%s", name, value)
            report.errors.append(f"{name}查詢失敗：{value}")
        else:
            setattr(report, attr, value)
    return report


def _starts(value: str, prefix: str) -> bool:
    return value.strip().startswith(prefix)


def compare_with_descriptions(report: OpenDataReport, directions: Sequence[DirectionResult]) -> list[str]:
    """影像判讀與公開資料的差異；只陳述兩邊各自的內容。"""
    described = [d for d in directions if d.description is not None]
    if not described:
        return []
    out: list[str] = []
    fac = report.facilities

    if fac and fac.signals_available:
        present = [d.description.signals.present for d in described]
        say_yes = [d.compass for d, p in zip(described, present) if _starts(p, "有")]
        say_no = [d.compass for d, p in zip(described, present) if _starts(p, "無") and not _starts(p, config.UNREADABLE)]
        if fac.signals and not say_yes and say_no:
            names = "、".join(s.name for s in fac.signals[:3])
            out.append(f"號誌：影像判讀各方向（{'、'.join(say_no)}）均為「無號誌」；"
                       f"縣市號誌位置資料於路口 {fac.signal_radius_m} 公尺內列有號誌點（{names}）")
        if not fac.signals and say_yes:
            out.append(f"號誌：影像判讀{'、'.join(say_yes)}方向可見號誌；"
                       f"縣市號誌位置資料於路口 {fac.signal_radius_m} 公尺內未列號誌點")

    if fac and fac.enforcement_available:
        cams = [d.description.other.speed_camera for d in described]
        say_no = [d.compass for d, c in zip(described, cams) if _starts(c, "無") and not _starts(c, config.UNREADABLE)]
        say_yes = [d.compass for d, c in zip(described, cams) if _starts(c, "有")]
        if fac.enforcement and not say_yes and say_no:
            devices = "；".join(f"{e.location}（{e.items or '取締項目未載'}"
                               + (f"，{e.direction}" if e.direction else "") + "）" for e in fac.enforcement[:3])
            out.append(f"科技執法：影像判讀{'、'.join(say_no)}方向未見執法設備；"
                       f"縣市科技執法資料於 {fac.enforcement_radius_m} 公尺內列有：{devices}")
        if not fac.enforcement and say_yes:
            out.append(f"科技執法：影像判讀{'、'.join(say_yes)}方向可見測照／執法設備；"
                       f"縣市科技執法資料於 {fac.enforcement_radius_m} 公尺內未列設備")
    return out


def supplement_unreadable(report: OpenDataReport, directions: Sequence[DirectionResult]) -> list[str]:
    """影像判讀為「無法判讀」、但公開資料有對應紀錄的項目；僅供現地確認參考，不改寫影像判讀結果。"""
    described = [d for d in directions if d.description is not None]
    fac = report.facilities
    if not described or fac is None:
        return []
    out: list[str] = []
    unreadable_signal = [d.compass for d in described if _starts(d.description.signals.present, config.UNREADABLE)]
    if unreadable_signal and fac.signals_available:
        listed = ("列有號誌點（" + "、".join(s.name for s in fac.signals[:3]) + "）") if fac.signals else "未列號誌點"
        out.append(f"號誌有無：影像判讀{'、'.join(unreadable_signal)}方向{config.UNREADABLE}；"
                   f"縣市號誌位置資料於路口 {fac.signal_radius_m} 公尺內{listed}")
    unreadable_cam = [d.compass for d in described if _starts(d.description.other.speed_camera, config.UNREADABLE)]
    if unreadable_cam and fac.enforcement_available:
        if fac.enforcement:
            listed = "列有：" + "；".join(
                f"{e.location}（{e.items or '取締項目未載'}" + (f"，{e.direction}" if e.direction else "") + "）"
                for e in fac.enforcement[:3])
        else:
            listed = "未列設備"
        out.append(f"科技執法：影像判讀{'、'.join(unreadable_cam)}方向{config.UNREADABLE}；"
                   f"縣市科技執法資料於路口 {fac.enforcement_radius_m} 公尺內{listed}")
    return out
