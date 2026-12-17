"""Validate optional timing adjustments for normalized brightness ramps."""

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.config import CONFIG_SCHEMA
from homeassistant.components.adaptive_lighting.const import (
    CONF_BRIGHTNESS_MODE,
    CONF_NORMALIZE_TANH,
    CONF_TANH_ALIGNMENT_BEFORE_ONLY,
    CONF_TANH_ALIGNMENT_WINDOW,
    DOMAIN,
    SERVICE_CHANGE_SWITCH_SETTINGS,
    change_switch_settings_schema,
)
from homeassistant.const import ATTR_ENTITY_ID, CONF_NAME
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service import async_get_all_descriptions

from .test_brightness_settings import (
    _advanced_fields,
    _load_profile,
    _load_yaml_profile,
    _switch,
)

ALIGNED = {
    CONF_BRIGHTNESS_MODE: "tanh",
    CONF_NORMALIZE_TANH: True,
    CONF_TANH_ALIGNMENT_WINDOW: 30,
    CONF_TANH_ALIGNMENT_BEFORE_ONLY: True,
}


def test_alignment_is_opt_in():
    """Keep legacy profiles unchanged and allow partial action updates."""
    profile = CONFIG_SCHEMA({DOMAIN: {}})[DOMAIN][0]
    assert profile[CONF_TANH_ALIGNMENT_WINDOW] == 0
    assert profile[CONF_TANH_ALIGNMENT_BEFORE_ONLY] is False
    action = vol.Schema(change_switch_settings_schema())
    assert CONF_TANH_ALIGNMENT_WINDOW not in action({})
    assert CONF_TANH_ALIGNMENT_BEFORE_ONLY not in action({})
    for value in (0, 1.0, "30", 300):
        data = {CONF_TANH_ALIGNMENT_WINDOW: value}
        for validated in (action(data), CONFIG_SCHEMA({DOMAIN: data})[DOMAIN][0]):
            window = validated[CONF_TANH_ALIGNMENT_WINDOW]
            assert type(window) is int
            assert window == int(value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (CONF_TANH_ALIGNMENT_WINDOW, invalid)
        for invalid in (-1, 301, "301", 1.5, True, None)
    ]
    + [(CONF_TANH_ALIGNMENT_BEFORE_ONLY, "invalid")],
)
async def test_invalid_alignment_settings(hass, key, value):
    """Apply the same bounds and type checks in all three entry points."""
    data = {key: value}
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: data})
    with pytest.raises(vol.Invalid):
        vol.Schema(change_switch_settings_schema())(data)
    entry = await _load_profile(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData) as error:
        await hass.config_entries.options.async_configure(
            form["flow_id"],
            user_input={"advanced": data},
        )
    assert key in error.value.path


async def test_yaml_alignment_and_duplicate(hass):
    """Copy the alignment settings and their prerequisites from a YAML profile."""
    entry = await _load_yaml_profile(hass, ALIGNED)
    switch = _switch(hass, entry)
    for key, value in ALIGNED.items():
        assert switch._config[key] == value
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        user_input={"action": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        user_input={CONF_NAME: "Duplicate"},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    for key, value in ALIGNED.items():
        assert result["options"][key] == value


async def test_alignment_options_and_selectors(hass):
    """Expose the same seconds slider in advanced options and the action."""
    entry = await _load_profile(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    fields = _advanced_fields(form)
    assert fields[CONF_TANH_ALIGNMENT_WINDOW]["default"] == 0
    assert fields[CONF_TANH_ALIGNMENT_BEFORE_ONLY]["default"] is False
    actions = await async_get_all_descriptions(hass)
    action_fields = actions[DOMAIN][SERVICE_CHANGE_SWITCH_SETTINGS]["fields"]
    for schema in (fields, action_fields):
        assert schema[CONF_TANH_ALIGNMENT_WINDOW]["selector"]["number"] == {
            "min": 0,
            "max": 300,
            "step": 1,
            "mode": "slider",
            "unit_of_measurement": "s",
        }
    assert "boolean" in action_fields[CONF_TANH_ALIGNMENT_BEFORE_ONLY]["selector"]
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        user_input={"advanced": ALIGNED},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    reopened = _advanced_fields(
        await hass.config_entries.options.async_init(entry.entry_id),
    )
    for key, value in ALIGNED.items():
        assert entry.options[key] == reopened[key]["default"] == value


async def test_runtime_alignment_changes_and_defaults(hass):
    """Preserve saved alignment settings across runtime overrides and resets."""
    entry = await _load_profile(hass, options=ALIGNED)
    switch = _switch(hass, entry)

    async def update(window, before_only, **settings):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CHANGE_SWITCH_SETTINGS,
            {
                ATTR_ENTITY_ID: switch.entity_id,
                "adapt_on_change": False,
                "include_config_in_attributes": True,
                **settings,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        config = hass.states.get(switch.entity_id).attributes["configuration"]
        assert config[CONF_TANH_ALIGNMENT_WINDOW] == window
        assert config[CONF_TANH_ALIGNMENT_BEFORE_ONLY] is before_only

    await update(15, True, tanh_alignment_window=15)
    await update(15, False, tanh_alignment_before_only=False)
    await update(0, False, tanh_alignment_window=0)
    await update(30, True, use_defaults="configuration")
    await update(0, False, use_defaults="factory")
    assert entry.options == ALIGNED
