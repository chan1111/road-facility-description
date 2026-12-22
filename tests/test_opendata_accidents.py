import zipfile

import pytest

from intersection_describer import osm
from intersection_describer.opendata import accidents

HEADER = ("發生年度,發生月份,發生日期,發生時間,事故類別名稱,發生地點,光線名稱,道路型態大類別名稱,道路型態子類別名稱,"
          "事故位置子類別名稱,事故類型及型態大類別名稱,事故類型及型態子類別名稱,肇因研判子類別名稱-主要,死亡受傷人數,"
          "當事者順位,當事者區分-類別-大類別名稱-車種,經度,緯度")

LAT, LNG = 22.62, 120.30


def _row(date, time, cls, lat, lng, party, vehicle, casualty="死亡0;受傷1", year="2026",
         a_type="車與車", a_sub="側撞", cause="未注意車前狀態", light="日間自然光線"):
    return ",".join([year, date[4:6], date, time, cls, "高雄市苓雅區某路口", light, "交岔路", "四岔路",
                     "交岔路口內", a_type, a_sub, cause, casualty, str(party), vehicle, f"{lng}", f"{lat}"])


def _csv(tmp_path, rows, name="a.csv"):
    path = tmp_path / name
    path.write_text("\ufeff" + HEADER + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def db(tmp_path):
    north = osm.destination(LAT, LNG, 0, 30)
    east = osm.destination(LAT, LNG, 90, 35)
    rows = [
        # 路口中心：同一案件 2 位當事者
        _row("20260105", "083000", "A2", LAT, LNG, 1, "機車"),
        _row("20260105", "083000", "A2", LAT, LNG, 2, "小客車"),
        # 北側路段
        _row("20260210", "173000", "A1", *north, 1, "機車", casualty="死亡1;受傷0", a_sub="追撞"),
        # 東側路段，114 年（民國年）
        _row("20250301", "220000", "A2", *east, 1, "小客車", year="114", light="夜間(或隧道、地下道、涵洞)有照明"),
        # 範圍外
        _row("20260101", "120000", "A2", LAT + 0.01, LNG, 1, "機車"),
    ]
    conn = accidents.connect(tmp_path / "t.sqlite")
    assert accidents.import_file(conn, _csv(tmp_path, rows), "test") == 4
    conn.execute("INSERT INTO datasets VALUES ('test','0','測試資料','2026-11-23T00:00:00+08:00',4,'20250301','20260210')")
    conn.commit()
    return conn


def test_parse_merges_parties_into_cases(tmp_path):
    rows = [_row("20260105", "083000", "A2", LAT, LNG, 1, "機車"),
            _row("20260105", "083000", "A2", LAT, LNG, 2, "小客車")]
    cases = list(accidents.parse_cases(accidents.iter_file_rows(_csv(tmp_path, rows))))
    assert len(cases) == 1
    assert cases[0].vehicles == ["機車", "小客車"]
    assert (cases[0].deaths, cases[0].injuries, cases[0].hour) == (0, 1, 8)


def test_zip_skips_manifest_files(tmp_path):
    csv_path = _csv(tmp_path, [_row("20260105", "083000", "A2", LAT, LNG, 1, "機車")])
    zip_path = tmp_path / "a.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.csv", "name,schema,description\nfile.csv,schema-file.csv,file\n")
        zf.write(csv_path, "NPA_TMA2_1.csv")
    assert len(list(accidents.parse_cases(accidents.iter_file_rows(zip_path)))) == 1


def test_query_counts_and_legs(db):
    stats = accidents.query(LAT, LNG, radius_m=50, legs=[(0, "北側"), (90, "東側"), (180, "南側")], conn=db)
    assert stats.available
    assert (stats.total, stats.a1, stats.a2, stats.deaths, stats.injuries) == (3, 1, 2, 1, 2)
    assert {c.label: c.count for c in stats.by_leg} == {"路口範圍內": 1, "北側": 1, "東側": 1}
    assert {c.label: c.count for c in stats.by_year} == {"2025": 1, "2026": 2}
    assert {c.label: c.count for c in stats.by_vehicle} == {"機車": 2, "小客車": 2}
    assert stats.date_from == "2025-03-01" and stats.date_to == "2026-02-10"
    assert any(c.label == "19:00–23:59" for c in stats.by_time_band)
    assert stats.sources[0].dataset_id == "0"


def test_query_filters_years(db):
    assert accidents.query(LAT, LNG, years=[2025], conn=db).total == 1


def test_query_without_data_reports_sync_hint():
    stats = accidents.query(LAT, LNG)
    assert not stats.available and "sync accidents" in stats.note
