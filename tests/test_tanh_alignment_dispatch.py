"""Check normalized ramp timing through the interval timers and light services."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.adaptive_lighting import color_and_brightness
from homeassistant.const import SERVICE_TURN_ON

from . import test_brightness_dispatch, test_sync_group
from .test_brightness_dispatch import _change
from .test_sync_group import PERIOD, _brightness, _only_timer, _profile, _tick, _toggle

dispatch = test_brightness_dispatch.dispatch
timers = test_sync_group.timers

RAMP = {
    "interval": 59,
    "transition": 55,
    "sunrise_time": "07:00:00",
    "sunset_time": "19:00:00",
    "brightness_mode": "tanh",
    "normalize_tanh": True,
    "brightness_mode_time_dark": 0,
    "brightness_mode_time_light": 139,
    "min_brightness": 10,
    "max_brightness": 87,
    "tanh_alignment_window": 20,
}


def _event(hass, hour):
    local = datetime(2026, 6, 15, hour, tzinfo=ZoneInfo(hass.config.time_zone))
    return local.astimezone(UTC)


@pytest.mark.parametrize(
    ("hour", "offset", "multicast"),
    [(19, -20, False), (20, 20, True)],
)
async def test_sunset_alignment_through_dispatch(
    hass,
    timers,
    dispatch,
    monkeypatch,
    hour,
    offset,
    multicast,
):
    """Both profiles use the same adjusted curve through delayed lamp dispatch."""
    active, _ = timers
    # With the start fixed, both 139 - 20 and 99 + 20 give two 59.5 s periods.
    settings = {
        **RAMP,
        "sync_group": "shared",
        "sunset_time": f"{hour}:00:00",
        "brightness_mode_time_light": 119 - offset,
    }
    end = _event(hass, hour) + timedelta(seconds=offset)
    tick = end - PERIOD - timedelta(seconds=55)
    monkeypatch.setattr(color_and_brightness, "utcnow", lambda: tick + PERIOD)
    _, reference = await _profile(hass, "reference", **settings)
    physical, lights, groups, clock = await dispatch(
        (39, 39),
        zwave_multicast=multicast,
        **settings,
    )
    timer = _only_timer(active)
    await _tick(hass, timer, tick)
    assert _brightness(hass, reference) == pytest.approx(48.5)
    assert _brightness(hass, physical) == _brightness(hass, reference)

    await clock.advance(PERIOD.total_seconds())
    await _tick(hass, timer, tick + PERIOD)
    assert _brightness(hass, physical) == _brightness(hass, reference) == 10
    if multicast:
        assert [group["value"] for group in groups] == [48, 10]
        assert all(
            group["options"] == {"transitionDuration": "55s"} for group in groups
        )
        assert all(not light.commands for light in lights)
    else:
        assert not groups
        for light in lights:
            assert light.commands == [
                {"brightness": 124, "transition": 55},
                {"brightness": 26, "transition": 55},
            ]


async def test_independent_sunrise_alignment(hass, dispatch, monkeypatch):
    """A standalone timer includes the split delay and the processing overhead."""
    settings = {
        **RAMP,
        "interval": 58,
        "send_split_delay": 1000,
        "tanh_alignment_before_only": True,
    }
    tick = _event(hass, 7) + PERIOD - timedelta(seconds=55)
    monkeypatch.setattr(color_and_brightness, "utcnow", lambda: tick + PERIOD)
    switch, (light,), _, clock = await dispatch((39,), **settings)
    await switch._async_update_at_interval_action(tick)
    await hass.async_block_till_done()
    assert _brightness(hass, switch) == pytest.approx(48.5)
    await clock.advance(PERIOD.total_seconds())
    await switch._async_update_at_interval_action(tick + PERIOD)
    await hass.async_block_till_done()
    assert _brightness(hass, switch) == 87
    assert light.commands == [
        {"brightness": 124, "transition": 55},
        {"brightness": 222, "transition": 55},
    ]


@pytest.mark.parametrize(
    "fixed",
    [
        {"tanh_alignment_window": 0},
        {"tanh_alignment_window": 9},
        {"tanh_alignment_before_only": True},
        {"normalize_tanh": False},
        {"brightness_mode": "linear"},
    ],
)
async def test_alignment_stays_per_profile(hass, timers, fixed):
    """Sharing a timer does not align ineligible ramps or widen their windows."""
    active, _ = timers
    settings = {**RAMP, "brightness_mode_time_light": 99}
    _, aligned = await _profile(hass, "aligned", **settings)
    _, original = await _profile(hass, "original", **{**settings, **fixed})
    # At the nominal midpoint the next fade ends 10 s late, the prior 49.5 s early.
    tick = _event(hass, 19) - timedelta(seconds=49.5 + 55)
    await _tick(hass, _only_timer(active), tick)
    assert _brightness(hass, original) == pytest.approx(48.5)
    # The extended curve has covered 49.5 of 109 seconds at this same sample.
    assert _brightness(hass, aligned) == pytest.approx(54.243, abs=0.001)


async def test_alignment_preserves_initial_and_sleep_fades(hass, dispatch, monkeypatch):
    """A settings change and Sleep Mode keep their own transition lengths."""
    switch, (light,), _, clock = await dispatch((39,), **RAMP)
    now = _event(hass, 19) - timedelta(seconds=69.5 + 3)
    monkeypatch.setattr(color_and_brightness, "utcnow", lambda: now)
    await _change(hass, switch, initial_transition=3, sleep_transition=1800)
    assert light.commands == [{"brightness": 124, "transition": 3}]
    await clock.advance(5)
    await _toggle(hass, switch.sleep_mode_switch, SERVICE_TURN_ON)
    await clock.advance(PERIOD.total_seconds())
    await switch._async_update_at_interval_action(now + PERIOD)
    await hass.async_block_till_done()
    assert _brightness(hass, switch) == 1
    assert light.commands == [
        {"brightness": 124, "transition": 3},
        {"brightness": 3, "transition": 1800},
    ]


@pytest.mark.parametrize("shift", [-25, 25])
async def test_shared_ramp_rejoin_during_final_fade(hass, timers, monkeypatch, shift):
    """A late join and a profile refresh must reuse the fade in progress."""
    active, _ = timers
    settings = {**RAMP, "brightness_mode_time_light": 3600, "tanh_alignment_window": 30}
    _, first = await _profile(hass, "first", **settings)
    end = _event(hass, 19) + timedelta(seconds=shift)
    tick = end - timedelta(seconds=55)
    await _tick(hass, _only_timer(active), tick)
    assert _brightness(hass, first) == 10
    now = tick + timedelta(seconds=1)
    monkeypatch.setattr(test_sync_group.al_switch.dt_util, "utcnow", lambda: now)
    _, joined = await _profile(hass, "joined", **settings)
    await _change(
        hass,
        joined,
        adapt_on_change=False,
        brightness_tolerance=4,
        sleep_transition=60,
    )
    assert _brightness(hass, first) == _brightness(hass, joined) > 10
    for switch in (first, joined):
        attrs = hass.states.get(switch.entity_id).attributes
        assert attrs["tanh_end_time"] == end.isoformat()
        assert attrs["tanh_duration"] == 3600 + shift
        assert attrs["tanh_end_shift"] == shift
    await _tick(hass, _only_timer(active), tick + PERIOD)
    for switch in (first, joined):
        assert _brightness(hass, switch) == 10
        assert switch.extra_state_attributes["tanh_end_shift"] == shift


async def test_tick_drift_and_runtime_window(hass, timers):
    """Reproject from the observed tick and honour runtime changes without rescheduling."""
    active, _ = timers
    _, switch = await _profile(
        hass,
        "aligned",
        **{**RAMP, "brightness_mode_time_light": 3600, "tanh_alignment_window": 30},
    )
    timer = _only_timer(active)
    tick = _event(hass, 19) - timedelta(seconds=30) - 30 * PERIOD
    await _tick(hass, timer, tick)
    assert switch.extra_state_attributes["tanh_end_shift"] == 25
    await _tick(hass, timer, tick + PERIOD + timedelta(milliseconds=750))
    assert switch.extra_state_attributes["tanh_end_shift"] == 25.75
    await _change(
        hass,
        switch,
        adapt_on_change=False,
        tanh_alignment_before_only=True,
        tanh_alignment_window=60,
    )
    assert switch.extra_state_attributes["tanh_end_shift"] == -33.75
    await _change(hass, switch, adapt_on_change=False, tanh_alignment_window=0)
    assert "tanh_end_shift" not in switch.extra_state_attributes
    assert _only_timer(active) is timer
