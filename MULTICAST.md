# Adaptive Lighting 1.36.1-mc.9.1

This experimental fork of Adaptive Lighting v1.36.1 adds independent brightness
settings for all light integrations. Z-Wave multicast remains optional and off
by default. Existing profiles need no migration. Test on staging before deploying.

See the [release overview](README.md) for changes, installation and rollback.
Use the tagged source archive for this distribution.

## Upgrading from mc.8 or mc.9 in an isolated instance

Back up the instance, including the current integration, settings and
automations. Replace the full `custom_components/adaptive_lighting` directory
with the copy from the mc.9.1 tag. Keep the domain and existing configuration.
Check the configuration before restarting. Confirm the version in the manifest,
the registered switch IDs, the startup handoff, and the configured end times.
To roll back, restore the saved integration directory and matching configuration,
check again and restart. Preserve existing startup blocks in both cases.

Use `adaptive_lighting.get_configuration` for saved settings. The optional
`configuration` state attribute reflects live overrides from the settings
automation. These can differ intentionally. Multicast still defaults to off.

If an interval update is waiting for a device refresh, a new Home Assistant
`light.turn_off` request excludes that light from this update. A raw Z-Wave
Basic Set (CC32) without a corresponding off request or state change cannot
be inferred from an unchanged on report. Verify actual device reports on
hardware before relying on radio delivery or timing.

## Fixed end times introduced in mc.8

Both options are per profile under **Configure → Advanced settings**. YAML
profiles remain YAML-managed. Use the same keys in
`adaptive_lighting.change_switch_settings`. Neither option turns lights on or
off, changes the Sleep Mode trigger, or creates an end-of-ramp timer.

| Setting | Default | Accepted values and behavior |
| --- | --- | --- |
| `align_end_time` | `false` | Boolean. When enabled, fit the last regular transition to the original brightness ramp. Applies to linear and normalized tanh sunrise and sunset. Also enables the optional Sleep deadline. |
| `sleep_end_time` | unset | Local wall time in quotes, `HH:MM` or `HH:MM:SS`. Blank or null clears it. Affects entry to Sleep Mode only when alignment is enabled. |

A synthetic profile illustrates the settings. Use the same effective interval,
curve, transition and alignment options for a calculation-only reference and its
peer. A reference can use `lights: []`. Each profile retains its own control state.

```yaml
adaptive_lighting:
  - name: Example
    lights: [light.example]
    interval: 131
    transition: 127
    brightness_mode: tanh
    normalize_tanh: true
    brightness_mode_time_light: 3600
    brightness_mode_time_dark: 0
    sunset_time: "19:00:00"
    align_end_time: true
    sleep_transition: 123
    sleep_end_time: "22:00:00"
    skip_redundant_commands: true
    brightness_tolerance: 4
```

### Which update gets adjusted?

The brightness formula and the original event boundaries stay in place.
For sunrise, the ramp ends at sunrise plus `brightness_mode_time_light`.
For sunset, it ends at sunset plus `brightness_mode_time_dark`. Each ramp
lasts the sum of the light and dark durations. The opt-in policy takes
precedence over both legacy tanh window options. Their values remain stored.
Turning alignment off restores the previous window behavior.

Use the actual timer phase. The effective period includes `interval`,
`send_split_delay` in milliseconds and the existing 0.5 s processing allowance.
If the next update would reach or pass the endpoint, sample the curve at the
endpoint. A longer configured transition can already reach it on an earlier
tick. In either case, start no earlier than the ramp start or the endpoint
minus the configured transition. Any wait uses the current adaptation task.
An active device transition still suppresses competing periodic updates.

For a 19:00:00 endpoint and a 131 s interval with a 127 s cap, an update
at 18:58:30 has 90 s left. An update at 18:57:50 waits 3 s and has at most
127 s left. Dispatch rechecks the clock after a refresh or wait, before
each multicast group and on confirmed pre-send fallback. A stale or expired
dispatch is discarded. A later regular tick may still correct a reported
discrepancy under the normal rules. No final command is scheduled.

