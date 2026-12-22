"""Exercise per-profile weather filtering with Home Assistant reports and timers."""

import json
from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
from homeassistant.components.adaptive_lighting.weather_filter import WeatherHysteresis
from homeassistant.components.adaptive_lighting.weather_freshness import WEATHER_TIMEOUT
from homeassistant.core import callback
from homeassistant.util import dt as dt_util

try:
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:
    from tests.common import async_fire_time_changed

from .test_ambient_color_profile import endpoints
from .test_ambient_profile import WEATHER, configure, set_sun
from .test_explain import explain
from .test_switch import setup_lights, setup_switch
from .test_virtual_profile import VIRTUAL, daylight
from .test_window_profile import CONFIG as WINDOWS
from .test_window_profile import current_factors

AMBIENT = {
    "daylight_mode": "ambient",
    "weather_entity": WEATHER,
    "weather_hysteresis": 60,
    "ambient_base_brightness": 70,
    "ambient_base_color_temp": 3800,
    "ambient_fog_weight": -0.5,
    "ambient_color_fog_weight": 0.6,
}


async def advance(hass, freezer, seconds):
    """Run the actual pending callbacks, without requiring another HA report."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def report(hass, condition, **attributes):
    hass.states.async_set(WEATHER, condition, attributes)
    await hass.async_block_till_done()


async def test_confirmation_keeps_deadline_and_uses_latest_report(hass, freezer):
    """Repeated reports and attribute changes do not restart the delay."""
    await report(hass, "sunny", cloud_coverage=40, uv_index=1)
    weather = WeatherHysteresis(seconds=60, points=5)
    refresh = Mock()
    remove = weather.listen(hass, WEATHER, refresh)
    try:
        await report(hass, "fog", cloud_coverage=90, uv_index=2)
        await advance(hass, freezer, 20)
        await report(hass, "fog", cloud_coverage=90, uv_index=2)
        await advance(hass, freezer, 20)
        await report(hass, "fog", cloud_coverage=42, uv_index=3)
        await advance(hass, freezer, 19)
        refresh.assert_not_called()
        assert weather.reading.state == "sunny"
        assert weather.reading.attributes == {"cloud_coverage": 40, "uv_index": 1}
        await advance(hass, freezer, 1)
        refresh.assert_called_once_with()
        assert weather.reading.state == "fog"
        # Cloud cover stays within the deadband even when the condition changes.
        assert weather.reading.attributes == {"cloud_coverage": 40, "uv_index": 3}
        assert hass.states.get(WEATHER).attributes["cloud_coverage"] == 42
    finally:
        remove()


async def test_oscillation_and_replacement_restart_the_delay(hass, freezer):
    """A return to the accepted condition or a different candidate cancels the old deadline."""
    await report(hass, "sunny")
    _, switch = await setup_switch(hass, AMBIENT)
    await report(hass, "fog")
    await advance(hass, freezer, 40)
    await report(hass, "sunny")
    await advance(hass, freezer, 10)
    await report(hass, "cloudy")
    await advance(hass, freezer, 10)
    assert endpoints(hass, switch) == (70, 3800)
    await report(hass, "fog")
    await advance(hass, freezer, 59)
    assert endpoints(hass, switch) == (70, 3800)
    await advance(hass, freezer, 1)
    assert endpoints(hass, switch) == (60, 4100)


async def test_cloud_threshold_uses_last_accepted_value_per_profile(hass):
    """Each profile uses an independent baseline and accepts equality in either direction."""
    await report(hass, "partlycloudy", cloud_coverage=40)
    config = {
        "daylight_mode": "ambient",
        "weather_entity": WEATHER,
        "ambient_base_brightness": 10,
        "ambient_range": 100,
        "ambient_cloud_weight": 1,
        "ambient_base_color_temp": 3000,
        "ambient_color_uv_weight": 1,
    }
    _, raw = await setup_switch(hass, config)
    _, filtered = await setup_switch(
        hass,
        {**config, "name": "filtered", "weather_cloud_hysteresis": 5},
    )
    for cloud, accepted in ((44, 40), (45, 45), (41, 45), (40, 40), (46, 46)):
        await report(hass, "partlycloudy", cloud_coverage=cloud, uv_index=8)
        assert endpoints(hass, raw) == (10 + cloud, 3500)
        assert endpoints(hass, filtered) == (10 + accepted, 3500)


async def test_explain_uses_accepted_weather_and_valid_cloud_values(hass, freezer):
    """Reports are filtered for Explain too, including non-finite cloud values."""
    await report(hass, "sunny", cloud_coverage=40)
    _, switch = await setup_switch(
        hass,
        {**AMBIENT, "weather_cloud_hysteresis": 5},
    )
    await report(hass, "fog", cloud_coverage=42)
    await advance(hass, freezer, 59)
    info = await explain(hass, switch.entity_id)
    assert info["weather"] == "sunny"
    assert info["effective_cloud_coverage"] == 40
    await advance(hass, freezer, 1)
    info = await explain(hass, switch.entity_id)
    assert info["weather"] == "fog"
    assert info["effective_cloud_coverage"] == 40
    for cloud in (float("nan"), float("inf"), 101, -1, True):
        await report(hass, "fog", cloud_coverage=cloud)
        info = await explain(hass, switch.entity_id)
        assert info["effective_cloud_coverage"] is None
        json.dumps(info, allow_nan=False)


async def test_retuning_preserves_pending_change_without_light_commands(hass, freezer):
    """Changing a weight rebinds listeners without starting a new weather delay."""
    lights = await setup_lights(hass)
    await report(hass, "sunny")
    _, switch = await setup_switch(
        hass,
        {**AMBIENT, "lights": [lights[0].entity_id], "weather_hysteresis": 10},
    )
    calls = []

    @callback
    def record(event):
        calls.append(event.data["domain"])

    remove = hass.bus.async_listen("call_service", record)
    try:
        await report(hass, "fog")
        await advance(hass, freezer, 6)
        await configure(hass, switch, ambient_fog_weight=0.5, adapt_on_change=False)
        await advance(hass, freezer, 3)
        assert endpoints(hass, switch) == (70, 3800)
        await advance(hass, freezer, 1)
        assert endpoints(hass, switch) == (80, 4100)
        assert {"light", "zwave_js"}.isdisjoint(calls)
    finally:
        remove()


async def test_simple_filter_precedes_existing_fade(hass, freezer):
    """Simple starts its ten-minute weather fade only after confirmation."""
    await report(hass, "sunny")
    _, switch = await setup_switch(
        hass,
        {"weather_entity": WEATHER, "weather_hysteresis": 60},
    )
    await switch.async_turn_off()
    await report(hass, "cloudy")
    await advance(hass, freezer, 60)
    assert switch._daylight_factor() == 1
    await advance(hass, freezer, 300)
    assert switch._daylight_factor() == pytest.approx(0.6)


async def test_windows_filter_delays_only_weather(hass, freezer):
    """Only a confirmed report advances the window model's asymmetric response."""
    set_sun(hass, 0)
    await report(hass, "sunny", cloud_coverage=0)
    _, switch = await setup_switch(hass, {**WINDOWS, "weather_hysteresis": 30})
    await report(hass, "cloudy", cloud_coverage=100)
    await advance(hass, freezer, 29)
    assert current_factors(hass, switch) == (0.749, 0.749)
    await advance(hass, freezer, 1)
    assert current_factors(hass, switch) == (0.910, 0.797)


