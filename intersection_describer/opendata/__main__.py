"""公開資料管理：python -m intersection_describer.opendata {sync,status,query} ..."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .. import cache, config
from ..http_utils import make_client
from . import accidents, city_signals


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m intersection_describer.opendata",
                                     description="下載／匯入台灣公開交通資料")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="下載並匯入資料")
    sync.add_argument("target", choices=["accidents", "city"], help="accidents＝警政署 A1/A2；city＝縣市號誌與科技執法")
    sync.add_argument("--datasets", default=",".join(accidents.DEFAULT_DATASETS),
                      help=f"事故資料集代號，逗號分隔（可用：{', '.join(accidents.DATASETS)}）")
    sync.add_argument("--years", default=None,
                      help="以民國年指定年度資料集（如 114），會與 --datasets 合併；a1/a2 為當年度即時資料")
    sync.add_argument("--dataset-id", action="append", default=[],
                      help="額外的 data.gov.tw 事故資料集 ID（欄位格式須與 A1/A2 相同）")

    sub.add_parser("status", help="顯示已匯入資料")

    query = sub.add_parser("query", help="查詢座標周邊事故統計")
    query.add_argument("lat", type=float)
    query.add_argument("lng", type=float)
    query.add_argument("--radius", type=int, default=config.ACCIDENT_RADIUS_M)
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


async def _sync(args: argparse.Namespace) -> int:
    async with make_client() as http:
        if args.target == "accidents":
            keys = [k.strip() for k in args.datasets.split(",") if k.strip()]
            if args.years:
                keys += [y.strip() for y in args.years.split(",") if y.strip()]
            unknown = [k for k in keys if k not in accidents.DATASETS]
            if unknown:
                print(f"錯誤：未登錄的資料集代號 {unknown}；可用 {list(accidents.DATASETS)}，"
                      "或以 --dataset-id 指定 data.gov.tw 資料集 ID", file=sys.stderr)
                return 2
            results = await accidents.sync(http, list(dict.fromkeys(keys)), args.dataset_id)
            for r in results:
                print(f"{r['title']}：{r['cases']} 件（{r['date_from']}～{r['date_to']}）")
        else:
            cache.configure(enabled=True)
            for source in city_signals.SOURCES:
                records, _ = await city_signals.load_records(http, source)
                print(f"{source.name}：{len(records)} 筆")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    config.setup_logging(args.verbose)
    try:
        if args.command == "sync":
            return asyncio.run(_sync(args))
        if args.command == "status":
            rows = accidents.status()
            if not rows:
                print("尚未匯入事故資料")
            for r in rows:
                print(f"[{r['key']}] {r['title']}：{r['cases']} 件，{r['date_from']}～{r['date_to']}，匯入於 {r['synced_at']}")
            for city, names in city_signals.supported_cities().items():
                print(f"{city}：{'、'.join(names)}（查詢時自動下載，快取 7 天）")
            return 0
        stats = accidents.query(args.lat, args.lng, radius_m=args.radius)
        print(json.dumps(stats.model_dump(), ensure_ascii=False, indent=2))
        return 0
    except config.DescriberError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
