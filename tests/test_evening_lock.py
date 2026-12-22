"""Exercise solar limits and evening holds through real AL profiles and actions."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import astral.sun
import pytest
from homeassistant.components.adaptive_lighting import color_and_brightness
from homeassistant.components.adaptive_lighting.daylight_control import EveningLock
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.restore_state import RestoredExtraData
from homeassistant.util import dt as dt_util

try:
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:
    from tests.common import async_fire_time_changed

from . import test_brightness_dispatch
from .test_ambient_profile import WEATHER, attributes, configure, set_sun
from .test_explain import explain
from .test_simulator import simulate
from .test_switch import setup_switch

dispatch = test_brightness_dispatch.dispatch
NOON = datetime(2026, 3, 20, 12, tzinfo=UTC)
BASE = {
    "daylight_mode": "ambient",
    "ambient_base_brightness": 70,
    "ambient_fog_weight": -1,
    "weather_entity": WEATHER,
    "brightness_mode": "linear",
    "sunrise_time": "03:00:00",
    "sunset_time": "23:00:00",
    "brightness_mode_time_light": 600,
    "brightness_mode_time_dark": 0,
    "min_brightness": 10,
    "max_brightness": 95,
    "sleep_brightness": 2,
}
SCHEDULE = {"evening_lock_mode": "time", "evening_lock_time": "17:30:00"}


@pytest.fixture(autouse=True)
async def site(hass, freezer, monkeypatch):
    """Keep astronomical sunrise and sunset distinct from both AL ramps."""
    freezer.move_to(NOON)
    monkeypatch.setattr(color_and_brightness, "utcnow", dt_util.utcnow)
    await hass.config.async_update(latitude=0, longitude=0, time_zone="UTC")
    set_sun(hass)
    hass.states.async_set(WEATHER, "sunny")


async def advance(hass, freezer, instant):
    """Move the actual HA event clock, including scheduled locks and releases."""
    freezer.move_to(instant)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


@pytest.mark.parametrize("mode", ["ambient", "virtual", "windows"])
async def test_real_sun_limits_and_transitions(hass, mode):
    """Use real horizon events on a virtual plateau, preserving sleep and color."""
    _, switch = await setup_switch(
        hass,
        {
            **BASE,
            "daylight_mode": mode,
            "sun_up_max_brightness": 60,
            "sun_up_min_brightness": 60,
            "sun_down_max_brightness": 20,
            "sun_down_min_brightness": 20,
            "sun_down_transition": 1200,
            "sun_up_transition": 3600,
        },
    )
    curve = switch._sun_light_settings
    for event, duration, values in (
        (astral.sun.sunrise, 3600, (20, 40, 60)),
        (astral.sun.sunset, 1200, (60, 40, 20)),
    ):
        at = event(curve.astral_observer, NOON.date())
        for offset, expected in zip((0, duration // 2, duration), values, strict=True):
            t = at + timedelta(seconds=offset)
            assert curve.brightness_pct(t, False) == expected
            assert curve.brightness_pct(t, True) == 2
    assert curve.brightness_pct(NOON.replace(hour=23, minute=30), False) == 10
    await configure(hass, switch, max_brightness=35)
    assert switch._sun_light_settings.brightness_pct(NOON, False) == 35
    await configure(hass, switch, daylight_apply_to_profile=False, max_brightness=95)
    assert switch._sun_light_settings.brightness_pct(NOON, False) == 95
    key = "daylight_brightness_pct" if mode == "windows" else "ambient_brightness_pct"
    assert attributes(hass, switch)[key] == 60


@pytest.mark.parametrize("mode", ["time", "sunset"])
async def test_automatic_capture_release_and_suppression(hass, freezer, mode):
    """Capture an evening target once, pause automatic recapture and release at dawn."""
    start = NOON.replace(hour=17, minute=30)
    _, switch = await setup_switch(
        hass,
        {**BASE, **SCHEDULE, "evening_lock_mode": mode},
    )
    if mode == "sunset":
        start = astral.sun.sunset(
            switch._sun_light_settings.astral_observer,
            NOON.date(),
        )
    assert not attributes(hass, switch)["evening_locked"]
    await advance(hass, freezer, start)
    held = attributes(hass, switch)
    assert held["evening_locked"]
    assert held["evening_brightness_pct"] == 70
    release = astral.sun.sunrise(
        switch._sun_light_settings.astral_observer,
        NOON.date() + timedelta(days=1),
    )
    assert datetime.fromisoformat(held["evening_lock_until"]) == release
    hass.states.async_set(WEATHER, "fog")
    await hass.async_block_till_done()
    assert switch._ambient_brightness() == 70
    assert (await explain(hass, switch.entity_id))["brightness_pct"]["day_target"] == 70
    assert switch._sun_light_settings.brightness_pct(start, False) == 70
    assert switch._sun_light_settings.brightness_pct(start, True) == 2
    await configure(hass, switch, evening_lock=False)
    assert not attributes(hass, switch)["evening_locked"]
    assert switch._ambient_brightness() == 50
    await configure(hass, switch, brightness_tolerance=4)
    assert not attributes(hass, switch)["evening_locked"]
    await configure(hass, switch, evening_lock=True)
    assert attributes(hass, switch)["evening_brightness_pct"] == 50
    hass.states.async_set(WEATHER, "sunny")
    await hass.async_block_till_done()
    await advance(hass, freezer, release - timedelta(seconds=1))
    assert switch._ambient_brightness() == 50
    await advance(hass, freezer, release)
    assert not attributes(hass, switch)["evening_locked"]
    assert switch._ambient_brightness() == 70


async def held_until_dawn(hass, freezer, transition=3600, night_max=20):
    """Capture 70 before sunset, then introduce a fresh daytime estimate of 50."""
    entry, switch = await setup_switch(
        hass,
        {
            **BASE,
            **SCHEDULE,
            "sun_up_transition": transition,
            "sun_down_max_brightness": night_max,
        },
    )
    await advance(hass, freezer, NOON.replace(hour=17, minute=30))
    held = attributes(hass, switch)
    assert held["evening_brightness_pct"] == 70
    sunrise = datetime.fromisoformat(held["evening_lock_until"])
    await advance(hass, freezer, sunrise - timedelta(minutes=1))
    hass.states.async_set(WEATHER, "fog")
    await hass.async_block_till_done()
    assert attributes(hass, switch)["ambient_brightness_pct"] == 70
    return entry, switch, sunrise


@pytest.mark.parametrize("night_max", [20, 100])
async def test_sunrise_release_survives_reload(hass, freezer, night_max):
    """The lock ends at sunrise but its endpoint fades into the new day."""
    entry, switch, sunrise = await held_until_dawn(hass, freezer, night_max=night_max)
    await advance(hass, freezer, sunrise)
    attrs = attributes(hass, switch)
    assert not attrs["evening_locked"]
    assert attrs["evening_brightness_pct"] is None
    assert attrs["evening_lock_until"] is None
    assert attrs["ambient_brightness_pct"] == 70
    await advance(hass, freezer, sunrise + timedelta(minutes=30))
    assert (await explain(hass, switch.entity_id))["brightness_pct"]["day_target"] == 60
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    attrs = attributes(hass, switch)
    assert not attrs["evening_locked"]
    assert attrs["ambient_brightness_pct"] == 60
    await advance(hass, freezer, sunrise + timedelta(hours=1))
    assert (await explain(hass, switch.entity_id))["brightness_pct"]["day_target"] == 50


async def test_release_blends_to_profile_cap(hass, freezer):
    """An unreachable day minimum must not cause early arrival at the cap."""
    _, switch = await setup_switch(
        hass,
        {
            **BASE,
            "max_brightness": 40,
            "sun_up_min_brightness": 80,
            "sun_down_max_brightness": 20,
            "sun_up_transition": 600,
        },
    )
    await advance(hass, freezer, NOON.replace(hour=21))
    await configure(hass, switch, evening_lock=True)
    hold = attributes(hass, switch)
    assert hold["evening_brightness_pct"] == 20
    sunrise = datetime.fromisoformat(hold["evening_lock_until"])
    for seconds, expected in ((0, 20), (300, 30), (600, 40)):
        await advance(hass, freezer, sunrise + timedelta(seconds=seconds))
        assert switch._ambient_brightness() == expected


async def test_extending_duration_does_not_revive_finished_hold(hass, freezer):
    """Once the blend ends, extending it must not revive the evening reference."""
    _, switch, sunrise = await held_until_dawn(
        hass,
        freezer,
        transition=600,
        night_max=100,
    )
    await advance(hass, freezer, sunrise + timedelta(minutes=30))
    assert switch._ambient_brightness() == 50
    assert switch.extra_restore_state_data is None
    await configure(hass, switch, sun_up_transition=3600)
    assert switch._ambient_brightness() == 50


async def test_sunrise_release_lookahead(hass, freezer):
    """An AL command crossing sunrise sees the fade without releasing the live hold."""
    _, switch, _ = await held_until_dawn(hass, freezer)
    curve = switch._sun_light_settings
    for seconds, expected in ((60, 70), (1860, 60), (3660, 50)):
        assert curve.get_settings(False, seconds)["brightness_pct"] == expected
    assert curve.get_settings(True, 1860)["brightness_pct"] == 2
    assert attributes(hass, switch)["evening_locked"]
    assert switch._ambient_brightness() == 70


@pytest.mark.parametrize(
    ("transition", "early", "start", "midpoint"),
    [(0, False, 50, 50), (3600, True, 20, 35)],
)
async def test_no_hold_blend_for_instant_or_manual_release(
    hass,
    freezer,
    transition,
    early,
    start,
    midpoint,
):
    """Early release resumes the ordinary night-to-day curve immediately."""
    _, switch, sunrise = await held_until_dawn(hass, freezer, transition)
    if early:
        await configure(hass, switch, evening_lock=False)
        assert switch._ambient_brightness() == 20
    await advance(hass, freezer, sunrise)
    assert not attributes(hass, switch)["evening_locked"]
    assert switch._ambient_brightness() == start
    await advance(hass, freezer, sunrise + timedelta(minutes=30))
    assert switch._ambient_brightness() == midpoint


@pytest.mark.parametrize("multicast", [False, True])
async def test_lock_only_action_never_dispatches(hass, dispatch, multicast):
    """An event may freeze ALC while the normal interval retains light ownership."""
    switch, lights, groups, _ = await dispatch(
        (51, 51, 0),
        zwave_multicast=multicast,
        **BASE,
    )
    await configure(hass, switch, evening_lock=True)
    hass.states.async_set(WEATHER, "fog")
    await hass.async_block_till_done()
    await configure(hass, switch, evening_lock_time="18:35:00")
    assert attributes(hass, switch)["evening_brightness_pct"] == 70
    await configure(hass, switch, evening_lock=True)
    assert attributes(hass, switch)["evening_brightness_pct"] == 70
    assert all(not light.commands for light in lights)
    assert not groups
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    if multicast:
        assert [group["value"] for group in groups] == [69]
        assert set(groups[0]["entity_id"]) == {light.entity_id for light in lights[:2]}
        assert all(not light.commands for light in lights)
    else:
        assert not groups
        assert [light.commands[0]["brightness"] for light in lights[:2]] == [178, 178]
        assert not lights[2].commands


async def test_reset_manual_and_restore_separate_profiles(hass):
    """An active lock survives reload and compatible restart but stays profile-local."""
    entry, first = await setup_switch(hass, BASE)
    await configure(hass, first, evening_lock=True)
    assert "evening_lock" not in first._current_settings
    saved = first.extra_restore_state_data.as_dict()
    hass.states.async_set(WEATHER, "fog")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    attrs = attributes(hass, first)
    assert attrs["evening_brightness_pct"] == 70
    assert attrs["ambient_brightness_pct"] == 70
    _, second = await setup_switch(hass, {**BASE, "name": "second"})
    assert second._ambient_brightness() == 50
    with patch(
        "homeassistant.helpers.restore_state.RestoreEntity.async_get_last_extra_data",
        return_value=RestoredExtraData(saved),
    ):
        _, restored = await setup_switch(hass, {**BASE, "name": "restored"})
        assert restored._ambient_brightness() == 70
        _, changed = await setup_switch(
            hass,
            {**BASE, "name": "changed", "weather_entity": "weather.other"},
        )
        assert not attributes(hass, changed)["evening_locked"]
    await configure(hass, restored, max_brightness=55)
    assert restored._ambient_brightness() == 55
    await configure(hass, restored, evening_lock=False)
    assert restored._ambient_brightness() == 50


async def test_preview_and_simulation_isolated(hass):
    """A scheduled simulator hold is independent of a live manual reference."""
    _, switch = await setup_switch(
        hass,
        {
            **BASE,
            **SCHEDULE,
            "sun_down_max_brightness": 30,
            "daylight_apply_to_profile": False,
        },
    )
    await configure(hass, switch, evening_lock=True)
    before = switch.extra_restore_state_data.as_dict()
    result = await simulate(
        hass,
        switch,
        date="2026-03-20",
        weather="fog",
        step_minutes=60,
    )
    assert result["samples"][21]["profile"]["day_brightness_pct"] == 50
    assert result["samples"][21]["profile"]["brightness_pct"] == 95
    assert switch.extra_restore_state_data.as_dict() == before
    assert switch._ambient_brightness() == 70
    assert switch._sun_light_settings.brightness_pct(NOON, False) == 95


async def test_no_lock_for_non_alc_profiles(hass):
    """Reject an explicit hold before changing any unrelated setting."""
    _, switch = await setup_switch(hass, {})
    original = switch._current_settings.copy()
    with pytest.raises(ServiceValidationError):
        await configure(hass, switch, evening_lock=True, min_brightness=45)
    assert switch._current_settings == original
    assert "evening_locked" not in attributes(hass, switch)


@pytest.mark.parametrize(
    ("level", "until"),
    [
        (False, "2026-03-20T16:00:00+00:00"),
        (0, "2026-03-20T16:00:00+00:00"),
        (101, "2026-03-20T16:00:00+00:00"),
        (22, "2026-03-20T12:00:00+00:00"),
        (43, "invalid"),
        (47, "2026-03-21T05:00:00"),
        (47, "2027-03-21T05:00:00+00:00"),
    ],
)
def test_ignore_bad_restore(level, until):
    """Expired and malformed saved values cannot block a new hold."""
    assert EveningLock.restore({"level": level, "until": until}, NOON) is None


@pytest.mark.parametrize("mode", ["simple", "windows"])
async def test_dormant_controls_do_not_adapt(hass, dispatch, mode):
    """An unused limit should not interrupt an ongoing transition."""
    switch, lights, groups, _ = await dispatch((51, 51, 0), daylight_mode=mode)
    await configure(hass, switch, sun_up_max_brightness=60, weather_hysteresis=180)
    assert all(not light.commands for light in lights)
    assert not groups


@pytest.mark.parametrize("mode", ["sunset", "time"])
async def test_simulator_uses_exact_evening_boundary(hass, mode):
    """A short transition at sunset must not change the sampled reference."""
    _, switch = await setup_switch(
        hass,
        {
            **BASE,
            **SCHEDULE,
            "evening_lock_mode": mode,
            "sun_down_max_brightness": 20,
            "sun_down_transition": 30,
        },
    )
    result = await simulate(hass, switch, date="2026-03-20", step_minutes=60)
    for hour in (0, 1, 21, 22, 23):
        assert result["samples"][hour]["profile"]["day_brightness_pct"] == 70
    assert not attributes(hass, switch)["evening_locked"]
