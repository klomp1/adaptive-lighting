"""Stabilize each profile's weather inputs before the daylight models run."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .weather_freshness import async_track_weather, weather_status
from .window_daylight import finite_number

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State


@dataclass(frozen=True)
class WeatherReading:
    """Only the weather fields used by the models. Never edit an HA state."""

    state: str
    attributes: Mapping[str, object]


class WeatherHysteresis:
    """Keep the last accepted condition and cloud reading for one source."""

    def __init__(self, seconds: int, points: int) -> None:
        """Start without a pending change or previously accepted cloud level."""
        self.seconds = seconds
        self.points = points
        self.reading: WeatherReading | None = None
        self._pending: tuple[str, datetime] | None = None

    def _observe(self, state: State | None, now: datetime) -> datetime | None:
        """Return the one pending deadline, or accept the report immediately."""
        if state is None or weather_status(state, now) != "current":
            self.reading = self._pending = None
            return None
        previous = self.reading
        same = previous is not None and previous.state == state.state
        if self.seconds and previous is not None and not same:
            if self._pending is None or self._pending[0] != state.state:
                self._pending = state.state, now + timedelta(seconds=self.seconds)
            if self._pending[1] > now:
                return self._pending[1]
        self._pending = None
        cloud = state.attributes.get("cloud_coverage")
        if self.points and previous is not None:
            old = finite_number(previous.attributes.get("cloud_coverage"))
            new = finite_number(cloud)
            if (
                old is not None
                and 0 <= old <= 100
                and new is not None
                and 0 <= new <= 100
                and abs(new - old) < self.points
            ):
                cloud = old
        self.reading = WeatherReading(
            state.state,
            {"cloud_coverage": cloud, "uv_index": state.attributes.get("uv_index")},
        )
        return None

    @callback
    def listen(
        self,
        hass: HomeAssistant,
        entity_id: str,
        refresh: Callable[[], None],
    ) -> CALLBACK_TYPE:
        """Observe HA reports. A stable change needs no second report or polling."""
        attached = True
        cancel: CALLBACK_TYPE | None = None
        deadline: datetime | None = None

        @callback
        def settle(_: datetime) -> None:
            nonlocal cancel, deadline
            if attached and cancel is not None:
                cancel = deadline = None
                observe()

        @callback
        def observe(*, initial: bool = False) -> None:
            nonlocal cancel, deadline
            previous = self.reading
            target = self._observe(hass.states.get(entity_id), dt_util.utcnow())
            if deadline != target:
                if cancel is not None:
                    cancel()
                deadline = target
                cancel = (
                    async_track_point_in_utc_time(hass, settle, target)
                    if target is not None
                    else None
                )
            if not initial and previous != self.reading:
                refresh()

        observe(initial=True)
        remove = async_track_weather(hass, entity_id, observe)

        @callback
        def detach() -> None:
            nonlocal attached
            attached = False
            remove()
            if cancel is not None:
                cancel()

        return detach
