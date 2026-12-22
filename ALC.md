# Adaptive Lighting with Ambient Light Control

## Development build 1.35.1-mc.7.alc.9

This branch combines ALC.9 with [mc.7](MULTICAST.md). It uses the same
`adaptive_lighting` domain. Daylight compensation is opt-in on existing
ordinary AL profiles. No physical light sensor, new cloud account, room
temperature or blind position is needed. Multicast remains optional.

| Milestone | What to try |
| --- | --- |
| ALC.5 | Choose one of five editable presets. Configure it in profile options, YAML or a change-settings action. |
| ALC.6 | Request an explanation of the brightness and color targets, including signed contributions. |
| ALC.7 | Repeated reads of matching inputs reuse each profile's last channel results. |
| ALC.8 | Compare a day under different weather, room orientations, reference levels or presets. |
| ALC.9 | Test preview and undo, reload, weather timeouts and recovery after identical reports. |

### Synchronized profiles and brightness ramps

Profiles in a sync group share a timer. Each profile still calculates its own
daylight adjustment. Use matching ambient settings and inputs if a reference
profile and a lighting profile should report the same brightness.

A normalized sunrise ramp with timing alignment ends at the daylight-adjusted
target. The simulator uses the configured schedule because the live timer phase
is unavailable for a simulated day. Check the running profile’s `tanh_end_time`
and `tanh_end_shift` for the actual planned adjustment.

### Weather filters, sun limits and evening brightness

These controls are optional per profile. Leave the new settings at their
defaults to keep the previous behavior. Configure them in the profile options
or in YAML for an imported profile. The same settings are available through
`adaptive_lighting.change_switch_settings`. Automations remain responsible for
turning lights on and off.

The following example uses a calculation-only profile. The actual sunrise and
sunset determine which brightness range applies. The configured AL curve can
still use a different schedule.

```yaml
adaptive_lighting:
  - name: Example daylight
    lights: []
    daylight_mode: ambient
    daylight_apply_to_profile: true
    weather_entity: weather.example
    weather_hysteresis: 300
    weather_cloud_hysteresis: 5
    ambient_base_brightness: 70
    ambient_range: 20
    ambient_cloud_weight: 0.5
    sun_up_min_brightness: 40
    sun_up_max_brightness: 85
    sun_down_min_brightness: 25
    sun_down_max_brightness: 55
    sun_up_transition: 1800
    sun_down_transition: 1200
    evening_lock_mode: "off"
```

**Weather.** The first valid report is accepted immediately. A change from
sunny to cloudy must last 300 seconds in this example. Another condition
restarts the wait. Returning to sunny cancels it. During the wait the previous
weather inputs stay in use. No second report is needed to confirm a stable
condition. A missing, unavailable or expired source follows the existing
fallback for its mode immediately and clears pending weather changes.

Cloud cover has a separate threshold in percentage points. With a last
accepted reading of 40%, a report of 43% is ignored and a report of 45% is
accepted. Changes accumulate relative to the accepted value. The two filters
work in all four weather modes, before any model-specific smoothing or
Virtual lux hysteresis. Both default to zero. The ranges are 0–3600 seconds
and 0–100 percentage points. Each profile keeps its own history in memory.
Reloading starts a fresh weather history.

**Brightness.** Ambient, Virtual and Windows support separate limits of
1–100% for each side of the horizon. Windows needs a configured weather
source. Set a pair of equal values for a fixed reference. The defaults are
1% and 100% on both sides. Each minimum must be at most its corresponding
maximum. The profile's own limits still apply when compensation is enabled.

For example, if ALC computes 75% with the settings above, the two candidate
levels are 75% while the sun is up and 55% while it is down. With stable
weather, the reference is 65% ten minutes into the 20-minute sunset blend.
The two durations are independent. Choose 0 for an immediate change or
1–7200 seconds for a linear blend after the astronomical event. AL samples
the curve for the end of its configured device transition as usual. The
blend adds no extra light commands or periodic timer.

These limits affect the ALC brightness reference before AL applies its own
sunrise and sunset ramps, intensity and Sleep Mode. A final level below the
daylight minimum can therefore be intentional. The color channel follows its
own settings. With `daylight_apply_to_profile: false`, the same reference is
available in preview while the AL curve continues without compensation.

**Evening lock.** Choose one of the following settings per profile.

| `evening_lock_mode` | Behavior |
| --- | --- |
| `"off"` | Default. No scheduled capture. Quote this value in YAML. |
| `sunset` | Capture the ALC reference at the actual sunset. |
| `time` | Capture at `evening_lock_time` in the Home Assistant time zone. The default is `"17:30:00"`. |

The reference stays fixed until the next actual sunrise. This takes precedence
over later changes from weather and sun limits, including any remaining blend.
For example, locking at sunset with a 20-minute blend holds the starting level
of that blend. To keep the full blend, lock later with a time or automation.
With zero blend duration the sunset capture uses the sun-down range.
Ordinary AL ramps, sleep, manual control and the profile's own brightness
limits still apply. If there is no sunrise on a given day, the release time
for that day is 06:00 local time. A day without sunset has no sunset capture.

At automatic release, a positive `sun_up_transition` blends from the saved
evening level to the current daylight target. For example, a saved 70% and
a new target of 50% give 70%, 60% and 50% at the start, midpoint and end
of the transition under stable conditions. The lock is already off at the
start. A zero duration switches immediately. An early manual release
resumes the ordinary solar curve without starting a new transition.

