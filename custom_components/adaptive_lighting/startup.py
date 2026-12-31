"""Optional cold-start coordination for profiles configured by HA automations."""

from __future__ import annotations

import asyncio
import logging
from contextvars import Context, copy_context
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.trace import script_execution_get, trace_id_get
from homeassistant.util import dt as dt_util

from .const import CONF_MAX_BRIGHTNESS, CONF_MIN_BRIGHTNESS, CONF_NAME, DOMAIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.config_entries import ConfigEntry

    from .switch import AdaptiveSwitch

_LOGGER = logging.getLogger(__name__)
KEY = f"{DOMAIN}.startup"
SERVICE = "configure_startup"
SCHEMA = vol.Schema(
    {
        vol.Required("profiles"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Optional("settings_automation"): cv.entity_id,
        vol.Optional("lights_automation"): cv.entity_id,
    },
)


STARTUP_ATTRIBUTES = (
    "startup_pending",
    "startup_ready",
    "startup_phase",
    "startup_profiles_configured",
    "startup_profiles_expected",
    "startup_waiting_for",
    "startup_error",
)


async def async_setup_startup(
    hass: HomeAssistant,
    profiles: list[dict[str, Any]],
) -> None:
    """Save choices for the next boot without reloading any live switches."""
    store = Store[dict[str, Any]](hass, 1, KEY)

    async def configure(call: ServiceCall) -> None:
        profiles = call.data["profiles"]
        if not profiles:
            await store.async_remove()
            return
        registry = er.async_get(hass)
        entries = set()
        for entity in profiles:
            row = registry.async_get(entity)
            if (
                row is None
                or row.platform != DOMAIN
                or not row.config_entry_id
                or (
                    switch := hass.data.get(DOMAIN, {})
                    .get(row.config_entry_id, {})
                    .get("switch")
                )
                is None
                or switch.entity_id != entity
            ):
                msg = f"Select a loaded Adaptive Lighting main switch: {entity}"
                raise ServiceValidationError(msg)
            entries.add(row.config_entry_id)
        settings = call.data.get("settings_automation")
        lights = call.data.get("lights_automation")
        if not settings or settings == lights:
            msg = "Select a settings automation and optionally a separate lighting automation"
            raise ServiceValidationError(msg)
        for entity in filter(None, [settings, lights]):
            if not entity.startswith("automation.") or not hass.states.is_state(
                entity,
                STATE_ON,
            ):
                msg = f"Select an enabled automation: {entity}"
                raise ServiceValidationError(msg)
        await store.async_save(
            {"entries": sorted(entries), "settings": settings, "lights": lights},
        )

    service.async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE,
        configure,
        schema=SCHEMA,
    )
    # Domain setup runs once per boot, even when an integration loads late.
    # Reloading a profile does not run this function again.
    groups: dict[tuple[str, str | None], list[str]] = {}
    for profile in profiles:
        if policy := profile.get("startup"):
            owners = policy["settings_automation"], policy.get("lights_automation")
            groups.setdefault(owners, []).append(profile[CONF_NAME])
    # A new YAML profile may not have an entry ID yet. Only override saved
    # selections for profiles that explicitly declare their own policy.
    active: dict[tuple[bool, str], Startup] = {}
    for (settings, lights), names in groups.items():
        coordinator = Startup(hass, names, settings, lights, declarative=True)
        active.update({(True, name): coordinator for name in names})
    if saved := await store.async_load():
        remaining = []
        for entry_id in saved["entries"]:
            entry = hass.config_entries.async_get_entry(entry_id)
            if not entry or (True, entry.unique_id) not in active:
                remaining.append(entry_id)
        if remaining:
            legacy = Startup(hass, remaining, saved["settings"], saved.get("lights"))
            active.update({(False, entry_id): legacy for entry_id in remaining})
    if active:
        hass.data[KEY] = active


def startup_for(hass: HomeAssistant, entry: ConfigEntry) -> Startup | None:
    """Match a YAML profile by name before falling back to the stored entry ID."""
    active = hass.data.get(KEY)
    if isinstance(active, Startup):
        return active if entry.entry_id in active.entries - active.released else None
    if active:
        candidate = active.get((True, entry.unique_id)) or active.get(
            (False, entry.entry_id),
        )
        if isinstance(candidate, Startup):
            return candidate
    return None