### Sleep, arrival and clock changes

Keep the existing Sleep Mode automation. Set its normal trigger near
`sleep_end_time - sleep_transition`. For a 22:00 finish with a 123 s cap,
21:57:57 allows 123 s and 21:58:07 allows 113 s. For a 20:45 finish with a
119 s cap, 20:43:01 allows 119 s and 20:43:11 allows 109 s.

The integration matches a nearby deadline if the planned start is less
than one effective interval ahead and the end is in the future. An early
trigger can wait inside that interval. An end missed by less than one
interval suppresses that late Sleep command. More distant triggers use
ordinary Sleep duration. Missing settings and waking up keep the existing
duration. The daily lookup considers adjacent dates, uses UTC elapsed time
and checks both occurrences of a repeated local time. A nonexistent spring
time has no deadline. A qualifying future occurrence takes priority over
a just-missed occurrence.

A deadline never toggles Sleep Mode. Keep the trigger even if the night ramp
already targets the same brightness. With filtering enabled, an active
brightness-only transition from this profile's last regular update can
continue across the switch. Its target must exactly match Sleep brightness
and its planned end must be no later than the Sleep deadline. Manual control
and lights needing color adaptation keep their existing Sleep logic.

An overlapping arrival sequence cannot be identified from a Sleep switch
event alone. Clear the fixed deadline **before** activating that sequence,
or supply its own local end time. For a timer-driven sequence use the local
time of the timer's actual finish, even if it falls after midnight. Restore
the normal deadline before the next scheduled entry. Run the settings action
while the timer is active and before switching Sleep Mode on.

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example
  use_defaults: current
  adapt_on_change: false
  sleep_transition: 1800
  sleep_end_time: >-
    {{ as_local(as_datetime(state_attr('timer.example', 'finishes_at'))).strftime('%H:%M:%S') }}
```

If there is no active timer or the finish is unknown, clear the optional
deadline with `sleep_end_time: ""` and use the configured duration instead.

When a split command is needed, brightness and color share the remaining
budget after the split delay. Brightness may therefore finish earlier.
The second command rechecks time and control state and can be omitted if
late. If just one axis needs a change, it has the full remaining budget.
A reload, changed profile, light turned off, manual takeover or a new Sleep
phase can invalidate a pending command. Commands already handed to a device
cannot be recalled.

### What the clock guarantees

The deadline describes the target calculation and the available time at
dispatch. It cannot promise a physical completion instant. At tolerance
4, a target of 102 accepts reports from 98 through 106 on the 0–255 scale.
This applies also to the last adjustment and to Sleep. No adjustment may
be needed, so the actual level can settle earlier or remain slightly offset.
The default for other profiles remains 2.

Native Z-Wave singlecast uses whole seconds through 127 s. Longer durations
use encodable whole minutes, keeping 127 s if that fits better. The integration
can spend the excess in the current wait when it fits before the next tick.
For example 179 s can use a short wait and 127 s, while 180 s can use three
minutes. The existing Home Assistant duration limit also applies. Network
delay, driver queuing, a missed minute boundary, a dimmer's resolution or a
device ignoring durations may shift the result. The 100 ms scheduling
allowance for minute boundaries cannot remove these uncertainties. Missing
one by 10 ms can result in a command finishing 59.99 s early. This trades
timing accuracy for staying within the deadline and avoiding another send.

Z-Wave JS 15.34.1 encodes an unadjusted 128–131 s request as two minutes.
An aligned final fade can instead wait and request 127 s. A positive
remaining time below one second cannot use the minimum one-second multicast
duration. Standard Z-Wave singlecast then uses zero seconds. An expired
dispatch is dropped. At 1% brightness the rounded target is 3 on the
0–255 scale. A light reporting 7 can remain there indefinitely when the
tolerance is 4. This is true for both curves and for Sleep. Do not infer
a physical completion time from a filtered command.

CC38 multicast remains limited to eligible periodic brightness-only commands
with 1–127 whole seconds. Other commands retain ordinary singlecast behavior.
Sleep entry uses the existing Sleep path. No new polling, retries, CC32
dispatch or per-device acknowledgements were added. Distinguish a completed
Home Assistant service, controller transmit status and each dimmer's response
when measuring on real hardware.

## Optional startup coordination

Use this when an automation computes profile settings on every Home Assistant
start. Leave `startup` out to keep the usual behavior. A previously saved
`adaptive_lighting.configure_startup` selection still applies unless overridden.
A profile can participate from the first YAML import, before it has an entity
ID. No helper, extra user automation or service call to register the policy
is needed.

```yaml
adaptive_lighting:
  - name: "Reference"
    startup: &boot
      settings_automation: automation.configure_profiles
      lights_automation: automation.manage_lights
    lights: []
    sync_group: example
    interval: 131
    transition: 127
    send_split_delay: 0
    include_config_in_attributes: true
  - name: "Example"
    startup: *boot
    lights: [light.example]
    sync_group: example
    interval: 131
    transition: 127
    send_split_delay: 0
    include_config_in_attributes: true
    initial_transition: 1
    adapt_delay: 0.25
    skip_redundant_commands: true
    brightness_tolerance: 4
