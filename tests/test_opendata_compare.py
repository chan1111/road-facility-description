from intersection_describer.opendata.collect import compare_with_descriptions, supplement_unreadable
from intersection_describer.opendata.models import CityFacilities, EnforcementDevice, OpenDataReport, SignalPoint
from intersection_describer.schemas import DirectionDescription, DirectionResult

from .conftest import sample_description_dict


def _direction(compass, *, present="有", camera="無"):
    data = sample_description_dict()
    data["signals"]["present"] = present
    data["other"]["speed_camera"] = camera
    return DirectionResult(heading=0, compass=compass, heading_source="osm", pano_id="P", fov=90, pitch=0,
                           size="640x640", viewer_url="u", description=DirectionDescription.model_validate(data))


def _report(signals=(), enforcement=()):
    return OpenDataReport(city="臺北市", facilities=CityFacilities(
        city="臺北市", signals_available=True, signals=list(signals), signal_radius_m=40,
        enforcement_available=True, enforcement=list(enforcement), enforcement_radius_m=60))


SIGNAL = SignalPoint(name="A路／B路", lat=0, lng=0, distance_m=10)
DEVICE = EnforcementDevice(location="A路與B路口", items="闖紅燈", direction="西向東", lat=0, lng=0, distance_m=20)


def test_signal_in_data_but_image_says_none():
    out = compare_with_descriptions(_report(signals=[SIGNAL]), [_direction("北", present="無"), _direction("南", present="無")])
    assert len(out) == 1 and "A路／B路" in out[0] and "北、南" in out[0]


def test_image_signal_but_no_data_point():
    out = compare_with_descriptions(_report(), [_direction("北")])
    assert len(out) == 1 and "未列號誌點" in out[0]


def test_unreadable_is_not_a_discrepancy():
    out = compare_with_descriptions(_report(signals=[SIGNAL]), [_direction("北", present="無法判讀（遮擋）")])
    assert out == []


def test_enforcement_listed_but_not_seen():
    out = compare_with_descriptions(_report(signals=[SIGNAL], enforcement=[DEVICE]), [_direction("東")])
    assert len(out) == 1 and "闖紅燈" in out[0] and "西向東" in out[0]


def test_supplement_for_unreadable_items():
    directions = [_direction("北", present="無法判讀（太遠）", camera="無法判讀（視角不足）"),
                  _direction("南", camera="有，右側桿上")]
    out = supplement_unreadable(_report(signals=[SIGNAL], enforcement=[DEVICE]), directions)
    assert len(out) == 2
    assert "北方向無法判讀" in out[0] and "A路／B路" in out[0]
    assert "闖紅燈" in out[1]
    assert compare_with_descriptions(_report(signals=[SIGNAL], enforcement=[DEVICE]), directions) == []


def test_consistent_has_no_output():
    assert compare_with_descriptions(_report(signals=[SIGNAL], enforcement=[DEVICE]),
                                     [_direction("東", camera="有，路口右側桿上")]) == []
