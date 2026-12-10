"""Experimental multicast dispatch for classic non-secure Z-Wave dimmers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_SUPPORTED_COLOR_MODES,
    ATTR_TRANSITION,
    ColorMode,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.helpers import entity_registry as er

from .adaptation_utils import LightControlAttributes

if TYPE_CHECKING:
    from homeassistant.core import Context, HomeAssistant, State

    from .switch import AdaptiveSwitch

_LOGGER = logging.getLogger(__name__)

DOMAIN = "zwave_js"
SERVICE = "multicast_set_value"


def eligible_node(hass: HomeAssistant, light: str) -> tuple[str, int] | None:
    """Return the config entry and node for a compatible root dimmer."""
    state = hass.states.get(light)
    if (
        not hass.services.has_service(DOMAIN, SERVICE)
        or state is None
        or state.state != STATE_ON
        or set(state.attributes.get(ATTR_SUPPORTED_COLOR_MODES) or ())
        != {ColorMode.BRIGHTNESS}
    ):
        return None

    registry = er.async_get(hass)
    entry = registry.async_get(light)
    if (
        entry is None
        or entry.platform != DOMAIN
        or not entry.config_entry_id
        or not entry.unique_id.endswith("-38-0-currentValue")
    ):
        return None

    try:
        # Import only for actual Z-Wave entities; Z-Wave is optional.
        from homeassistant.components.zwave_js.helpers import (
            async_get_node_from_entity_id,
        )

        node = async_get_node_from_entity_id(hass, light, registry)
        if (
            node.ready is not True
            or node.is_listening is not True
            or node.is_secure is not False
            or node.status.name != "ALIVE"
            or not 1 <= node.node_id <= 232
        ):
            return None
        value = node.values.get(f"{node.node_id}-38-0-targetValue")
        metadata = value.metadata if value is not None else None
        if (
            metadata is None
            or metadata.type != "number"
            or metadata.writeable is not True
            or "transitionDuration" not in metadata.value_change_options
        ):
            return None
    except Exception:
        _LOGGER.debug("AL MC: ineligible node %s", light, exc_info=True)
        return None
    else:
        return entry.config_entry_id, node.node_id


def command_key(
    node: tuple[str, int],
    command: dict,
) -> tuple[str, int, int] | None:
    """Group only simple brightness commands with supported durations."""
    if set(command) != {ATTR_ENTITY_ID, ATTR_BRIGHTNESS, ATTR_TRANSITION}:
        return None
    brightness = command[ATTR_BRIGHTNESS]
    duration = command[ATTR_TRANSITION]
    if (
        type(brightness) is not int
        or not 1 <= brightness <= 255
        or type(duration) not in (int, float)
        or not 1 <= duration <= 127
        or int(duration) != duration
    ):
        return None
    return node[0], max(1, round((brightness / 255) * 99)), int(duration)


async def adapt_multicast(
    switch: AdaptiveSwitch,
    candidates: list[tuple[str, State]],
    context: Context,
    transition: int | None,
    grace: float,
    settings: object,
    sleep: bool,
) -> None:
    """Batch interval adaptations, preserving individual AL decisions."""
    hass = switch.hass
    manager = switch.manager
    groups = {}
    singles = []

    def current(light, snapshot):
        lock = manager.turn_off_locks.get(light)
        return (
            not switch._removed
            and not hass.is_stopping
            and switch.is_on
            and switch._sun_light_settings is settings
            and switch.sleep_mode_switch.is_on == sleep
            and light in switch.lights
            and hass.states.get(light) is snapshot
            and snapshot.state == STATE_ON
            and not manager.turn_off_in_progress(light)
            and not (lock and lock.locked())
            and not manager.is_transition_timer_running(light)
            and LightControlAttributes.BRIGHTNESS
            in manager.get_adaption_control_attributes(switch, light)
            and not any(
                task is not None and not task.done()
                for task in (
                    manager.adaptation_tasks_brightness.get(light),
                    manager.adaptation_tasks_color.get(light),
                )
            )
        )

    for light, snapshot in candidates:
        if not current(light, snapshot):
            continue
        node = eligible_node(hass, light)
        if node is None:
            singles.append((light, snapshot))
            continue
        data = await switch.prepare_adaptation_data(
            light,
            transition=transition,
            force=False,
            context=context,
        )
        if data is None:
            continue
        if data.max_length != 1 or data.initial_sleep:
            singles.append((light, snapshot))
            continue
        command = await data.next_service_call_data()
        if not command:
            continue
        key = command_key(node, command)
        if key is None:
            singles.append((light, snapshot))
            continue
        groups.setdefault(key, []).append((light, snapshot, node, command))

    for key, members in groups.items():
        await _dispatch_group(
            switch,
            key,
            members,
            singles,
            current,
            context,
            grace,
            transition,
        )

    for light, snapshot in singles:
        if current(light, snapshot):
            await switch._adapt_light(light, context, transition, force=False)


async def _dispatch_group(
    switch,
    key,
    members,
    singles,
    current,
    context,
    grace,
    transition,
):
    """Revalidate and dispatch one group or return its members to standard AL."""
    hass = switch.hass
    manager = switch.manager
    active = []
    for light, snapshot, node, command in members:
        if not current(light, snapshot):
            continue
        if eligible_node(hass, light) != node:
            singles.append((light, snapshot))
            continue
        active.append((light, snapshot, node, command))

    if (
        not switch._zwave_multicast
        or len(active) < 2
        or len({item[2][1] for item in active}) != len(active)
    ):
        singles.extend((light, snapshot) for light, snapshot, _, _ in active)
        return

    _, level, duration = key
    targets = [item[0] for item in active]
    recorded = {}
    try:
        # Bookkeeping happens before transmission; failures here are safe to retry.
        for light, _, _, command in active:
            timer = manager.record_adaptation_command(
                command,
                context.id,
                transition_grace=grace,
            )
            recorded[light] = (manager.last_service_data.get(light), timer)
    except Exception:
        _LOGGER.exception(
            "AL MC bookkeeping failed before transmission: %s; using singlecast",
            switch._name,
        )
        await _fallback_to_singlecast(
            switch,
            active,
            recorded,
            current,
            context,
            transition,
        )
        return

    try:
        await hass.services.async_call(
            DOMAIN,
            SERVICE,
            {
                "entity_id": targets,
                "broadcast": False,
                "command_class": 38,
                "endpoint": 0,
                "property": "targetValue",
                "value": level,
                "options": {"transitionDuration": f"{duration}s"},
            },
            blocking=True,
            context=context,
        )
    except Exception:
        # The service may have transmitted before raising. Do not duplicate it.
        _LOGGER.exception(
            "AL MC service outcome uncertain: %s; skipping singlecast fallback",
            switch._name,
        )
        return

    _LOGGER.info(
        "AL MC: %s | %s lights | level=%s | duration=%ss",
        switch._name,
        len(targets),
        level,
        duration,
    )


async def _fallback_to_singlecast(
    switch,
    active,
    recorded,
    current,
    context,
    transition,
):
    """Restore AL bookkeeping and retry eligible lights through standard AL."""
    manager = switch.manager
    for light, (baseline, timer) in recorded.items():
        if manager.last_service_data.get(light) is baseline:
            manager.last_service_data.pop(light, None)
        active_timer = manager.transition_timers.get(light)
        if (
            timer is not None
            and active_timer is not None
            and active_timer.task is timer
        ):
            manager._cancel_transition_timer(light)
    for light, snapshot, _, _ in active:
        if current(light, snapshot):
            await switch._adapt_light(light, context, transition, force=False)
