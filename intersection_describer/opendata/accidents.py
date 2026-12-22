"""警政署 A1／A2 交通事故資料：匯入本機 SQLite 與路口周邊統計。

原始資料一列為一位當事者；匯入時以「日期＋時間＋經緯度＋地點」合併為一筆案件。
統計結果只呈現件數與人數，不做任何評估。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from .. import config
from ..osm import angle_diff, bearing_deg, haversine_m
from . import datagov
from .models import AccidentStats, CountItem, SourceInfo

log = logging.getLogger(__name__)

# 資料集代號 → data.gov.tw 資料集 ID
DATASETS = {
    "a1": "12818",      # 即時交通事故資料(A1類)，當年度
    "a2": "13139",      # 即時交通事故資料(A2類)，當年度每月 ZIP
    "114": "177136",    # 114 年傷亡道路交通事故資料（A1＋A2）
}
DEFAULT_DATASETS = ("a1", "a2", "114")
PROVIDER = "內政部警政署"

TIME_BANDS = ((0, 6, "00:00–05:59"), (6, 9, "06:00–08:59"), (9, 16, "09:00–15:59"),
              (16, 19, "16:00–18:59"), (19, 24, "19:00–23:59"))

_CASUALTY_RE = re.compile(r"死亡\s*(\d+)\s*[;；]\s*受傷\s*(\d+)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accidents (
    case_key TEXT PRIMARY KEY,
    year INTEGER, date TEXT, time TEXT, hour INTEGER,
    class TEXT, location TEXT, lat REAL, lng REAL,
    light TEXT, road_type TEXT, position TEXT,
    accident_type TEXT, accident_subtype TEXT, cause TEXT,
    deaths INTEGER, injuries INTEGER, vehicles TEXT, dataset TEXT
);
CREATE INDEX IF NOT EXISTS idx_accidents_lat_lng ON accidents(lat, lng);
CREATE TABLE IF NOT EXISTS datasets (
    key TEXT PRIMARY KEY, dataset_id TEXT, title TEXT, synced_at TEXT,
    cases INTEGER, date_from TEXT, date_to TEXT
);
"""


def db_path() -> Path:
    return config.DATA_DIR / "opendata.sqlite"


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


# --- 解析 ---


@dataclass
class Case:
    case_key: str
    year: int
    date: str
    time: str
    hour: int | None
    cls: str
    location: str
    lat: float
    lng: float
    light: str
    road_type: str
    position: str
    accident_type: str
    accident_subtype: str
    cause: str
    deaths: int
    injuries: int
    vehicles: list[str]

    def row(self, dataset: str) -> tuple:
        return (self.case_key, self.year, self.date, self.time, self.hour, self.cls, self.location,
                self.lat, self.lng, self.light, self.road_type, self.position, self.accident_type,
                self.accident_subtype, self.cause, self.deaths, self.injuries,
                json.dumps(self.vehicles, ensure_ascii=False), dataset)


