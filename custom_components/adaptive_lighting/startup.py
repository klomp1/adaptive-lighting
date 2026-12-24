"""Optional cold-start coordination for profiles configured by HA automations."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP, STATE_ON
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .const import DOMAIN

if TYPE_CHECKING:
    from .switch import AdaptiveSwitch

_LOGGER = logging.getLogger(__name__)
KEY = f"{DOMAIN}.startup"
SERVICE = "configure_startup"
SCHEMA = vol.Schema(
    {
        vol.Required("profiles"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Optional("settings_automation"): cv.entity_id,
        vol.Optional("lights_automation"): cv.entity_id,
    }
)


async def async_setup_startup(hass: HomeAssistant) -> None:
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
                entity, STATE_ON
            ):
                msg = f"Select an enabled automation: {entity}"
                raise ServiceValidationError(msg)
        await store.async_save(
            {"entries": sorted(entries), "settings": settings, "lights": lights}
        )

    service.async_register_admin_service(
        hass, DOMAIN, SERVICE, configure, schema=SCHEMA
    )
    if not hass.is_running and (saved := await store.async_load()):
        hass.data[KEY] = Startup(hass, **saved)


class Startup:
    """Watch a complete settings run, then let the light owner finish its decisions."""

    def __init__(
        self, hass: HomeAssistant, entries: list[str], settings: str, lights: str | None
    ) -> None:
        self.hass = hass
        self.entries = set(entries)
        self.settings = settings
        self.lights = lights
        self.configured: set[str] = set()
        self.turning_off: set[str] = set()
        self.published = False
        self._cancel = async_track_state_change_event(
            hass, [settings, lights] if lights else [settings], self._changed
        )
        self._cancel_zwave = hass.bus.async_listen(
            EVENT_CALL_SERVICE, self._track_basic
        )
        self._cancel_warning = None
        self._cancel_start = async_at_started(hass, self._started)
        self._cancel_stop = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._stop
        )

    @callback
    def _stop(self, _event=None) -> None:
        self._cancel()
        if _event is not None:
            self._cancel_zwave()
        self._cancel_start()
        if self._cancel_warning:
            self._cancel_warning()
        self.hass.data.pop(KEY, None)

    @callback
    def settings_applied(self, entry_id: str) -> None:
        """Ignore unrelated changes while the settings automation is idle."""
        state = self.hass.states.get(self.settings)
        if state and state.state == STATE_ON and state.attributes.get("current", 0) > 0:
            self.configured.add(entry_id)

    @callback
    def _track_basic(self, event) -> None:
        """A Basic Set may finish before the physical 'off' report arrives."""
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
            self.turning_off.update(targets)
        else:
            self.turning_off.difference_update(targets)

    @callback
    def _started(self, hass: HomeAssistant) -> None:
        self._cancel_warning = async_call_later(hass, 120, self._warn)

    @callback
    def _warn(self, _now) -> None:
        _LOGGER.warning(
            "Startup still waiting for %s (%d of %d profiles configured). "
            "Check the startup automations. No fallback brightness will be applied",
            self.lights if self.published else self.settings,
            len(self.configured),
            len(self.entries),
        )

    @callback
    def _changed(self, event) -> None:
        before = event.data["old_state"]
        after = event.data["new_state"]
        if (
            self.hass.data.get(KEY) is not self
            or before is None
            or after is None
            or after.state != STATE_ON
            or before.attributes.get("current", 0) <= 0
            or after.attributes.get("current") != 0
            or self.hass.is_stopping
        ):
            return
        switches: list[AdaptiveSwitch] = []
        for entry in self.entries:
            switch = self.hass.data.get(DOMAIN, {}).get(entry, {}).get("switch")
            if switch is None or switch._removed or entry not in self.configured:
                return
            switches.append(switch)

        if not self.published:
            if after.entity_id != self.settings:
                return
            # Make the final calculation available to the lighting automation.
            self.published = True
            for switch in switches:
                switch.publish_startup_reference()
        if self.lights and after.entity_id != self.lights:
            return

        self._cancel_stop()
        self._stop()
        self.hass.async_create_task(self._finish(switches))

    async def _finish(self, switches: list[AdaptiveSwitch]) -> None:
        """Track Basic Set commands through the last deferred light call."""
        try:
            results = await asyncio.gather(
                *(switch.async_finish_startup() for switch in switches),
                return_exceptions=True,
            )
            for switch, result in zip(switches, results, strict=True):
                if isinstance(result, Exception):
                    _LOGGER.error(
                        "Startup adjustment failed for %s",
                        switch.entity_id,
                        exc_info=result,
                    )
        finally:
            self._cancel_zwave()
