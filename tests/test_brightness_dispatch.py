"""Exercise brightness suppression through Adaptive Lighting's dispatch paths."""

import asyncio

import pytest
from homeassistant.components.adaptive_lighting import switch as al_switch
from homeassistant.components.adaptive_lighting import zwave_multicast
from homeassistant.components.adaptive_lighting.adaptation_utils import (
    LightControlAttributes,
)
from homeassistant.components.adaptive_lighting.const import (
    CONF_BRIGHTNESS_TOLERANCE,
    CONF_DETECT_NON_HA_CHANGES,
    CONF_INITIAL_TRANSITION,
    CONF_INTERCEPT,
    CONF_INTERVAL,
    CONF_LIGHTS,
    CONF_MANUAL_BRIGHTNESS_THRESHOLD,
    CONF_MAX_BRIGHTNESS,
    CONF_MAX_COLOR_TEMP,
    CONF_MIN_BRIGHTNESS,
    CONF_MIN_COLOR_TEMP,
    CONF_MULTI_LIGHT_INTERCEPT,
    CONF_SEPARATE_TURN_ON_COMMANDS,
    CONF_SKIP_REDUNDANT_COMMANDS,
    CONF_SLEEP_BRIGHTNESS,
    CONF_SLEEP_TRANSITION,
    CONF_TAKE_OVER_CONTROL,
    CONF_TRANSITION,
    CONF_ZWAVE_MULTICAST,
    DOMAIN,
    SERVICE_CHANGE_SWITCH_SETTINGS,
)
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_TRANSITION,
    DATA_COMPONENT,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    MAJOR_VERSION,
    MINOR_VERSION,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_UNAVAILABLE,
)
from homeassistant.exceptions import ServiceNotFound
from homeassistant.setup import async_setup_component

from .test_switch import (
    _call_light,
    _control_transition_clock,
    _mock_sun_light_settings,
    setup_switch,
)


class _DispatchLight(LightEntity):
    """Capture the commands separately from physical reports."""

    _attr_supported_features = LightEntityFeature.TRANSITION
    _attr_should_poll = False
    _attr_color_temp_kelvin = 2700

    def __init__(self, index, brightness, mode):
        self._attr_name = f"Dispatch Light {index}"
        self._attr_brightness = brightness
        self._attr_is_on = bool(brightness)
        self._attr_available = brightness is not None
        self._attr_color_mode = mode
        self._attr_supported_color_modes = {mode}
        self.commands = []

    async def async_turn_on(self, **kwargs):
        """Record a request without emitting a device report."""
        self.commands.append(kwargs)

    def report_brightness(self, brightness):
        """Publish a physical device report."""
        self._attr_brightness = brightness
        self._attr_is_on = brightness > 0
        self.async_write_ha_state()


@pytest.fixture
async def dispatch(hass, monkeypatch):
    """Create a real profile and light services with a simulated Z-Wave service."""
    assert await async_setup_component(hass, "light", {})
    async with _control_transition_clock() as clock:

        async def setup(
            brightness,
            *,
            unsupported=(),
            modes=None,
            rejection=False,
            **options,
        ):
            lights = [
                _DispatchLight(
                    index,
                    value,
                    (modes or {}).get(index, ColorMode.BRIGHTNESS),
                )
                for index, value in enumerate(brightness)
            ]
            await hass.data[DATA_COMPONENT].async_add_entities(lights)
            members = [light.entity_id for light in lights]
            groups = []

            async def multicast(call):
                groups.append(call.data)
                if rejection:
                    raise ServiceNotFound(
                        zwave_multicast.DOMAIN,
                        zwave_multicast.SERVICE,
                    )

            hass.services.async_register("zwave_js", "multicast_set_value", multicast)
            eligible = {
                light.entity_id: ("network", index + 1)
                for index, light in enumerate(lights)
                if index not in unsupported
                and light.supported_color_modes == {ColorMode.BRIGHTNESS}
            }

            def get_node(_hass, entity_id):
                return eligible.get(entity_id)

            monkeypatch.setattr(al_switch, "eligible_node", get_node)
            monkeypatch.setattr(zwave_multicast, "eligible_node", get_node)
            _, switch = await setup_switch(
                hass,
                {
                    CONF_LIGHTS: members,
                    CONF_DETECT_NON_HA_CHANGES: False,
                    CONF_MIN_BRIGHTNESS: 50,
                    CONF_MAX_BRIGHTNESS: 50,
                    CONF_MULTI_LIGHT_INTERCEPT: False,
                    CONF_INTERVAL: 3600,
                    CONF_INITIAL_TRANSITION: 0,
                    CONF_TRANSITION: 55,
                    CONF_SKIP_REDUNDANT_COMMANDS: True,
                    **options,
                },
            )
            for light in lights:
                light.commands.clear()
            return switch, lights, groups, clock

        yield setup


