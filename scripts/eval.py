"""評測：重跑（或讀取既有）路口結果，統計「無法判讀」件數、公開資料不一致、耗時與 token 用量。

用法：
  python scripts/eval.py --label baseline                  # 重跑預設 6 個路口（views=full）
  python scripts/eval.py --label detail --views detail
  python scripts/eval.py --label old --from-results runs   # 只讀既有 result.json，不呼叫 API
輸出 eval/<label>/summary.csv（每路口一列）與 eval/<label>/fields.csv（各欄位無法判讀次數）。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from intersection_describer import cache, config, report  # noqa: E402
from intersection_describer.pipeline import run_pipeline  # noqa: E402
from intersection_describer.schemas import RunResult  # noqa: E402

DEFAULT_INTERSECTIONS = (
    "高雄市四維三路與林森二路路口",
    "台北市忠孝東路與復興南路口",
    "台中市臺灣大道與文心路口",
    "新竹市光復路與建功路口",
    "台南市中華東路與東門路口",
    "新北市板橋區文化路與民生路口",
)

SUMMARY_FIELDS = ("name", "views", "directions", "failed", "unreadable_total", "unreadable_per_direction",
                  "poor_or_partial_views", "inconsistencies", "opendata_discrepancies", "accidents_total",
                  "seconds", "gemini_calls", "prompt_tokens", "output_tokens", "total_tokens")


def _slug(name: str) -> str:
    return re.sub(r"[\\/:*?\"<>|\s]+", "_", name)[:40]


def metrics(result: RunResult) -> tuple[dict, Counter]:
    described = [d for d in result.directions if d.description is not None]
    fields: Counter = Counter()
    for d in described:
        for u in d.description.uncertainties:
            fields[u.field.value] += 1
    total = sum(fields.values())
    od = result.opendata
    row = {
        "name": result.geocode.query,
        "views": result.views_mode,
        "directions": len(result.directions),
        "failed": len(result.directions) - len(described),
        "unreadable_total": total,
        "unreadable_per_direction": round(total / len(described), 2) if described else "",
        "poor_or_partial_views": sum(d.description.view_quality.rating.value != "clear" for d in described),
        "inconsistencies": len(result.summary.inconsistencies) if result.summary else "",
        "opendata_discrepancies": len(od.discrepancies) if od else "",
        "accidents_total": od.accidents.total if od and od.accidents and od.accidents.available else "",
        "seconds": round(sum(result.timings_s.values()), 1) if result.timings_s else "",
        "gemini_calls": result.token_usage.get("calls", ""),
        "prompt_tokens": result.token_usage.get("prompt_tokens", ""),
        "output_tokens": result.token_usage.get("output_tokens", ""),
        "total_tokens": result.token_usage.get("total_tokens", ""),
    }
    return row, fields


async def _run_all(names: list[str], views: str, out: Path) -> list[RunResult]:
    settings = config.load_settings()
    results = []
    for name in names:
        started = time.perf_counter()
        try:
            result = await run_pipeline(name, settings, views=views)
        except config.DescriberError as exc:
            print(f"[失敗] {name}：{exc}", file=sys.stderr)
            continue
        target = out / _slug(name)
        report.write_json(result, target / "result.json")
        report.write_markdown(result, target / "report.md")
        print(f"[完成] {name}（{time.perf_counter() - started:.0f} 秒）")
        results.append(result)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", required=True, help="本次評測名稱（輸出到 eval/<label>/）")
    parser.add_argument("--views", choices=config.VIEW_MODES, default="full")
    parser.add_argument("--names", nargs="*", default=list(DEFAULT_INTERSECTIONS))
    parser.add_argument("--from-results", type=Path, default=None,
                        help="不重跑，改讀此目錄下各子目錄的 result.json")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    out = Path("eval") / args.label
    if args.from_results:
        results = [RunResult.model_validate_json(p.read_text(encoding="utf-8"))
                   for p in sorted(args.from_results.glob("*/result.json"))]
    else:
        try:
            config.setup_logging(False, config.load_settings().secrets, log_file=out / "eval.log")
        except config.ConfigError as exc:
            print(f"錯誤：{exc}", file=sys.stderr)
            return 2
        cache.configure(enabled=True)
        results = asyncio.run(_run_all(args.names, args.views, out))

    out.mkdir(parents=True, exist_ok=True)
    rows, field_counts = [], Counter()
    for result in results:
        row, fields = metrics(result)
        rows.append(row)
        field_counts.update(fields)
    with (out / "summary.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    with (out / "fields.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["field", "count"])
        writer.writerows(field_counts.most_common())

    total = sum(r["unreadable_total"] for r in rows)
    dirs = sum(r["directions"] - r["failed"] for r in rows)
    print(f"{len(rows)} 個路口、{dirs} 個方向：無法判讀共 {total} 項（平均每方向 {total / dirs if dirs else 0:.2f}）")
    print("最常無法判讀：" + "、".join(f"{k} {v}" for k, v in field_counts.most_common(6)))
    print(f"輸出：{out / 'summary.csv'}、{out / 'fields.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
