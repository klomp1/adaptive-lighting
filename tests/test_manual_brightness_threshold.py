"""Regression tests for per-profile manual brightness detection."""

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.adaptation_utils import (
    LightControlAttributes,
    _remove_redundant_attributes,
)
from homeassistant.components.adaptive_lighting.const import (
    _DOMAIN_SCHEMA,
    CONF_BRIGHTNESS_TOLERANCE,
    CONF_MANUAL_BRIGHTNESS_THRESHOLD,
    change_switch_settings_schema,
)
from homeassistant.components.adaptive_lighting.switch import (
    _attributes_have_changed,
    validate,
)
from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.const import STATE_ON
from homeassistant.core import Context, State


@pytest.mark.parametrize(
    ("threshold", "difference", "manual"),
    [
        (0, 0, False),
        (0, 1, True),
        (4, 4, False),
        (4, 5, True),
        (25, 25, False),
        (25, 26, True),
        (50, 50, False),
        (50, 51, True),
        (25, -26, True),
        (25, -25, False),
    ],
)
def test_manual_threshold_boundaries(threshold, difference, manual):
    """Only differences strictly greater than the threshold are manual."""
    result = _attributes_have_changed(
        "light.test",
        {ATTR_BRIGHTNESS: 102},
        {ATTR_BRIGHTNESS: 102 + difference},
        Context(),
        attributes=LightControlAttributes.BRIGHTNESS,
        manual_brightness_threshold=threshold,
    )
    assert bool(result & LightControlAttributes.BRIGHTNESS) is manual


def test_manual_threshold_and_redundancy_are_independent():
    """An external deviation may be nonredundant without being manual."""
    state = State("light.test", STATE_ON, {ATTR_BRIGHTNESS: 110})
    command = {ATTR_BRIGHTNESS: 102}
    assert (
        _remove_redundant_attributes(
            command,
            state,
            brightness_tolerance=4,
        )
        == command
    )
    assert not _attributes_have_changed(
        "light.test",
        command,
        state.attributes,
        Context(),
        attributes=LightControlAttributes.BRIGHTNESS,
        manual_brightness_threshold=25,
    )


def test_manual_threshold_default_and_settings():
    """Defaults and the runtime settings schema retain independent values."""
    assert validate(None, service_data={})[CONF_MANUAL_BRIGHTNESS_THRESHOLD] == 25
    schema = vol.Schema(change_switch_settings_schema())
    data = schema(
        {CONF_MANUAL_BRIGHTNESS_THRESHOLD: 50, CONF_BRIGHTNESS_TOLERANCE: 4},
    )
    assert data[CONF_MANUAL_BRIGHTNESS_THRESHOLD] == 50
    assert data[CONF_BRIGHTNESS_TOLERANCE] == 4


@pytest.mark.parametrize("value", [-1, 51])
def test_manual_threshold_rejects_out_of_range(value):
    """Both YAML and runtime settings reject out-of-range thresholds."""
    with pytest.raises(vol.Invalid):
        _DOMAIN_SCHEMA({CONF_MANUAL_BRIGHTNESS_THRESHOLD: value})
    with pytest.raises(vol.Invalid):
        vol.Schema(change_switch_settings_schema())(
            {CONF_MANUAL_BRIGHTNESS_THRESHOLD: value},
        )
