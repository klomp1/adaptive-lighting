"""Daylight limits and a per-profile, expiring brightness reference."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .const import (
    CONF_DAYLIGHT_APPLY_TO_PROFILE,
    CONF_DAYLIGHT_MODE,
    CONF_EVENING_LOCK_MODE,
    CONF_EVENING_LOCK_TIME,
    CONF_MAX_BRIGHTNESS,
    CONF_MIN_BRIGHTNESS,
    CONF_SUN_DOWN_TRANSITION,
    CONF_SUN_UP_TRANSITION,
    CONF_WEATHER_ENTITY,
)
from .daylight_limits import (
    apply_sun_limits,
    evening_lock_window,
    next_evening_lock,
    next_sunrise,
    release_in_progress,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .color_and_brightness import SunLightSettings


@dataclass(frozen=True)
class EveningLock:
    """A null level explicitly releases an automatic lock for this window."""

    until: datetime
    level: int | None

    def as_dict(self) -> dict[str, Any]:
        """Store the hold as JSON-compatible Home Assistant restore data."""
        return {"until": self.until.isoformat(), "level": self.level}

    @classmethod
    def restore(
        cls,
        saved: Any,
        now: datetime,
        history: timedelta = timedelta(0),
    ) -> EveningLock | None:
        """Restore an active hold or the starting point of an ongoing blend."""
        if not isinstance(saved, dict) or "level" not in saved:
            return None
        level = saved["level"]
        if level is not None and (type(level) is not int or not 1 <= level <= 100):
            return None
        try:
            until = datetime.fromisoformat(saved["until"])
            if until.tzinfo is None:
                return None
            until = until.astimezone(UTC)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        earliest = now - history if level is not None else now
        if not earliest < until <= now + timedelta(days=2):
            return None
        return cls(until, level)


class DaylightControl:
    """Share the same endpoint calculation with the isolated day simulator."""

    def __init__(self, settings: SunLightSettings, data: dict[str, Any]) -> None:
        """Use the site coordinates, independent of AL curve overrides."""
        self.observer = settings.astral_observer
        self.timezone = settings.timezone
        self.data = data
        self.lock: EveningLock | None = None
        # A short polar day can end before the sunrise blend finishes.
        # Its sunset may still depend on the level reached at that point.
        sunrise = data[CONF_SUN_UP_TRANSITION]
        self.history = timedelta(
            seconds=sunrise + data[CONF_SUN_DOWN_TRANSITION] if sunrise else 0,
        )
        self.signature = {
            key: data[key]
            for key in (
                CONF_DAYLIGHT_MODE,
                CONF_WEATHER_ENTITY,
                CONF_EVENING_LOCK_MODE,
            )
        }
        if data[CONF_EVENING_LOCK_MODE] == "time":
            self.signature[CONF_EVENING_LOCK_TIME] = data[CONF_EVENING_LOCK_TIME]

    def _bound(self, value: float) -> int:
        if not self.data[CONF_DAYLIGHT_APPLY_TO_PROFILE]:
            return round(value)
        high = self.data[CONF_MAX_BRIGHTNESS]
        low = min(high, self.data[CONF_MIN_BRIGHTNESS])
        return int(min(high, max(low, round(value))))

    def current_reference(self, now: datetime) -> EveningLock | None:
        """Avoid reviving a finished blend on reload or a duration change."""
        lock = self.lock
        if not lock or now < lock.until:
            return lock
        if lock.level is None or not release_in_progress(
            lock.until,
            now,
            self.observer,
            self.timezone,
            self.data,
        ):
            return None
        return lock

    def endpoint(self, now: datetime, level: int) -> int:
        """Read without taking a lock or modifying an observation filter."""
        release = None
        lock = self.current_reference(now)
        if lock and lock.level is not None:
            if now < lock.until:
                return self._bound(lock.level)
            # A projected target can cross sunrise before the timer fires.
            release = (lock.until, self._bound(lock.level))
        return self._bound(
            apply_sun_limits(
                level,
                now,
                self.observer,
                self.timezone,
                self.data,
                release=release,
            ),
        )

    def update(
        self,
        now: datetime,
        sample: Callable[[], int],
        manual: bool | None = None,
    ) -> None:
        """Capture once per evening. A repeated lock command is idempotent."""
        if (
            self.lock
            and now < self.lock.until
            and (manual is None or manual == (self.lock.level is not None))
        ):
            return
        if manual is True:
            end = next_sunrise(now, self.observer, self.timezone)
        else:
            window = evening_lock_window(now, self.observer, self.timezone, self.data)
            if window is None:
                self.lock = None if manual is False else self.current_reference(now)
                return
            _, end = window
        self.lock = EveningLock(
            end,
            None if manual is False else self.endpoint(now, sample()),
        )

    def deadline(self, now: datetime) -> datetime | None:
        """Schedule only the next state change, with a daily check during polar seasons."""
        if self.lock and now < self.lock.until:
            return self.lock.until
        if self.data[CONF_EVENING_LOCK_MODE] == "off":
            return None
        return next_evening_lock(
            now,
            self.observer,
            self.timezone,
            self.data,
        ) or now + timedelta(days=1)