An automation can also hold the current reference on any event. This works
even with the schedule set to `"off"`. The action flag `evening_lock` is
optional and belongs only to this call.

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example_daylight
  use_defaults: current
  evening_lock: true
```

Repeating `true` leaves an existing hold unchanged. Send `false` to release it
and skip automatic recapture for the rest of the active evening window.
A later explicit `true` can lock again. Changing only the lock sends no
light command. The next normal adaptation uses the updated reference.

The profile exposes `evening_locked`, `evening_brightness_pct` and
`evening_lock_until` (UTC). Use `ambient_brightness_pct` in Ambient or Virtual,
and `daylight_brightness_pct` in Windows, to read the effective reference.
The `explain` action shows the same hold and, when filtering is configured,
the accepted condition and cloud cover. A compatible saved hold or manual
release survives a restart until its deadline. Changing model, weather source
or active lock schedule invalidates that saved state. If Home Assistant was
offline at capture and no compatible hold exists, the profile uses the inputs
available when it starts. It cannot reconstruct missed weather reports.

The simulator calculates scheduled holds independently, including an evening
that began the previous day. Its fixed weather scenarios have no changing
weather reports to filter. Live manual holds, external automation events and
filter history from the previous day are outside the simulation.

### Before upgrading

1. Back up Home Assistant, including the entire existing integration, your
   YAML and saved profile options. Record the installed version.
2. Use a test installation first. The upstream project and this fork use
   the same directory. Keep a single installation and one update source.
3. When a pre-release is available, select this fork and its exact version
   in HACS. A branch alone is not a published release. If the expected
   version is absent, do not use a different build by accident.
4. For a manual trial, use the exact versioned branch. With Home Assistant
   stopped, replace the complete integration directory with
   `custom_components/adaptive_lighting` from the selected revision. Keep
   the original copy outside the custom components directory.
5. Start Home Assistant. Check the loaded version, startup log, existing
   switches and the two read-only actions before editing any profile.

### A first comparison

Choose a main profile under Developer Tools → Actions. Run
`adaptive_lighting.explain` to record its starting point. Run
`adaptive_lighting.simulate` with a winter date, fog, sleep disabled
and the Balanced comparison. Repeat with a summer date and clear sky.
The simulator computes both sides in isolation. Each sample shows
the daytime endpoints and the current curve outputs separately.
Changing the comparison does not save an option.

Use a profile with no assigned lights and no automation consuming its
values for live previews. For an ordinary profile with no weather source,
set **Apply to profile** to off while choosing a preset. The change-settings
action can do this in one call. A passive preview leaves the regular
lighting schedule in place. Switching away from an already applied
model, changing other lighting settings, reloading a profile or enabling
compensation can cause ordinary AL adaptation.

- **Windows** estimates demand for artificial light. Compare
  `daylight_raw_factor` and `daylight_factor` against an existing calculated
  factor. Use the unadjusted profile maximum as the reference. Applying a
  factor a second time will compound the reduction.
- **Virtual** estimates available daylight. Higher values mean more light.
  Set a positive lux weight to increase artificial lighting in sunshine
  or a negative one to reduce it. Compare `ambient_estimated_lux` and
  `ambient_light_factor`. The first describes outdoor light, the second
  includes room direction, reference and filtering.
- **Color** is an independent channel. A fixed white range keeps its
  daytime endpoint when applied. A brightness-only device cannot change
  color temperature. A preview may show values outside the lamp's range.

Compare one setting at a time at morning, noon and dusk. A larger lux
reference reduces the response at the same estimated light level.
Check the individual contributions, channel limit and final profile
limits with Explain. Enabling ALC on a profile that feeds another
automation can affect that automation even if the profile owns no lights.

### Loss of data and restart

The weather status is one of `not_configured`, `missing`, `restored`,
`unavailable`, `stale` and `current`. After three hours without a Home
Assistant report the old reading expires. Identical reports extend the
deadline and can restore availability. A provider that keeps repeating
old values can still appear current. The action to simulate current
weather rejects unavailable data. Fixed skies remain available.

| Mode | When weather is lost |
| --- | --- |
| Simple | Holds the previous adjustment for 15 minutes, then fades to ordinary AL over 10 minutes. |
| Windows | Keeps the last valid filtered factor or uses the configured fallback. |
| Ambient | Omits weather terms and keeps independent solar and clock terms. |
| Virtual | Uses a clear-sky daylight estimate. Missing solar elevation clears the estimate and lux contribution. |

A reload or restart reads saved YAML or UI settings again. Temporary
action overrides expire. Windows can restore its filter for compatible
settings. Virtual starts its estimate from the available observations.
The simulator starts each day with fresh filters and cannot replay
external automations, dimmer transitions or previous manual decisions.

### Rollback

1. Stop automations using the new actions. Revert changed YAML and UI
   options to the compatible profile configuration from before the test.
2. Restore the previous complete integration and matching configuration
   from backup, or select the exact previous compatible release from the
   same fork. Avoid overlaying an older directory on newer files.
3. Restart Home Assistant, check the version and logs, then verify
   the baseline targets, sleep, manual override and multicast selection
   before re-enabling automations.

See the [mode and weight reference](README.md) for the formulas and
[the multicast guide](MULTICAST.md) for hardware-specific checks.
