"""Check aligned brightness ramps against ambient daylight and real AL dispatch."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest

from . import test_brightness_dispatch, test_sync_group
from .test_intensity import make_settings
from .test_simulator import simulate
from .test_sync_group import PERIOD, _brightness, _only_timer, _profile, _tick
from .test_tanh_alignment_dispatch import RAMP, _event

dispatch = test_brightness_dispatch.dispatch
timers = test_sync_group.timers

AMBIENT = {**RAMP, "daylight_mode": "ambient", "ambient_base_brightness": 70}


@pytest.mark.parametrize(
    ("options", "endpoint"),
    [
        ({"daylight_endpoint_factor": lambda: 0.6}, 60),
        ({"daylight_factor": lambda: 1, "daylight_reduction": 30}, 70),
    ],
)
def test_adjusted_daylight_at_aligned_sunrise(monkeypatch, options, endpoint):
    """Neither the endpoint nor the plateau should bypass daylight correction."""
    monkeypatch.setattr("astral.sun.elevation", lambda *_args, **_kwargs: 60)
    curve = make_settings(
        timezone=UTC,
        sunrise_time=time(7),
        sunset_time=time(19),
        brightness_mode="tanh",
        normalize_tanh=True,
        **options,
    )
    end = datetime(2026, 6, 15, 8, 0, 20, tzinfo=UTC)
    ramp = curve.aligned_ramp(end - PERIOD, PERIOD, 20, before_only=False)
    assert ramp.end == end
    aligned = replace(curve, tanh_ramp=ramp)
    assert aligned.brightness_pct(end, False) == endpoint
    assert aligned.brightness_pct(end + PERIOD, False) == endpoint
    assert aligned.brightness_pct(end, True) == curve.sleep_brightness


async def test_ambient_sunrise_multicast(hass, timers, dispatch):
    """An aligned 119-second ramp should reach the ambient target on both profiles."""
    active, _ = timers
    _, reference = await _profile(hass, "reference", **AMBIENT)
    physical, lights, groups, clock = await dispatch(
        (39, 39),
        zwave_multicast=True,
        sync_group="shared",
        **AMBIENT,
    )
    timer = _only_timer(active)
    tick = _event(hass, 7) + PERIOD - timedelta(seconds=55)
    await _tick(hass, timer, tick)
    assert _brightness(hass, reference) == pytest.approx(40)
    assert _brightness(hass, physical) == _brightness(hass, reference)

    await clock.advance(PERIOD.total_seconds())
    await _tick(hass, timer, tick + PERIOD)
    assert _brightness(hass, physical) == _brightness(hass, reference) == 70
    assert [group["value"] for group in groups] == [40, 69]
    assert all(not light.commands for light in lights)


async def test_simulation_ignores_live_timer_phase(hass):
    """A day's nominal curve must be independent of the live timer's phase."""
    _, switch = await _profile(
        hass,
        "reference",
        **{**AMBIENT, "brightness_mode_time_light": 3600},
    )
    nominal = _event(hass, 8)
    switch._schedule_ramp(nominal + timedelta(seconds=20 - 55))
    live = switch._sun_light_settings
    assert live.tanh_ramp.shift == 20
    assert live.brightness_pct(nominal, False) < 70
    result = await simulate(hass, switch, date="2026-06-15")
    assert result["samples"][8]["profile"]["brightness_pct"] == 70
    assert switch._sun_light_settings is live


async def test_preview_join_and_deferred_activation(hass, timers, dispatch):
    """Preview while joining a group, then apply ALC at the next shared tick."""
    active, _ = timers
    _, reference = await _profile(hass, "reference", **RAMP)
    timer = _only_timer(active)
    physical, lights, groups, _ = await dispatch(
        (39, 39, 0),
        zwave_multicast=True,
        **RAMP,
    )
    await test_brightness_dispatch._change(
        hass,
        physical,
        sync_group="shared",
        daylight_mode="ambient",
        daylight_apply_to_profile=False,
        ambient_base_brightness=70,
    )
    assert _only_timer(active) is timer
    assert _brightness(hass, physical) == _brightness(hass, reference)
    assert not groups
    assert all(not light.commands for light in lights)

    await test_brightness_dispatch._change(
        hass,
        physical,
        daylight_apply_to_profile=True,
        adapt_on_change=False,
    )
    assert _only_timer(active) is timer
    assert not groups
    assert all(not light.commands for light in lights)
    await _tick(hass, timer, _event(hass, 12))
    assert _brightness(hass, reference) == 87
    assert _brightness(hass, physical) == 70
    assert [group["value"] for group in groups] == [69]
    assert set(groups[0]["entity_id"]) == {light.entity_id for light in lights[:2]}
    assert all(not light.commands for light in lights)
