"""輸出 result.json 與繁體中文 report.md。"""

from __future__ import annotations

import logging
from pathlib import Path

from . import config
from .geocode import LOCATION_TYPE_LABELS
from .opendata.models import CountItem, OpenDataReport
from .schemas import (
    CONFIDENCE_LABELS,
    FIELD_LABELS,
    SECTION_LABELS,
    VIEW_KIND_LABELS,
    VIEW_QUALITY_LABELS,
    DirectionResult,
    RunResult,
    ViewInfo,
)

log = logging.getLogger(__name__)

SECTION_TITLES = (
    "一、路口基本資料",
    "二、路口整體概述",
    "三、各方向詳述",
    "四、無法判讀與需現地確認事項",
    "五、資料來源與參數",
)
APPENDIX_TITLE = "附錄：公開資料參照"


def write_json(result: RunResult, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    log.info("已輸出 %s", path)


def write_markdown(result: RunResult, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(result), encoding="utf-8")
    log.info("已輸出 %s", path)


def _cell(text: object) -> str:
    return str(text if text not in (None, "") else "—").replace("|", "\\|").replace("\n", "<br>")


def _direction_title(d: DirectionResult) -> str:
    road = f"，{d.road_name}" if d.road_name else ""
    return f"{d.compass}向（heading {d.heading:.0f}°{road}）"


def _sorted(directions: list[DirectionResult]) -> list[DirectionResult]:
    return sorted(directions, key=lambda d: d.heading % 360)


def _pano_date_text(result: RunResult) -> str:
    dates = sorted({d for d in [result.streetview.date, *(x.pano_date for x in result.directions)] if d})
    return "、".join(dates) if dates else "未知"


def render_markdown(result: RunResult) -> str:
    out: list[str] = []
    g, sv = result.geocode, result.streetview
    directions = _sorted(result.directions)

    out.append(f"# 路口街景現況描述報告：{g.query}\n")
    out.append("> 本報告為依 Google 街景影像所做之**現況描述**，僅記錄影像中可見之事實，"
               "不含缺失評判與改善建議。\n")

    # 一、基本資料
    out.append(f"## {SECTION_TITLES[0]}\n")
    out.append("| 項目 | 內容 |\n|---|---|")
    rows = [
        ("查詢名稱", g.query),
        ("Geocoding 地址", g.formatted_address),
        ("Geocoding 座標", f"{g.lat:.6f}, {g.lng:.6f}"),
        ("Geocoding 精確度", LOCATION_TYPE_LABELS.get(g.location_type, g.location_type)
         + ("；部分比對" if g.partial_match else "")),
    ]
    if result.osm_intersection:
        oi = result.osm_intersection
        rows.append(("路口中心（OSM）", f"{oi['center_lat']:.6f}, {oi['center_lng']:.6f}"))
    rows += [
        ("街景位置", f"{sv.lat:.6f}, {sv.lng:.6f}（查詢半徑 {sv.radius_used}m）"),
        ("街景拍攝日期", _pano_date_text(result)),
        ("進場方向數", f"{len(directions)}（方向來源：{_heading_source_text(result)}）"),
    ]
    out += [f"| {_cell(k)} | {_cell(v)} |" for k, v in rows]
    out.append("")
    out.append(f"> 注意：街景拍攝於 {_pano_date_text(result)}，可能與路口現況有落差，"
               "重要事項請以現地調查為準。\n")

    # 二、整體概述
    out.append(f"## {SECTION_TITLES[1]}\n")
    if result.summary:
        s = result.summary
        out.append(s.overview + "\n")
        if s.approaches:
            out.append("**各方向進出車道一覽**（寬度皆為依影像比例推估，僅供參考）\n")
            out.append("| 方向 | 道路 | 進場車道 | 出口車道 | 快慢車道分隔 | 中央分隔 | 車道寬度 |")
            out.append("|---|---|---|---|---|---|---|")
            for a in s.approaches:
                out.append(f"| {_cell(a.direction)} | {_cell(a.road_name)} | {_cell(a.approach_lanes)} | "
                           f"{_cell(a.exit_lanes)} | {_cell(a.fast_slow_separation)} | {_cell(a.median)} | "
                           f"{_cell(a.lane_width)} |")
            out.append("")
        out.append(f"- 路口型態：{s.intersection_type}")
        out.append(f"- 號誌設置概況：{s.signal_control}")
        if s.key_features:
            out.append("- 主要設施：")
            out += [f"  - {f}" for f in s.key_features]
        out.append(f"- 彙整信心：{CONFIDENCE_LABELS[s.confidence.value]}\n")
    else:
        out.append(f"（彙整失敗：{result.summary_error or '未知原因'}；請參閱各方向詳述。）\n")

    # 三、各方向詳述
    out.append(f"## {SECTION_TITLES[2]}\n")
    for d in directions:
        out += _render_direction(d)

    # 四、無法判讀與需現地確認
    out.append(f"## {SECTION_TITLES[3]}\n")
    out += _render_uncertainties(result, directions)

    # 五、資料來源與參數
    out.append(f"## {SECTION_TITLES[4]}\n")
    out.append("| 方向 | 視角 | heading | 道路名稱 | pano_id | 拍攝日期 | fov | pitch | 影像尺寸 | 街景連結 |")
    out.append("|---|---|---|---|---|---|---|---|---|---|")
    for d in directions:
        for v in _views(d):
            out.append(f"| {_cell(d.compass)} | {VIEW_KIND_LABELS.get(v.kind, v.kind)} | {v.heading:.1f}° | "
                       f"{_cell(d.road_name)} | `{v.pano_id}` | {_cell(v.pano_date)} | {v.fov} | {v.pitch} | "
                       f"{v.size} | [開啟]({v.viewer_url}) |")
    out.append("")
    out.append(f"- 模型：`{result.model}`")
    out.append(f"- 產生時間：{result.generated_at}")
    out.append(f"- 方向模式：`{result.headings_mode}`（{_heading_source_text(result)}）")
    out.append("- 資料來源：Google Geocoding API、Google Street View Static API"
               + (f"（{sv.copyright}）" if sv.copyright else "")
               + "；路口方位：© OpenStreetMap contributors（ODbL）")
    out.append("- 視角定義：「路口中心朝外」自路口中央朝該路段看（出口車道、分隔島、路口幾何）；"
               "「進場視角」自該路段上游面向路口（駕駛人視角：進場車道、箭頭、停止線、號誌）；"
               "「進場號誌特寫」為同一位置的窄視角仰拍；「號誌細部特寫（左／右）」為 detail 模式額外的"
               f"更窄視角（fov {config.DETAIL_FOV}°、仰角 {config.DETAIL_PITCH}°）。")
    out.append("- 寬度皆為 Gemini 依影像中參考物（車道線段、車輛）比例推估，非實測值。")
    out.append("- 「OSM 車道標籤」取自 OpenStreetMap 社群編輯資料，未經影像驗證，僅供對照。")
    if result.opendata is not None:
        out.append("- 公開資料：詳見「附錄：公開資料參照」，各資料集來源、資料時間與授權列於附錄末。")
    if result.warnings:
        out.append("- 執行警告：")
        out += [f"  - {w}" for w in result.warnings]
    out.append("")

    if result.opendata is not None:
        out += _render_opendata(result.opendata)
    return "\n".join(out)


def _count_text(items: list[CountItem], unit: str = "件") -> str:
    return "、".join(f"{c.label} {c.count} {unit}" for c in items) if items else "—"


def _render_opendata(od: OpenDataReport) -> list[str]:
    out = [f"## {APPENDIX_TITLE}\n",
           "> 以下為政府開放資料彙整，僅呈現資料內容與數字，非評估結論；"
           "資料期間與更新時間依各來源，可能與街景拍攝時間不同。\n"]

    out.append("### 交通事故（警政署 A1／A2 類）\n")
    acc = od.accidents
    if acc is None:
        out.append("- 未查詢\n")
    elif not acc.available:
        out.append(f"- {acc.note}\n")
    else:
        out.append(f"- 統計範圍：路口中心半徑 {acc.radius_m} 公尺；事故期間 {acc.date_from or '—'}～{acc.date_to or '—'}")
        out.append(f"- 事故件數：{acc.total} 件（A1 {acc.a1} 件、A2 {acc.a2} 件）；死亡 {acc.deaths} 人、受傷 {acc.injuries} 人")
        if acc.note:
            out.append(f"- {acc.note}")
        out.append("")
        if acc.total:
            out.append("| 分類 | 件數 |\n|---|---|")
            for label, items in (("年度", acc.by_year), ("所在路段（依事故點方位）", acc.by_leg),
                                 ("事故類型", acc.by_type), ("當事者車種（每案計一次）", acc.by_vehicle),
                                 ("時段", acc.by_time_band), ("光線", acc.by_light), ("主要肇因（警方研判）", acc.by_cause)):
                out.append(f"| {label} | {_cell(_count_text(items))} |")
            out.append("")
            out.append("所在路段以事故座標相對路口中心的方位判定；距中心 "
                       f"{config.ACCIDENT_IN_JUNCTION_M} 公尺內歸為「路口範圍內」。事故座標為警方紀錄位置，可能有誤差。\n")

    out.append("### 號誌位置與科技執法（縣市開放資料）\n")
    fac = od.facilities
    if fac is None:
        out.append("- 未查詢\n")
    else:
        if fac.note:
            out.append(f"- {fac.note}")
        if fac.signals_available:
            if fac.signals:
                out.append(f"- 路口 {fac.signal_radius_m} 公尺內號誌點：" + "；".join(
                    f"{s.name}（{s.district or '—'}，距 {s.distance_m:.0f} 公尺）" for s in fac.signals))
            else:
                out.append(f"- 路口 {fac.signal_radius_m} 公尺內無號誌點資料")
        if fac.enforcement_available:
            if fac.enforcement:
                out.append(f"- 路口 {fac.enforcement_radius_m} 公尺內科技執法設備：\n")
                out.append("| 設置地點 | 種類 | 取締項目 | 測照行向 | 啟用日期 | 距離 |\n|---|---|---|---|---|---|")
                for e in fac.enforcement:
                    out.append(f"| {_cell(e.location)} | {_cell(e.kind)} | {_cell(e.items)} | {_cell(e.direction)} | "
                               f"{_cell(e.since)} | {e.distance_m:.0f} 公尺 |")
            else:
                out.append(f"- 路口 {fac.enforcement_radius_m} 公尺內無科技執法設備資料")
        out.append("")

    out.append("### 車輛偵測器（VD）與 CCTV（TDX）\n")
    tr = od.traffic
    if tr is None:
        out.append("- 未查詢\n")
    elif tr.skipped:
        out.append(f"- 略過：{tr.skipped}\n")
    else:
        out.append(f"- 查詢時間：{tr.retrieved_at}（即時資料，僅代表查詢當下）")
        if tr.vds:
            out.append(f"- 路口 {tr.vd_radius_m} 公尺內車輛偵測器：\n")
            out.append("| VD 代碼 | 道路 | 方向 | 設置位置 | 距離 | 即時（車道：車速 km/h／佔有率 %／流量） | 資料時間 |")
            out.append("|---|---|---|---|---|---|---|")
            for v in tr.vds:
                live = "—"
                if v.live and v.live.lanes:
                    live = "；".join(f"{ln.lane_type or ln.lane_id}：{_num(ln.speed)}／{_num(ln.occupancy)}／{_num(ln.volume)}"
                                    for ln in v.live.lanes)
                out.append(f"| `{v.vd_id}` | {_cell(v.road_name)} | {_cell(v.bearing)} | {_cell(v.location_type)} | "
                           f"{v.distance_m:.0f} 公尺 | {_cell(live)} | "
                           f"{_cell(v.live.collect_time if v.live else None)} |")
        else:
            out.append(f"- 路口 {tr.vd_radius_m} 公尺內無車輛偵測器資料")
        if tr.cctvs:
            out.append(f"\n- 路口 {tr.cctv_radius_m} 公尺內 CCTV（僅列連結，不擷取影像）：\n")
            out.append("| CCTV 代碼 | 道路 | 拍攝地點 | 距離 | 影像 |\n|---|---|---|---|---|")
            for c in tr.cctvs:
                link = f"[串流]({c.stream_url})" if c.stream_url else (f"[快照]({c.image_url})" if c.image_url else "—")
                out.append(f"| `{c.cctv_id}` | {_cell(c.road_name)} | {_cell(c.description)} | {c.distance_m:.0f} 公尺 | {link} |")
        else:
            out.append(f"- 路口 {tr.cctv_radius_m} 公尺內無 CCTV 資料")
        out += [f"- {e}" for e in tr.errors]
        out.append("")

    sources = [s for part in (acc, fac, tr) if part is not None for s in part.sources]
    if sources:
        out.append("### 公開資料來源\n")
        out.append("| 資料集 | 提供機關 | 資料時間 | 授權 |\n|---|---|---|---|")
        for s in sources:
            out.append(f"| [{_cell(s.name)}]({s.url}) | {_cell(s.provider)} | {_cell(s.data_time)} | {_cell(s.license)} |")
        out.append("")
    if od.errors:
        out.append("### 查詢錯誤\n")
        out += [f"- {e}" for e in od.errors]
        out.append("")
    return out


def _num(value: float | int | None) -> str:
    if value is None:
        return "—"
    return f"{value:.0f}" if isinstance(value, float) else str(value)


def _heading_source_text(result: RunResult) -> str:
    sources = {d.heading_source for d in result.directions}
    if sources == {"osm"}:
        return "OpenStreetMap 路段方位"
    if "fallback" in sources:
        return "固定 0/90/180/270（未取得 OSM 路口資料）"
    return "固定方位"


def _views(d: DirectionResult) -> list[ViewInfo]:
    if d.views:
        return d.views
    return [ViewInfo(kind="center_out", pano_id=d.pano_id, pano_date=d.pano_date, lat=0, lng=0,
                     heading=d.heading, fov=d.fov, pitch=d.pitch, size=d.size, viewer_url=d.viewer_url,
                     image_file=d.image_file)]


def _render_direction(d: DirectionResult) -> list[str]:
    out = [f"### {_direction_title(d)}\n"]
    view_text = "；".join(
        f"[{VIEW_KIND_LABELS.get(v.kind, v.kind)}]({v.viewer_url})（{v.pano_date or '日期未知'}）"
        for v in _views(d)
    )
    out.append(f"- 使用影像：{view_text}")
    if d.osm_lanes:
        out.append(f"- OSM 車道標籤（參考，非影像判讀）：{d.osm_lanes}")
    if d.description is None:
        out.append(f"- 判讀失敗：{d.error or '未知原因'}（本方向全部項目視為{config.UNREADABLE}）\n")
        return out

    desc = d.description
    vq = desc.view_quality
    out.append(f"- 畫面品質：{VIEW_QUALITY_LABELS[vq.rating.value]}（{vq.rating.value}）— {vq.description}\n")
    out.append(f"**摘要**（信心：{CONFIDENCE_LABELS[desc.summary.confidence.value]}）：{desc.summary.text}\n")

    for section_name, section_label in SECTION_LABELS.items():
        section = getattr(desc, section_name)
        conf = CONFIDENCE_LABELS[section.confidence.value]
        out.append(f"**{section_label}**（信心：{conf}）\n")
        out.append("| 項目 | 描述 |\n|---|---|")
        if section_name == "signs":
            if not section.items:
                out.append("| 標誌 | 影像中未見標誌 |")
            for item in section.items:
                out.append(f"| {_cell(item.category)} | {_cell(item.content)}（{_cell(item.position)}） |")
            out.append(f"| 補充說明 | {_cell(section.notes)} |")
        else:
            for name, value in section:
                if name == "confidence" or isinstance(value, list):
                    continue
                out.append(f"| {FIELD_LABELS.get(name, name)} | {_cell(value)} |")
        out.append("")
        if section_name == "lanes" and section.approach_lanes:
            out.append("進場車道逐條配置（駕駛人面向路口，由左至右）：\n")
            out.append("| 車道 | 類型 | 動線（導向箭頭） | 寬度（推估） |\n|---|---|---|---|")
            for lane in section.approach_lanes:
                out.append(f"| {_cell(lane.position)} | {_cell(lane.lane_type)} | {_cell(lane.movements)} | "
                           f"{_cell(lane.width_estimate)} |")
            out.append("")
    return out


def _render_uncertainties(result: RunResult, directions: list[DirectionResult]) -> list[str]:
    out: list[str] = []
    any_item = False

    out.append("### 各方向無法判讀項目\n")
    for d in directions:
        if d.description is None:
            out.append(f"- **{_direction_title(d)}**：判讀失敗，全部項目需現地確認（{d.error}）")
            any_item = True
            continue
        if d.description.view_quality.rating.value != "clear":
            out.append(f"- **{_direction_title(d)}**：畫面品質"
                       f"{VIEW_QUALITY_LABELS[d.description.view_quality.rating.value]}"
                       f"（{d.description.view_quality.description}）")
            any_item = True
        for u in d.description.uncertainties:
            out.append(f"- **{_direction_title(d)}**：{u.item}－{config.UNREADABLE}（{u.reason}）")
            any_item = True
    if not any_item:
        out.append("- 無")
    out.append("")

    out.append("### 各方向間不一致之處\n")
    if result.summary and result.summary.inconsistencies:
        for inc in result.summary.inconsistencies:
            out.append(f"- **{inc.topic}**（{'、'.join(inc.directions)}）：{inc.description}")
    elif result.summary:
        out.append("- 無")
    else:
        out.append("- 彙整未完成，無法比對")
    out.append("")

    out.append("### 影像判讀與公開資料不一致\n")
    if result.opendata is None:
        out.append("- 未查詢公開資料")
    elif result.opendata.discrepancies:
        out += [f"- {d}" for d in result.opendata.discrepancies]
    else:
        out.append("- 無（或公開資料未涵蓋本路口）")
    out.append("")
    if result.opendata is not None and result.opendata.supplements:
        out.append("### 無法判讀項目的公開資料參照\n")
        out.append("> 以下為公開資料的紀錄，僅供現地確認參考；影像判讀結果維持「無法判讀」。\n")
        out += [f"- {s}" for s in result.opendata.supplements]
        out.append("")

    out.append("### 需現地確認事項\n")
    items = list(result.summary.field_check_items) if result.summary else []
    items.append("號誌是否於特定時段閃光運作，靜態影像無法判斷，需現地或向號誌管理單位確認")
    items.append("車道與分隔島寬度為影像比例推估，如需精確數值須現地量測")
    items.append(f"街景拍攝日期為 {_pano_date_text(result)}，需確認現況是否已變更")
    out += [f"- {i}" for i in items]
    out.append("")
    return out
