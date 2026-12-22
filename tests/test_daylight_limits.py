"""Check real solar boundaries, daylight ranges and evening lock scheduling."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import astral.sun
import pytest
from astral import Observer
from homeassistant.components.adaptive_lighting import daylight_limits as limits

ZONE = ZoneInfo("Europe/Stockholm")
OBSERVER = Observer(55, 15)
DAY = date(2026, 4, 14)
SECOND = timedelta(seconds=1)
SUNSET = {"evening_lock_mode": "sunset"}
CLOCK = {"evening_lock_mode": "time"}
RANGES = {
    "sun_up_min_brightness": 10,
    "sun_up_max_brightness": 90,
    "sun_down_min_brightness": 20,
    "sun_down_max_brightness": 40,
}


def test_disabled_controls_bypass_solar_calculation(monkeypatch):
    """Existing profiles do not incur any solar event lookups."""
    now = datetime(2026, 4, 14, tzinfo=UTC)
    monkeypatch.setattr(limits, "_events", lambda *_: pytest.fail("solar lookup"))
    assert limits.apply_sun_limits(41.25, now, OBSERVER, ZONE, {}) == 41.25
    assert limits.next_evening_lock(now, OBSERVER, ZONE, {}) is None
    assert limits.evening_lock_window(now, OBSERVER, ZONE, {}) is None


@pytest.mark.parametrize(
    ("raw", "up", "down"),
    [(1, 10, 20), (55, 55, 40), (100, 90, 40)],
)
def test_real_sun_linear_blends_between_clamped_targets(raw, up, down):
    """At mid-transition interpolate outputs rather than the configured limits."""
    settings = {
        **RANGES,
        "sunrise_time": "11:00:00",
        "sunset_time": "15:00:00",
        "sunrise_offset": 3600,
        "sunset_offset": -3600,
        "sun_up_transition": 1800,
        "sun_down_transition": 3600,
    }
    for event, initial, target, duration in (
        (astral.sun.sunrise, down, up, 1800),
        (astral.sun.sunset, up, down, 3600),
    ):
        start = event(OBSERVER, DAY).astimezone(UTC)
        assert limits.sun_is_up(start, OBSERVER, ZONE) is (event is astral.sun.sunrise)
        assert limits.apply_sun_limits(raw, start, OBSERVER, ZONE, RANGES) == target
        for seconds, expected in (
            (-1, initial),
            (0, initial),
            (duration / 2, (initial + target) / 2),
            (duration, target),
        ):
            when = start + seconds * SECOND
            assert (
                limits.apply_sun_limits(raw, when, OBSERVER, ZONE, settings) == expected
            )


def test_short_night_continues_unfinished_transition():
    """A short night after local midnight should reverse without a jump."""
    observer = Observer(66, 15)
    sunset = astral.sun.sunset(observer, date(2026, 6, 6)).astimezone(UTC)
    sunrise = astral.sun.sunrise(observer, date(2026, 6, 7)).astimezone(UTC)
    assert sunset.astimezone(ZONE).date() == date(2026, 6, 7)
    assert limits.next_evening_lock(sunset - SECOND, observer, ZONE, SUNSET) == sunset
    assert limits.evening_lock_window(sunset, observer, ZONE, SUNSET) == (
        sunset,
        sunrise,
    )
    settings = {
        **RANGES,
        "sun_up_min_brightness": 90,
        "sun_down_max_brightness": 20,
        "sun_up_transition": 7200,
        "sun_down_transition": 7200,
    }
    reached = 90 - 70 * (sunrise - sunset).total_seconds() / 7200
    assert 20 < reached < 90
    for seconds, expected in ((0, reached), (3600, (90 + reached) / 2), (7200, 90)):
        when = sunrise + seconds * SECOND
        assert limits.apply_sun_limits(
            50,
            when,
            observer,
            ZONE,
            settings,
        ) == pytest.approx(expected)


@pytest.mark.parametrize("day", [date(2026, 3, 28), date(2026, 10, 24)])
@pytest.mark.parametrize(
    "settings",
    [SUNSET, CLOCK, {**CLOCK, "evening_lock_time": time(18)}],
)
def test_overnight_window_across_dst(day, settings):
    """A clock or a sunset hold ends exactly at the next real sunrise."""
    tomorrow = day + timedelta(days=1)
    start = (
        astral.sun.sunset(OBSERVER, day)
        if settings == SUNSET
        else datetime.combine(
            day,
            settings.get("evening_lock_time", time(17, 30)),
            ZONE,
        )
    ).astimezone(UTC)
    end = astral.sun.sunrise(OBSERVER, tomorrow).astimezone(UTC)
    midnight = datetime.combine(tomorrow, time(), ZONE).astimezone(UTC)
    assert limits.next_evening_lock(start - SECOND, OBSERVER, ZONE, settings) == start
    assert limits.next_evening_lock(start, OBSERVER, ZONE, settings) > end
    assert limits.evening_lock_window(start - SECOND, OBSERVER, ZONE, settings) is None
    for instant in (start, midnight, end - SECOND):
        assert limits.evening_lock_window(instant, OBSERVER, ZONE, settings) == (
            start,
            end,
        )
        assert limits.next_sunrise(instant, OBSERVER, ZONE) == end
    assert limits.evening_lock_window(end, OBSERVER, ZONE, settings) is None
    assert limits.next_sunrise(end, OBSERVER, ZONE) > end


@pytest.mark.parametrize(("month", "expected"), [(6, 90), (12, 40)])
def test_polar_lock_release_and_limits(month, expected):
    """No synthetic sunsets, and a clock/manual lock has a bounded lifetime."""
    observer = Observer(75, 15)
    midnight = datetime(2026, month, 21, tzinfo=ZONE).astimezone(UTC)
    start = midnight - timedelta(hours=6)
    end = midnight + timedelta(hours=6)
    settings = {**CLOCK, "evening_lock_time": "18:00:00"}
    assert limits.apply_sun_limits(95, midnight, observer, ZONE, RANGES) == expected
    assert limits.next_evening_lock(midnight, observer, ZONE, SUNSET) is None
    assert limits.evening_lock_window(midnight, observer, ZONE, SUNSET) is None
    assert limits.evening_lock_window(midnight, observer, ZONE, settings) == (
        start,
        end,
    )
    assert limits.next_sunrise(start, observer, ZONE) == end
    assert limits.evening_lock_window(end, observer, ZONE, settings) is None
    # At the polar release, fade to the actual day or night range.
    assert (
        limits.apply_sun_limits(
            95,
            end + timedelta(minutes=15),
            observer,
            ZONE,
            {**RANGES, "sun_up_transition": 1800},
            release=(end, 60),
        )
        == (60 + expected) / 2
    )


@pytest.mark.parametrize(
    ("month", "day", "hour_utc"),
    [(3, 29, 1), (10, 25, 0)],
)
def test_dst_gap_and_fold_have_one_clock_trigger(month, day, hour_utc):
    """Shift nonexistent times by the gap and use the first repeated hour."""
    settings = {**CLOCK, "evening_lock_time": "02:30:00"}
    start = datetime(2026, month, day, hour_utc, 30, tzinfo=UTC)
    assert limits.next_evening_lock(start - SECOND, OBSERVER, ZONE, settings) == start
    assert limits.next_evening_lock(
        start,
        OBSERVER,
        ZONE,
        settings,
    ) > start + timedelta(hours=22)
    assert limits.evening_lock_window(start, OBSERVER, ZONE, settings)[0] == start


def test_polar_day_never_switches_down_at_solar_midnight():
    """At 66° N the sun's center dips below zero without an actual sunset."""
    observer = Observer(66, 0)
    midnight = datetime(2026, 6, 16, tzinfo=UTC)
    settings = {"sun_down_max_brightness": 20, "sun_down_transition": 600}
    for minutes in (-20, 0, 60):
        now = midnight + timedelta(minutes=minutes)
        assert limits.sun_is_up(now, observer, UTC)
        assert limits.apply_sun_limits(80, now, observer, UTC, settings) == 80


def test_first_sunset_after_polar_day_starts_transition():
    """Start the transition at the crossing even if the center dipped earlier."""
    observer = Observer(66, 0)
    sunset = astral.sun.sunset(observer, date(2026, 6, 29), UTC)
    settings = {"sun_down_max_brightness": 20, "sun_down_transition": 600}
    assert limits.sun_is_up(sunset - SECOND, observer, UTC)
    assert not limits.sun_is_up(sunset, observer, UTC)
    for seconds, expected in ((-1, 80), (0, 80), (300, 50), (600, 20)):
        now = sunset + seconds * SECOND
        assert limits.apply_sun_limits(80, now, observer, UTC, settings) == expected