def _multicast_targets(groups):
    return [set(group[ATTR_ENTITY_ID]) for group in groups]


@pytest.mark.parametrize(
    ("multicast", "tolerance", "brightness", "unsupported", "group", "singles"),
    [
        pytest.param(False, 0, (127, 128), (), (), (0,), id="singlecast-strict"),
        pytest.param(True, 0, (127, 126), (), (0, 1), (), id="multicast-strict"),
        pytest.param(True, 2, (126, 130), (), (), (), id="all-redundant"),
        pytest.param(True, 4, (124, 123), (), (), (1,), id="only-one-remaining"),
        pytest.param(True, 4, (124, 123, 133), (), (1, 2), (), id="mixed-reports"),
        pytest.param(True, 4, (123, 133, 60), (2,), (0, 1), (2,), id="mixed-devices"),
        pytest.param(True, 4, (123, 133, 0), (), (0, 1), (), id="off-member"),
        pytest.param(
            True,
            4,
            (123, 133, None),
            (),
            (0, 1),
            (),
            id="unavailable-member",
        ),
    ],
)
async def test_periodic_brightness_dispatch(
    hass,
    dispatch,
    multicast,
    tolerance,
    brightness,
    unsupported,
    group,
    singles,
):
    """Filter each report before grouping and protect every nonredundant fade."""
    switch, lights, groups, _ = await dispatch(
        brightness,
        unsupported=unsupported,
        **{
            CONF_ZWAVE_MULTICAST: multicast,
            CONF_BRIGHTNESS_TOLERANCE: tolerance,
        },
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert _multicast_targets(groups) == (
        [{lights[index].entity_id for index in group}] if group else []
    )
    if groups:
        (call,) = groups
        assert call["command_class"] == 38
        assert call["endpoint"] == 0
        assert call["property"] == "targetValue"
        assert call["value"] == 50
        assert call["options"] == {"transitionDuration": "55s"}
    for index, light in enumerate(lights):
        assert light.commands == (
            [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}] if index in singles else []
        )
        assert switch.manager.is_transition_timer_running(light.entity_id) is (
            index in group or index in singles
        )
        if brightness[index] == 0:
            assert hass.states.is_state(light.entity_id, STATE_OFF)
        elif brightness[index] is None:
            assert hass.states.is_state(light.entity_id, STATE_UNAVAILABLE)


async def test_different_targets_use_different_commands(hass, dispatch, monkeypatch):
    """Eligible dimmers sharing a network only batch matching target levels."""
    switch, lights, groups, _ = await dispatch(
        (110, 112, 114),
        **{CONF_ZWAVE_MULTICAST: True, CONF_BRIGHTNESS_TOLERANCE: 4},
    )
    settings = switch._sun_light_settings.get_settings(False, 55)
    _mock_sun_light_settings(switch, settings)
    original = switch.prepare_adaptation_data

    async def prepare(light, *args, **kwargs):
        settings["brightness_pct"] = 60 if light == lights[2].entity_id else 50
        return await original(light, *args, **kwargs)

    monkeypatch.setattr(switch, "prepare_adaptation_data", prepare)
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert _multicast_targets(groups) == [{light.entity_id for light in lights[:2]}]
    assert groups[0]["value"] == 50
    assert all(not light.commands for light in lights[:2])
    assert lights[2].commands == [{ATTR_BRIGHTNESS: 153, ATTR_TRANSITION: 55}]


