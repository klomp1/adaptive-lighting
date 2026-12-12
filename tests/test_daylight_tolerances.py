"""Weather-derived targets at the command and manual-control boundaries."""

import pytest
from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode

from .test_switch import (
    _track_adaptive_light_calls,
    set_light_brightness,
    set_light_color_mode,
    setup_lights,
    setup_switch,
)

WEATHER = "weather.local"


async def setup_daylight_dimmer(hass, freezer, manual_threshold):
    """Start one dimmer on its actual AL daytime target under a clear sky."""
    freezer.move_to("2025-06-21 19:00:00+00:00")
    light = (await setup_lights(hass))[0]
    set_light_color_mode(light, ColorMode.BRIGHTNESS)
    hass.states.async_set(WEATHER, "sunny", {"cloud_coverage": 0})
    hass.states.async_set("sun.sun", "above_horizon", {"azimuth": 250, "elevation": 30})
    _, switch = await setup_switch(
        hass,
        {
            "lights": [light.entity_id],
            "weather_entity": WEATHER,
            "daylight_mode": "windows",
            "daylight_response_up": 100,
            "max_brightness": 90,
            "initial_transition": 0,
            "transition": 0,
            "skip_redundant_commands": True,
            "brightness_tolerance": 10,
            "take_over_control": True,
            "detect_non_ha_changes": True,
            "manual_brightness_threshold": manual_threshold,
        },
    )
    return switch, light


async def test_daylight_updates_despite_redundant_command(hass, freezer):
    """A small daylight change publishes a new goal before a larger change is sent."""
    switch, light = await setup_daylight_dimmer(hass, freezer, 0)
    observed = light.brightness
    original = hass.states.get(switch.entity_id).attributes["daylight_factor"]
    calls = _track_adaptive_light_calls(hass)

    hass.states.async_set(WEATHER, "sunny", {"cloud_coverage": 30})
    await hass.async_block_till_done()
    assert hass.states.get(switch.entity_id).attributes["daylight_factor"] > original
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    attrs = hass.states.get(switch.entity_id).attributes
    assert 0 < round(255 * attrs["brightness_pct"] / 100) - observed <= 10
    assert not calls
    assert light.brightness == observed

    hass.states.async_set(WEATHER, "cloudy", {"cloud_coverage": 100})
    await hass.async_block_till_done()
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    attrs = hass.states.get(switch.entity_id).attributes
    target = round(255 * attrs["brightness_pct"] / 100)
    assert target - observed > 10
    assert [call[ATTR_BRIGHTNESS] for call in calls] == [target]
    assert not attrs["manual_control_brightness"]


@pytest.mark.parametrize(("threshold", "pause"), [(5, True), (6, False)])
async def test_physical_adjustment_during_weather_change(
    hass,
    freezer,
    threshold,
    pause,
):
    """Compare physical movement to the last actual command as the weather changes."""
    switch, light = await setup_daylight_dimmer(hass, freezer, threshold)
    physical = light.brightness + 6
    set_light_brightness(light, physical)
    light.async_write_ha_state()
    calls = _track_adaptive_light_calls(hass)
    hass.states.async_set(WEATHER, "cloudy", {"cloud_coverage": 100})
    await hass.async_block_till_done()
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    attrs = hass.states.get(switch.entity_id).attributes
    target = round(255 * attrs["brightness_pct"] / 100)
    assert target - physical > 10
    assert (light.entity_id in attrs["manual_control_brightness"]) is pause
    assert [call[ATTR_BRIGHTNESS] for call in calls] == ([] if pause else [target])
    assert light.brightness == (physical if pause else target)
