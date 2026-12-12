"""Validate ambient compensation in YAML and partial settings actions."""

import json

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.config import CONFIG_SCHEMA
from homeassistant.components.adaptive_lighting.const import (
    AMBIENT_WEIGHT_KEYS,
    DOMAIN,
    change_switch_settings_schema,
)
from homeassistant.components.adaptive_lighting.switch import validate


def test_ambient_defaults_are_opt_in():
    """Older profiles retain their model and gain neutral ambient controls."""
    assert set(AMBIENT_WEIGHT_KEYS) == {
        "sun",
        "cloud",
        "fog",
        "precipitation",
        "north",
        "east",
        "south",
        "west",
        "twilight",
        "morning",
        "midday",
        "evening",
    }
    for profile in (CONFIG_SCHEMA({DOMAIN: [{}]})[DOMAIN][0], validate(None, {})):
        assert profile["daylight_mode"] == "simple"
        assert profile["ambient_base_brightness"] == 0
        assert profile["ambient_range"] == 20
        for signal in AMBIENT_WEIGHT_KEYS:
            assert profile[f"ambient_{signal}_weight"] == 0.0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ambient_base_brightness", -1),
        ("ambient_base_brightness", "100.01"),
        ("ambient_base_brightness", 80.1),
        ("ambient_range", 101),
        ("ambient_range", False),
        ("ambient_range", "5.5"),
        ("ambient_sun_weight", True),
        ("ambient_cloud_weight", -1.01),
        ("ambient_fog_weight", 1.01),
        ("ambient_precipitation_weight", None),
        ("ambient_north_weight", "None"),
        ("ambient_morning_weight", float("inf")),
        ("ambient_twilight_weight", "nan"),
    ],
)
def test_ambient_rejects_invalid_values(key, value):
    """Check input bounds before saving or applying a profile."""
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: [{key: value}]})
    with pytest.raises(vol.Invalid):
        vol.Schema(change_switch_settings_schema())({key: value})


def test_ambient_partial_updates_and_serialization():
    """Missing keys retain their settings while zero explicitly clears a weight."""
    settings = {
        "daylight_mode": "ambient",
        "weather_entity": "weather.home",
        "daylight_weather_curve": "logarithmic",
        "daylight_apply_to_profile": False,
        "daylight_sun_weight": -0.5,
        "daylight_window_east": 0.25,
        "ambient_base_brightness": "80",
        "ambient_range": 100,
        "ambient_sun_weight": "1",
        "ambient_east_weight": -1,
        "ambient_evening_weight": -0.35,
    }
    profile = CONFIG_SCHEMA({DOMAIN: [settings]})[DOMAIN][0]
    action = vol.Schema(change_switch_settings_schema())
    expected = {**settings, "ambient_base_brightness": 80, "ambient_sun_weight": 1.0}
    for validated in (profile, action(settings)):
        stored = json.loads(json.dumps(validated, allow_nan=False))
        assert {key: stored[key] for key in expected} == expected
    current = validate(None, profile)
    change = action({"ambient_east_weight": 0, "ambient_range": 0})
    assert "ambient_sun_weight" not in change
    updated = validate(None, change, current)
    assert updated["ambient_east_weight"] == 0
    assert updated["ambient_range"] == 0
    assert updated["ambient_sun_weight"] == 1
    assert updated["daylight_window_east"] == 0.25
    assert updated["daylight_sun_weight"] == -0.5
    assert updated["daylight_apply_to_profile"] is False
    assert current["ambient_east_weight"] == -1
