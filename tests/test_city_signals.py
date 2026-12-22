import httpx
import respx

from intersection_describer import config
from intersection_describer.opendata import city_signals

TAIPEI_SIGNAL = city_signals.sources_for("臺北市", "signal")[0]
TAIPEI_ENF = city_signals.sources_for("台北市", "enforcement")[0]
KH_ENF = city_signals.sources_for("高雄市", "enforcement")[0]

SIGNAL_TSV = ("流水號\t地點\t行政區\tWGS經度座標\tWGS緯度座標\n"
              "1\t忠孝東三段　　復興南一段\t大安區\t121.5437\t25.0416\n"
              "2\t遠處路口\t文山區\t121.6\t25.0\n").encode("cp950")
ENF_CSV = ("編號,縣市,縣市代碼,行政區,科技執法種類,取締項目,設置地點（路口或路段）,座標緯度,座標經度,啟用時間,啟用民國日期,啟用日期,備註\n"
           "1,臺北市,63000,大安區,路口多功能執法,闖紅燈,忠孝東路與復興南路口,25.0416,121.5438,,,2025-01-01,\n").encode("cp950")
KH_CSV = ("\ufeffSeq,編號,設置位置,取締項目,測照行向,座標緯度,座標經度,備註\n"
          "1,1,左營區大中二路/華夏路口,路口各項違規,西向東,22.683281,120.307615,\n").encode("utf-8")


def test_parse_taipei_signals_big5_tab():
    records = city_signals.parse_records(SIGNAL_TSV, TAIPEI_SIGNAL)
    assert records[0]["name"] == "忠孝東三段／復興南一段"
    assert records[0]["district"] == "大安區"
    assert records[0]["lat"] == 25.0416


def test_parse_kaohsiung_enforcement():
    records = city_signals.parse_records(KH_CSV, KH_ENF)
    assert records[0]["direction"] == "西向東" and records[0]["location"].startswith("左營區")


def _mock_dataset(dataset_id, url):
    respx.get(config.DATA_GOV_DATASET_API.format(dataset_id=dataset_id)).mock(return_value=httpx.Response(
        200, json={"success": True, "result": {"title": "t", "distribution": [
            {"resourceFormat": "CSV", "resourceDescription": "d", "resourceDownloadUrl": url}]}}))


@respx.mock
async def test_nearby_taipei():
    _mock_dataset(TAIPEI_SIGNAL.dataset_id, "https://example.test/signal.csv")
    _mock_dataset(TAIPEI_ENF.dataset_id, "https://example.test/enf.csv")
    respx.get("https://example.test/signal.csv").mock(return_value=httpx.Response(200, content=SIGNAL_TSV))
    respx.get("https://example.test/enf.csv").mock(return_value=httpx.Response(200, content=ENF_CSV))
    async with httpx.AsyncClient() as client:
        result = await city_signals.nearby(client, "台北市", 25.0418, 121.5437)
    assert result.signals_available and result.enforcement_available
    assert [s.name for s in result.signals] == ["忠孝東三段／復興南一段"]
    assert result.enforcement[0].items == "闖紅燈" and result.enforcement[0].since == "2025-01-01"
    assert len(result.sources) == 2 and result.note is None


async def test_unsupported_city_note():
    async with httpx.AsyncClient() as client:
        result = await city_signals.nearby(client, "臺中市", 24.15, 120.68)
    assert not result.signals_available and "臺中市" in result.note