@pytest.mark.parametrize("multicast", [False, True])
@pytest.mark.parametrize(
    ("tolerance", "levels", "timer_running"),
    [(0, (126, 127), False), (10, (123, 124), True)],
)
async def test_unfiltered_dispatch_keeps_default_timer_check(
    hass,
    dispatch,
    multicast,
    tolerance,
    levels,
    timer_running,
):
    """With filtering off, send both commands and classify fades using tolerance 2."""
    switch, lights, groups, _ = await dispatch(
        levels,
        **{
            CONF_ZWAVE_MULTICAST: multicast,
            CONF_SKIP_REDUNDANT_COMMANDS: False,
            CONF_BRIGHTNESS_TOLERANCE: tolerance,
        },
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert _multicast_targets(groups) == (
        [{light.entity_id for light in lights}] if multicast else []
    )
    for light in lights:
        assert light.commands == (
            [] if multicast else [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]
        )
        assert (
            switch.manager.is_transition_timer_running(light.entity_id) is timer_running
        )


async def test_rejected_multicast_preserves_strict_tolerance(hass, dispatch):
    """A pre-send rejection uses the same strict tolerance and fade in singlecast."""
    switch, lights, groups, _ = await dispatch(
        (127, 126, 128),
        rejection=True,
        **{CONF_ZWAVE_MULTICAST: True, CONF_BRIGHTNESS_TOLERANCE: 0},
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert _multicast_targets(groups) == [{light.entity_id for light in lights[:2]}]
    for light in lights[:2]:
        assert light.commands == [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]
        assert switch.manager.is_transition_timer_running(light.entity_id)
    assert not lights[2].commands
    assert not switch.manager.is_transition_timer_running(lights[2].entity_id)


@pytest.mark.parametrize("threshold", [4, 5])
async def test_manual_threshold_and_tolerance_apply_independently(
    hass,
    dispatch,
    threshold,
):
    """A deviation above the redundancy tolerance obeys the separate manual threshold."""
    switch, lights, groups, _ = await dispatch(
        (120, 120),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_TAKE_OVER_CONTROL: True,
            CONF_DETECT_NON_HA_CHANGES: True,
            CONF_BRIGHTNESS_TOLERANCE: 4,
            CONF_MANUAL_BRIGHTNESS_THRESHOLD: threshold,
        },
    )
    # The initial standard adaptation requested 128 before these physical reports.
    assert all(
        switch.manager.last_service_data[light.entity_id][ATTR_BRIGHTNESS] == 128
        for light in lights
    )
    lights[0].report_brightness(123)
    lights[1].report_brightness(132)
    await hass.async_block_till_done()

    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    manual = switch.manager.get_manual_control_attributes(lights[0].entity_id)
    assert (LightControlAttributes.BRIGHTNESS in manual) is (threshold == 4)
    assert lights[0].commands == (
        [] if threshold == 4 else [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]
    )
    assert not lights[1].commands
    assert not groups


async def test_explicit_brightness_change_still_takes_control(hass, dispatch):
    """A Home Assistant brightness command pauses the member even within tolerance."""
    switch, lights, groups, _ = await dispatch(
        (123, 123),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_TAKE_OVER_CONTROL: True,
            CONF_BRIGHTNESS_TOLERANCE: 4,
            CONF_MANUAL_BRIGHTNESS_THRESHOLD: 50,
        },
    )
    first, second = lights
    await _call_light(
        hass,
        SERVICE_TURN_ON,
        first.entity_id,
        **{ATTR_BRIGHTNESS: 124},
    )
    await hass.async_block_till_done()
    first.commands.clear()

    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    manual = switch.manager.get_manual_control_attributes(first.entity_id)
    assert LightControlAttributes.BRIGHTNESS in manual
    assert not groups
    assert not first.commands
    assert second.commands == [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]


