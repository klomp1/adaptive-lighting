# Adaptive Lighting 1.35.1-mc.7.1

This experimental fork of Adaptive Lighting v1.35.1 adds independent brightness
settings for all light integrations. Z-Wave multicast remains optional and off
by default. Existing profiles need no migration. Test on staging before deploying.

## Optional startup coordination

Use this only when an automation configures the selected profiles at every
Home Assistant start. Existing installations keep their startup behavior until
an administrator runs `adaptive_lighting.configure_startup`. The action saves
one policy for the next startup. It does not reload the switches or send
light commands.

- Select the **main switches** in `profiles`, including any calculation-only
  reference the lighting automation uses.
- Set `settings_automation` to the enabled automation that calls
  `adaptive_lighting.change_switch_settings` with both `min_brightness` and
  `max_brightness` for each selected profile during startup. The switches
  expose their configuration while withholding provisional brightness values.
  After all selected profiles have received limits and the automation queue
  drains, the switches publish the configured references.
- Optionally select a separate `lights_automation` that finishes after
  configuration and owns the on/off decisions. This can be an automation
  triggered by the new brightness reference. Its queue must drain after the
  reference is ready. Do not make it wait for `startup_pending` to clear.

After these steps, each enabled profile makes one pass over lights currently
on, using its own initial transition. Manual control, disabled channels,
`only_once`, brightness tolerance and pending off commands are respected.
Ongoing Home Assistant automation activity is detected through the
`current` attribute. A completed run alone cannot confirm physical device state.

While waiting, `startup_pending` is true. After two minutes the integration
logs a warning and continues to wait. If a selected profile is missing or a
required automation did not run, check the automation traces and rerun the
settings and lighting automations in order. Update the policy if automation
IDs or profile membership change. Run the same action with `profiles: []` to
disable coordination at the next restart.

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
that member's transition. Both profiles in the example look 55 seconds ahead.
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

### Align the end of a brightness ramp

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

## Install or upgrade through HACS

Use this method only if mc.7 has been published in HACS. For a local build, use the manual steps below.

1. Make a full Home Assistant backup and keep a copy off the host. Save any
   manually installed component outside `custom_components`. Both upstream
   and this fork use the same domain and files. Use only one update source.
   Do not remove integration entries or duplicate existing profiles.
2. In HACS open **Custom repositories**, add
   `https://github.com/klomp1/adaptive-lighting` as **Integration** and open
   the fork. Show prereleases or beta versions and select **1.35.1-mc.7**
   explicitly. Stop if HACS shows only upstream or the default branch.
3. Download the selected version. Run `ha core check` before restarting Core.
   If the check fails, restore the previous files and configuration first.
4. After restarting, verify the version under **Devices & services**, the
   existing entity IDs and the Core logs. Test manual control and normal
   interval updates before enabling multicast on a new profile.

## Downgrade compatibility

- Before returning to `1.35.1-mc.6`, restore the previous automation and
  remove `tanh_alignment_window` and `tanh_alignment_before_only` from YAML
  and actions. You can keep `normalize_tanh` and `sync_group`.
- Before returning to `1.35.1-mc.5`, also remove `sync_group` from YAML and actions.
- Before returning to `1.35.1-mc.4`, also remove `normalize_tanh` from YAML and actions,
  and remove `adapt_on_change` from actions. Restore the old automation before replacing the component.
- Before returning to `1.35.1-mc.2`, also remove both comparison settings from YAML and
  `change_switch_settings` actions. The mc.3 development snapshot accepts
  `brightness_tolerance` only, so remove `manual_brightness_threshold`.
  Earlier forms can discard unknown UI options when saved. Keep the backup.
  Read configuration warnings before restarting. Core can omit an invalid
  profile and report only a warning about the unsupported option.
- In HACS select the previous release from this fork and download it again,
  or restore the saved files and profile data. Run `ha core check`, restart
  only after success and verify the loaded version. Do not edit `.storage`.