```

Use distinct, enabled automation entity IDs. The settings owner is required.
Omit the light owner if no separate automation controls power. The anchor
shares the policy within this YAML document. Each distinct automation pair
coordinates independently. Match the effective cadence of synchronized
profiles. Set `include_config_in_attributes` when an automation reads back
settings. Keep any delays required for external sensors or devices.

### Sequence

1. At domain setup the integration identifies participants before importing
   the profiles. It keeps configuration readable while withholding calculated
   brightness and blocking automatic adaptation. A switch reload while
   pending invalidates that switch's acknowledgement.
2. The settings automation calls `adaptive_lighting.change_switch_settings`
   directly for each participating main switch with **both** brightness bounds
   in one valid call, even when unchanged. Use `use_defaults: current` and
   `adapt_on_change: false` for passive updates. Set Sleep Mode and the
   enabled axes in that same automation before it finishes. A matrix that
   normally skips equal settings can check `startup_pending` to send them
   during initialization. Keep values and sensor fallbacks in the matrix.
3. The coordinator checks the HA context of the call and the issuing script's
   result. It waits for the queue to drain. Partial limits, unrelated calls,
   cancelled runs and errors cannot confirm a declarative profile. The
   profiles publish the calculated references using a common UTC instant.
   Publication by itself sends no light commands.
4. The optional power automation can observe the new numeric
   `brightness_pct` even while `startup_pending` is true. It must finish
   after publication, including queued runs. An already running automation
   can wait for the numeric reference. Waiting for `startup_ready` in that
   automation would create a circular dependency. Only this automation
   decides which lights to turn on or off.
5. Each enabled profile gets at most one initial pass over eligible lights
   reported on. It uses `initial_transition` and the ordinary single-light
   path. Reference-only profiles and `only_once` send nothing. Disabled
   axes, manual control, pending off commands and normal redundancy filtering
   still apply. A later interval can use CC38 as usual. The coordinator
   adds no periodic timer, radio refresh or retry.

An observed Z-Wave JS Basic Set (CC32) targeting an entity with value zero
can finish before the dimmer reports off. A stale on state remains excluded
after coordination until an off report or a newer explicit on command.
Use entity targets for Basic Set. Commands addressed only by node, device
or area cannot reliably be associated with individual lights by this guard.
If a report never arrives, inspect the device and the power automation.
An external automation can repeat its own Basic Set while it sees stale state.
HA service acceptance, controller transmission and individual device reception
are three distinct observations.

### Diagnostics and recovery

The participating main switches expose `startup_pending`, `startup_ready`,
`startup_phase` (settings, lights, adjusting or ready),
`startup_profiles_configured`, `startup_profiles_expected`,
`startup_waiting_for` and `startup_error`. Counts refer to this policy group.
The final values describe the handoff for that switch. These fields are
excluded from Recorder history. No extra entities are created.

- `automation_unavailable` means an owner is absent or disabled.
  `settings_unconfirmed` or `lights_unconfirmed` means AL could not prove
  completion. Use direct actions, stable automation IDs and enable stored
  traces for synchronous template triggers. HA can buffer a nested trigger
  in its parent's context. AL checks the matching invocation, never an old
  trace. An anonymous inline trigger without identifiable completion waits
  for a subsequent verifiable run.
- After 120 seconds AL logs a warning. Confirmed profiles can progress
  independently at that point, still subject to the power owner. Missing
  or unconfirmed profiles wait safely. A matrix that stops before setting
  any profile leaves the whole group waiting. Other groups remain independent.
  A timeout never substitutes a default or maximum brightness.
- Correct missing dependencies and allow the next normal settings run
  and power run to complete. A successful settings run can confirm the same
  values again. AL does not invoke either automation itself. Re-enabling an
  automation alone is insufficient. Use a trigger on availability or reload
  if the automation can finish before its dependencies load. A restart
  discards in-memory confirmations. Reloading a finished switch does not
  start a second cold boot.
- `adjustment_failed` indicates an exception preparing or dispatching an
  initial adjustment. Other light tasks can finish. The startup pass is
  never replayed automatically. Normal adaptation resumes after handoff.
  Ready means the coordination phase ended. Device status and HA service
  errors still need separate inspection.

### Compatibility and rollback

The administrator action `adaptive_lighting.configure_startup` remains
available for UI profiles and previous deployments. It stores a selection
for the next boot. Each explicit YAML policy overrides the saved selection
for that profile. Other saved entries retain their policy. Passing
`profiles: []` clears only the saved selection. Removing a YAML block can
therefore expose a previously saved policy again. The YAML block does not
enter config entries, the options flow or runtime settings.

For an isolated upgrade, back up the previous component directory and
configuration separately. Replace the full component directory, add the
YAML blocks and check the configuration before restarting. Inspect the
numeric references, queue completion and actual service targets. To revert
to an older build that lacks YAML startup support, remove all `startup` blocks and aliases, restore
the matched configuration and component directory, check again and restart.
If a previous build relies on a saved startup policy, verify it before
restarting. Do not edit Home Assistant storage manually.

## Synchronized profiles

Use `sync_group` to give a reference profile and a profile with lights the
same periodic timer. The group name is optional and case-sensitive. Leave it
empty to keep the independent staggered schedule.

```yaml
adaptive_lighting:
  - name: Example reference
    lights: []
    sync_group: example
    interval: 59
    transition: 55
    send_split_delay: 0
  - name: Example lights
    lights:
      - light.example
    sync_group: example
    interval: 59
    transition: 55
    send_split_delay: 0
