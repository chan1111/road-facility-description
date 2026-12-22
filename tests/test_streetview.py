import httpx
import pytest
import respx

from intersection_describer import config, streetview
from intersection_describer.http_utils import ExternalAPIError

OK_META = {"status": "OK", "pano_id": "PANO1", "date": "2024-03",
           "location": {"lat": 22.6201, "lng": 120.3001}, "copyright": "© Google"}


@respx.mock
async def test_metadata_falls_back_to_50m():
    route = respx.get(config.STREETVIEW_METADATA_URL).mock(side_effect=[
        httpx.Response(200, json={"status": "ZERO_RESULTS"}),
        httpx.Response(200, json=OK_META),
    ])
    async with httpx.AsyncClient() as client:
        meta = await streetview.get_metadata(client, 22.62, 120.30, "KEY")
    assert meta.pano_id == "PANO1" and meta.radius_used == 50 and meta.date == "2024-03"
    radii = [call.request.url.params["radius"] for call in route.calls]
    assert radii == ["30", "50"]


@respx.mock
async def test_metadata_not_found_raises_clear_error():
    respx.get(config.STREETVIEW_METADATA_URL).mock(return_value=httpx.Response(200, json={"status": "ZERO_RESULTS"}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(streetview.NoStreetViewError, match="查無戶外街景"):
            await streetview.get_metadata(client, 22.62, 120.30, "KEY")


@respx.mock
async def test_metadata_denied():
    respx.get(config.STREETVIEW_METADATA_URL).mock(return_value=httpx.Response(200, json={"status": "REQUEST_DENIED"}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalAPIError, match="REQUEST_DENIED"):
            await streetview.get_metadata(client, 22.62, 120.30, "KEY")


@respx.mock
async def test_fetch_image_uses_pano_and_config_params():
    route = respx.get(config.STREETVIEW_IMAGE_URL).mock(
        return_value=httpx.Response(200, content=b"JPEG", headers={"content-type": "image/jpeg"}))
    async with httpx.AsyncClient() as client:
        data = await streetview.fetch_image(client, "PANO1", 123.4, "KEY")
    params = route.calls[0].request.url.params
    assert data == b"JPEG"
    assert params["pano"] == "PANO1" and params["heading"] == "123.4"
    assert params["fov"] == str(config.FOV) and params["pitch"] == str(config.PITCH)
    assert params["size"] == config.IMAGE_SIZE


@respx.mock
async def test_fetch_image_rejects_non_image():
    respx.get(config.STREETVIEW_IMAGE_URL).mock(
        return_value=httpx.Response(200, text="oops", headers={"content-type": "text/html"}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalAPIError):
            await streetview.fetch_image(client, "PANO1", 0, "KEY")


def _meta_at(lat, lng, pano="UP1", copyright="© 2025 Google"):
    return {"status": "OK", "pano_id": pano, "date": "2024-05", "location": {"lat": lat, "lng": lng},
            "copyright": copyright}


@respx.mock
async def test_user_uploaded_pano_replaced_by_nearby_official():
    from intersection_describer import osm
    nearby = osm.destination(22.62, 120.30, 90, 12)

    def handler(request):
        loc = request.url.params["location"]
        if loc == "22.6200000,120.3000000":
            return httpx.Response(200, json=_meta_at(22.62, 120.30, pano="CAoSindoor", copyright="© 某使用者"))
        return httpx.Response(200, json=_meta_at(*nearby, pano="OFFICIAL"))

    respx.get(config.STREETVIEW_METADATA_URL).mock(side_effect=handler)
    async with httpx.AsyncClient() as client:
        meta = await streetview.get_metadata(client, 22.62, 120.30, "KEY")
    assert meta.pano_id == "OFFICIAL"


@respx.mock
async def test_only_user_uploaded_raises():
    respx.get(config.STREETVIEW_METADATA_URL).mock(
        return_value=httpx.Response(200, json=_meta_at(22.62, 120.30, pano="CAoS", copyright="© 某使用者")))
    async with httpx.AsyncClient() as client:
        with pytest.raises(streetview.NoStreetViewError, match="使用者上傳"):
            await streetview.get_metadata(client, 22.62, 120.30, "KEY")


@respx.mock
async def test_find_approach_pano_skips_user_uploaded():
    from intersection_describer import osm
    up = osm.destination(22.62, 120.30, 90, 35)
    respx.get(config.STREETVIEW_METADATA_URL).mock(side_effect=[
        httpx.Response(200, json=_meta_at(*up, pano="USER", copyright="© 某使用者")),
        httpx.Response(200, json=_meta_at(*up, pano="OFFICIAL")),
    ])
    async with httpx.AsyncClient() as client:
        meta = await streetview.find_approach_pano(client, 22.62, 120.30, 90, "KEY", exclude_pano="CENTER")
    assert meta.pano_id == "OFFICIAL"


@respx.mock
async def test_find_approach_pano_upstream():
    from intersection_describer import osm
    up = osm.destination(22.62, 120.30, 90, 33)
    respx.get(config.STREETVIEW_METADATA_URL).mock(return_value=httpx.Response(200, json=_meta_at(*up)))
    async with httpx.AsyncClient() as client:
        meta = await streetview.find_approach_pano(client, 22.62, 120.30, 90, "KEY", exclude_pano="CENTER")
    assert meta is not None and meta.pano_id == "UP1"


@respx.mock
async def test_find_approach_pano_rejects_center_and_wrong_side():
    from intersection_describer import osm
    wrong_side = osm.destination(22.62, 120.30, 270, 30)
    responses = [httpx.Response(200, json=_meta_at(22.62, 120.30, pano="CENTER"))]
    responses += [httpx.Response(200, json=_meta_at(*wrong_side)) for _ in range(10)]
    respx.get(config.STREETVIEW_METADATA_URL).mock(side_effect=responses)
    async with httpx.AsyncClient() as client:
        meta = await streetview.find_approach_pano(client, 22.62, 120.30, 90, "KEY", exclude_pano="CENTER")
    assert meta is None


@respx.mock
async def test_fetch_image_custom_fov_pitch():
    route = respx.get(config.STREETVIEW_IMAGE_URL).mock(
        return_value=httpx.Response(200, content=b"JPEG", headers={"content-type": "image/jpeg"}))
    async with httpx.AsyncClient() as client:
        await streetview.fetch_image(client, "P", 10, "KEY", fov=45, pitch=8)
    params = route.calls[0].request.url.params
    assert params["fov"] == "45" and params["pitch"] == "8"


@pytest.mark.parametrize("heading,expected", [
    (0, "北"), (359, "北"), (22, "北"), (23, "東北"), (90, "東"), (135, "東南"),
    (180, "南"), (225, "西南"), (270, "西"), (315, "西北"), (338, "北"),
])
def test_heading_to_compass(heading, expected):
    assert streetview.heading_to_compass(heading) == expected


def test_viewer_url_has_no_key():
    url = streetview.maps_viewer_url("PANO1", 90)
    assert "key=" not in url and "pano=PANO1" in url
