"""Bound the last ordinary adaptation by a fixed, absolute UTC deadline."""

from __future__ import annotations

from asyncio import sleep
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.helpers import entity_registry
from homeassistant.util import dt as dt_util

from .color_and_brightness import SunEvent

if TYPE_CHECKING:
    from datetime import time, tzinfo

    from homeassistant.core import HomeAssistant

    from .color_and_brightness import SunLightSettings


def is_zwave(hass: HomeAssistant, light: str) -> bool:
    """Apply CC duration granularity to native singlecast as well."""
    entry = entity_registry.async_get(hass).async_get(light)
    return entry is not None and entry.platform == "zwave_js"


def zwave_seconds(seconds: float) -> int:
    """Round down to an encodable duration. The HA service limit applies first."""
    # CC duration bytes 0..127 are seconds, 128..254 are 1..127 minutes.
    whole = int(max(0, seconds))
    if whole <= 127:
        return whole
    return min(7620, max(127, (whole // 60) * 60))


def zwave_gap(seconds: float) -> float:
    """Leave 100 ms for scheduling near a whole-minute boundary."""
    if seconds <= 127:
        return 0.0
    return max(0.0, seconds - zwave_seconds(seconds) - 0.1)


@dataclass(frozen=True, slots=True)
class Fade:
    """One existing tick or Sleep Mode action, never a recurring schedule."""

    start: datetime
    end: datetime
    next_tick: datetime

    async def wait(self, *, zwave: bool) -> None:
        """Defer this dispatch within the interval, then let callers revalidate."""
        now = dt_util.utcnow()
        send_at = self.start
        if zwave:
            available = (self.end - max(now, self.start)).total_seconds()
            # Missing a whole-minute boundary can cost almost another minute.
            candidate = max(now, self.start) + timedelta(seconds=zwave_gap(available))
            if candidate < self.next_tick:
                send_at = candidate
        if now < send_at:
            await sleep((send_at - now).total_seconds())

    def remaining(self) -> float:
        """Use the clock again after a wait, a state refresh or a service call."""
        now = dt_util.utcnow()
        if now < self.start:
            return 0
        return max(0.0, (self.end - now).total_seconds())


def ramp_fade(
    settings: SunLightSettings,
    tick: datetime,
    interval: timedelta,
    transition: float,
) -> Fade | None:
    """Use the scheduled curve unchanged and fit its boundary transitions."""
    if transition <= 0 or not (
        settings.brightness_mode == "linear"
        or (settings.brightness_mode == "tanh" and settings.normalize_tanh)
    ):
        return None
    dark = settings.brightness_mode_time_dark
    light = settings.brightness_mode_time_light
    if dark + light <= timedelta(0):
        return None
    tick = tick.astimezone(UTC)
    duration = timedelta(seconds=transition)
    event, ts = settings.sun.closest_event(tick)
    instant = datetime.fromtimestamp(ts, UTC)
    end = instant + (light if event == SunEvent.SUNRISE else dark)
    start = end - (dark + light)
    if tick >= end:
        return None
    if end > tick + max(interval, duration):
        # A normal lookahead may straddle the beginning of a ramp. Wait
        # until it starts, keeping the original sample and completion time.
        if not tick < start < tick + duration:
            return None
        end = tick + duration
    return Fade(max(tick, start, end - duration), end, tick + interval)


def sleep_fade(
    now: datetime,
    clock: time | None,
    timezone: tzinfo,
    interval: timedelta,
    transition: float,
) -> Fade | None:
    """Match a nearby local finish to this activation, never to wake-up."""
    if clock is None or transition <= 0:
        return None
    now = now.astimezone(UTC)
    today = now.astimezone(timezone).date()
    duration = timedelta(seconds=transition)
    expired = None
    for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
        wall = datetime.combine(day, clock)
        for fold in (0, 1):
            end = wall.replace(tzinfo=timezone, fold=fold).astimezone(UTC)
            # A local time in the spring gap has no corresponding instant.
            if end.astimezone(timezone).replace(tzinfo=None) != wall:
                continue
            if now < end and end - duration < now + interval:
                return Fade(max(now, end - duration), end, now + interval)
            if now - interval < end <= now:
                # A just-missed deadline must not restart a full sleep fade.
                # Still try the second occurrence of a repeated wall time.
                expired = Fade(end, end, now + interval)
    # A separate, unscheduled sleep sequence (e.g. arrival) uses its own
    # duration. Never wait until a different day's scheduled bedtime.
    return expired
