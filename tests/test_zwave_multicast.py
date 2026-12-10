"""Unit tests for optional Z-Wave multicast adaptation."""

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
)
from homeassistant.const import STATE_ON
from homeassistant.core import Context, State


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
        last_service_data={},
        get_adaption_control_attributes=Mock(
            side_effect=lambda _, light: (
                LightControlAttributes.NONE
                if manual and light == lights[1]
                else LightControlAttributes.BRIGHTNESS
            ),
        ),
    )

    def record(command, context_id, *, transition_grace):
        if failure == "bookkeeping" and command["entity_id"] == lights[1]:
            raise RuntimeError("failure before transmission")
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
