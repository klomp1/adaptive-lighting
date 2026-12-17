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


@pytest.mark.parametrize(
    ("hour", "dark", "light"),
    [(7, 300, 2400), (19, 300, 3300), (21, 0, 3600)],
)
@pytest.mark.parametrize(
    ("offset", "window", "before_only", "expected"),
    [
        (25, 30, False, 25),
        (25, 24, False, 0),
        (25, 60, True, -34.5),
        (25, 30, True, 0),
        (29.75, 30, False, -29.75),
        (34.5, 25, False, -25),
        (0, 30, True, 0),
        (0.123456, 1, False, 0.123456),
    ],
)
def test_aligned_ramp_endpoints(
    profile,
    hour,
    dark,
    light,
    offset,
    window,
    before_only,
    expected,
):
    """Vary the event, phase, allowed side and bounds including a subsecond tie."""
    settings = replace(
        profile,
        sunset_time=dt.time(19 if hour == 7 else hour),
        brightness_mode_time_light=dt.timedelta(seconds=light),
        brightness_mode_time_dark=dt.timedelta(seconds=dark),
        normalize_tanh=True,
    )
    nominal = DAY + dt.timedelta(hours=hour, seconds=light if hour == 7 else dark)
    start = nominal - dt.timedelta(seconds=light + dark)
    period = dt.timedelta(seconds=59.5)
    completion = nominal + dt.timedelta(seconds=offset) - 30 * period
    ramp = settings.aligned_ramp(completion, period, window, before_only=before_only)
    assert ramp.start == start
    assert ramp.nominal_end == nominal
    assert ramp.shift == expected
    aligned = replace(settings, tanh_ramp=ramp)
    end = nominal + dt.timedelta(seconds=expected)
    middle = start + (end - start) / 2
    initial, final = (10, 87) if hour == 7 else (87, 10)
    assert aligned.brightness_pct(start, False) == initial
    assert aligned.brightness_pct(middle, False) == pytest.approx(48.5)
    assert aligned.brightness_pct(end, False) == final
    assert aligned.brightness_pct(end + period, False) == final
    assert aligned.brightness_pct(middle, True) == 1
    for when in (middle, end):
        before = settings.brightness_and_color(when, False)
        after = aligned.brightness_and_color(when, False)
        before.pop("brightness_pct")
        after.pop("brightness_pct")
        assert before == after
        tomorrow = when + dt.timedelta(days=1)
        assert aligned.brightness_pct(tomorrow, False) == settings.brightness_pct(
            tomorrow,
            False,
        )


def test_alignment_never_reverses_or_revives_a_ramp(profile):
    """Exclude completions before the first timer tick and nonpositive spans."""
    settings = replace(
        profile,
        normalize_tanh=True,
        brightness_mode_time_light=dt.timedelta(seconds=10),
    )
    nominal = DAY + dt.timedelta(hours=19)
    period = dt.timedelta(seconds=60)
    first = nominal - dt.timedelta(seconds=10)
    assert settings.aligned_ramp(first, period, 60, before_only=True).shift == 0
    assert settings.aligned_ramp(first, period, 60, before_only=False).shift == 50
    late = nominal + dt.timedelta(seconds=59)
    assert settings.aligned_ramp(late, period, 30, before_only=False).shift == 0
    for change in (
        {"brightness_mode_time_light": dt.timedelta()},
        {"normalize_tanh": False},
        {"brightness_mode": "linear"},
    ):
        assert (
            replace(settings, **change).aligned_ramp(
                first,
                period,
                60,
                before_only=False,
            )
            is None
        )
