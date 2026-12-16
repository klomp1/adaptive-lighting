"""Validate the optional group for synchronizing periodic adaptations."""

import pytest
import voluptuous as vol
from homeassistant.components.adaptive_lighting.config import CONFIG_SCHEMA
from homeassistant.components.adaptive_lighting.const import (
    CONF_SYNC_GROUP,
    DOMAIN,
    SERVICE_CHANGE_SWITCH_SETTINGS,
    change_switch_settings_schema,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service import async_get_all_descriptions

from .test_brightness_settings import (
    _advanced_fields,
    _load_profile,
    _load_yaml_profile,
    _switch,
)


def test_sync_group_is_opt_in():
    """Omitted action fields retain settings and empty names opt out."""
    action = vol.Schema(change_switch_settings_schema())
    assert CONF_SYNC_GROUP not in action({})
    assert CONFIG_SCHEMA({DOMAIN: {}})[DOMAIN][0][CONF_SYNC_GROUP] == ""
    for name, expected in (("", ""), ("   ", ""), (" Hall A ", "Hall A")):
        data = {CONF_SYNC_GROUP: name}
        assert action(data)[CONF_SYNC_GROUP] == expected
        assert CONFIG_SCHEMA({DOMAIN: data})[DOMAIN][0][CONF_SYNC_GROUP] == expected
    for invalid in (True, 123, [], {}, None):
        with pytest.raises(vol.Invalid):
            action({CONF_SYNC_GROUP: invalid})
        with pytest.raises(vol.Invalid):
            CONFIG_SCHEMA({DOMAIN: {CONF_SYNC_GROUP: invalid}})


async def test_sync_group_yaml_import(hass):
    """Propagate the normalized name to an imported profile."""
    entry = await _load_yaml_profile(hass, {CONF_SYNC_GROUP: "  shared  "})
    assert entry.data[CONF_SYNC_GROUP] == "shared"
    assert _switch(hass, entry)._config[CONF_SYNC_GROUP] == "shared"


async def test_sync_group_options_and_clear(hass):
    """Clearing the optional text field must override legacy entry data."""
    entry = await _load_profile(hass, data={CONF_SYNC_GROUP: "old"})
    for before, advanced, after in (
        ("old", {CONF_SYNC_GROUP: "  Living Room "}, "Living Room"),
        ("Living Room", {}, ""),
    ):
        form = await hass.config_entries.options.async_init(entry.entry_id)
        field = _advanced_fields(form)[CONF_SYNC_GROUP]
        assert field["required"] is False
        assert "text" in field["selector"]
        assert field["description"]["suggested_value"] == before
        result = await hass.config_entries.options.async_configure(
            form["flow_id"],
            user_input={"advanced": advanced},
        )
        assert result["type"] == FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options[CONF_SYNC_GROUP] == after
        assert _switch(hass, entry)._config[CONF_SYNC_GROUP] == after

    descriptions = await async_get_all_descriptions(hass)
    fields = descriptions[DOMAIN][SERVICE_CHANGE_SWITCH_SETTINGS]["fields"]
    assert "text" in fields[CONF_SYNC_GROUP]["selector"]


async def test_runtime_group_changes_and_defaults(hass):
    """The saved group survives runtime changes and an explicit factory reset."""
    entry = await _load_profile(hass, options={CONF_SYNC_GROUP: "saved"})
    switch = _switch(hass, entry)

    async def update(expected, **settings):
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
        assert config[CONF_SYNC_GROUP] == expected

    await update("shared", sync_group=" shared ")
    await update("shared", use_defaults="current")
    await update("", sync_group="")
    await update("saved", use_defaults="configuration")
    await update("", use_defaults="factory")
    assert entry.options[CONF_SYNC_GROUP] == "saved"
