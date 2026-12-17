"""Validate profile and per-call settings for brightness curve changes."""

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.config import CONFIG_SCHEMA
from homeassistant.components.adaptive_lighting.const import (
    CONF_ADAPT_ON_CHANGE,
    CONF_BRIGHTNESS_MODE,
    CONF_NORMALIZE_TANH,
    DOMAIN,
    SERVICE_CHANGE_SWITCH_SETTINGS,
    change_switch_settings_schema,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service import async_get_all_descriptions

from .test_brightness_settings import _advanced_fields, _load_profile, _switch


def test_normalization_is_opt_in_and_defer_is_per_call():
    """Default to the legacy ramp and immediate updates for existing users."""
    profile = CONFIG_SCHEMA({DOMAIN: {}})[DOMAIN][0]
    assert profile[CONF_NORMALIZE_TANH] is False
    assert CONF_ADAPT_ON_CHANGE not in profile
    settings = {CONF_BRIGHTNESS_MODE: "tanh", CONF_NORMALIZE_TANH: True}
    assert CONFIG_SCHEMA({DOMAIN: settings})[DOMAIN][0][CONF_NORMALIZE_TANH] is True
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {CONF_ADAPT_ON_CHANGE: False}})

    action = vol.Schema(change_switch_settings_schema())
    assert action({})[CONF_ADAPT_ON_CHANGE] is True
    assert CONF_NORMALIZE_TANH not in action({})
    changed = action({**settings, CONF_ADAPT_ON_CHANGE: False})
    assert changed[CONF_NORMALIZE_TANH] is True
    assert changed[CONF_ADAPT_ON_CHANGE] is False
    for key in (CONF_ADAPT_ON_CHANGE, CONF_NORMALIZE_TANH):
        with pytest.raises(vol.Invalid):
            action({key: "invalid"})


async def test_only_normalization_appears_in_profile_options(hass):
    """Keep the action flag separate from the saved brightness setting."""
    entry = await _load_profile(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    fields = _advanced_fields(result)
    assert fields[CONF_NORMALIZE_TANH]["default"] is False
    assert CONF_ADAPT_ON_CHANGE not in fields
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"advanced": {CONF_NORMALIZE_TANH: True}},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_NORMALIZE_TANH] is True
    assert CONF_ADAPT_ON_CHANGE not in entry.options
    reopened = await hass.config_entries.options.async_init(entry.entry_id)
    assert _advanced_fields(reopened)[CONF_NORMALIZE_TANH]["default"] is True

    actions = await async_get_all_descriptions(hass)
    action_fields = actions[DOMAIN][SERVICE_CHANGE_SWITCH_SETTINGS]["fields"]
    for key in (CONF_ADAPT_ON_CHANGE, CONF_NORMALIZE_TANH):
        assert "boolean" in action_fields[key]["selector"]


async def test_runtime_normalization_respects_defaults_and_never_saves_call_flag(hass):
    """Restore saved or factory settings without leaking the per-call option."""
    entry = await _load_profile(
        hass,
        options={CONF_BRIGHTNESS_MODE: "tanh", CONF_NORMALIZE_TANH: True},
    )
    switch = _switch(hass, entry)

    async def update(expected, **settings):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CHANGE_SWITCH_SETTINGS,
            {ATTR_ENTITY_ID: switch.entity_id, **settings},
            blocking=True,
        )
        await hass.async_block_till_done()
        config = hass.states.get(switch.entity_id).attributes["configuration"]
        assert config[CONF_NORMALIZE_TANH] is expected
        assert switch._sun_light_settings.normalize_tanh is expected
        assert CONF_ADAPT_ON_CHANGE not in config
        assert CONF_ADAPT_ON_CHANGE not in switch._current_settings

    await update(False, normalize_tanh=False, adapt_on_change=False)
    await update(False, use_defaults="current")
    await update(True, use_defaults="configuration")
    await update(False, use_defaults="factory", include_config_in_attributes=True)
    assert entry.options[CONF_NORMALIZE_TANH] is True
