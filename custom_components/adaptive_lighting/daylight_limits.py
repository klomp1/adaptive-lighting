"""Daylight limits and evening locks based on the real, unshifted horizon."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import astral.sun
from astral import Observer

from . import const

if TYPE_CHECKING:
    from collections.abc import Mapping

_DAY = timedelta(days=1)
_DEFAULT_LOCK = time(17, 30)
_POLAR_RELEASE = time(6)


@lru_cache(maxsize=128)
def _crossings(
    day: date,
    timezone: tzinfo,
    latitude: float,
    longitude: float,
    elevation: float | tuple[float, float],
) -> tuple[tuple[datetime, bool], ...]:
    """Cache actual (UTC instant, rising) crossings on a local calendar day."""
    observer = Observer(latitude, longitude, elevation)
    events = set()
    # Astral can return a sunset after local midnight on the following date.
    for candidate in (day - _DAY, day, day + _DAY):
        for event, rising in ((astral.sun.sunrise, True), (astral.sun.sunset, False)):
            try:
                instant = event(observer, candidate, timezone)
            except ValueError:
                # A polar day may lack either crossing or both.
                continue
            if instant.date() == day:
                events.add((instant.astimezone(UTC), rising))
    return tuple(sorted(events))


def _events(
    day: date,
    observer: Observer,
    timezone: tzinfo,
) -> tuple[tuple[datetime, bool], ...]:
    # Observer itself is mutable and unhashable.
    return _crossings(
        day,
        timezone,
        observer.latitude,
        observer.longitude,
        observer.elevation,
    )


def _recent(
    now: datetime,
    observer: Observer,
    timezone: tzinfo,
) -> list[tuple[datetime, bool]]:
    today = now.astimezone(timezone).date()
    return [
        (instant, rising)
        for day in (today - _DAY, today)
        for instant, rising in _events(day, observer, timezone)
        if instant <= now
    ]


@lru_cache(maxsize=128)
def _polar_day(
    day: date,
    latitude: float,
    longitude: float,
    elevation: float | tuple[float, float],
) -> bool:
    """Classify a crossing-free day once, even when the solar center grazes zero."""
    observer = Observer(latitude, longitude, elevation)
    # Use the same seasonal test as AL's polar fallback without inventing events.
    high: float = astral.sun.elevation(observer, astral.sun.noon(observer, day))
    low: float = astral.sun.elevation(observer, astral.sun.midnight(observer, day))
    return high + low > 0


def _before_crossings(now: datetime, observer: Observer, timezone: tzinfo) -> bool:
    """Resolve the state before the first event following a polar season."""
    day = now.astimezone(timezone).date()
    events = _events(day, observer, timezone)
    if events:
        return not events[0][1]
    return _polar_day(day, observer.latitude, observer.longitude, observer.elevation)


def sun_is_up(now: datetime, observer: Observer, timezone: tzinfo) -> bool:
    """Return the real horizon state, including crossing-free polar days."""
    events = _recent(now, observer, timezone)
    return events[-1][1] if events else _before_crossings(now, observer, timezone)


def release_in_progress(
    start: datetime,
    now: datetime,
    observer: Observer,
    timezone: tzinfo,
    settings: Mapping[str, Any],
) -> bool:
    """Keep the saved level only while it can still affect a transition."""
    sunrise = settings[const.CONF_SUN_UP_TRANSITION]
    sunset = settings[const.CONF_SUN_DOWN_TRANSITION]
    elapsed = (now - start).total_seconds()
    if elapsed < sunrise:
        return True
    if not sunrise or elapsed >= sunrise + sunset:
        return False
    # A very short day may have ended before the morning blend finished.
    return any(
        not rising
        and start < at
        and (at - start).total_seconds() < sunrise
        and (now - at).total_seconds() < sunset
        for at, rising in _recent(now, observer, timezone)
    )


def apply_sun_limits(
    brightness: float,
    now: datetime,
    observer: Observer,
    timezone: tzinfo,
    settings: Mapping[str, Any],
    *,
    release: tuple[datetime, int] | None = None,
) -> float:
    """Blend the two clamped daytime targets over elapsed UTC seconds."""
    up: float = min(
        settings.get(const.CONF_SUN_UP_MAX_BRIGHTNESS, 100),
        max(settings.get(const.CONF_SUN_UP_MIN_BRIGHTNESS, 1), brightness),
    )
    down: float = min(
        settings.get(const.CONF_SUN_DOWN_MAX_BRIGHTNESS, 100),
        max(settings.get(const.CONF_SUN_DOWN_MIN_BRIGHTNESS, 1), brightness),
    )
    if up == down and release is None:
        return up
    now = now.astimezone(UTC)
    events = _recent(now, observer, timezone)
    if release is not None:
        # The held reference replaces the night level at sunrise. On days
        # without a sunrise the 06:00 release follows the actual horizon.
        if settings.get(const.CONF_DAYLIGHT_APPLY_TO_PROFILE):
            # Blend to the reachable endpoint, so a cap never shortens the fade.
            high = settings[const.CONF_MAX_BRIGHTNESS]
            low = min(high, settings[const.CONF_MIN_BRIGHTNESS])
            up = min(high, max(low, up))
            down = min(high, max(low, down))
        at, held = release
        value: float = held
        events = [(at, sun_is_up(at, observer, timezone))] + [
            event for event in events if event[0] > at
        ]
    elif not events:
        return up if _before_crossings(now, observer, timezone) else down
    else:
        value = down if events[0][1] else up

    # A very short day or night can end before its transition completes.
    # Start the next transition at the fraction actually reached.
    for i, (start, rising) in enumerate(events):
        end = events[i + 1][0] if i + 1 < len(events) else now
        elapsed = (end - start).total_seconds()
        duration = settings.get(
            (
                const.CONF_SUN_UP_TRANSITION
                if rising or (i == 0 and release is not None)
                else const.CONF_SUN_DOWN_TRANSITION
            ),
            0,
        )
        target = up if rising else down
        value = (
            target
            if elapsed >= duration
            else value + (target - value) * elapsed / duration
        )
    return value


def next_sunrise(now: datetime, observer: Observer, timezone: tzinfo) -> datetime:
    """Return the next release in UTC, using local 06:00 on sunriseless days."""
    today = now.astimezone(timezone).date()
    for day in (today, today + _DAY):
        rises = [at for at, rising in _events(day, observer, timezone) if rising]
        if not rises:
            rises = [datetime.combine(day, _POLAR_RELEASE, timezone).astimezone(UTC)]
        for instant in rises:
            if instant > now:
                return instant
    msg = "Could not determine the next morning"
    raise ValueError(msg)


def _lock_starts(
    day: date,
    observer: Observer,
    timezone: tzinfo,
    settings: Mapping[str, Any],
) -> list[datetime]:
    mode = settings.get(const.CONF_EVENING_LOCK_MODE, "off")
    if mode == "sunset":
        return [at for at, rising in _events(day, observer, timezone) if not rising]
    if mode == "time":
        clock = settings.get(const.CONF_EVENING_LOCK_TIME, _DEFAULT_LOCK)
        if isinstance(clock, str):
            clock = time.fromisoformat(clock)
        # Use the first occurrence on a fold and shift a skipped time by the gap.
        return [datetime.combine(day, clock, timezone).astimezone(UTC)]
    return []


def evening_lock_window(
    now: datetime,
    observer: Observer,
    timezone: tzinfo,
    settings: Mapping[str, Any],
    *,
    history: timedelta = timedelta(0),
) -> tuple[datetime, datetime] | None:
    """Find a scheduled hold, optionally including a recent simulator release."""
    today = now.astimezone(timezone).date()
    earliest = (now - history).astimezone(timezone).date() - _DAY
    day = today
    while day >= earliest:
        for start in reversed(_lock_starts(day, observer, timezone, settings)):
            if start <= now:
                release = next_sunrise(start, observer, timezone)
                return (start, release) if now - release < history else None
        day -= _DAY
    return None


def next_evening_lock(
    now: datetime,
    observer: Observer,
    timezone: tzinfo,
    settings: Mapping[str, Any],
) -> datetime | None:
    """Find a strictly future automatic start in UTC through the next two days."""
    today = now.astimezone(timezone).date()
    for day in (today, today + _DAY, today + 2 * _DAY):
        for start in _lock_starts(day, observer, timezone, settings):
            if start > now:
                return start
    return None
