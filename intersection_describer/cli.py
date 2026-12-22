"""命令列介面：python -m intersection_describer "<路口名稱>" ..."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from . import cache, config, report
from .pipeline import PlannedDirection, PlannedView, plan_directions, run_pipeline  # noqa: F401
from .schemas import RunResult

log = logging.getLogger("intersection_describer")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m intersection_describer",
        description="輸入台灣路口名稱，取得各進場方向 Google 街景並以 Gemini 產生現況描述報告。",
    )
    parser.add_argument("name", help="路口名稱，例：高雄市四維三路與林森二路路口")
    parser.add_argument("--headings", choices=["auto", "4", "8"], default="auto",
                        help="auto＝依 OSM 路段方位（預設）；4／8＝固定方位")
    parser.add_argument("--pick", type=int, default=None, metavar="N",
                        help="Geocoding 有多個候選、或結果不是路口時，指定／確認採用第 N 筆（1 起算）")
    parser.add_argument("--out", type=Path, default=Path("./output"), help="輸出目錄（預設 ./output）")
    parser.add_argument("--views", choices=config.VIEW_MODES, default="full",
                        help="full＝路口中心朝外＋進場視角＋號誌特寫（預設）；center＝只用路口中心朝外一張；"
                             "detail＝full 再加兩張號誌細部特寫（Gemini 成本較高）")
    parser.add_argument("--save-images", action="store_true",
                        help="另存街景影像（預設不存，請留意 Google Maps Platform 內容快取限制）")
    parser.add_argument("--no-opendata", action="store_true",
                        help="不查詢公開資料（事故、號誌、科技執法、TDX 車輛偵測器與 CCTV）")
    parser.add_argument("--no-cache", action="store_true", help="不使用 Geocoding／Overpass／開放資料磁碟快取")
    parser.add_argument("-v", "--verbose", action="store_true", help="輸出除錯 log")
    return parser


async def run(args: argparse.Namespace, settings: config.Settings) -> RunResult:
    return await run_pipeline(
        args.name, settings, pick=args.pick, headings=args.headings, views=args.views,
        save_images_dir=args.out if args.save_images else None,
        include_opendata=not args.no_opendata,
    )


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)

    try:
        settings = config.load_settings()
    except config.ConfigError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2

    config.setup_logging(args.verbose, settings.secrets, log_file=args.out / "run.log")
    cache.configure(enabled=not args.no_cache)
    log.info("開始處理：%s（模型 %s，方向模式 %s，視角 %s）", args.name, settings.gemini_model,
             args.headings, args.views)

    try:
        result = asyncio.run(run(args, settings))
    except config.DescriberError as exc:
        log.debug("處理中止：%s", type(exc).__name__)
        print(f"\n錯誤：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中斷", file=sys.stderr)
        return 130

    report.write_json(result, args.out / "result.json")
    report.write_markdown(result, args.out / "report.md")
    failed = sum(1 for d in result.directions if d.description is None)
    print(f"完成：{len(result.directions)} 個方向（失敗 {failed}），報告位於 {args.out / 'report.md'}")
    return 0 if failed == 0 else 3
