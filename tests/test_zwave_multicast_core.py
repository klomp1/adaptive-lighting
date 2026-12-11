"""Exercise Adaptive Lighting through Home Assistant's Z-Wave service."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.adaptive_lighting import zwave_multicast
from homeassistant.components.adaptive_lighting.adaptation_utils import (
    LightControlAttributes,
)
from homeassistant.components.adaptive_lighting.switch import (
    AdaptiveLightingManager,
)
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION, STATE_ON
from homeassistant.core import Context
from homeassistant.setup import async_setup_component

pytestmark = pytest.mark.skipif(
    (MAJOR_VERSION, MINOR_VERSION) < (2026, 12),
    reason="Home Assistant 2026.12 introduced typed multicast target errors",
)


@pytest.fixture
async def manager(hass):
    """Set up AL's real bookkeeping and release timers on teardown."""
    assert await async_setup_component(hass, "light", {})
    manager = AdaptiveLightingManager(hass)
    try:
        yield manager
    finally:
        manager.disable()


@pytest.mark.parametrize(
    ("failure", "expected_multicasts", "expected_singlecasts"),
    [
        ("none", 1, 0),
        ("no_nodes", 0, 2),
        ("mixed_networks", 0, 2),
        ("driver_not_ready", 0, 2),
        ("callback", 1, 0),
    ],
)
async def test_core_service_dispatch(
    hass,
    manager,
    monkeypatch,
    failure,
    expected_multicasts,
    expected_singlecasts,
):
    """Fall back only if the Core service rejects the call before sending."""
    from homeassistant.components.zwave_js import services
    from zwave_js_server.exceptions import FailedZWaveCommand

    services.async_setup_services(hass)
    lights = ("light.first_dimmer", "light.second_dimmer")
    for light in lights:
        hass.states.async_set(light, STATE_ON, {"brightness": 64})
        manager.last_service_data[light] = {"brightness": 64}

    send_command = AsyncMock(return_value={"result": {"status": 255}})
    if failure == "callback":
        send_command.side_effect = FailedZWaveCommand(
            "multicast",
            204,
            "Controller callback failed",
        )
    client = SimpleNamespace(
        driver=SimpleNamespace(controller=SimpleNamespace(home_id=1234)),
        async_send_command=send_command,
    )
    nodes = {
        light: Mock(node_id=node_id, client=client, values={})
        for node_id, light in enumerate(lights, start=1)
    }
    if failure == "mixed_networks":
        nodes[lights[1]].client = SimpleNamespace(
            driver=SimpleNamespace(controller=SimpleNamespace(home_id=5678)),
        )
    if failure == "driver_not_ready":
        nodes[lights[1]].client = SimpleNamespace(driver=None)
    monkeypatch.setattr(
        zwave_multicast,
        "eligible_node",
        lambda _, light: ("network", nodes[light].node_id),
    )
    resolve = Mock(return_value=set() if failure == "no_nodes" else set(nodes.values()))
    monkeypatch.setattr(services, "async_get_nodes_from_targets", resolve)

    async def prepare(light, **kwargs):
        return SimpleNamespace(
            max_length=1,
            initial_sleep=False,
            next_service_call_data=AsyncMock(
                return_value={"entity_id": light, "brightness": 128, "transition": 55},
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
        enabled_adaptation_attributes=LightControlAttributes.BRIGHTNESS,
        _zwave_multicast=True,
        _name="Core multicast",
        prepare_adaptation_data=prepare,
        _adapt_light=AsyncMock(),
    )
    context = Context()
    await zwave_multicast.adapt_multicast(
        switch,
        [(light, hass.states.get(light)) for light in lights],
        context,
        55,
        2,
        settings,
        False,
    )

    resolve.assert_called_once()
    assert send_command.await_count == expected_multicasts
    assert switch._adapt_light.await_count == expected_singlecasts
    if expected_singlecasts:
        assert not manager.transition_timers
        for light in lights:
            switch._adapt_light.assert_any_await(light, context, 55, force=False)
            assert manager.last_service_data[light] == {"brightness": 64}
    if expected_multicasts:
        assert all(manager.is_transition_timer_running(light) for light in lights)
        assert all(
            manager.last_service_data[light]["brightness"] == 128 for light in lights
        )
        message, _schema = send_command.await_args.args
        assert message["command"] == "multicast_group.set_value"
        assert set(message["nodeIDs"]) == {1, 2}
        assert message["valueId"] == {
            "commandClass": 38,
            "endpoint": 0,
            "property": "targetValue",
        }
        assert message["value"] == 50
        assert message["options"] == {"transitionDuration": "55s"}