def track_basic(event, pending: set[str], *, remember_off: bool) -> None:
    """An explicit new Basic Set supersedes a delayed startup off report."""
    if event.data.get("domain") != "zwave_js" or event.data.get("service") not in (
        "set_value",
        "multicast_set_value",
    ):
        return
    data = event.data.get("service_data", {})
    if data.get("command_class") != 32 or data.get("property") != "targetValue":
        return
    targets = cv.ensure_list(data.get("entity_id"))
    if data.get("value") in (0, "0"):
        if remember_off:
            pending.update(targets)
    elif data.get("value") is not None:
        pending.difference_update(targets)


class Startup:
    """Hold commands until the settings and power owners have handed off."""

    def __init__(
        self,
        hass: HomeAssistant,
        entries: list[str],
        settings: str,
        lights: str | None,
        *,
        declarative: bool = False,
    ) -> None:
        """Watch one independent group, without starting either automation."""
        self.hass = hass
        self.entries = set(entries)
        self.settings = settings
        self.lights = lights
        self.declarative = declarative
        self.switches: dict[str, AdaptiveSwitch] = {}
        self.configured: set[str] = set()
        self.published: set[str] = set()
        self.turning_off: set[str] = set()
        self._pending: dict[str, tuple[str, Context]] = {}
        self._runs: set[str] = set()
        self.released: set[str] = set()
        self._attempted: set[str] = set()
        self._failed: set[str] = set()
        self._lighting_run: tuple[str, str | None] | None = None
        self._lighting_context: Context | None = None
        self._lights_done = False
        self._late = False
        self._finishing = False
        self._closed = False
        self._error: str | None = None
        self._cancel = async_track_state_change_event(
            hass,
            [settings, lights] if lights else [settings],
            self._changed,
        )
        self._cancel_runs = hass.bus.async_listen(
            "automation_triggered",
            self._triggered,
        )
        self._cancel_zwave = hass.bus.async_listen(
            EVENT_CALL_SERVICE,
            self._track_basic,
        )
        self._cancel_warning: Callable[[], None] | None = None
        self._cancel_start = async_at_started(hass, self._started)
        self._cancel_stop = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP,
            self._stop,
        )

    def _key(self, switch: AdaptiveSwitch) -> str:
        entry = switch._config_entry
        return str(entry.unique_id) if self.declarative else entry.entry_id

    @callback
    def attach(self, switch: AdaptiveSwitch) -> None:
        """Do not inherit a previous switch instance's confirmation."""
        self.switches[self._key(switch)] = switch

    @callback
    def detach(self, switch: AdaptiveSwitch) -> None:
        """A replacement must be configured before it can participate."""
        key = self._key(switch)
        if self.switches.get(key) is switch:
            del self.switches[key]
            self._invalidate(key)
            self._notify()

    def _invalidate(self, key: str) -> None:
        self.configured.discard(key)
        self.published.discard(key)
        self._pending.pop(key, None)

    @callback
    def _stop(self, _event=None) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel()
        self._cancel_runs()
        self._cancel_zwave()
        self._cancel_start()
        if _event is None:
            self._cancel_stop()
        if self._cancel_warning:
            self._cancel_warning()
        active = self.hass.data.get(KEY)
        if active is self or not active:
            self.hass.data.pop(KEY, None)

    def is_published(self, switch: AdaptiveSwitch) -> bool:
        """Only expose references acknowledged during this boot."""
        return self._key(switch) in self.published

    def attributes(
        self,
        switch: AdaptiveSwitch,
        *,
        done: bool = False,
    ) -> dict[str, Any]:
        """Report progress on participating switches without recording each tick."""
        phase = "settings"
        waiting = self.settings
        if done:
            phase, waiting = "ready", ""
        elif self.is_published(switch):
            if self._finishing:
                phase, waiting = "adjusting", ""
            else:
                phase, waiting = "lights", self.lights or ""
        error = self._error or ("timeout" if self._late else None)
        if waiting and not self.hass.states.is_state(waiting, STATE_ON):
            error = "automation_unavailable"
        return {
            "startup_pending": not done,
            "startup_ready": done,
            "startup_phase": phase,
            "startup_profiles_configured": len(self.configured),
            "startup_profiles_expected": len(self.entries),
            "startup_waiting_for": waiting or None,
            "startup_error": None if done else error,
        }

    def _notify(self) -> None:
        for switch in self.switches.values():
            if (
                switch.entity_id
                and switch.hass
                and self.hass.states.get(switch.entity_id)
            ):
                switch.async_write_ha_state()

    @callback
    def _triggered(self, event) -> None:
        # HA gives each queued invocation a different context. Its script result
        # is final only after the run ends, even when tracing history is disabled.
        entity = event.data.get("entity_id")
        if entity == self.settings:
            self._runs.add(event.context.id)
        elif entity == self.lights:
            self._lighting_run = (
                f"automation.{event.data.get('item_id')}",
                event.data.get("run_id"),
            )
            self._lighting_context = (
                copy_context() if self._is_lighting_context() else None
            )
            self._lights_done = False

    @callback
    def settings_applied(self, switch: AdaptiveSwitch, call: ServiceCall) -> None:
        """Confirm both bounds together, including unchanged values, on success."""
        key = self._key(switch)
        data = call.data
        if data.get("use_defaults", "current") == "current" and not (
            {CONF_MIN_BRIGHTNESS, CONF_MAX_BRIGHTNESS} & data.keys()
        ):
            return
        self._invalidate(key)
        state = self.hass.states.get(self.settings)
        if not state or state.state != STATE_ON or not state.attributes.get("current"):
            return
        if (
            CONF_MIN_BRIGHTNESS in data
            and CONF_MAX_BRIGHTNESS in data
            and data[CONF_MIN_BRIGHTNESS] <= data[CONF_MAX_BRIGHTNESS]
        ):
            self._pending[key] = (call.context.id, copy_context())

    @callback
    def _track_basic(self, event) -> None:
        """A Basic Set may finish before the physical 'off' report arrives."""
        if event.data.get("domain") == "light":
            data = event.data.get("service_data", {})
            targets = cv.ensure_list(data.get("entity_id"))
            if event.data.get("service") == "turn_on":
                self.turning_off.difference_update(targets)
            elif event.data.get("service") == "turn_off":
                self.turning_off.update(targets)
            return
        track_basic(event, self.turning_off, remember_off=True)

    @callback
    def _started(self, hass: HomeAssistant) -> None:
        self._cancel_warning = async_call_later(hass, 120, self._warn)

    @callback
    def _warn(self, _now) -> None:
        self._cancel_warning = None
        self._late = True
        _LOGGER.warning(
            "Startup still waiting for %s (%d of %d profiles configured). "
            "Check the startup automations. No fallback brightness will be applied",
            self.lights if self.published else self.settings,
            len(self.configured),
            len(self.entries),
        )
        self._notify()
        self._advance()

    def _idle(self, entity: str) -> bool:
        state = self.hass.states.get(entity)
        return bool(
            state and state.state == STATE_ON and state.attributes.get("current") == 0,
        )

    @callback
    def _changed(self, event) -> None:
        before = event.data["old_state"]
        after = event.data["new_state"]
        owner = event.data["entity_id"]
        if after is None or after.state != STATE_ON:
            if owner == self.settings:
                self._runs.clear()
                self._pending.clear()
                self.configured.difference_update(self.switches)
                self.published.clear()
            self._lighting_run = None
            self._lighting_context = None
            self._lights_done = False
            self._notify()
        elif before is None or before.state != STATE_ON:
            self._notify()
        elif (
            before.attributes.get("current", 0) > 0
            and after.attributes.get("current") == 0
        ):
            # A queue that drained before publication cannot have acted on
            # the reference, even if both queues drain on the same loop turn.
            if owner == self.lights and not self.published:
                self._lighting_run = None
                self._lighting_context = None
                return
            self.hass.async_create_task(self._drained(owner))

    async def _drained(self, owner: str) -> None:
        await asyncio.sleep(0)
        if self._closed or self.hass.is_stopping or not self._idle(owner):
            return
        if owner == self.settings:
            self._error = None
            for key, (run_id, run) in self._pending.items():
                if (
                    run_id in self._runs and run.run(script_execution_get) == "finished"
                ) or (not self.declarative and not self._runs):
                    self.configured.add(key)
                else:
                    self._error = "settings_unconfirmed"
            self._pending.clear()
            self._runs.clear()
        elif owner == self.lights:
            lighting_run = self._lighting_run
            if self.published and lighting_run:
                finished = await self._lighting_finished()
                if lighting_run is not self._lighting_run or not self._idle(owner):
                    return
                self._lights_done = finished
                self._error = None if finished else "lights_unconfirmed"
            elif not self.declarative and not lighting_run:
                self._lights_done = bool(self.published)
            self._lighting_run = None
            self._lighting_context = None
        # A template triggered by publication may execute inline. Do not let it
        # inherit the finished settings automation's trace (both can lack IDs).
        Context().run(self._advance)

    def _is_lighting_context(self) -> bool:
        # A nested automation_triggered event can be delivered in its parent's
        # task. Never accept the settings script's stop reason for the light owner.
        current = trace_id_get()
        if not current or not self._lighting_run:
            return False
        key, run_id = self._lighting_run
        return current[0] == key and (not run_id or current[1] == run_id)

    async def _lighting_finished(self) -> bool:
        if self._is_lighting_context():
            return script_execution_get() == "finished"
        if self._lighting_context:
            return self._lighting_context.run(script_execution_get) == "finished"
        if not self._lighting_run:
            return False
        # For a synchronous, nested template action both events may have been
        # buffered. Use only the exact invocation, never a previous trace.
        from homeassistant.components.trace.util import async_list_traces

        key, run_id = self._lighting_run
        if not run_id:
            return False
        traces = await async_list_traces(self.hass, "automation", key)
        return any(
            trace["run_id"] == run_id and trace["script_execution"] == "finished"
            for trace in traces
        )

    @callback
    def _advance(self) -> None:
        if (
            self._closed
            or self._finishing
            or self.hass.is_stopping
            or not self._idle(self.settings)
        ):
            return
        ready = self.switches.keys() & self.configured
        if not ready or (not self._late and self.configured != self.entries):
            self._notify()
            return
        if fresh := ready - self.published:
            self._lights_done = False
            self.published.update(fresh)
            instant = dt_util.utcnow()
            for key in sorted(fresh):
                self.switches[key].publish_startup_reference(instant)
        if self.lights and not (self._lights_done and self._idle(self.lights)):
            self._notify()
            return
        # Let a template triggered by publication enqueue its own run first.
        self._finishing = True
        self._notify()
        self.hass.async_create_task(self._finish())

    def dispatch_allowed(self, switch: AdaptiveSwitch) -> bool:
        """Recheck owner queues after yielding to HA or a delayed light command."""
        return bool(
            not self._closed
            and self.switches.get(self._key(switch)) is switch
            and self.is_published(switch)
            and self._idle(self.settings)
            and (not self.lights or (self._lights_done and self._idle(self.lights))),
        )

    @callback
    def release(self, switch: AdaptiveSwitch) -> None:
        """Release a single switch once, keeping missing profiles behind the gate."""
        if not self.dispatch_allowed(switch):
            return
        key = self._key(switch)
        self.switches.pop(key)
        # CC32 completion can precede the off report by several normal ticks.
        # An unconfirmed off must outlive this short-lived coordinator.
        switch.manager.startup_off.update(
            light
            for light in switch.lights
            if light in self.turning_off
            and not self.hass.states.is_state(light, STATE_OFF)
        )
        switch._startup_result = self.attributes(switch, done=True)
        if key in self._failed:
            switch._startup_result["startup_error"] = "adjustment_failed"
        switch._startup = None
        self.released.add(key)
        if isinstance(active := self.hass.data.get(KEY), dict):
            active.pop((self.declarative, key))
        switch.async_write_ha_state()

    async def _adjust(self, switch: AdaptiveSwitch) -> None:
        if not self.dispatch_allowed(switch):
            return
        key = self._key(switch)
        # A queue may restart during a split command. Once a dispatch has
        # begun, a later handoff can release it but must never replay it.
        if key not in self._attempted:
            self._attempted.add(key)
            try:
                await switch.async_finish_startup()
            except Exception:
                self._failed.add(key)
                _LOGGER.exception("Startup adjustment failed for %s", switch.entity_id)
        self.release(switch)

    async def _finish(self) -> None:
        """Keep the gate in place until the last deferred light call returns."""
        try:
            await asyncio.sleep(0)
            await asyncio.gather(
                *(self._adjust(switch) for switch in self.switches.values()),
            )
        finally:
            self._finishing = False
            if self.entries == self.released:
                self._stop()
            elif not self._closed and not self.hass.is_stopping:
                self._advance()
