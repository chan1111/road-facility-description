import httpx
import pytest
import respx

from intersection_describer import config, geocode
from intersection_describer.http_utils import ExternalAPIError


def _result(address, lat, lng, location_type="GEOMETRIC_CENTER", types=("intersection",)):
    return {"formatted_address": address, "geometry": {"location": {"lat": lat, "lng": lng},
            "location_type": location_type}, "place_id": "p", "types": list(types)}


@respx.mock
async def test_geocode_single_result_sends_region_and_language():
    route = respx.get(config.GEOCODE_URL).mock(return_value=httpx.Response(200, json={
        "status": "OK", "results": [_result("四維三路 & 林森二路", 22.62, 120.30)]}))
    async with httpx.AsyncClient() as client:
        cands = await geocode.geocode(client, "高雄市四維三路與林森二路路口", "KEY")
    params = route.calls[0].request.url.params
    assert params["region"] == "tw" and params["language"] == "zh-TW"
    chosen = geocode.select_candidate("q", cands, None)
    assert chosen.lat == 22.62 and chosen.is_intersection


@respx.mock
async def test_zero_results():
    respx.get(config.GEOCODE_URL).mock(return_value=httpx.Response(200, json={"status": "ZERO_RESULTS", "results": []}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(geocode.LocationNotFoundError):
            await geocode.geocode(client, "不存在的路口", "KEY")


@respx.mock
async def test_request_denied_is_reported():
    respx.get(config.GEOCODE_URL).mock(return_value=httpx.Response(200, json={
        "status": "REQUEST_DENIED", "error_message": "API not enabled"}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalAPIError, match="REQUEST_DENIED"):
            await geocode.geocode(client, "x", "KEY")


@respx.mock
async def test_retries_on_5xx_then_succeeds():
    route = respx.get(config.GEOCODE_URL).mock(side_effect=[
        httpx.Response(503), httpx.Response(500),
        httpx.Response(200, json={"status": "OK", "results": [_result("a", 22.6, 120.3)]}),
    ])
    async with httpx.AsyncClient() as client:
        cands = await geocode.geocode(client, "x", "KEY")
    assert len(cands) == 1 and route.call_count == 3


@respx.mock
async def test_gives_up_after_max_retries():
    route = respx.get(config.GEOCODE_URL).mock(return_value=httpx.Response(503))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalAPIError, match="已重試 3 次"):
            await geocode.geocode(client, "x", "KEY")
    assert route.call_count == config.MAX_RETRIES + 1


def _cands(n):
    return [geocode.Candidate(f"地址{i}", 22.6 + i * 0.01, 120.3, "GEOMETRIC_CENTER", types=["intersection"])
            for i in range(n)]


def test_multiple_candidates_require_pick():
    with pytest.raises(geocode.AmbiguousLocationError) as exc:
        geocode.select_candidate("中山路口", _cands(5), None)
    message = str(exc.value)
    assert "--pick" in message and "[3]" in message and "[4]" not in message
    assert len(exc.value.candidates) == 3


def test_pick_selects_candidate():
    assert geocode.select_candidate("q", _cands(3), 2).formatted_address == "地址1"


def test_pick_out_of_range():
    with pytest.raises(config.DescriberError, match="超出範圍"):
        geocode.select_candidate("q", _cands(2), 3)


def test_out_of_taiwan():
    cand = geocode.Candidate("Tokyo", 35.68, 139.76, "ROOFTOP", types=["intersection"])
    with pytest.raises(geocode.OutOfTaiwanError):
        geocode.select_candidate("q", [cand], None)


def test_approximate_requires_explicit_pick():
    cand = geocode.Candidate("台灣高雄市", 22.62, 120.31, "APPROXIMATE", types=["locality"])
    with pytest.raises(geocode.ImpreciseLocationError, match="概略位置"):
        geocode.select_candidate("某路口", [cand], None)
    assert geocode.select_candidate("某路口", [cand], 1) is cand


def test_non_intersection_single_result_requires_explicit_pick():
    cand = geocode.Candidate("中山路口站", 25.05, 121.52, "GEOMETRIC_CENTER", types=["transit_station"])
    with pytest.raises(geocode.ImpreciseLocationError) as exc:
        geocode.select_candidate("中山路口", [cand], None)
    assert "不是路口" in str(exc.value) and "--pick 1" in str(exc.value)
    assert geocode.select_candidate("中山路口", [cand], 1) is cand