```

Both profiles here share a timer every 59.5 seconds. Adaptive Lighting adds
the split delay and 0.5 seconds of processing time to the configured interval.
Profiles with different effective intervals keep separate timers even if their
names for the group match. Joining an active group keeps its next scheduled
tick. Disabling the last member cancels the timer.

On each tick, the integration samples every member at the same time plus
that member's transition, capped at the ramp boundary for aligned updates. Both profiles in the example look 55 seconds ahead.
Each publishes its own target before device I/O. Singlecast and multicast use
that sample throughout dispatch. Individual turn-on and explicit apply commands
can use shorter transitions without overwriting the shared reference.

Equal brightness targets require equal curves, intensity, sleep state and
transition settings. Group membership leaves manual control, light ownership,
redundancy filters and Sleep Mode independent. A target can differ from the
brightness reported by a dimmer during a fade.

You can also set `sync_group` under **Advanced settings** or pass it to
`adaptive_lighting.change_switch_settings`. Use `sync_group: ""` to leave.
Changing just the group sends no light commands. When setting other options
at the same time, use `adapt_on_change: false` to defer adjustments.

## Brightness curves and scheduled updates

Since mc.5, `normalize_tanh: true` makes a `tanh` brightness ramp start and end
at its configured levels. For example, a sunset from 87% to 10% now targets
87%, 48.5% and 10% at the start, midpoint and end. The default is `false`.
Linear ramps, color temperature and the Sleep Mode target are unchanged.

### Legacy tanh window with `align_end_time` disabled

In mc.7 you can shorten or extend a normalized `tanh` ramp to finish with a
scheduled transition. The start stays fixed. The entire curve stretches or
contracts, keeping both brightness limits and the regular transition length.
This works with independent and shared timers.

In **Configure → Advanced settings**, select `tanh` for `brightness_mode`
and enable `normalize_tanh`. The same settings are available in the profile's
YAML and in `adaptive_lighting.change_switch_settings`.

| Setting | Default | Effect |
| --- | --- | --- |
| `tanh_alignment_window` | `0` | Maximum shift in either direction, in whole seconds from 0 to 300. Zero keeps the original schedule. |
| `tanh_alignment_before_only` | `false` | When enabled, allow only transitions finishing at or before the planned end. Useful before Sleep Mode. |

Adaptive Lighting uses the timer's actual tick time, effective interval and
regular `transition` to predict when fades finish. It chooses the nearest
finish inside the window, preferring the earlier one in a tie. If none fits,
the planned end stays in place. The timing applies to sunrise and sunset.
An automation can use different windows for successive ramps.

When alignment is active outside Sleep Mode, the main switch reports
`tanh_end_time` (UTC), `tanh_end_shift` (signed seconds) and `tanh_duration`
(effective seconds). These describe the calculated brightness ramp. Its
configured duration stays unchanged. A delayed tick can move the prediction
within the allowed window. Devices may finish later due to network delays.

For example, with the 59.5-second cadence above, a tick at 18:29:22 and a
55-second transition give a finish at 18:30:17. For a planned end at 18:30,
a 30-second window allows the 17-second extension. With a 60-second window
and `tanh_alignment_before_only: true`, the preceding fade finishes at
18:29:17.5 instead. If an automation replaces the curve at the planned end,
use the earlier-only option or delay the switch through the allowed window.

To apply the ±30-second example to a running profile and keep its next
scheduled adjustment, use this action.

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example
  use_defaults: current
  brightness_mode: tanh
  normalize_tanh: true
  tanh_alignment_window: 30
  tanh_alignment_before_only: false
  adapt_on_change: false
```

