"""Verify the opted-in startup order with HA lights and profile actions."""

import pytest
from homeassistant.components.adaptive_lighting import startup
from homeassistant.components.adaptive_lighting.adaptation_utils import (
    LightControlAttributes,
)
from homeassistant.components.adaptive_lighting.const import DOMAIN
from homeassistant.components.light import DATA_COMPONENT, ColorMode
from homeassistant.const import STATE_ON
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component

from .test_brightness_dispatch import _change, _DispatchLight
from .test_switch import MockConfigEntry

SETTINGS = "automation.configure_profiles"
LIGHTS = "automation.manage_lights"


async def _running(hass, entity, count):
    hass.states.async_set(entity, STATE_ON, {"current": count})
    await hass.async_block_till_done()


async def _prepare(hass, *, only_once=False, sync_group=""):
    assert await async_setup_component(hass, "light", {})
    lights = [
        _DispatchLight(i, value, ColorMode.BRIGHTNESS)
        for i, value in enumerate([255, 0, None, 210, 215, 220])
    ]
    await hass.data[DATA_COMPONENT].async_add_entities(lights)
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            data={
                "name": name,
                "lights": targets,
                "initial_transition": 1,
                "min_brightness": 100,
                "max_brightness": 100,
                "intercept": False,
                "sync_group": sync_group,
                "only_once": only_once,
                "detect_non_ha_changes": True,
                "zwave_multicast": True,
            },
        )
        for name, targets in (
            ("reference", []),
            ("physical", [light.entity_id for light in lights]),
        )
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    await _running(hass, SETTINGS, 0)
    await _running(hass, LIGHTS, 0)
    hass.data[startup.KEY] = startup.Startup(
        hass, [entry.entry_id for entry in entries], SETTINGS, LIGHTS
    )
    for entry in entries:
        if entry.state.value != "loaded":
            assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    switches = [hass.data[DOMAIN][entry.entry_id]["switch"] for entry in entries]
    assert all(not light.commands for light in lights)
    return switches, lights


async def _configure(hass, switch, level):
    await _change(
        hass, switch, min_brightness=level, max_brightness=level, adapt_on_change=False
    )


@pytest.mark.parametrize("sync_group", ["", "shared"])
async def test_wait_for_both_owners(hass, sync_group):
    """Do not apply defaults, stale group targets, or commands to ineligible members."""
    (ref, physical), lights = await _prepare(hass, sync_group=sync_group)
    await _running(hass, SETTINGS, 1)
    await _running(hass, LIGHTS, 1)
    await _configure(hass, ref, 88)
    await physical._async_update_at_interval_action()
    assert hass.states.get(ref.entity_id).attributes.get("brightness_pct") is None
    await _running(hass, SETTINGS, 2)
    await _configure(hass, physical, 40)
    await _running(hass, SETTINGS, 1)
    assert hass.states.get(ref.entity_id).attributes.get("brightness_pct") is None
    await _running(hass, SETTINGS, 0)
    assert hass.states.get(ref.entity_id).attributes["brightness_pct"] == 88
    assert all(not light.commands for light in lights)
    physical.manager.add_manual_control_attributes(
        lights[3].entity_id, LightControlAttributes.ALL
    )
    lights[4].report_brightness(0)

    async def multicast(call):
        pass

    hass.services.async_register("zwave_js", "multicast_set_value", multicast)
    await hass.services.async_call(
        "zwave_js",
        "multicast_set_value",
        {
            "entity_id": [lights[5].entity_id],
            "command_class": 32,
            "property": "targetValue",
            "value": 0,
        },
        blocking=True,
    )
    await _running(hass, LIGHTS, 0)
    assert lights[0].commands == [{"brightness": 102, "transition": 1}]
    assert all(not light.commands for light in lights[1:])
    assert startup.KEY not in hass.data
    await _running(hass, LIGHTS, 1)
    await _running(hass, LIGHTS, 0)
    assert len(lights[0].commands) == 1


@pytest.mark.parametrize("only_once", [True, False])
async def test_incomplete_settings_and_sleep(hass, only_once):
    """A failed matrix never releases the defaults. Retry using the final Sleep state."""
    (ref, physical), lights = await _prepare(hass, only_once=only_once)
    await _configure(hass, physical, 90)
    await _running(hass, SETTINGS, 1)
    await _configure(hass, ref, 20)
    await _change(hass, physical, brightness_tolerance=4)
    await _running(hass, SETTINGS, 0)
    await _running(hass, LIGHTS, 1)
    await _running(hass, LIGHTS, 0)
    assert all(not light.commands for light in lights)
    assert hass.states.get(physical.entity_id).attributes["startup_pending"]
    await _running(hass, SETTINGS, 1)
    await _configure(hass, physical, 40)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": physical.sleep_mode_switch.entity_id},
        blocking=True,
    )
    await _running(hass, SETTINGS, 0)
    assert all(not light.commands for light in lights)
    await _running(hass, LIGHTS, 1)
    await _running(hass, LIGHTS, 0)
    assert lights[0].commands == (
        [] if only_once else [{"brightness": 3, "transition": 1}]
    )
    assert startup.KEY not in hass.data


