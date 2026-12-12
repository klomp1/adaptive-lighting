"""Estimate lighting demand from solar geometry, windows, and current weather."""

import math
from dataclasses import dataclass

Facades = tuple[tuple[float, float, float], ...]

_WEATHER_PENALTY = {
    "pouring": 0.22,
    "lightning-rainy": 0.22,
    "rainy": 0.22,
    "snowy-rainy": 0.22,
    "hail": 0.22,
    "snowy": 0.18,
    "lightning": 0.18,
    "fog": 0.18,
    "cloudy": 0.15,
    "windy-variant": 0.15,
    "partlycloudy": 0.08,
    "windy": 0.08,
    "sunny": 0.0,
    "clear-night": 0.0,
}


def parse_facades(value: str) -> Facades:
    """Read comma-separated azimuth:weight:half-width triples in degrees."""
    if not isinstance(value, str):
        msg = "Window directions must be a string"
        raise ValueError(msg)  # noqa: TRY004 - schema validator.
    if not value.strip():
        return ()
    items = value.split(",")
    if len(items) > 16:
        msg = "Enter at most 16 window directions"
        raise ValueError(msg)
    facades = []
    for item in items:
        try:
            bearing, weight, width = (float(part) for part in item.split(":"))
        except ValueError as err:
            msg = "Each window direction needs azimuth:weight:half-width"
            raise ValueError(msg) from err
        if not (0 <= bearing <= 360 and 0 <= weight < math.inf and 0 < width <= 180):
            msg = "Use azimuth 0-360 degrees, a finite nonnegative weight, and half-width (0, 180] degrees"
            raise ValueError(msg)
        facades.append((bearing % 360, weight, width))
    return tuple(facades)


def _finite_number(value: object) -> float | None:
    if not isinstance(value, (float, int, str)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _daylight_gain(
    elevation: float,
    azimuth: float,
    condition: str | None,
    cloud: float,
    facades: Facades,
) -> float:
    """Combine normalized outdoor sky and directional window contributions."""
    sun = max(0.0, math.sin(math.radians(elevation))) ** 0.85
    windows = 0.0
    for bearing, weight, width in facades:
        # Shortest angular distance lets a north-facing window span 359° and 1°.
        distance = abs((azimuth - bearing + 180.0) % 360.0 - 180.0)
        windows += weight * max(0.0, 1.0 - distance / width)
    window_gain = min(1.0, windows / 1.55)
    penalty = _WEATHER_PENALTY.get((condition or "").lower(), 0.12)
    gain = 0.14 * sun + 0.08 * window_gain + 0.08 * (1.0 - cloud / 100.0) - penalty
    if elevation < 10:
        return gain * 0.70
    if elevation < 20:
        return gain * 0.85
    return gain


@dataclass
class WindowDaylight:
    """Keep the three-decimal raw factor and the asymmetric, event-driven filter."""

    raw: float | None = None
    filtered: float | None = None

    def restore(self, raw: object, filtered: object) -> None:
        """Load numeric state and discard missing or malformed values."""
        self.raw = _finite_number(raw)
        self.filtered = _finite_number(filtered)

    def update(
        self,
        elevation: object,
        azimuth: object,
        condition: str | None,
        cloud: object,
        *,
        facades: Facades,
        calibration: float,
        rise: float,
        fall: float,
        minimum: float,
        maximum: float,
        force: bool = False,
    ) -> float:
        """Advance once on a changed rounded raw factor or a forced startup tick."""
        gain = _daylight_gain(
            _finite_number(elevation) or 0.0,
            _finite_number(azimuth) or 0.0,
            condition,
            min(100.0, max(0.0, _finite_number(cloud) or 0.0)),
            facades,
        )
        target = round(min(maximum, max(minimum, 1.0 - gain + calibration)), 3)
        if (
            target == self.raw
            and self.filtered is not None
            and minimum <= self.filtered <= maximum
            and not force
        ):
            return self.filtered
        self.raw = target
        previous = self.filtered if self.filtered is not None else target
        difference = target - previous
        response = rise if difference > 0 else fall
        candidate = previous + response * difference
        output = previous if abs(candidate - previous) < 0.01 else candidate
        self.filtered = round(min(maximum, max(minimum, output)), 3)
        return self.filtered
