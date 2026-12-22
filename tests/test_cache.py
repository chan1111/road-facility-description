import time

import httpx
import respx

from intersection_describer import cache, config, geocode


def test_put_get_and_ttl(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, "_enabled", True)
    monkeypatch.setattr(cache, "_directory", tmp_path)
    cache.put("ns", ["a", 1], {"x": 1})
    assert cache.get("ns", ["a", 1], ttl_s=60) == {"x": 1}
    assert cache.get("ns", ["a", 2], ttl_s=60) is None
    real_time = time.time
    monkeypatch.setattr(cache.time, "time", lambda: real_time() + 120)
    assert cache.get("ns", ["a", 1], ttl_s=60) is None


def test_disabled_cache_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "_directory", tmp_path)
    cache.put("ns", "k", 1)
    assert cache.get("ns", "k", ttl_s=60) is None
    assert not any(tmp_path.iterdir())


@respx.mock
async def test_geocode_cached_without_key(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, "_enabled", True)
    monkeypatch.setattr(cache, "_directory", tmp_path)
    route = respx.get(config.GEOCODE_URL).mock(return_value=httpx.Response(200, json={
        "status": "OK", "results": [{"formatted_address": "X", "types": ["intersection"],
                                     "geometry": {"location": {"lat": 22.6, "lng": 120.3},
                                                  "location_type": "GEOMETRIC_CENTER"}}]}))
    async with httpx.AsyncClient() as client:
        first = await geocode.geocode(client, "某路口", "SECRET_KEY")
        second = await geocode.geocode(client, "某路口", "SECRET_KEY")
    assert route.call_count == 1
    assert first[0].lat == second[0].lat == 22.6
    for path in tmp_path.rglob("*.json"):
        assert "SECRET_KEY" not in path.read_text(encoding="utf-8")
