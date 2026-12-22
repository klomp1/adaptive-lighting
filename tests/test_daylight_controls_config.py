"""Check daylight limits, weather filters and lock settings across HA entry points."""

import json

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.config import CONFIG_SCHEMA
from homeassistant.components.adaptive_lighting.const import (
    DAYLIGHT_CONTROL_KEYS,
    DOMAIN,
    SERVICE_CHANGE_SWITCH_SETTINGS,
    change_switch_settings_schema,
)
from homeassistant.components.adaptive_lighting.switch import validate
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_get_all_descriptions

from .test_brightness_settings import (
    INVALID_SERVICE_DATA,
    _load_profile,
    _load_yaml_profile,
    _switch,
    to_field_list,
)

ACTION = vol.Schema(change_switch_settings_schema())
SLIDERS = {
    "weather_hysteresis": (0, 3600, "s"),
    "weather_cloud_hysteresis": (0, 100, "%"),
    "sun_up_min_brightness": (1, 100, "%"),
    "sun_up_max_brightness": (1, 100, "%"),
    "sun_up_transition": (0, 7200, "s"),
    "sun_down_min_brightness": (1, 100, "%"),
    "sun_down_max_brightness": (1, 100, "%"),
    "sun_down_transition": (0, 7200, "s"),
}
DEFAULTS = {
    "weather_hysteresis": 0,
    "weather_cloud_hysteresis": 0,
    "sun_up_min_brightness": 1,
    "sun_up_max_brightness": 100,
    "sun_up_transition": 0,
    "sun_down_min_brightness": 1,
    "sun_down_max_brightness": 100,
    "sun_down_transition": 0,
    "evening_lock_mode": "off",
    "evening_lock_time": "17:30:00",
}
CUSTOM = {
    "weather_hysteresis": 180,
    "weather_cloud_hysteresis": 5,
    "sun_up_min_brightness": 25,
    "sun_up_max_brightness": 90,
    "sun_up_transition": 300,
    "sun_down_min_brightness": 60,
    "sun_down_max_brightness": 60,
    "sun_down_transition": 900,
    "evening_lock_mode": "time",
    "evening_lock_time": "19:00:25",
}


def _controls(profile):
    return {key: profile[key] for key in DAYLIGHT_CONTROL_KEYS}


def test_defaults_and_action_only_lock():
    """Existing profiles do not change. Automatic and explicit locks stay separate."""
    assert _controls(CONFIG_SCHEMA({DOMAIN: {}})[DOMAIN][0]) == DEFAULTS
    assert _controls(validate(None, {})) == DEFAULTS
    assert not set(DEFAULTS).intersection(ACTION({}))
    assert "evening_lock" not in ACTION({})
    for enabled in (False, True):
        assert ACTION({"evening_lock": enabled})["evening_lock"] is enabled
        with pytest.raises(vol.Invalid):
            CONFIG_SCHEMA({DOMAIN: {"evening_lock": enabled}})
    with pytest.raises(vol.Invalid):
        ACTION({"evening_lock": "invalid"})


@pytest.mark.parametrize("key", SLIDERS)
def test_limits_and_types(key):
    """Check both endpoints and reject fractional, nonfinite and invalid values."""
    low, high, _ = SLIDERS[key]
    for value in (low, high):
        data = {key: str(value)}
        for profile in (ACTION(data), CONFIG_SCHEMA({DOMAIN: data})[DOMAIN][0]):
            assert type(profile[key]) is int
            assert profile[key] == value
    for bad in (low - 1, high + 1, 1.5, True, None, "nan", float("inf")):
        with pytest.raises(vol.Invalid):
            ACTION({key: bad})
        with pytest.raises(vol.Invalid):
            CONFIG_SCHEMA({DOMAIN: {key: bad}})


@pytest.mark.parametrize(
    "invalid",
    [
        {"evening_lock_time": "24:00:00"},
        {"evening_lock_time": "17:30:00+02:00"},
        {"evening_lock_time": "17:30:00:00"},
        {"evening_lock_time": None},
        {"evening_lock_mode": "sunrise"},
        {"evening_lock_mode": False},
    ],
)
def test_invalid_schedule(invalid):
    """Accept only supported modes and valid local times."""
    with pytest.raises(vol.Invalid):
        ACTION(invalid)
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: invalid})


async def test_import_and_runtime_changes(hass):
    """Import a preset, keep local times serializable, then apply partial actions."""
    entry = await _load_yaml_profile(hass, {"ambient_preset": "balanced", **CUSTOM})
    assert _controls(entry.data) == CUSTOM
    entity_id = _switch(hass, entry).entity_id

    def current():
        config = hass.states.get(entity_id).attributes["configuration"]
        assert "evening_lock" not in config
        return json.loads(json.dumps(_controls(config)))

    async def change(**data):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CHANGE_SWITCH_SETTINGS,
            {ATTR_ENTITY_ID: entity_id, "adapt_on_change": False, **data},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert current() == CUSTOM
    with pytest.raises(INVALID_SERVICE_DATA):
        await change(sun_down_max_brightness=59)
    assert current() == CUSTOM
    await change(evening_lock_mode="sunset", evening_lock_time="18:20")
    assert current() == {
        **CUSTOM,
        "evening_lock_mode": "sunset",
        "evening_lock_time": "18:20:00",
    }
    await change(use_defaults="factory", include_config_in_attributes=True)
    assert current() == DEFAULTS
    await change(use_defaults="configuration")
    assert current() == CUSTOM
    assert _controls(entry.data) == CUSTOM


async def test_options_and_service_selectors(hass):
    """Keep controls together and use the same units in options and actions."""
    entry = await _load_profile(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    groups = to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
    group = next(item for item in groups if item["name"] == "daylight_controls")
    assert group["type"] == "expandable"
    fields = {field["name"]: field for field in group["schema"]}
    assert {key: field["default"] for key, field in fields.items()} == DEFAULTS
    descriptions = await async_get_all_descriptions(hass)
    service = descriptions[DOMAIN][SERVICE_CHANGE_SWITCH_SETTINGS]["fields"]
    assert "boolean" in service["evening_lock"]["selector"]
    for schema in (fields, service):
        for key, (low, high, unit) in SLIDERS.items():
            assert schema[key]["selector"]["number"] == {
                "min": low,
                "max": high,
                "step": 1,
                "mode": "slider",
                "unit_of_measurement": unit,
            }
        assert "time" in schema["evening_lock_time"]["selector"]
        assert schema["evening_lock_mode"]["selector"]["select"]["options"] == [
            "off",
            "sunset",
            "time",
        ]
    for invalid in ({"weather_hysteresis": 2.5}, {"evening_lock_time": "00:78"}):
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                form["flow_id"],
                user_input={"daylight_controls": invalid},
            )

    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        user_input={"daylight_controls": CUSTOM},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert _controls(entry.options) == CUSTOM
    assert "daylight_controls" not in entry.options


@pytest.mark.parametrize("phase", ["sun_up", "sun_down"])
async def test_invalid_brightness_pair(hass, phase):
    """Reject a reversed pair in YAML, the form and a partial profile update."""
    low, high = f"{phase}_min_brightness", f"{phase}_max_brightness"
    invalid = {low: 61, high: 60}
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: invalid})
    current = validate(None, {low: 60, high: 60})
    with pytest.raises(vol.Invalid):
        validate(None, ACTION({low: 61}), current)
    entry = await _load_profile(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        user_input={"daylight_controls": invalid},
    )
    assert result["errors"] == {low: "invalid_sun_brightness_bounds"}
    assert not entry.options
