"""Combine signed solar, weather and time adjustments to brightness and white point."""

import math
from dataclasses import dataclass

from .window_daylight import (
    PRECIPITATION,
    Facades,
    cloud_opacity,
    finite_number,
    window_exposure,
)

# Infer cloud cover only where the condition itself describes cloudiness.
_CLOUD_FALLBACK = {"partlycloudy": 50.0, "cloudy": 100.0, "windy-variant": 100.0}


def cloud_percentage(condition: str, cloud: object) -> float:
    """Use the reported coverage, falling back to the sky condition."""
    coverage = finite_number(cloud)
    if coverage is None or not 0 <= coverage <= 100:
        return _CLOUD_FALLBACK.get(condition.lower(), 0.0)
    return coverage


@dataclass(frozen=True)
class VirtualSettings:
    """Settings that affect the estimated light factor and its history."""

    facades: Facades
    reference: int
    smoothing: int
    hysteresis: int


@dataclass(frozen=True)
class AmbientWeights:
    """Signed fractions of the adjustment span. Zero disables a signal."""

    sun: float = 0.0
    cloud: float = 0.0
    fog: float = 0.0
    precipitation: float = 0.0
    north: float = 0.0
    east: float = 0.0
    south: float = 0.0
    west: float = 0.0
    twilight: float = 0.0
    morning: float = 0.0
    midday: float = 0.0
    evening: float = 0.0
    lux: float = 0.0
    uv: float = 0.0
    elevation: float = 0.0
    sunrise: float = 0.0
    sunset: float = 0.0


@dataclass(frozen=True)
class AmbientProfile:
    """Independent channel weights sharing a single set of event listeners."""

    brightness: AmbientWeights
    color_temp: AmbientWeights
    virtual: VirtualSettings | None = None

    @property
    def uses_clock(self) -> bool:
        """Listen for local time changes when either channel uses time of day."""
        return any(
            w.morning or w.midday or w.evening
            for w in (self.brightness, self.color_temp)
        )


def _time_weight(hour: float, weights: AmbientWeights) -> float:
    """Interpolate local clock weights, returning to zero at both midnights."""
    if hour < 8:
        return weights.morning * hour / 8
    if hour < 13:
        return (weights.morning * (13 - hour) + weights.midday * (hour - 8)) / 5
    if hour < 18:
        return (weights.midday * (18 - hour) + weights.evening * (hour - 13)) / 5
    return weights.evening * (24 - hour) / 6


def ambient_adjustment(
    elevation: float | None,
    azimuth: float | None,
    rising: bool | None,
    condition: str,
    cloud: object,
    hour: float,
    *,
    weights: AmbientWeights,
    span: int,
    curve: str,
    light_factor: float | None = None,
    uv_index: object = None,
) -> float:
    """Return an adjustment in the span's units (percentage points or kelvin).

    For missing or invalid cloud readings, use 50% for partly cloudy, 100% for
    cloudy or windy-variant, and 0% otherwise. A sun or window adjustment also
    requires a sunny or partly cloudy condition.
    """
    condition = condition.lower()
    opacity = cloud_opacity(cloud_percentage(condition, cloud), curve)
    adjustment = _time_weight(hour, weights) + opacity * weights.cloud
    if condition == "fog":
        adjustment += weights.fog
    elif condition in PRECIPITATION:
        adjustment += weights.precipitation

    if light_factor is not None:
        adjustment += light_factor * weights.lux
    uv = finite_number(uv_index)
    if uv is not None and uv > 0:
        adjustment += min(1.0, uv / 8) * weights.uv
    if elevation is None:
        return span * max(-1.0, min(1.0, adjustment))

    adjustment += math.sin(math.radians(max(0.0, elevation))) * weights.elevation
    if rising is True or rising is False:
        horizon = max(0.0, 1.0 - abs(elevation) / (6 if elevation < 0 else 15))
        adjustment += horizon * (weights.sunrise if rising else weights.sunset)
    if elevation > 0 and condition in ("sunny", "partlycloudy"):
        direct = min(1.0, elevation / 15) * (1.0 - opacity)
        adjustment += direct * weights.sun
        if azimuth is not None:
            adjustment += direct * (
                weights.north * window_exposure(azimuth, 0)
                + weights.east * window_exposure(azimuth, 90)
                + weights.south * window_exposure(azimuth, 180)
                + weights.west * window_exposure(azimuth, 270)
            )
    elif elevation < 0 and rising is False:
        adjustment += min(1.0, -elevation / 6) * weights.twilight

    return span * max(-1.0, min(1.0, adjustment))
