import json

from intersection_describer import report
from intersection_describer.opendata.models import (
    AccidentStats,
    CityFacilities,
    CountItem,
    EnforcementDevice,
    OpenDataReport,
    SourceInfo,
    TrafficLive,
)
from intersection_describer.schemas import (
    DirectionResult,
    GeocodeInfo,
    IntersectionSummary,
    RunResult,
    StreetViewInfo,
)

from .test_describe import SUMMARY


def _direction(heading, compass, description=None, error=None):
    return DirectionResult(heading=heading, compass=compass, road_name="A路", heading_source="osm",
                           pano_id="PANO1", pano_date="2024-03", fov=90, pitch=0, size="640x640",
                           viewer_url="https://www.google.com/maps/@?api=1", description=description, error=error)


def _result(description, with_summary=True):
    return RunResult(
        generated_at="2026-11-18T16:00:00+08:00", model="gemini-test", headings_mode="auto",
        geocode=GeocodeInfo(query="高雄市四維三路與林森二路路口", formatted_address="802台灣高雄市苓雅區",
                            lat=22.62, lng=120.30, location_type="GEOMETRIC_CENTER", types=["intersection"]),
        streetview=StreetViewInfo(pano_id="PANO1", date="2024-03", lat=22.62, lng=120.30, radius_used=30),
        directions=[_direction(270, "西", description), _direction(0, "北", description),
                    _direction(90, "東", None, error="Gemini 失敗")],
        summary=IntersectionSummary.model_validate(SUMMARY) if with_summary else None,
        summary_error=None if with_summary else "彙整失敗原因",
    )


def test_report_has_all_sections_in_order(description):
    md = report.render_markdown(_result(description))
    positions = [md.index(f"## {title}") for title in report.SECTION_TITLES]
    assert positions == sorted(positions)
    assert "可能與路口現況有落差" in md
    assert "2024-03" in md


def test_directions_sorted_by_heading(description):
    md = report.render_markdown(_result(description))
    assert md.index("### 北向") < md.index("### 東向") < md.index("### 西向")


def test_unreadable_items_listed(description):
    md = report.render_markdown(_result(description))
    section4 = md[md.index("## 四、"):md.index("## 五、")]
    assert "左轉專用號誌－無法判讀（距離過遠）" in section4
    assert "判讀失敗" in section4
    assert "分隔島" in section4  # 不一致項目
    assert "被公車遮擋" in section4  # 畫面品質 partial


def test_section5_contains_reproduction_params(description):
    md = report.render_markdown(_result(description))
    section5 = md[md.index("## 五、"):]
    assert "`PANO1`" in section5 and "gemini-test" in section5 and "2026-11-18" in section5
    assert "key=" not in md


def test_lane_tables_rendered(description):
    md = report.render_markdown(_result(description))
    section2 = md[md.index("## 二、"):md.index("## 三、")]
    assert "各方向進出車道一覽" in section2 and "約 3.2 公尺（推估）" in section2
    section3 = md[md.index("## 三、"):md.index("## 四、")]
    assert "進場車道逐條配置" in section3 and "| 第 3 條 | 慢車道 | 直行＋右轉 |" in section3
    assert "快慢分隔島寬度（推估）" in section3


def test_summary_failure_rendered(description):
    md = report.render_markdown(_result(description, with_summary=False))
    assert "彙整失敗原因" in md


def _opendata():
    return OpenDataReport(
        city="高雄市",
        accidents=AccidentStats(available=True, radius_m=50, total=3, a1=1, a2=2, deaths=1, injuries=2,
                                date_from="2025-01-01", date_to="2026-10-31",
                                by_leg=[CountItem(label="北側（A路）", count=2)],
                                by_vehicle=[CountItem(label="機車", count=3)],
                                sources=[SourceInfo(name="A1", provider="內政部警政署", url="https://data.gov.tw/dataset/12818")]),
        facilities=CityFacilities(city="高雄市", enforcement_available=True, enforcement_radius_m=60, enforcement=[
            EnforcementDevice(location="A路/B路口", items="闖紅燈", direction="西向東", lat=0, lng=0, distance_m=12)],
            note="高雄市未登錄號誌位置開放資料"),
        traffic=TrafficLive(skipped="未設定 TDX 金鑰"),
        discrepancies=["科技執法：影像判讀北方向未見執法設備；縣市科技執法資料於 60 公尺內列有：A路/B路口"],
    )


def test_opendata_appendix_and_discrepancies(description):
    result = _result(description)
    result.opendata = _opendata()
    md = report.render_markdown(result)
    section4 = md[md.index("## 四、"):md.index("## 五、")]
    assert "影像判讀與公開資料不一致" in section4 and "A路/B路口" in section4
    appendix = md[md.index(f"## {report.APPENDIX_TITLE}"):]
    assert "事故件數：3 件（A1 1 件、A2 2 件）" in appendix
    assert "北側（A路） 2 件" in appendix
    assert "| A路/B路口 |" in appendix and "西向東" in appendix
    assert "略過：未設定 TDX 金鑰" in appendix
    assert "政府資料開放授權條款" in appendix
    assert md.index("## 五、") < md.index(f"## {report.APPENDIX_TITLE}")


def test_no_opendata_has_no_appendix(description):
    md = report.render_markdown(_result(description))
    assert report.APPENDIX_TITLE not in md
    assert "未查詢公開資料" in md


def test_write_json_roundtrip(tmp_path, description):
    path = tmp_path / "result.json"
    report.write_json(_result(description), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["directions"][0]["pano_id"] == "PANO1"
    assert data["model"] == "gemini-test"