async def test_active_transitions_prevent_duplicate_multicast(hass, dispatch):
    """An unfinished fade blocks adaptation until its timer expires."""
    switch, lights, groups, clock = await dispatch(
        (123, 133),
        **{CONF_ZWAVE_MULTICAST: True, CONF_BRIGHTNESS_TOLERANCE: 4},
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    await clock.advance(54)
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert _multicast_targets(groups) == [{light.entity_id for light in lights}]

    for light in lights:
        light.report_brightness(128)
    await hass.async_block_till_done()
    await clock.advance(3)
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert len(groups) == 1
    assert all(not light.commands for light in lights)
    assert all(
        not switch.manager.is_transition_timer_running(light.entity_id)
        for light in lights
    )


@pytest.mark.parametrize("missing", [False, True])
async def test_light_disappears_during_refresh(hass, dispatch, monkeypatch, missing):
    """A refresh that loses a state never adapts that member or creates a new group."""
    switch, (remaining, lost), groups, _ = await dispatch(
        (120, 120),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_TAKE_OVER_CONTROL: True,
            CONF_DETECT_NON_HA_CHANGES: True,
        },
    )
    refreshed = []

    async def refresh(_hass, entity_id):
        refreshed.append(entity_id)
        if entity_id == lost.entity_id:
            if missing:
                hass.states.async_remove(entity_id)
            else:
                lost.report_brightness(0)

    monkeypatch.setattr(al_switch, "async_update_entity", refresh)
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert refreshed == [remaining.entity_id, lost.entity_id]
    assert not groups
    assert remaining.commands == [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]
    assert not lost.commands
    assert not switch.manager.is_transition_timer_running(lost.entity_id)


async def test_change_threshold_while_refresh_is_running(hass, dispatch, monkeypatch):
    """An interrupted interval leaves the new comparison policy for the next tick."""
    switch, lights, groups, _ = await dispatch(
        (120, 120),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_TAKE_OVER_CONTROL: True,
            CONF_DETECT_NON_HA_CHANGES: True,
        },
    )
    started = asyncio.Event()
    finish = asyncio.Event()

    async def refresh(_hass, entity_id):
        if entity_id == lights[0].entity_id:
            started.set()
            await finish.wait()

    monkeypatch.setattr(al_switch, "async_update_entity", refresh)
    interval = asyncio.create_task(switch._async_update_at_interval_action())
    try:
        await started.wait()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CHANGE_SWITCH_SETTINGS,
            {ATTR_ENTITY_ID: switch.entity_id, CONF_MANUAL_BRIGHTNESS_THRESHOLD: 5},
            blocking=True,
        )
    finally:
        finish.set()
        await interval
    await hass.async_block_till_done()

    manager = switch.manager
    assert all(
        not manager.get_manual_control_attributes(light.entity_id) for light in lights
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert all(
        LightControlAttributes.BRIGHTNESS
        in manager.get_manual_control_attributes(light.entity_id)
        for light in lights
    )
    assert all(not light.commands for light in lights)
    assert not groups


async def test_split_adaptation_keeps_color_when_brightness_is_redundant(
    hass,
    dispatch,
):
    """A filtered brightness phase never suppresses an unrelated color request."""
    switch, (light,), groups, _ = await dispatch(
        (124,),
        modes={0: ColorMode.COLOR_TEMP},
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_BRIGHTNESS_TOLERANCE: 4,
            CONF_SEPARATE_TURN_ON_COMMANDS: True,
            CONF_MIN_COLOR_TEMP: 3500,
            CONF_MAX_COLOR_TEMP: 3500,
            CONF_TRANSITION: 2,
        },
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert not groups
    expected = {ATTR_COLOR_TEMP_KELVIN: 3500, ATTR_TRANSITION: 1}
    if (MAJOR_VERSION, MINOR_VERSION) < (2026, 3):
        # Older Core adds the equivalent mired value at light dispatch.
        expected["color_temp"] = 285
    assert light.commands == [expected]


async def test_intercepted_turn_on_then_periodic_filtering(hass, dispatch):
    """Intercepted activation starts both lights before periodic filtering applies."""
    switch, lights, groups, _ = await dispatch(
        (0, 0),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_INTERCEPT: True,
            CONF_MULTI_LIGHT_INTERCEPT: True,
            CONF_BRIGHTNESS_TOLERANCE: 4,
        },
    )
    await _call_light(hass, SERVICE_TURN_ON, [light.entity_id for light in lights])
    await hass.async_block_till_done()
    assert [light.commands for light in lights] == [[{ATTR_BRIGHTNESS: 128}]] * 2
    for light, brightness in zip(lights, (124, 123), strict=True):
        light.report_brightness(brightness)
        light.commands.clear()
    await hass.async_block_till_done()

    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert not groups
    assert not lights[0].commands
    assert lights[1].commands == [{ATTR_BRIGHTNESS: 128, ATTR_TRANSITION: 55}]