async def test_configure_startup_is_persistent_and_reversible(hass):
    """Saving a policy must not cause an immediate reload or adaptation."""
    from .test_switch import setup_switch

    entry, switch = await setup_switch(hass, {"name": "selected", "lights": []})
    await _running(hass, SETTINGS, 0)
    store = Store(hass, 1, startup.KEY)

    async def configure(profiles):
        await hass.services.async_call(
            DOMAIN,
            startup.SERVICE,
            {
                "profiles": profiles,
                "settings_automation": SETTINGS,
            },
            blocking=True,
        )

    with pytest.raises(ServiceValidationError):
        await configure([switch.sleep_mode_switch.entity_id])
    await configure([switch.entity_id])
    assert (await store.async_load())["entries"] == [entry.entry_id]
    assert startup.KEY not in hass.data
    await configure([])
    assert await store.async_load() is None


async def test_cold_boot_with_ha_automations(hass):
    """Load a saved policy before switch setup and observe real automation runs."""
    from homeassistant.core import CoreState

    assert await async_setup_component(hass, "light", {})
    light = _DispatchLight(0, 255, ColorMode.BRIGHTNESS)
    await hass.data[DATA_COMPONENT].async_add_entities([light])
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "name": "load",
            "lights": [light.entity_id],
            "intercept": False,
            "initial_transition": 1,
            "min_brightness": 100,
            "max_brightness": 100,
        },
    )
    entry.add_to_hass(hass)
    await Store(hass, 1, startup.KEY).async_save(
        {"entries": [entry.entry_id], "settings": SETTINGS, "lights": LIGHTS}
    )
    hass.set_state(CoreState.not_running)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()
    switch = hass.data[DOMAIN][entry.entry_id]["switch"]
    assert not light.commands
    assert hass.states.get(switch.entity_id).attributes["startup_pending"]
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Configure profiles",
                    "mode": "queued",
                    "triggers": [{"trigger": "event", "event_type": "test_configure"}],
                    "actions": [
                        {
                            "action": "adaptive_lighting.change_switch_settings",
                            "target": {"entity_id": switch.entity_id},
                            "data": {
                                "min_brightness": 40,
                                "max_brightness": 40,
                                "adapt_on_change": False,
                            },
                        }
                    ],
                },
                {
                    "alias": "Manage lights",
                    "mode": "queued",
                    "triggers": [{"trigger": "event", "event_type": "test_power"}],
                    "actions": [{"variables": {"ready": True}}],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    hass.bus.async_fire("test_configure")
    await hass.async_block_till_done()
    assert hass.states.get(switch.entity_id).attributes["brightness_pct"] == 40
    assert not light.commands
    hass.bus.async_fire("test_power")
    await hass.async_block_till_done()
    assert light.commands == [{"brightness": 102, "transition": 1}]
    assert startup.KEY not in hass.data


@pytest.mark.parametrize("basic", [False, True])
async def test_off_report_after_selection_cancels_even_forced_startup(
    hass, monkeypatch, basic
):
    """The light may be switched off after selection but before actual dispatch."""
    (ref, physical), lights = await _prepare(hass)
    await _running(hass, SETTINGS, 1)
    await _configure(hass, ref, 88)
    await _configure(hass, physical, 40)
    await _running(hass, SETTINGS, 0)
    await _running(hass, LIGHTS, 1)
    original = physical._execute_adaptation_calls

    async def multicast(call):
        pass

    hass.services.async_register("zwave_js", "multicast_set_value", multicast)

    async def late_report(data):
        if data.entity_id == lights[0].entity_id:
            if basic:
                await hass.services.async_call(
                    "zwave_js",
                    "multicast_set_value",
                    {
                        "entity_id": [data.entity_id],
                        "command_class": 32,
                        "property": "targetValue",
                        "value": 0,
                    },
                    blocking=True,
                )
            else:
                lights[0].report_brightness(0)
        await original(data)

    monkeypatch.setattr(physical, "_execute_adaptation_calls", late_report)
    await _running(hass, LIGHTS, 0)
    assert not lights[0].commands
    assert lights[3].commands == [{"brightness": 102, "transition": 1}]


async def test_settings_only_and_normal_operation_after_boot(hass):
    """An ordinary phase change stays passive and future explicit calls still work."""
    (ref, physical), lights = await _prepare(hass)
    hass.data[startup.KEY].lights = None
    await _running(hass, SETTINGS, 1)
    await _configure(hass, ref, 88)
    await _configure(hass, physical, 40)
    await _running(hass, SETTINGS, 0)
    assert lights[0].commands == [{"brightness": 102, "transition": 1}]
    await _configure(hass, physical, 25)
    assert len(lights[0].commands) == 1
    await _change(
        hass, physical, min_brightness=20, max_brightness=20, adapt_on_change=True
    )
    assert lights[0].commands[-1] == {"brightness": 51, "transition": 1}
    assert not lights[1].commands
