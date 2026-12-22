import json

import pytest

from intersection_describer import config, geocode, osm, pipeline, streetview
from intersection_describer.opendata.models import OpenDataReport

from .conftest import sample_description_dict
from .test_describe import SUMMARY, FakeModels, _client

LAT, LNG = 22.62, 120.30


@pytest.fixture
def fake_world(monkeypatch):
    calls = {"images": [], "opendata": []}

    async def resolve(client, name, key, pick):
        return geocode.Candidate("802台灣高雄市苓雅區", LAT, LNG, "GEOMETRIC_CENTER", types=["intersection"])

    async def find_intersection(client, lat, lng):
        legs = [osm.Leg(0, "A路", 0, 0), osm.Leg(90, "B路", 0, 0)]
        return osm.Intersection(LAT, LNG, legs, [1])

    meta = streetview.PanoMetadata("PANO_C", "2024-03", LAT, LNG, 30, "© 2024 Google")

    async def get_metadata(client, lat, lng, key):
        return meta

    async def find_approach_pano(client, clat, clng, bearing, key, exclude):
        a_lat, a_lng = osm.destination(clat, clng, bearing, 35)
        return streetview.PanoMetadata(f"PANO_{bearing:.0f}", "2024-05", a_lat, a_lng, 15, "© 2024 Google")

    async def fetch_image(client, pano_id, heading, key, fov=90, pitch=0):
        calls["images"].append((pano_id, heading, fov, pitch))
        return b"jpeg"

    async def collect(http, settings, *, city, lat, lng, legs):
        calls["opendata"].append((city, legs))
        return OpenDataReport(city=city)

    monkeypatch.setattr(geocode, "resolve", resolve)
    monkeypatch.setattr(osm, "find_intersection", find_intersection)
    monkeypatch.setattr(streetview, "get_metadata", get_metadata)
    monkeypatch.setattr(streetview, "find_approach_pano", find_approach_pano)
    monkeypatch.setattr(streetview, "fetch_image", fetch_image)
    monkeypatch.setattr(pipeline, "collect_opendata", collect)
    return calls


def _genai():
    responses = [json.dumps(sample_description_dict(), ensure_ascii=False)] * 2 + [json.dumps(SUMMARY, ensure_ascii=False)]
    return _client(FakeModels(responses))


SETTINGS = config.Settings(gemini_api_key="g", maps_api_key="m")


async def test_run_pipeline_progress_and_opendata(fake_world):
    steps = []

    async def progress(step, total, message):
        steps.append((step, total, message))

    result = await pipeline.run_pipeline("高雄市A路與B路口", SETTINGS, progress=progress, genai_client=_genai())
    assert [s[0] for s in steps] == list(range(1, pipeline.TOTAL_STEPS + 1))
    assert all(s[1] == pipeline.TOTAL_STEPS for s in steps)
    assert len(result.directions) == 2 and all(d.description for d in result.directions)
    assert [v.kind for v in result.directions[0].views] == ["center_out", "approach", "approach_zoom"]
    city, legs = fake_world["opendata"][0]
    assert city == "高雄市" and legs[0][1] == "北側（A路）"
    assert result.opendata is not None and result.views_mode == "full"
    assert result.token_usage["calls"] == 3
    assert set(result.timings_s) == {s[2] for s in steps}


async def test_detail_views_add_two_narrow_shots(fake_world):
    result = await pipeline.run_pipeline("高雄市A路與B路口", SETTINGS, views="detail", include_opendata=False,
                                         genai_client=_genai())
    kinds = [v.kind for v in result.directions[0].views]
    assert kinds == ["center_out", "approach", "approach_zoom", "detail_left", "detail_right"]
    detail = [v for v in result.directions[0].views if v.kind.startswith("detail")]
    assert all(v.fov == config.DETAIL_FOV and v.pitch == config.DETAIL_PITCH for v in detail)
    approach = result.directions[0].views[1].heading
    assert detail[0].heading == pytest.approx((approach - 10) % 360, abs=0.2)
    assert result.opendata is None and not fake_world["opendata"]


async def test_center_only_and_save_images(fake_world, tmp_path):
    result = await pipeline.run_pipeline("高雄市A路與B路口", SETTINGS, views="center", include_opendata=False,
                                         save_images_dir=tmp_path, genai_client=_genai())
    assert all(len(d.views) == 1 for d in result.directions)
    assert (tmp_path / result.directions[0].image_file).read_bytes() == b"jpeg"
