import logging

import pytest

from intersection_describer import config


def test_missing_both_keys():
    with pytest.raises(config.ConfigError) as exc:
        config.load_settings({})
    assert "GEMINI_API_KEY" in str(exc.value)
    assert "GOOGLE_MAPS_API_KEY" in str(exc.value)


def test_missing_one_key_names_only_that_key():
    with pytest.raises(config.ConfigError) as exc:
        config.load_settings({"GEMINI_API_KEY": "g"})
    assert "GOOGLE_MAPS_API_KEY" in str(exc.value)
    assert "GEMINI_API_KEY" not in str(exc.value)


def test_model_default_and_override():
    env = {"GEMINI_API_KEY": "g", "GOOGLE_MAPS_API_KEY": "m"}
    assert config.load_settings(env).gemini_model == config.DEFAULT_GEMINI_MODEL
    assert config.load_settings({**env, "GEMINI_MODEL": "gemini-x"}).gemini_model == "gemini-x"


def test_require_subset_and_optional_tdx():
    settings = config.load_settings({"GOOGLE_MAPS_API_KEY": "m"}, require=["maps"])
    assert settings.maps_api_key == "m" and not settings.has_tdx
    with pytest.raises(config.ConfigError) as exc:
        config.load_settings({}, require=["tdx"])
    assert "TDX_CLIENT_ID" in str(exc.value) and "GEMINI_API_KEY" not in str(exc.value)
    full = config.load_settings({"GEMINI_API_KEY": "g", "GOOGLE_MAPS_API_KEY": "m",
                                 "TDX_CLIENT_ID": "tid", "TDX_CLIENT_SECRET": "tsecret"})
    assert full.has_tdx and "tsecret" in full.secrets and "tsecret" not in repr(full)


def test_settings_repr_hides_keys():
    settings = config.load_settings({"GEMINI_API_KEY": "SECRET_G", "GOOGLE_MAPS_API_KEY": "SECRET_M"})
    assert "SECRET" not in repr(settings)


def test_redact_known_secret_and_key_param():
    text = "GET https://x/api?location=1,2&key=AIzaABC123 token SECRET_G"
    redacted = config.redact(text, ["SECRET_G"])
    assert "AIzaABC123" not in redacted
    assert "SECRET_G" not in redacted
    assert "key=***" in redacted


def test_logging_redacts(capsys):
    config.setup_logging(False, ["TOPSECRET"])
    logging.getLogger("t").info("calling with %s and url ?key=%s", "TOPSECRET", "AIzaXYZ")
    err = capsys.readouterr().err
    assert "TOPSECRET" not in err
    assert "AIzaXYZ" not in err
    logging.getLogger().handlers.clear()
