import pytest

from intersection_describer import cli, config, osm

LAT, LNG = 22.62, 120.30


def _intersection():
    legs = [osm.Leg(0, "A路", 0, 0), osm.Leg(90, "B路", 0, 0), osm.Leg(200, "A路", 0, 0)]
    return osm.Intersection(LAT, LNG, legs, [1])


def test_auto_uses_osm_legs():
    planned = cli.plan_directions("auto", _intersection(), LAT, LNG)
    assert [p.heading for p in planned] == pytest.approx([0, 90, 200], abs=0.5)
    assert all(p.source == "osm" for p in planned)


def test_auto_heading_corrected_for_pano_offset():
    pano_lat, pano_lng = osm.destination(LAT, LNG, 180, 15)
    planned = cli.plan_directions("auto", _intersection(), pano_lat, pano_lng)
    assert planned[0].heading == pytest.approx(0, abs=0.5)
    assert planned[1].heading < 90  # 街景位於南側，看向東側路段需略偏北


def test_auto_fallback_to_four():
    planned = cli.plan_directions("auto", None, LAT, LNG)
    assert [p.heading for p in planned] == [0, 90, 180, 270]
    assert all(p.source == "fallback" for p in planned)


def test_fixed_eight_with_names():
    planned = cli.plan_directions("8", _intersection(), LAT, LNG)
    assert len(planned) == 8
    assert planned[0].road_name == "A路" and planned[2].road_name == "B路"
    assert planned[1].road_name is None


def test_main_reports_missing_env(monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    assert cli.main(["某路口"]) == 2
    err = capsys.readouterr().err
    assert "GEMINI_API_KEY" in err and "GOOGLE_MAPS_API_KEY" in err


def test_main_reports_describer_error(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "m")

    async def fake_run(args, settings):
        raise config.DescriberError("查無「某路口」")

    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main(["某路口", "--out", str(tmp_path)]) == 1
    assert "查無「某路口」" in capsys.readouterr().err