`adapt_on_change` applies to this call only and defaults to `true`. With
`false`, an enabled switch publishes its updated target immediately, preserving
ongoing fades and manual control. No light command is sent by this action.
The next eligible interval uses the new settings. Profiles with `only_once`
still skip periodic adaptation. Changing the split delay can reschedule the
interval. A subsequent Sleep Mode change uses `sleep_transition` directly.
Normal turn-on still uses `initial_transition`. Device reporting, brightness
tolerance and the timing of interval updates can affect the observed levels.

## Brightness settings

Open a UI profile under **Settings → Devices & services → Adaptive Lighting →
Configure → Advanced settings**. The sliders remain visible on all supported
Core versions so disabling a related option does not discard a saved value.
Keep editing imported profiles in YAML. The two sliders below use whole steps
on Home Assistant's 0–255 brightness scale.

| Setting | Range | Default | Effect |
| --- | --- | --- | --- |
| `brightness_tolerance` | 0–10 | 2 | With `skip_redundant_commands`, omit brightness if the absolute difference from the current target is at most the tolerance. Zero requires an exact match. |
| `manual_brightness_threshold` | 0–50 | 25 | With `detect_non_ha_changes` and effective `take_over_control`, a reported difference must exceed this threshold to count as an external manual adjustment. Zero detects any nonzero difference. |

Manual detection checks the last command or tracked manual value before the
redundancy filter runs. Existing conditions still apply, including the enabled
axes and transition timers. As in upstream, enabling `detect_non_ha_changes`
also enables takeover if configured off. Explicit Home Assistant commands
and color comparisons keep their existing rules.

> [!WARNING]
> A manual threshold below the tolerance may pause adaptation for a difference
> that would otherwise need no correction. Both settings are kept as entered.

With the following profile and both the target and baseline at 102, reports of
102, 104 and 106 need no brightness command. Reports of 107, 120 and 127 allow
normal correction. Reports of 128 or 150 can trigger manual control.

