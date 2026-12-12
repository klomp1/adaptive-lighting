"""Directional daylight model and filter tests using synthetic observations."""

import pytest
from homeassistant.components.adaptive_lighting.window_daylight import (
    WindowDaylight,
    parse_facades,
)

SETTINGS = {
    "facades": parse_facades("90:1.55:90"),
    "calibration": 0.0,
    "rise": 0.30,
    "fall": 0.14,
    "minimum": 0.70,
    "maximum": 1.00,
}


def test_parse_facades():
    assert parse_facades("  ") == ()
    assert parse_facades(" 90 : 0.95 : 85 , 360:0.5:20 ") == (
        (90, 0.95, 85),
        (0, 0.5, 20),
    )


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [90, 2, 90],
        "east",
        "10:5",
        "0:1:5:4",
        "0:1:45,",
        "-1:1:25",
        "361:1:25",
        "90:-1:10",
        "90:nan:90",
        "90:inf:90",
        "NaN:1:90",
        "0:1:0",
        "0:1:181",
        ",".join(["0:1:90"] * 17),
    ],
)
def test_invalid_facade_strings(invalid):
    with pytest.raises(ValueError, match=r"window|Window|azimuth"):
        parse_facades(invalid)


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("pouring", 0.92),
        ("lightning-rainy", 0.92),
        ("rainy", 0.92),
        ("snowy-rainy", 0.92),
        ("hail", 0.92),
        ("snowy", 0.88),
        ("lightning", 0.88),
        ("fog", 0.88),
        ("cloudy", 0.85),
        ("windy-variant", 0.85),
        ("partlycloudy", 0.78),
        ("windy", 0.78),
        ("sunny", 0.70),
        ("clear-night", 0.70),
        ("exceptional", 0.82),
        (None, 0.82),
    ],
)
def test_weather_penalty(condition, expected):
    assert WindowDaylight().update(90, 90, condition, 0, **SETTINGS) == expected


def test_directional_gain_clips_and_wraps_at_north():
    settings = {**SETTINGS, "facades": parse_facades("0:1.55:90")}
    assert WindowDaylight().update(90, 359, "sunny", 0, **settings) == 0.701
    assert WindowDaylight().update(90, 1, "sunny", 0, **settings) == 0.701
    assert WindowDaylight().update(90, 180, "sunny", 0, **settings) == 0.78
    assert (
        WindowDaylight().update(
            90,
            1,
            "sunny",
            0,
            **{**settings, "facades": ()},
        )
        == 0.78
    )
    assert (
        WindowDaylight().update(
            90,
            0,
            "sunny",
            0,
            **{**settings, "facades": parse_facades("0:3:90")},
        )
        == 0.70
    )


def test_low_sun_and_missing_observations():
    model = WindowDaylight()
    assert model.update(-5, 90, "sunny", 0, **SETTINGS) == 0.888
    assert WindowDaylight().update(10, 90, "sunny", 0, **SETTINGS) == 0.837
    assert WindowDaylight().update(20, 90, "sunny", 0, **SETTINGS) == 0.784
    assert (
        WindowDaylight().update(
            None,
            float("nan"),
            None,
            "bad",
            **{**SETTINGS, "calibration": -0.15},
        )
        == 0.878
    )
    assert (
        WindowDaylight().update(
            90,
            90,
            "sunny",
            0,
            **{**SETTINGS, "calibration": -0.15},
        )
        == 0.70
    )


def test_response_deadband_duplicate_signals_and_startup():
    model = WindowDaylight()
    assert model.update(90, 90, "sunny", 0, **SETTINGS) == 0.70
    assert model.update(90, 90, "rainy", 100, **SETTINGS) == 0.79
    assert model.raw == 1
    assert model.update(90, 90, "rainy", 100, **SETTINGS) == 0.79
    assert model.update(90, 90, "sunny", 0, **SETTINGS) == 0.777
    # No weather change in a new packet. The raw value still rounds to 0.700.
    assert model.update(90, 90, "sunny", 0.1, **SETTINGS) == 0.777
    restored = WindowDaylight()
    restored.restore("0.700", "0.777")
    assert restored.update(90, 90, "sunny", 0, **SETTINGS) == 0.777
    assert restored.update(90, 90, "sunny", 0, force=True, **SETTINGS) == 0.766
    # At a difference of 0.066 the proposed fall is 0.00924, below the deadband.
    assert restored.update(90, 90, "sunny", 0, force=True, **SETTINGS) == 0.766


def test_restore_invalid_data_and_changed_bounds():
    model = WindowDaylight()
    model.restore("NaN", "unavailable")
    assert model.raw is model.filtered is None
    assert model.update(90, 90, "sunny", 0, **SETTINGS) == 0.70
    model.restore(1, 0.65)
    assert model.update(90, 90, "rainy", 100, **SETTINGS) == 0.755
