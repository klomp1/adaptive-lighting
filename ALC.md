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