```yaml
adaptive_lighting:
  - name: Example
    lights:
      - light.dimmer_one
      - light.dimmer_two
    skip_redundant_commands: true
    brightness_tolerance: 4
    take_over_control: true
    detect_non_ha_changes: true
    manual_brightness_threshold: 25
    zwave_multicast: false
```

In **Developer tools → Actions**, change a running profile with:

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example
  use_defaults: current
  brightness_tolerance: 4
  manual_brightness_threshold: 25
```

Use integers. Whole-valued numbers such as `4.0` and digit strings such as
`"4"` are also accepted and stored as integers. Fractions, booleans, null,
nonfinite numbers and out-of-range values are rejected. `current` preserves
omitted settings, `configuration` starts from saved settings and `factory`
starts from factory defaults. Runtime changes last until reload or restart.
Enable `include_config_in_attributes` to inspect the switch's `configuration`.

Changing only these comparison settings takes effect on the next eligible
adaptation. It preserves manual control, the last comparison value and active
fades. Already prepared split commands retain their original tolerance.
With filtering on, transition tracking uses the same tolerance as dispatch
for singlecast, multicast and intercepted calls. With filtering off, AL sends
ordinary adaptations and uses the original two-step timer comparison.
Filtering occurs before grouping. A lone remaining target uses singlecast.

## Upgrade from mc.6 on an isolated test instance

1. Verify the current version and save a complete, separate backup of the
   test instance, including its integration directory, profiles and automations.
   Keep the previous backup intact. Pause automatic replacement of this
   integration by other managers in the test instance.
2. Inspect the release tag. Stage only its complete
   `custom_components/adaptive_lighting` directory outside the live component
   tree. Verify `manifest.json` reports `1.36.1-mc.9.1` and contains domain
   `adaptive_lighting`. Keep a separate copy of the previous directory. Replace
   the directory as a unit to avoid stale files. Keep all existing entries,
   names, entity IDs and configuration.
3. Run `ha core check`, inspect warnings and restore the previous directory
   on failure. Restart the test instance only after a clean check. Verify the
   version, entity IDs, coordinated startup policy if used, manual state
   and the normal cadence with the new feature off.
4. Enable alignment first on a virtual reference. Then compare a small
   isolated set of lamps with singlecast, then eligible multicast. Do not
   enable a second integration in the same domain. Do not use upstream HACS
   update buttons to install this prerelease.

## Roll back to mc.6

1. On the test instance restore the mc.6 profile and automation configuration.
   Remove `startup`, `align_end_time`, `sleep_end_time`, `tanh_alignment_window` and
   `tanh_alignment_before_only` from YAML and actions. Restore the previous
   startup orchestration and remove any call to `configure_startup`. The
   saved startup policy has no consumer in mc.6. Keep the original startup
   configuration in the backup. Do not edit `.storage`.
2. Restore the complete known-good mc.6 integration directory. Use the
   pre-upgrade backup for UI entries if needed. Verify the manifest shows
   `1.35.1-mc.6`. The options `sync_group` and `normalize_tanh` remain valid.
3. Check configuration and warnings, then restart only after a clean check.
   Verify the loaded version, reference state, normal settings automation,
   light membership, manual control and cadence before resuming tests.

For mc.7.1 remove `startup` and the two new timing options. For mc.7 also restore the
previous startup sequence. Runtime settings do not survive reload or restart.

## Enable multicast per profile

`zwave_multicast` defaults to `false`. Enable it only for selected
profiles. Start with a profile containing two compatible dimmers.

Preliminary compatibility recommendation: initial real-world testing
suggests disabling both interception options in multicast-enabled
profiles (`intercept: false` and `multi_light_intercept: false`).
This is a recommended test configuration, not a confirmed technical
requirement. Compatibility with interception enabled needs further
testing. Normal manual control detection and takeover remain available;
`detect_non_ha_changes` and `take_over_control` can remain enabled.

### YAML configuration

For an existing YAML-based profile, add `zwave_multicast: true`
to that profile without changing its name or lights. For example:

```yaml
adaptive_lighting:
  - name: "Example"
    lights:
      - light.dimmer_one
      - light.dimmer_two
    interval: 59
    transition: 55
    zwave_multicast: true
    intercept: false
    multi_light_intercept: false
