"""Test optional full-range tanh ramps for brightness only."""

import datetime as dt
from dataclasses import replace

import pytest
from astral import Observer
from homeassistant.components.adaptive_lighting.color_and_brightness import (
    SunLightSettings,
)

DAY = dt.datetime(2026, 12, 16, tzinfo=dt.UTC)


@pytest.fixture
def profile():
    return SunLightSettings(
        name="Main lights",
        astral_observer=Observer(),
        adapt_until_sleep=False,
        min_brightness=10,
        max_brightness=87,
        min_color_temp=2000,
        max_color_temp=6000,
        sleep_brightness=1,
        sleep_rgb_or_color_temp="color_temp",
        sleep_color_temp=2000,
        sleep_rgb_color=(255, 56, 0),
        sunrise_time=dt.time(7),
        sunset_time=dt.time(19),
        min_sunrise_time=None,
        max_sunrise_time=None,
        min_sunset_time=None,
        max_sunset_time=None,
        brightness_mode="tanh",
        brightness_mode_time_dark=dt.timedelta(),
        brightness_mode_time_light=dt.timedelta(hours=1),
        color_temp_mode="tanh",
        color_temp_mode_time_dark=dt.timedelta(),
    )


@pytest.mark.parametrize(
    ("low", "high", "light", "dark"),
    [
        (10, 87, 3600, 0),  # first sunset
        (5, 10, 3600, 0),  # second sunset
        (10, 20, 1800, 0),  # homecoming
        (1, 70, 2700, 0),  # short morning
        (80, 10, 900, 1800),  # inverted and asymmetric
        (25, 25, 0, 1800),  # fixed brightness
    ],
)
def test_full_range_and_plateaus(profile, low, high, light, dark):
    settings = replace(
        profile,
        min_brightness=low,
        max_brightness=high,
        brightness_mode_time_light=dt.timedelta(seconds=light),
        brightness_mode_time_dark=dt.timedelta(seconds=dark),
        normalize_tanh=True,
    )
    sunrise = DAY + dt.timedelta(hours=7, seconds=-dark)
    sunset = DAY + dt.timedelta(hours=19, seconds=dark)
    for start, direction in ((sunrise, 1), (sunset, -1)):
        duration = dt.timedelta(seconds=(light + dark) * direction)
        samples = {
            t: settings.brightness_pct(start + t * duration, is_sleep=False)
            for t in (-0.1, 0, 0.25, 0.5, 0.75, 1, 1.1)
        }
        assert samples[-0.1] == samples[0] == low
        assert samples[1.1] == samples[1] == high
        assert samples[0.25] == pytest.approx(low + (high - low) * 0.1517838854)
        assert samples[0.5] == pytest.approx((low + high) / 2)
        assert samples[0.75] == pytest.approx(high - (high - low) * 0.1517838854)


def test_opt_in_and_color_isolation(profile):
    normalized = replace(profile, normalize_tanh=True)
    for hour, expected in ((7, 13.85), (8, 83.15), (18, 83.15), (19, 13.85)):
        when = DAY + dt.timedelta(hours=hour)
        before = profile.brightness_and_color(when, is_sleep=False)
        after = normalized.brightness_and_color(when, is_sleep=False)
        assert before.pop("brightness_pct") == pytest.approx(expected)
        assert after.pop("brightness_pct") == (10 if hour in (7, 19) else 87)
        assert before == after
        assert normalized.brightness_pct(when, is_sleep=True) == 1


@pytest.mark.parametrize("mode", ["default", "linear"])
def test_other_brightness_modes_unchanged(profile, mode):
    original = replace(profile, brightness_mode=mode)
    normalized = replace(original, normalize_tanh=True)
    for minutes in (0, 15, 45, 60):
        when = DAY + dt.timedelta(hours=18, minutes=minutes)
        expected = original.brightness_pct(when, is_sleep=False)
        assert normalized.brightness_pct(when, is_sleep=False) == expected


def test_zero_duration_still_steps_at_event(profile):
    settings = replace(
        profile,
        brightness_mode_time_light=dt.timedelta(),
        normalize_tanh=True,
    )
    for hour, start, end in ((7, 10, 87), (19, 87, 10)):
        event = DAY + dt.timedelta(hours=hour)
        assert settings.brightness_pct(event - dt.timedelta(seconds=1), False) == start
        assert settings.brightness_pct(event, False) == end