async def test_sleep_transition_respects_tolerance(hass, dispatch):
    """A sleep change suppresses redundant brightness and retains its own duration."""
    switch, lights, groups, _ = await dispatch(
        (53, 66),
        **{
            CONF_ZWAVE_MULTICAST: True,
            CONF_BRIGHTNESS_TOLERANCE: 4,
            CONF_SLEEP_BRIGHTNESS: 20,
            CONF_SLEEP_TRANSITION: 6,
        },
    )
    await hass.services.async_call(
        "switch",
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: switch.sleep_mode_switch.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert not lights[0].commands
    assert lights[1].commands == [{ATTR_BRIGHTNESS: 51, ATTR_TRANSITION: 6}]
    assert not groups
    assert not switch.manager.is_transition_timer_running(lights[0].entity_id)
    assert switch.manager.is_transition_timer_running(lights[1].entity_id)


async def _change(hass, switch, **settings):
    await hass.services.async_call(
        DOMAIN,
        SERVICE_CHANGE_SWITCH_SETTINGS,
        {ATTR_ENTITY_ID: switch.entity_id, **settings},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_interval_does_not_supersede_pending_sleep(hass, dispatch, monkeypatch):
    """An interval between sleep activation and send must not replace the fade."""
    switch, (light,), groups, _ = await dispatch(
        (64,),
        sleep_brightness=1,
        sleep_transition=10,
        transition=120,
    )
    waiting = asyncio.Event()
    release = asyncio.Event()
    execute = switch._execute_adaptation_calls

    async def delayed(data):
        if data.force:
            waiting.set()
            await release.wait()
        await execute(data)

    monkeypatch.setattr(switch, "_execute_adaptation_calls", delayed)
    try:
        await hass.services.async_call(
            "switch",
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: switch.sleep_mode_switch.entity_id},
            blocking=True,
        )
        await waiting.wait()
        await switch._async_update_at_interval_action()
        assert not light.commands
    finally:
        release.set()
    await hass.async_block_till_done()
    assert light.commands == [{ATTR_BRIGHTNESS: 3, ATTR_TRANSITION: 10}]
    assert not groups
    assert not switch._sleep_dispatches


async def test_defer_settings_until_regular_multicast(hass, dispatch):
    """Publish the new target now and use the existing interval for delivery."""
    switch, lights, groups, _ = await dispatch(
        (39, 39, 0),
        zwave_multicast=True,
        include_config_in_attributes=True,
        brightness_tolerance=4,
    )
    before = switch.remove_interval
    await _change(
        hass,
        switch,
        adapt_on_change=False,
        normalize_tanh=True,
        min_brightness=10,
        max_brightness=10,
        initial_transition=1,
    )
    state = hass.states.get(switch.entity_id)
    assert state.attributes["brightness_pct"] == 10
    assert state.attributes["configuration"]["normalize_tanh"] is True
    assert switch._sun_light_settings.normalize_tanh is True
    assert "adapt_on_change" not in state.attributes["configuration"]
    assert "adapt_on_change" not in switch._current_settings
    assert switch.remove_interval is before
    assert not groups
    assert all(not light.commands for light in lights)

    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert _multicast_targets(groups) == [{light.entity_id for light in lights[:2]}]
    assert groups[0]["value"] == 10
    assert groups[0]["options"] == {"transitionDuration": "55s"}
    assert all(not light.commands for light in lights)
    assert hass.states.is_state(lights[2].entity_id, STATE_OFF)


async def test_defer_is_per_call_and_only_cadence_changes_rearm(hass, dispatch):
    """Restore the default on the next call, with no changes to initial dimming."""
    switch, (light,), _, _ = await dispatch((39,))
    before = switch.remove_interval
    await _change(
        hass,
        switch,
        adapt_on_change=False,
        initial_transition=1,
        send_split_delay=250,
    )
    assert switch.remove_interval is not before
    assert not light.commands
    updated = switch.remove_interval
    await _change(hass, switch, min_brightness=10, max_brightness=10)
    assert light.commands == [{ATTR_BRIGHTNESS: 26, ATTR_TRANSITION: 1}]
    assert switch.remove_interval is updated


@pytest.mark.parametrize("duration", [1800, 2700, 3600, 6300])
async def test_sleep_fade_survives_deferred_profile_updates(hass, dispatch, duration):
    """Go directly from the last reported level to sleep, then leave it alone."""
    switch, (light,), groups, clock = await dispatch(
        (16,),
        brightness_tolerance=4,
        zwave_multicast=True,
    )
    await _change(
        hass,
        switch,
        adapt_on_change=False,
        min_brightness=5,
        max_brightness=5,
        initial_transition=1,
        sleep_transition=duration,
        sleep_brightness=1,
    )
    assert not light.commands
    await hass.services.async_call(
        "switch",
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: switch.sleep_mode_switch.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert light.commands == [{ATTR_BRIGHTNESS: 3, ATTR_TRANSITION: duration}]
    manager = switch.manager
    entity = light.entity_id
    timer = manager.transition_timers[entity].task
    baseline = manager.last_service_data[entity]
    await clock.advance(60)
    await _change(
        hass,
        switch,
        adapt_on_change=False,
        max_brightness=20,
        sleep_transition=30,
        transition=30,
        normalize_tanh=True,
    )
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert hass.states.get(switch.entity_id).attributes["brightness_pct"] == 1
    assert manager.transition_timers[entity].task is timer
    assert manager.last_service_data[entity] is baseline
    assert manager.is_transition_timer_running(entity)
    assert len(light.commands) == 1
    assert not groups
    await clock.advance(duration - 59)
    assert not manager.is_transition_timer_running(entity)


@pytest.mark.parametrize(
    ("before", "after", "levels", "next_group_count"),
    [
        (0, 4, (127, 126), 1),
        (4, 0, (123, 133), 2),
    ],
)
async def test_change_tolerance_while_multicast_awaits_result(
    hass,
    dispatch,
    before,
    after,
    levels,
    next_group_count,
):
    """Changing tolerance preserves the running fade and affects the next send."""
    switch, lights, groups, clock = await dispatch(
        levels,
        **{CONF_ZWAVE_MULTICAST: True, CONF_BRIGHTNESS_TOLERANCE: before},
    )
    received = asyncio.Event()
    finish = asyncio.Event()

    async def multicast(call):
        groups.append(call.data)
        received.set()
        await finish.wait()

    hass.services.async_register("zwave_js", "multicast_set_value", multicast)
    interval = asyncio.create_task(switch._async_update_at_interval_action())
    try:
        await received.wait()
        prior_tasks = {
            light.entity_id: switch.manager.transition_timers[light.entity_id].task
            for light in lights
        }
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CHANGE_SWITCH_SETTINGS,
            {ATTR_ENTITY_ID: switch.entity_id, CONF_BRIGHTNESS_TOLERANCE: after},
            blocking=True,
        )
    finally:
        finish.set()
        await interval
    await hass.async_block_till_done()

    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()
    assert _multicast_targets(groups) == [{light.entity_id for light in lights}]
    assert all(not light.commands for light in lights)
    assert all(
        switch.manager.is_transition_timer_running(entity_id)
        and switch.manager.transition_timers[entity_id].task is task
        for entity_id, task in prior_tasks.items()
    )

    for light, brightness in zip(lights, (127, 126), strict=True):
        light.report_brightness(brightness)
    await hass.async_block_till_done()
    await clock.advance(60)
    assert all(task.done() for task in prior_tasks.values())
    await switch._async_update_at_interval_action()
    await hass.async_block_till_done()

    assert len(groups) == next_group_count
    assert all(not light.commands for light in lights)