async def test_virtual_filter_keeps_solar_updates_live(hass, freezer):
    """A new solar elevation uses the accepted condition until the new one settles."""
    set_sun(hass, 10)
    await report(hass, "sunny")
    _, switch = await setup_switch(
        hass,
        {**VIRTUAL, "weather_entity": WEATHER, "weather_hysteresis": 60},
    )
    await report(hass, "fog")
    set_sun(hass, 5)
    await advance(hass, freezer, 59)
    assert daylight(hass, switch) == (4760, 0.476)
    await advance(hass, freezer, 1)
    assert daylight(hass, switch) == (714, 0.0714)


async def test_invalid_reports_clear_history_and_cancel_pending(hass, freezer):
    """Missing data, expiry and identical recovery never retain an old baseline."""
    await report(hass, "sunny", cloud_coverage=40)
    weather = WeatherHysteresis(seconds=60, points=5)
    refresh = Mock()
    remove = weather.listen(hass, WEATHER, refresh)
    try:
        await report(hass, "fog")
        await advance(hass, freezer, 30)
        await report(hass, "unavailable")
        assert weather.reading is None
        await report(hass, "cloudy", cloud_coverage=42)
        await advance(hass, freezer, 30)
        assert weather.reading.state == "cloudy"
        assert weather.reading.attributes["cloud_coverage"] == 42
        assert refresh.call_count == 2
        await advance(hass, freezer, WEATHER_TIMEOUT.total_seconds() - 30)
        assert weather.reading is None
        await report(hass, "cloudy", cloud_coverage=42)
        assert weather.reading.state == "cloudy"
        assert refresh.call_count == 4
    finally:
        remove()


@pytest.mark.parametrize("operation", ["rebind", "reload", "unload"])
async def test_detach_cancels_pending_condition(hass, freezer, operation):
    """Even an already queued callback must not update a detached profile."""
    await report(hass, "sunny")
    entry, switch = await setup_switch(hass, AMBIENT)
    previous = switch._weather_filter
    with patch(
        "homeassistant.components.adaptive_lighting.weather_filter.async_track_point_in_utc_time",
    ) as track:
        await report(hass, "fog")
        _, settle, when = track.call_args.args
        if operation == "rebind":
            hass.states.async_set("weather.other", "sunny")
            await configure(hass, switch, weather_entity="weather.other")
        elif operation == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        track.return_value.assert_called_once_with()
        freezer.move_to(when)
        settle(dt_util.utcnow())
        assert previous.reading.state == "sunny"
        if operation != "unload":
            expected = (60, 4100) if operation == "reload" else (70, 3800)
            assert endpoints(hass, switch) == expected
