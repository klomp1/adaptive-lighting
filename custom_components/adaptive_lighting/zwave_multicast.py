"""Experimental multicast dispatch for classic non-secure Z-Wave dimmers."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_SUPPORTED_COLOR_MODES,
    ATTR_TRANSITION,
    ColorMode,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotFound,
    ServiceValidationError,
)
from homeassistant.helpers import entity_registry as er

from .adaptation_utils import LightControlAttributes

if TYPE_CHECKING:
    from asyncio import Task
    from collections.abc import Mapping

    from homeassistant.core import Context, HomeAssistant, State

    from .adaptation_utils import ServiceData
    from .end_time import Fade
    from .switch import AdaptiveLightingManager, AdaptiveSwitch, _AsyncSingleShotTimer

    type _GroupMember = tuple[str, State, tuple[str, int], ServiceData]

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
    transition: float | None,
    grace: float,
    settings: object,
    sleep: bool,
    *,
    fade: Fade | None = None,
    off_events: Mapping[str, object] | None = None,
) -> None:
    """Batch interval adaptations, preserving individual AL decisions."""
    hass = switch.hass
    manager = switch.manager
    groups: dict[tuple[str, int, int], list[_GroupMember]] = {}
    singles = []

    async def single(light):
        if fade is None:
            await switch._adapt_light(light, context, transition, force=False)
        else:
            await switch._adapt_light(
                light,
                context,
                transition,
                force=False,
                fade=fade,
            )

    def current(light, snapshot):
        lock = manager.turn_off_locks.get(light)
        return (
            not switch._removed
            and not hass.is_stopping
            and switch.is_on
            and (
                fade is None
                or (switch._pending_fade is fade and off_events is not None)
            )
            # Another device's refresh or a previous group can outlast the
            # normal off guard, even for intervals without a scheduled fade.
            and (
                off_events is None
                or manager.turn_off_event.get(light) is off_events.get(light)
            )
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

    # Group the sampled targets before waiting. Refreshing a different
    # synchronized profile during the wait must not change these targets.
    duration = int((fade.end - fade.start).total_seconds()) if fade else None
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
            fade=fade,
        )
        if data is None:
            continue
        if data.max_length != 1 or data.initial_sleep:
            singles.append((light, snapshot))
            continue
        command = await data.next_service_call_data()
        if not command:
            continue
        if duration is not None and ATTR_TRANSITION in command:
            command[ATTR_TRANSITION] = duration
        key = command_key(node, command)
        if key is None:
            singles.append((light, snapshot))
            continue
        groups.setdefault(key, []).append((light, snapshot, node, command))

    if fade and groups:
        await fade.wait(zwave=True)
    for key, members in groups.items():
        await _dispatch_group(
            switch,
            key,
            members,
            singles,
            current,
            context,
            grace,
            single,
            fade,
        )

    for light, snapshot in singles:
        if current(light, snapshot):
            await single(light)


async def _dispatch_group(
    switch,
    key,
    members,
    singles,
    current,
    context,
    grace,
    single,
    fade,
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

    _, level, duration = key
    # An earlier group on another network may have blocked on the driver.
    if fade:
        duration = min(duration, int(fade.remaining()))
    if (
        not duration
        or not switch._zwave_multicast
        or len(active) < 2
        or len({item[2][1] for item in active}) != len(active)
    ):
        singles.extend((light, snapshot) for light, snapshot, _, _ in active)
        return

    targets = [item[0] for item in active]
    checkpoints = {}
    calling_service = False
    try:
        for light, _, _, command in active:
            command[ATTR_TRANSITION] = duration
            checkpoints[light] = _CommandCheckpoint.capture(manager, light)
            manager.record_adaptation_command(
                command,
                context.id,
                transition_grace=grace,
                brightness_tolerance=switch._transition_brightness_tolerance,
            )
        calling_service = True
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
    except Exception as error:
        if calling_service and not _rejected_before_send(error):
            _LOGGER.exception(
                "AL MC service outcome uncertain: %s; skipping singlecast fallback",
                switch._name,
            )
            return
        _LOGGER.exception(
            "AL MC failed before transmission: %s; using singlecast",
            switch._name,
        )
    else:
        _LOGGER.info(
            "AL MC: %s | %s lights | level=%s | duration=%ss",
            switch._name,
            len(targets),
            level,
            duration,
        )
        return

    for light, checkpoint in checkpoints.items():
        checkpoint.restore(manager, light)
    for light, snapshot, _, _ in active:
        if current(light, snapshot):
            await single(light)


def _rejected_before_send(error: Exception) -> bool:
    """Recognize service errors raised before the multicast transport is called."""
    if isinstance(error, ServiceNotFound):
        return (error.domain, error.service) == (DOMAIN, SERVICE)
    if not isinstance(error, HomeAssistantError) or error.translation_domain != DOMAIN:
        return False
    # These Z-Wave JS errors come from synchronous target validation.
    if error.translation_key == "driver_not_ready":
        return True
    return isinstance(error, ServiceValidationError) and error.translation_key in {
        "no_nodes_found",
        "multicast_different_networks",
    }


@dataclass(slots=True)
class _CommandCheckpoint:
    """Save the manager state a brightness command can change before dispatch."""

    baseline: ServiceData | None
    manual_state: dict[LightControlAttributes, ServiceData] | None
    pending_manual_state: dict[LightControlAttributes, str] | None
    timer: _AsyncSingleShotTimer | None
    timer_task: Task[None] | None
    pending_transition_context: str | None

    @classmethod
    def capture(
        cls,
        manager: AdaptiveLightingManager,
        light: str,
    ) -> _CommandCheckpoint:
        """Capture state even for a command whose bookkeeping may fail partway."""
        manual_state = manager.last_manual_control_state.get(light)
        pending_manual_state = manager.pending_manual_control_state.get(light)
        timer = manager.transition_timers.get(light)
        return cls(
            manager.last_service_data.get(light),
            manual_state.copy() if manual_state is not None else None,
            pending_manual_state.copy() if pending_manual_state is not None else None,
            timer,
            timer.task if timer is not None else None,
            manager.pending_transition_context_ids.get(light),
        )

    def restore(self, manager: AdaptiveLightingManager, light: str) -> None:
        """Restore comparison state and cancel only a timer started by this attempt."""
        timer = manager.transition_timers.get(light)
        if timer is not None and (
            timer is not self.timer or timer.task is not self.timer_task
        ):
            manager._cancel_transition_timer(light)

        def restore_value[T](mapping: dict[str, T], previous: T | None) -> None:
            if previous is None:
                mapping.pop(light, None)
            else:
                mapping[light] = previous

        restore_value(manager.last_service_data, self.baseline)
        restore_value(manager.last_manual_control_state, self.manual_state)
        restore_value(manager.pending_manual_control_state, self.pending_manual_state)
        restore_value(
            manager.pending_transition_context_ids,
            self.pending_transition_context,
        )
