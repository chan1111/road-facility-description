"""intersection-describer：端到端路口街景現況描述（需 GEMINI_API_KEY、GOOGLE_MAPS_API_KEY；TDX 選用）。

一次描述約需 1.5–4 分鐘，過程以 MCP progress 通知回報。
啟動：python -m intersection_describer.mcp.describer
"""

import json
import re
from datetime import datetime
from pathlib import Path

from .. import config, geocode, report
from ..pipeline import run_pipeline
from ..schemas import RunResult
from .common import Context, ToolError, create_server, http_of, load, safe_tool, setup

server = create_server(
    "intersection-describer",
    "輸入台灣路口名稱，取得各進場方向 Google 街景並以 Gemini 產生繁體中文現況描述報告（號誌、標線、標誌、"
    "進出車道、快慢分隔、寬度推估），並附公開資料（事故、號誌、科技執法、VD／CCTV）參照。"
    "報告只描述現況，不評判缺失、不提改善建議。名稱有多個候選時會回傳候選清單，請讓使用者選擇後以 pick 重新呼叫。",
)

_latest: dict[str, str] = {}


def _runs_dir() -> Path:
    return config.DATA_DIR / "runs"


def _slug(name: str) -> str:
    return re.sub(r"[\\/:*?\"<>|\s]+", "_", name)[:40]


def _summary(result: RunResult, out_dir: Path) -> dict:
    unreadable = {d.compass: len(d.description.uncertainties) if d.description else None for d in result.directions}
    od = result.opendata
    return {
        "status": "ok",
        "report_path": str(out_dir / "report.md"),
        "result_path": str(out_dir / "result.json"),
        "address": result.geocode.formatted_address,
        "overview": result.summary.overview if result.summary else None,
        "approaches": [a.model_dump() for a in result.summary.approaches] if result.summary else [],
        "unreadable_per_direction": unreadable,
        "failed_directions": [d.compass for d in result.directions if d.description is None],
        "opendata_discrepancies": od.discrepancies if od else [],
        "accidents_total": od.accidents.total if od and od.accidents and od.accidents.available else None,
        "warnings": result.warnings,
        "timings_s": result.timings_s,
        "token_usage": result.token_usage,
    }


@server.tool()
@safe_tool
async def describe_intersection(name: str, ctx: Context, pick: int | None = None, headings: str = "auto",
                                views: str = "full", include_opendata: bool = True,
                                out_dir: str | None = None) -> dict:
    """描述台灣路口現況並輸出 report.md／result.json，回傳摘要與報告路徑。

    headings：auto（依 OSM 路段方位）／4／8；views：full（預設）／center（最省）／detail（多兩張號誌特寫，成本較高）。
    out_dir 未指定時存於 data/runs/<路口>_<時間>/。不儲存街景影像。
    """
    if headings not in ("auto", "4", "8"):
        raise ToolError("headings 需為 auto、4 或 8")
    if views not in config.VIEW_MODES:
        raise ToolError(f"views 需為 {'、'.join(config.VIEW_MODES)} 其中之一")
    settings = load(["maps", "gemini"])

    async def progress(step: int, total: int, message: str) -> None:
        await ctx.report_progress(step, total, message)

    try:
        result = await run_pipeline(name, settings, pick=pick, headings=headings, views=views,
                                    include_opendata=include_opendata, progress=progress, http=http_of(ctx))
    except geocode.AmbiguousLocationError as exc:
        return {"status": "ambiguous", "message": str(exc),
                "candidates": [c.to_dict() for c in exc.candidates]}
    except geocode.ImpreciseLocationError as exc:
        return {"status": "imprecise", "message": str(exc)}

    target = Path(out_dir) if out_dir else _runs_dir() / f"{_slug(name)}_{datetime.now():%Y%m%d_%H%M%S}"
    report.write_json(result, target / "result.json")
    report.write_markdown(result, target / "report.md")
    _latest["result_path"] = str(target / "result.json")
    return _summary(result, target)


@server.tool()
@safe_tool
async def render_report(result_path: str) -> str:
    """由既有的 result.json 重新產生繁體中文 report.md 內容（Markdown 文字），不重新呼叫任何 API。"""
    path = Path(result_path)
    if not path.is_file():
        raise ToolError(f"找不到 {path}")
    result = RunResult.model_validate_json(path.read_text(encoding="utf-8"))
    return report.render_markdown(result)


@server.resource("result://latest", mime_type="application/json",
                 description="本次 server 執行期間最近一次 describe_intersection 的 result.json")
def latest_result() -> str:
    path = _latest.get("result_path")
    if not path or not Path(path).is_file():
        return json.dumps({"status": "empty", "message": "尚未執行 describe_intersection"}, ensure_ascii=False)
    return Path(path).read_text(encoding="utf-8")


def main() -> None:
    setup()
    server.run()


if __name__ == "__main__":
    main()