- For upstream, also remove `zwave_multicast` and restore the corresponding
  pre-fork configuration. [Older manual installation and rollback instructions](https://github.com/klomp1/adaptive-lighting/blob/1.35.1-mc.2/MULTICAST.md)
  remain available for previous releases.

## Upgrade from 1.35.1-mc.6 to 1.35.1-mc.7

Use these steps for a manually installed multicast fork on Home Assistant OS.
Keep your existing Adaptive Lighting profiles, YAML, automation settings
and entity IDs. The existing `zwave_multicast` value still applies per
profile. If an integration manager owns the installed files, resolve that
ownership before replacing them manually, since the manager can overwrite
the fork on its next update.

1. Create a Home Assistant backup and keep a copy outside the host.
   Keep any original upstream Adaptive Lighting backup as well.
2. In Terminal & SSH, verify that the installed manifest at
   `/config/custom_components/adaptive_lighting/manifest.json` contains
   `"version": "1.35.1-mc.6"`. Stop if it shows a different version.
   The installed manifest is the version check for this manual upgrade.
3. Extract the mc.7 package outside `custom_components`. Copy the extracted
   `custom_components/adaptive_lighting` directory to
   `/config/.adaptive_lighting_1.35.1-mc.7_stage`. Verify the staged
   `manifest.json` contains `"version": "1.35.1-mc.7"` and the staged
   directory contains `zwave_multicast.py`.
4. Run the following as one operation. It moves the existing integration
   to a separate backup and restores it if the file swap or configuration
   check fails. Keep the two paths used for staging and backup outside
   `custom_components`. Avoid running integration updates or restarting
   Core during the swap. Keep profile options as they were until you
   have finished checking the upgrade and rollback.

   ```sh
   (
       set -eu
       cd /config
       lock=.adaptive_lighting_mc_upgrade.lock
       mkdir "$lock" || exit 1
       trap 'rmdir "$lock"' 0
       trap 'exit 1' HUP INT TERM
       target=custom_components/adaptive_lighting
       stage=.adaptive_lighting_1.35.1-mc.7_stage
       backup=.adaptive_lighting_backup_1.35.1-mc.6
       test -d "$target" && test ! -L "$target" || exit 1
       test -d "$stage" && test ! -L "$stage" || exit 1
       test ! -e "$backup" && test ! -L "$backup" || exit 1
       grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]6"' "$target/manifest.json"
       grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]7"' "$stage/manifest.json"
       grep -Eq '"domain"[[:space:]]*:[[:space:]]*"adaptive_lighting"' "$stage/manifest.json"
       test -f "$stage/zwave_multicast.py"
       mv "$target" "$backup"
       if ! mv "$stage" "$target"; then
           mv "$backup" "$target"
           exit 1
       fi
       if ! ha core check; then
           mv "$target" "$stage"
           mv "$backup" "$target"
           exit 1
       fi
   )
   ```
5. If the command exits successfully, run `ha core restart`. Verify
   that Adaptive Lighting loads, the existing profiles are available,
   and both standard adaptation and periodic multicast operate as
   expected. Use the [multicast test instructions](#test-multicast).
   Keep the backup directory for rollback. Apply the new timing settings
   only after verifying that mc.7 has loaded.

## Roll back to 1.35.1-mc.6

Restore your mc.6 automation and remove both new timing settings as described
under [Downgrade compatibility](#downgrade-compatibility).
Use the backup created by the upgrade. If it is missing, use your Home
Assistant backup or obtain the original files from the
[1.35.1-mc.6 prerelease](https://github.com/klomp1/adaptive-lighting/releases/tag/1.35.1-mc.6).
In Terminal & SSH, run:

```sh
(
    set -eu
    cd /config
    lock=.adaptive_lighting_mc_upgrade.lock
    mkdir "$lock" || exit 1
    trap 'rmdir "$lock"' 0
    trap 'exit 1' HUP INT TERM
    target=custom_components/adaptive_lighting
    backup=.adaptive_lighting_backup_1.35.1-mc.6
    removed=.adaptive_lighting_removed_1.35.1-mc.7
    test -d "$target" && test ! -L "$target" || exit 1
    test -d "$backup" && test ! -L "$backup" || exit 1
    test ! -e "$removed" && test ! -L "$removed" || exit 1
    grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]7"' "$target/manifest.json"
    grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]6"' "$backup/manifest.json"
    mv "$target" "$removed"
    if ! mv "$backup" "$target"; then
        mv "$removed" "$target"
        exit 1
    fi
    if ! ha core check; then
        mv "$target" "$backup"
        mv "$removed" "$target"
        exit 1
    fi
)
```

After a successful check, run `ha core restart` and verify that
`1.35.1-mc.6` loads. The removed newer files remain under
`/config/.adaptive_lighting_removed_1.35.1-mc.7`. If either procedure is
interrupted during the file moves, inspect the three named paths before
restarting. Recover the saved integration directory before running
`ha core check`.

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

Do not add this parameter to an automation still running upstream AL:
the original 1.34.1 service does not support it.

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
