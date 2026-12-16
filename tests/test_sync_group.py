"""Verify shared interval scheduling through Home Assistant switch and light services."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.adaptive_lighting import color_and_brightness
from homeassistant.components.adaptive_lighting import switch as al_switch
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON

from . import test_brightness_dispatch
from .test_brightness_dispatch import _change
from .test_switch import setup_switch

dispatch = test_brightness_dispatch.dispatch
PERIOD = timedelta(seconds=59.5)


@pytest.fixture
def timers(monkeypatch):
    """Observe registered timers without advancing unrelated Home Assistant jobs."""
    active = []
    pending = []

    def track(hass, action, interval):
        job = (interval, action)
        active.append(job)
        return lambda: active.remove(job)

    def delay(hass, delay, action):
        pending.append(action)
        return lambda: pending.remove(action)

    monkeypatch.setattr(al_switch, "async_track_time_interval", track)
    monkeypatch.setattr(al_switch, "async_call_later", delay)
    return active, pending


async def _profile(hass, name, **options):
    return await setup_switch(
        hass,
        {
            "name": name,
            "lights": [],
            "sync_group": "shared",
            "interval": 59,
            "transition": 55,
            **options,
        },
    )


async def _toggle(hass, switch, service):
    await hass.services.async_call(
        "switch",
        service,
        {ATTR_ENTITY_ID: switch.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()


def _only_timer(active):
    (job,) = active
    return job


async def _tick(hass, job, when):
    _, action = job
    if result := action(when):
        await result
    await hass.async_block_till_done()


def _brightness(hass, switch):
    return hass.states.get(switch.entity_id).attributes["brightness_pct"]


async def test_group_lifetime(hass, timers):
    """Late joins and departures keep the original clock until the last exit."""
    active, pending = timers
    first, reference = await _profile(hass, "reference")
    timer = _only_timer(active)
    assert timer[0] == PERIOD
    second, lights = await _profile(hass, "lights")
    assert not pending
    assert _only_timer(active) is timer

    await _toggle(hass, reference, SERVICE_TURN_OFF)
    assert _only_timer(active) is timer
    await _toggle(hass, reference, SERVICE_TURN_ON)
    assert _only_timer(active) is timer
    assert await hass.config_entries.async_unload(first.entry_id)
    assert _only_timer(active) is timer

    await _toggle(hass, lights, SERVICE_TURN_OFF)
    assert not active
    await _toggle(hass, lights, SERVICE_TURN_ON)
    assert len(active) == 1
    assert await hass.config_entries.async_unload(second.entry_id)
    assert not active
    assert not pending


async def test_group_scheduling_is_isolated(hass, timers):
    """Keep different groups, incompatible intervals and ungrouped profiles apart."""
    active, pending = timers
    await _profile(hass, "reference")
    await _profile(hass, "same_period", interval=58, send_split_delay=1000)
    await _profile(hass, "longer", interval=61)
    await _profile(hass, "other", sync_group="other")
    await _profile(hass, "independent", sync_group="")
    assert len(pending) == 1
    assert sorted(period for period, _ in active) == [
        PERIOD,
        PERIOD,
        PERIOD + timedelta(seconds=2),
    ]


async def test_change_group_during_stagger(hass, timers):
    """Runtime changes retire standalone timers and preserve an existing group."""
    active, pending = timers
    _, first = await _profile(hass, "first", sync_group="")
    _, second = await _profile(hass, "second", sync_group="")
    assert len(pending) == 2
    await _change(hass, first, sync_group="shared", adapt_on_change=False)
    timer = _only_timer(active)
    assert len(pending) == 1
    await _change(hass, second, sync_group="shared", adapt_on_change=False)
    await _change(hass, first, max_brightness=87, adapt_on_change=False)
    assert not pending
    assert _only_timer(active) is timer
    await _change(hass, second, send_split_delay=250, adapt_on_change=False)
    assert len(active) == 2
    assert active[0] is timer
    assert active[1][0] == PERIOD + timedelta(milliseconds=250)
    await _change(hass, second, send_split_delay=0, adapt_on_change=False)
    assert _only_timer(active) is timer
    await _change(hass, first, sync_group="", adapt_on_change=False)
    assert len(pending) == 1
    assert _only_timer(active) is timer
    await _change(hass, second, use_defaults="configuration", adapt_on_change=False)
    assert len(pending) == 2
    assert not active


async def test_group_only_change_preserves_lit_fade(hass, timers, dispatch):
    """Joining and leaving during a fade must not reset it or send commands."""
    active, pending = timers
    _, reference = await _profile(
        hass,
        "reference",
        min_brightness=50,
        max_brightness=50,
    )
    timer = _only_timer(active)
    physical, (light,), _, _ = await dispatch((39,), interval=59)
    await physical._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert light.commands == [{"brightness": 128, "transition": 55}]
    fade = physical.manager.transition_timers[light.entity_id].task
    light.commands.clear()

    # Omit adapt_on_change deliberately to exercise its normal default.
    for group in ("shared", ""):
        await _change(hass, physical, sync_group=group)
        assert _only_timer(active) is timer
        assert len(pending) == (0 if group else 1)
        assert _brightness(hass, physical) == _brightness(hass, reference) == 50
        assert not light.commands
        assert physical.manager.transition_timers[light.entity_id].task is fade
        assert not fade.done()


@pytest.mark.parametrize("mode", ["singlecast", "multicast", "fallback"])
async def test_group_uses_one_instant_through_dispatch(
    hass,
    timers,
    dispatch,
    monkeypatch,
    mode,
):
    """A real lamp adaptation must use the same ramp sample as its reference."""
    active, pending = timers
    settings = {
        "sync_group": "shared",
        "interval": 59,
        "transition": 55,
        "sunrise_time": "07:00:00",
        "sunset_time": "19:00:00",
        "brightness_mode": "tanh",
        "normalize_tanh": True,
        "brightness_mode_time_dark": 0,
        "brightness_mode_time_light": 3600,
        "min_brightness": 10,
        "max_brightness": 87,
    }
    # The scheduled time + 55 seconds falls exactly halfway through sunset.
    when = datetime(2026, 6, 15, 18, 29, 5, tzinfo=ZoneInfo(hass.config.time_zone))
    tick = when.astimezone(UTC)
    # A fresh clock read during the per-light or multicast pass would be wrong.
    monkeypatch.setattr(color_and_brightness, "utcnow", lambda: tick + PERIOD)
    _, reference = await _profile(hass, "reference", **settings)
    timer = _only_timer(active)
    await _tick(hass, timer, tick - PERIOD)
    assert _brightness(hass, reference) > 48.5
    physical, lights, groups, clock = await dispatch(
        (39, 39),
        zwave_multicast=mode != "singlecast",
        rejection=mode == "fallback",
        **settings,
    )
    assert not pending
    assert _only_timer(active) is timer
    await _tick(hass, timer, tick)
    expected = _brightness(hass, reference)
    assert expected == pytest.approx(48.5)
    assert _brightness(hass, physical) == expected
    assert physical._settings["brightness_pct"] == expected
    if mode != "singlecast":
        (group,) = groups
        assert set(group[ATTR_ENTITY_ID]) == {light.entity_id for light in lights}
        assert group["value"] == 48
        assert group["options"] == {"transitionDuration": "55s"}
    else:
        assert not groups
    if mode == "multicast":
        assert all(not light.commands for light in lights)
    else:
        for light in lights:
            assert light.commands == [{"brightness": 124, "transition": 55}]

    # A one-off command still uses its own transition and current wall time.
    # Publishing a state update afterwards must preserve the shared reference.
    await clock.advance(57)
    monkeypatch.setattr(
        color_and_brightness,
        "utcnow",
        lambda: tick + timedelta(hours=1),
    )
    await hass.services.async_call(
        "adaptive_lighting",
        "apply",
        {
            ATTR_ENTITY_ID: physical.entity_id,
            "lights": [lights[0].entity_id],
            "transition": 1,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    physical.async_write_ha_state()
    assert lights[0].commands[-1] == {"brightness": 26, "transition": 1}
    assert _brightness(hass, physical) == _brightness(hass, reference) == expected


async def test_group_keeps_individual_sleep_and_targets(hass, timers):
    """Sharing a timer leaves the profile's own limits and sleep switch intact."""
    active, _ = timers
    _, first = await _profile(hass, "first", min_brightness=80, max_brightness=80)
    _, second = await _profile(hass, "second", min_brightness=70, max_brightness=70)
    timer = _only_timer(active)
    await _toggle(hass, first.sleep_mode_switch, SERVICE_TURN_ON)
    await _tick(hass, timer, datetime.now(UTC))
    assert _brightness(hass, first) == 1
    assert _brightness(hass, second) == 70
    await _toggle(hass, first.sleep_mode_switch, SERVICE_TURN_OFF)
    await _tick(hass, timer, datetime.now(UTC) + PERIOD)
    assert _brightness(hass, first) == 80
    assert _brightness(hass, second) == 70