```

The names and timings above are examples, not required values. Restart
Home Assistant after changing its YAML configuration.

### Developer tools

In Developer tools > Actions, use YAML mode. Replace the example
switch with the main switch of your existing AL profile:

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example
  use_defaults: current
  zwave_multicast: true
```

The action changes the runtime settings. Do not rely on it to persist
through a restart. Use permanent profile configuration or an existing
startup automation for persistence. Applying the action can trigger a
normal forced AL adjustment; that adjustment itself is not multicast.

### Existing AL automation

If you already use an automation to manage AL settings, include the
same action above in its sequence, or add `zwave_multicast: true` to
the existing settings dictionary passed to
`adaptive_lighting.change_switch_settings`. Set it to `false`
for profiles that should retain standard AL. Keep `use_defaults: current`
to preserve other current settings, and include the new field in any
existing change-detection comparison. Apply the desired settings at
startup so the selected profiles are enabled after restart.

Only pass this parameter to an integration that supports it.

For profiles configured through the integration GUI, the option is
also available in Advanced options. You do not need a separate
automation if the permanent profile configuration enables multicast.

## Eligibility and limitations

Initially only ordinary periodic brightness-only adaptations are grouped.
Classic Z-Wave, non-secure (Security None), listening, ready, alive root
endpoint (0) Switch Multilevel (CC38) devices with transitionDuration
support are eligible. S0, S2, Long Range, other endpoints, color commands,
single targets, fractional durations and durations outside 1–127 seconds
use standard AL. No security changes are performed. Forced adjustments,
initial turn-on adaptation and long sleep transitions use standard AL.

The group key is the config entry, target value (1–99), and duration.
Individual AL manual-control checks and redundant-command filters run first.
The group is revalidated before dispatch, and AL records a per-light
comparison target and transition timer. Existing detect_non_ha_changes
polling remains; no extra refresh is introduced.

### Failure policy

- If multicast is not applicable, use standard Adaptive Lighting.
- If local bookkeeping fails or Core confirms rejection before transmission,
  restore comparison data and transition tracking, then use singlecast for
  still-eligible lights with their original transition duration.
- For other service exceptions the delivery status is uncertain.
  Log the error and do not immediately resend the same group by singlecast.
  Retain AL's comparison state and transition tracking.
- At the next eligible periodic adaptation, multicast can be attempted
  again. There is no persistent failure flag or restart requirement.

A failed delivery
can be mistaken for a physical brightness change, as with standard AL.

Service success is not proof that all physical nodes received the frame.
Z-Wave JS may use its own transmission and verification mechanisms.

## Test multicast

In Developer tools > Actions, enable logging:

```yaml
action: logger.set_level
data:
  custom_components.adaptive_lighting.zwave_multicast: info
```

Both dimmers must be on, eligible and need the same periodic brightness
adjustment. Look for `AL MC:` in the Core log and confirm the multicast
operation in the Z-Wave JS driver log. Example (not a captured result):

```text
AL MC: Example | 2 lights | level=25 | duration=55s
```

Check that both physical lights reach the expected level. Test manual
override, individual off, a single eligible node and concurrent turn-off.
A raw Z-Wave command may race with an in-flight multicast before HA receives
state reports; this is not an atomic per-light cancellation. Do not infer
that multicast failed merely because unchanged brightness targets generated
no commands. Restore your previous logging level when finished.

## Disable multicast without reinstalling

Use the same runtime action with `zwave_multicast: false`:

```yaml
action: adaptive_lighting.change_switch_settings
data:
  entity_id: switch.adaptive_lighting_example
  use_defaults: current
  zwave_multicast: false
```

Also disable it in the profile's permanent configuration and any automation
that would re-enable it. The fork continues to use standard AL behavior.
