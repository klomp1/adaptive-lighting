"""Unit tests for optional Z-Wave multicast adaptation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.adaptive_lighting import zwave_multicast as mc
from homeassistant.components.adaptive_lighting.adaptation_utils import (
    LightControlAttributes,
)
from homeassistant.components.adaptive_lighting.const import (
    CONF_ZWAVE_MULTICAST,
    VALIDATION_TUPLES,
    TakeOverControlMode,
)
from homeassistant.components.adaptive_lighting.switch import AdaptiveLightingManager
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import Context, State
from homeassistant.setup import async_setup_component


def test_default_disabled():
    """Existing profiles must remain unchanged."""
    assert (
        next(d for k, d, _ in VALIDATION_TUPLES if k == CONF_ZWAVE_MULTICAST) is False
    )


@pytest.mark.parametrize(
    ("brightness", "duration", "expected"),
    [
        (1, 55, ("network", 1, 55)),
        (128, 55, ("network", 50, 55)),
        (255, 127, ("network", 99, 127)),
        (0, 55, None),
        (256, 55, None),
        (128, 0, None),
        (128, 128, None),
        (128, 55.5, None),
        (True, 55, None),
    ],
)
def test_command_key(brightness, duration, expected):
    """Group only supported targets and transition durations."""
    assert (
        mc.command_key(
            ("network", 1),
            {
                "entity_id": "light.one",
                "brightness": brightness,
                "transition": duration,
            },
        )
        == expected
    )


def test_color_not_multicast():
    """Leave mixed commands to AL."""
    assert (
        mc.command_key(
            ("network", 1),
            {
                "entity_id": "light.one",
                "brightness": 128,
                "transition": 55,
                "color_temp_kelvin": 2700,
            },
        )
        is None
    )


@pytest.mark.parametrize(
    ("manual", "different_network", "failure", "expected_mc", "expected_sc"),
    [
        (False, False, None, 1, 0),
        (True, False, None, 0, 1),
        (False, True, None, 0, 2),
        (False, False, "service", 1, 0),
        (False, False, "bookkeeping", 0, 2),
    ],
)
async def test_dispatch(
    monkeypatch,
    manual,
    different_network,
    failure,
    expected_mc,
    expected_sc,
):
    """Batch compatible targets and retain manual control and failure policy."""
    lights = ["light.one", "light.two"]
    states = {light: State(light, STATE_ON) for light in lights}
    call = AsyncMock(
        side_effect=RuntimeError("failure") if failure == "service" else None,
    )
    hass = SimpleNamespace(
        states=states,
        is_stopping=False,
        services=SimpleNamespace(async_call=call),
    )
    manager = SimpleNamespace(
        turn_off_locks={},
        turn_off_in_progress=Mock(return_value=False),
        is_transition_timer_running=Mock(return_value=False),
        adaptation_tasks_brightness={},
        adaptation_tasks_color={},
        transition_timers={},
        pending_transition_context_ids={},
        last_service_data={},
        last_manual_control_state={},
        pending_manual_control_state={},
        get_adaption_control_attributes=Mock(
            side_effect=lambda _, light: (
                LightControlAttributes.NONE
                if manual and light == lights[1]
                else LightControlAttributes.BRIGHTNESS
            ),
        ),
    )

    def record(command, context_id, *, transition_grace, brightness_tolerance):
        assert brightness_tolerance == 2
        if failure == "bookkeeping" and command["entity_id"] == lights[1]:
            raise RuntimeError
        manager.last_service_data[command["entity_id"]] = command.copy()

    manager.record_adaptation_command = Mock(side_effect=record)

    async def prepare(light, **kwargs):
        return SimpleNamespace(
            max_length=1,
            initial_sleep=False,
            next_service_call_data=AsyncMock(
                return_value={
                    "entity_id": light,
                    "brightness": 128,
                    "transition": 55,
                },
            ),
        )

    settings = object()
    switch = SimpleNamespace(
        hass=hass,
        manager=manager,
        lights=lights,
        is_on=True,
        _removed=False,
        _sun_light_settings=settings,
        sleep_mode_switch=SimpleNamespace(is_on=False),
        _zwave_multicast=True,
        _transition_brightness_tolerance=2,
        _name="test",
        prepare_adaptation_data=prepare,
        _adapt_light=AsyncMock(),
    )
    monkeypatch.setattr(
        mc,
        "eligible_node",
        lambda _, light: (
            "other" if different_network and light == lights[1] else "network",
            lights.index(light) + 1,
        ),
    )
    ctx = Context()
    await mc.adapt_multicast(
        switch,
        list(states.items()),
        ctx,
        55,
        2,
        settings,
        False,
    )
    assert call.await_count == expected_mc
    assert switch._adapt_light.await_count == expected_sc
    if expected_mc:
        call.assert_awaited_once_with(
            "zwave_js",
            "multicast_set_value",
            {
                "entity_id": lights,
                "broadcast": False,
                "command_class": 38,
                "endpoint": 0,
                "property": "targetValue",
                "value": 50,
                "options": {"transitionDuration": "55s"},
            },
            blocking=True,
            context=ctx,
        )
        assert manager.record_adaptation_command.call_count == 2
    if failure == "bookkeeping":
        assert not manager.last_service_data
        for light in lights:
            switch._adapt_light.assert_any_await(light, ctx, 55, force=False)
    elif failure == "service":
        # An uncertain transmission may have reached the lights.
        assert set(manager.last_service_data) == set(lights)

    if failure is not None:
        # Simulate the next eligible interval after any transitions have ended.
        failure = None
        call.side_effect = None
        call.reset_mock()
        switch._adapt_light.reset_mock()
        next_context = Context()
        await mc.adapt_multicast(
            switch,
            list(states.items()),
            next_context,
            55,
            2,
            settings,
            False,
        )
        call.assert_awaited_once_with(
            "zwave_js",
            "multicast_set_value",
            {
                "entity_id": lights,
                "broadcast": False,
                "command_class": 38,
                "endpoint": 0,
                "property": "targetValue",
                "value": 50,
                "options": {"transitionDuration": "55s"},
            },
            blocking=True,
            context=next_context,
        )
        switch._adapt_light.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "turned_off"),
    [
        ("bookkeeping", False),
        ("bookkeeping", True),
        ("service_not_found", False),
    ],
)
async def test_pre_send_failure_restores_bookkeeping(
    hass,
    monkeypatch,
    failure,
    turned_off,
):
    """Restore prior comparisons and transition tracking before falling back."""
    assert await async_setup_component(hass, "light", {})
    lights = ["light.one", "light.two"]
    for light in lights:
        hass.states.async_set(light, STATE_ON, {"brightness": 64})

    manager = AdaptiveLightingManager(hass)
    brightness = LightControlAttributes.BRIGHTNESS
    color = LightControlAttributes.COLOR
    prior_targets = {
        light: {"entity_id": light, "brightness": 64, "transition": 10}
        for light in lights
    }
    prior_manual_states = {
        light: {brightness: {"brightness": 50}, color: {"color_temp_kelvin": 2700}}
        for light in lights
    }
    prior_manual_contexts = {
        light: {brightness: "earlier-brightness", color: "earlier-color"}
        for light in lights
    }
    manager.last_service_data.update(
        (light, target.copy()) for light, target in prior_targets.items()
    )
    manager.last_manual_control_state.update(
        (light, states.copy()) for light, states in prior_manual_states.items()
    )
    manager.pending_manual_control_state.update(
        (light, contexts.copy()) for light, contexts in prior_manual_contexts.items()
    )

    recorded_timers = []
    original_record = manager.record_adaptation_command

    def record(command, context_id, *, transition_grace, brightness_tolerance):
        assert brightness_tolerance == 2
        task = original_record(
            command,
            context_id,
            transition_grace=transition_grace,
            brightness_tolerance=brightness_tolerance,
        )
        assert task is not None
        recorded_timers.append(task)
        if failure == "bookkeeping" and command["entity_id"] == lights[1]:
            if turned_off:
                hass.states.async_set(lights[1], STATE_OFF)
            msg = "failed after updating the second light"
            raise RuntimeError(msg)
        return task

    async def check_fallback(light, context, transition, *, force):
        assert manager.last_service_data == prior_targets
        assert manager.last_manual_control_state == prior_manual_states
        assert manager.pending_manual_control_state == prior_manual_contexts
        assert not manager.pending_transition_context_ids
        assert not manager.transition_timers

    async def prepare(light, **kwargs):
        return SimpleNamespace(
            max_length=1,
            initial_sleep=False,
            next_service_call_data=AsyncMock(
                return_value={
                    "entity_id": light,
                    "brightness": 128,
                    "transition": 55,
                },
            ),
        )

    monkeypatch.setattr(manager, "record_adaptation_command", record)
    monkeypatch.setattr(
        mc,
        "eligible_node",
        lambda _, light: ("network", lights.index(light) + 1),
    )
    multicast = AsyncMock()
    if failure == "bookkeeping":
        hass.services.async_register("zwave_js", "multicast_set_value", multicast)

    settings = object()
    context = Context()
    switch = SimpleNamespace(
        hass=hass,
        manager=manager,
        lights=lights,
        is_on=True,
        sleep_mode_switch=SimpleNamespace(is_on=False),
        enabled_adaptation_attributes=LightControlAttributes.BRIGHTNESS,
        _take_over_control_mode=TakeOverControlMode.PAUSE_ALL,
        _sun_light_settings=settings,
        _zwave_multicast=True,
        _transition_brightness_tolerance=2,
        _removed=False,
        _name="test",
        prepare_adaptation_data=prepare,
        _adapt_light=AsyncMock(side_effect=check_fallback),
    )

    try:
        await mc.adapt_multicast(
            switch,
            [(light, hass.states.get(light)) for light in lights],
            context,
            55,
            2,
            settings,
            False,
        )
        await hass.async_block_till_done()

        assert len(recorded_timers) == len(lights)
        assert all(task.cancelled() for task in recorded_timers)
        multicast.assert_not_awaited()
        targets = lights[:1] if turned_off else lights
        assert switch._adapt_light.await_count == len(targets)
        for light in targets:
            switch._adapt_light.assert_any_await(light, context, 55, force=False)
    finally:
        for task in recorded_timers:
            task.cancel()
        await asyncio.gather(*recorded_timers, return_exceptions=True)