def _float(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def _case_from_row(row: dict[str, str]) -> Case | None:
    lat, lng = _float(row.get("緯度")), _float(row.get("經度"))
    date = (row.get("發生日期") or "").strip()
    if lat is None or lng is None or not date:
        return None
    time = (row.get("發生時間") or "").strip().zfill(6)
    location = (row.get("發生地點") or "").strip()
    year = int(row.get("發生年度") or date[:4] or 0)
    if 0 < year < 1911:
        year += 1911
    deaths = injuries = 0
    if m := _CASUALTY_RE.search(row.get("死亡受傷人數") or ""):
        deaths, injuries = int(m.group(1)), int(m.group(2))
    return Case(
        case_key=f"{date}|{time}|{lng:.6f}|{lat:.6f}|{location}",
        year=year, date=date, time=time, hour=int(time[:2]) if time[:2].isdigit() else None,
        cls=(row.get("事故類別名稱") or "").strip(), location=location, lat=lat, lng=lng,
        light=(row.get("光線名稱") or "").strip(),
        road_type=(row.get("道路型態子類別名稱") or row.get("道路型態大類別名稱") or "").strip(),
        position=(row.get("事故位置子類別名稱") or row.get("事故位置大類別名稱") or "").strip(),
        accident_type=(row.get("事故類型及型態大類別名稱") or "").strip(),
        accident_subtype=(row.get("事故類型及型態子類別名稱") or "").strip(),
        cause=(row.get("肇因研判子類別名稱-主要") or "").strip(),
        deaths=deaths, injuries=injuries, vehicles=[],
    )


def parse_cases(rows: Iterable[dict[str, str]]) -> Iterator[Case]:
    """將當事者逐列資料合併為案件；同一案件的各列在原始檔案中相鄰。"""
    current: Case | None = None
    for row in rows:
        case = _case_from_row(row)
        if case is None:
            continue
        if current is None or case.case_key != current.case_key:
            if current is not None:
                yield current
            current = case
        vehicle = (row.get("當事者區分-類別-大類別名稱-車種") or "").strip()
        if vehicle:
            current.vehicles.append(vehicle)
    if current is not None:
        yield current


def _csv_rows(stream: io.BufferedIOBase) -> Iterator[dict[str, str]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
    reader = csv.DictReader(text)
    if not reader.fieldnames or "發生日期" not in reader.fieldnames:
        return
    yield from reader


def iter_file_rows(path: Path) -> Iterator[dict[str, str]]:
    """讀取 CSV 或 ZIP（ZIP 內含 manifest 等說明檔，只讀有「發生日期」欄的 CSV）。"""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.lower().endswith(".csv"):
                    with zf.open(name) as fh:
                        yield from _csv_rows(fh)
    else:
        with path.open("rb") as fh:
            yield from _csv_rows(fh)


# --- 匯入 ---


def import_file(conn: sqlite3.Connection, path: Path, dataset_key: str) -> int:
    count = 0
    batch: list[tuple] = []
    for case in parse_cases(iter_file_rows(path)):
        batch.append(case.row(dataset_key))
        if len(batch) >= 5000:
            conn.executemany(f"INSERT OR REPLACE INTO accidents VALUES ({','.join('?' * 19)})", batch)
            count += len(batch)
            batch.clear()
    if batch:
        conn.executemany(f"INSERT OR REPLACE INTO accidents VALUES ({','.join('?' * 19)})", batch)
        count += len(batch)
    conn.commit()
    return count


async def sync(client: httpx.AsyncClient, keys: Sequence[str] = DEFAULT_DATASETS,
               extra_dataset_ids: Sequence[str] = (), conn: sqlite3.Connection | None = None) -> list[dict]:
    """下載並匯入事故資料集；回傳各資料集匯入摘要。"""
    conn = conn or connect()
    targets = [(k, DATASETS[k]) for k in keys] + [(f"ds{d}", d) for d in extra_dataset_ids]
    download_dir = config.DATA_DIR / "downloads"
    results = []
    for key, dataset_id in targets:
        dataset = await datagov.get_dataset(client, dataset_id)
        log.info("匯入事故資料：%s（%d 個檔案）", dataset.title, len(dataset.resources))
        conn.execute("DELETE FROM accidents WHERE dataset = ?", (key,))
        cases = 0
        for i, res in enumerate(dataset.resources, start=1):
            if res.format not in ("CSV", "ZIP"):
                continue
            path = download_dir / f"{dataset_id}_{i}.{res.format.lower()}"
            await datagov.download(client, res.url, path, what=f"{dataset.title}／{res.description}")
            n = import_file(conn, path, key)
            log.info("  %s：%d 件", res.description, n)
            cases += n
            path.unlink(missing_ok=True)
        date_from, date_to = conn.execute(
            "SELECT MIN(date), MAX(date) FROM accidents WHERE dataset = ?", (key,)).fetchone()
        synced_at = datetime.now().astimezone().isoformat(timespec="seconds")
        conn.execute("INSERT OR REPLACE INTO datasets VALUES (?,?,?,?,?,?,?)",
                     (key, dataset_id, dataset.title, synced_at, cases, date_from, date_to))
        conn.commit()
        results.append({"key": key, "dataset_id": dataset_id, "title": dataset.title, "cases": cases,
                        "date_from": date_from, "date_to": date_to, "synced_at": synced_at})
    return results


def status(conn: sqlite3.Connection | None = None) -> list[dict]:
    path = db_path()
    if conn is None and not path.exists():
        return []
    conn = conn or connect()
    rows = conn.execute("SELECT key, dataset_id, title, synced_at, cases, date_from, date_to FROM datasets").fetchall()
    keys = ("key", "dataset_id", "title", "synced_at", "cases", "date_from", "date_to")
    return [dict(zip(keys, r)) for r in rows]


# --- 查詢 ---


def _time_band(hour: int | None) -> str:
    if hour is None:
        return "不明"
    for start, end, label in TIME_BANDS:
        if start <= hour < end:
            return label
    return "不明"


def _counts(counter: Counter, limit: int | None = None) -> list[CountItem]:
    return [CountItem(label=k or "不明", count=v) for k, v in counter.most_common(limit)]


def _date_text(d: str | None) -> str | None:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if d and len(d) == 8 else d


def query(lat: float, lng: float, *, radius_m: int = config.ACCIDENT_RADIUS_M,
          years: Sequence[int] | None = None, legs: Sequence[tuple[float, str]] = (),
          conn: sqlite3.Connection | None = None) -> AccidentStats:
    """統計 (lat, lng) 半徑 radius_m 內的事故；legs 為 (路段方位角, 標籤)，用來依路段分配件數。"""
    if conn is None and not db_path().exists():
        return AccidentStats(available=False,
                             note="尚未匯入事故資料，請先執行：python -m intersection_describer.opendata sync accidents")
    conn = conn or connect()
    synced = status(conn)
    if not synced:
        return AccidentStats(available=False,
                             note="尚未匯入事故資料，請先執行：python -m intersection_describer.opendata sync accidents")

    dlat = radius_m / 111_320
    dlng = radius_m / (111_320 * max(math.cos(math.radians(lat)), 0.01))
    sql = ("SELECT year, date, hour, class, lat, lng, light, accident_type, accident_subtype, cause, "
           "deaths, injuries, vehicles FROM accidents WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?")
    params: list = [lat - dlat, lat + dlat, lng - dlng, lng + dlng]
    if years:
        sql += f" AND year IN ({','.join('?' * len(years))})"
        params += list(years)

    stats = AccidentStats(available=True, radius_m=radius_m)
    c_year, c_leg, c_type, c_cause, c_vehicle, c_light, c_band = (Counter() for _ in range(7))
    dates: list[str] = []
    for (year, date, hour, cls, a_lat, a_lng, light, a_type, a_sub, cause,
         deaths, injuries, vehicles) in conn.execute(sql, params):
        distance = haversine_m(lat, lng, a_lat, a_lng)
        if distance > radius_m:
            continue
        stats.total += 1
        stats.a1 += cls == "A1"
        stats.a2 += cls == "A2"
        stats.deaths += deaths or 0
        stats.injuries += injuries or 0
        dates.append(date)
        c_year[str(year)] += 1
        c_type[f"{a_type}／{a_sub}" if a_sub else a_type] += 1
        c_cause[cause] += 1
        c_light[light] += 1
        c_band[_time_band(hour)] += 1
        for v in set(json.loads(vehicles or "[]")):
            c_vehicle[v] += 1
        if legs:
            c_leg[_leg_label(lat, lng, a_lat, a_lng, distance, legs)] += 1

    if dates:
        stats.date_from, stats.date_to = _date_text(min(dates)), _date_text(max(dates))
    stats.by_year = sorted(_counts(c_year), key=lambda c: c.label)
    stats.by_leg = _counts(c_leg)
    stats.by_type = _counts(c_type, 8)
    stats.by_cause = _counts(c_cause, 8)
    stats.by_vehicle = _counts(c_vehicle)
    stats.by_light = _counts(c_light)
    stats.by_time_band = [CountItem(label=label, count=c_band[label]) for *_, label in TIME_BANDS if c_band[label]]
    stats.sources = [
        SourceInfo(name=s["title"], provider=PROVIDER, dataset_id=s["dataset_id"],
                   url=f"https://data.gov.tw/dataset/{s['dataset_id']}",
                   data_time=f"{_date_text(s['date_from'])}～{_date_text(s['date_to'])}（匯入 {s['synced_at'][:10]}）")
        for s in synced
    ]
    if not stats.total:
        stats.note = f"半徑 {radius_m} 公尺內於已匯入資料期間無事故紀錄"
    return stats


def _leg_label(lat: float, lng: float, a_lat: float, a_lng: float, distance: float,
               legs: Sequence[tuple[float, str]]) -> str:
    if distance <= config.ACCIDENT_IN_JUNCTION_M:
        return "路口範圍內"
    bearing = bearing_deg(lat, lng, a_lat, a_lng)
    dev, label = min((angle_diff(bearing, b), label) for b, label in legs)
    return label if dev <= config.ACCIDENT_LEG_MAX_DEV_DEG else "其他（不在各路段方位上）"
