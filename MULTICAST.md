# Experimental Z-Wave multicast

The [1.35.1-mc.2 prerelease](https://github.com/klomp1/adaptive-lighting/releases/tag/1.35.1-mc.2)
is based on Adaptive Lighting v1.35.1. It adds singlecast fallback for
confirmed pre-transmission failures and tests against Home Assistant
Core 2026.12.1.

## Upgrade from 1.34.1-mc.2 to 1.35.1-mc.2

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
   `"version": "1.34.1-mc.2"`. Stop if it shows a different version.
   The installed manifest is the version check for this manual upgrade.
3. Download the [tagged source archive](https://github.com/klomp1/adaptive-lighting/archive/refs/tags/1.35.1-mc.2.tar.gz)
   and extract it outside `custom_components`. Copy the extracted
   `custom_components/adaptive_lighting` directory to
   `/config/.adaptive_lighting_1.35.1-mc.2_stage`. Verify the staged
   `manifest.json` contains `"version": "1.35.1-mc.2"` and the staged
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
       stage=.adaptive_lighting_1.35.1-mc.2_stage
       backup=.adaptive_lighting_backup_1.34.1-mc.2
       test -d "$target" && test ! -L "$target" || exit 1
       test -d "$stage" && test ! -L "$stage" || exit 1
       test ! -e "$backup" && test ! -L "$backup" || exit 1
       grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]34[.]1-mc[.]2"' "$target/manifest.json"
       grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]2"' "$stage/manifest.json"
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
   Keep the backup directory for rollback.

## Roll back to 1.34.1-mc.2

Use the backup created by the upgrade. If it is missing, use your Home
Assistant backup or obtain the original files from the
[1.34.1-mc.2 prerelease](https://github.com/klomp1/adaptive-lighting/releases/tag/1.34.1-mc.2).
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
    backup=.adaptive_lighting_backup_1.34.1-mc.2
    removed=.adaptive_lighting_removed_1.35.1-mc.2
    test -d "$target" && test ! -L "$target" || exit 1
    test -d "$backup" && test ! -L "$backup" || exit 1
    test ! -e "$removed" && test ! -L "$removed" || exit 1
    grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]35[.]1-mc[.]2"' "$target/manifest.json"
    grep -Eq '"version"[[:space:]]*:[[:space:]]*"1[.]34[.]1-mc[.]2"' "$backup/manifest.json"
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
`1.34.1-mc.2` loads. The removed newer files remain under
`/config/.adaptive_lighting_removed_1.35.1-mc.2`. If either procedure is
interrupted during the file moves, inspect the three named paths before
restarting. Recover the saved integration directory before running
`ha core check`.

The remaining installation and rollback scripts are historical examples
for [1.34.1-mc.1](https://github.com/klomp1/adaptive-lighting/releases/tag/1.34.1-mc.1),
pinned to `15e4d1bbe6cd057075e9f881355ab63e135d6d6d`.

## Before installing

- Create a full Home Assistant backup and keep a copy outside the host.
- These example commands are intended for Home Assistant OS with the
  Terminal & SSH add-on, access to `/config`, the `ha` CLI, and GitHub.
  They replace an existing manually installed Adaptive Lighting 1.34.1.
  The commands have not yet been tested on a physical installation.
- Both versions use the domain `adaptive_lighting` and the same
  `custom_components/adaptive_lighting` directory. Do not delete the
  integration in Devices & services or create replacement profiles.
- This fork is not listed in the default HACS catalog. HACS custom
  repository installation has not been validated. If upstream AL is
  managed by HACS, do not use these commands until you have resolved
  the repository ownership/update conflict. HACS updates or removal
  may overwrite or delete the shared files.
- Keep the existing configuration, entity registry and profile names.
  Keep the original automation YAML separately if you intend to add
  `zwave_multicast` to your automations.
- Run only one maintenance operation at a time. Do not reload AL,
  update HACS or restart Core during the file replacement. The commands
  check the configuration and leave the restart as an explicit step.
  A configuration check is not a runtime or physical network test.

## Install the prerelease

In Terminal & SSH, paste the complete block. The installer downloads
the pinned commit, checks the manifest and expected files, and moves
the original integration outside `custom_components`. If the swap
or configuration check fails, it attempts to restore the original.
It does not edit configuration YAML or enable multicast.

```sh
sh <<'AL_INSTALL'
set -eu

CONFIG="/config"
TARGET="$CONFIG/custom_components/adaptive_lighting"
BACKUP="$CONFIG/.adaptive_lighting_original_1.34.1"
LOCK="$CONFIG/.al_mc_terminal.lock"
ORIGINAL="1.34.1"
VERSION="1.34.1-mc.1"
COMMIT="15e4d1bbe6cd057075e9f881355ab63e135d6d6d"

verify() {
    [ -d "$1" ] && [ ! -L "$1" ] &&
    [ -f "$1/manifest.json" ] &&
    tr -d '[:space:]' < "$1/manifest.json" |
        grep -Fq "\"version\":\"$2\"" &&
    tr -d '[:space:]' < "$1/manifest.json" |
        grep -Fq '"domain":"adaptive_lighting"'
}

mkdir "$LOCK" || {
    echo "Another operation is active, or a stale lock exists."
    exit 1
}
WORK=""
SUCCESS=0
SWAP=0

cleanup() {
    RC=$?
    trap - 0 INT TERM HUP
    set +e
    if [ "$SUCCESS" -ne 1 ] && [ "$SWAP" -eq 1 ] &&
       [ -d "$BACKUP" ]; then
        echo "Restoring original Adaptive Lighting..."
        if [ -e "$TARGET" ]; then
            mv "$TARGET" "$WORK/failed" || {
                echo "Recovery failed. Keep $BACKUP and $WORK."
                exit 1
            }
        fi
        mv "$BACKUP" "$TARGET" || {
            echo "Recovery failed. Keep $BACKUP and $WORK."
            exit 1
        }
    fi
    if [ -n "$WORK" ]; then rm -rf "$WORK"; fi
    rmdir "$LOCK"
    exit "$RC"
}

trap cleanup 0
trap 'exit 130' INT
trap 'exit 143' TERM HUP

if verify "$TARGET" "$VERSION"; then
    echo "$VERSION is already on disk. Check backup and running version."
    exit 0
fi
verify "$TARGET" "$ORIGINAL" || {
    echo "Expected original Adaptive Lighting $ORIGINAL."
    exit 1
}
if [ -e "$BACKUP" ] || [ -L "$BACKUP" ]; then
    echo "Original backup already exists; refusing to overwrite."
    exit 1
fi

WORK="$(mktemp -d "$CONFIG/.al_mc_install.XXXXXX")"
curl -fL --retry 3 --connect-timeout 20 \
    --proto '=https' --proto-redir '=https' \
    "https://github.com/klomp1/adaptive-lighting/archive/$COMMIT.tar.gz" \
    -o "$WORK/release.tar.gz"
tar -xzf "$WORK/release.tar.gz" -C "$WORK"

SOURCE="$WORK/adaptive-lighting-$COMMIT/custom_components/adaptive_lighting"
verify "$SOURCE" "$VERSION"
for FILE in manifest.json __init__.py const.py switch.py \
    config_flow.py services.yaml zwave_multicast.py; do
    test -f "$SOURCE/$FILE"
done

SWAP=1
mv "$TARGET" "$BACKUP"
mv "$SOURCE" "$TARGET"
ha core check
SUCCESS=1

echo "Installed $VERSION on disk; original saved at $BACKUP."
echo "Configuration check passed. Run ha core restart."
AL_INSTALL
```

Only after a successful installation and configuration check, run:

```sh
ha core restart
```

Confirm that Home Assistant starts and that all existing AL profiles
work normally with multicast still disabled. The manifest on disk
should contain version `1.34.1-mc.1`:

```sh
cat /config/custom_components/adaptive_lighting/manifest.json
```

Check the Core log for integration setup errors. Do not treat the
manifest alone as proof that the new code is loaded.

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

### Failure policy in mc.2

- If multicast is not applicable, use standard Adaptive Lighting.
- If local bookkeeping fails before the multicast service is invoked,
  return still-eligible lights to standard AL, using the original
  transition duration.
- If the multicast service raises an exception, delivery is uncertain.
  Log the error and do not immediately resend the same group by singlecast.
  Retain AL's comparison state and transition tracking.
- At the next eligible periodic adaptation, multicast can be attempted
  again. There is no persistent failure flag or restart requirement.

Normal AL manual-control detection is unchanged. A failed delivery
can be mistaken for a physical brightness change, as with standard AL.
The mc.1 release used a different policy: a service exception disabled
multicast for that profile until the option was toggled or AL restarted.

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

## Restore original Adaptive Lighting

Before restoring upstream, remove `zwave_multicast` from all AL YAML,
saved profile options and service-call automations. For GUI profiles,
remove fork-only saved options (setting false alone may still leave an
unknown key); restore the pre-install configuration from your backup
if necessary. Do not delete existing profiles. This is particularly
important if your startup automation passes the fork-only parameter.

The following block restores the original local files without downloading
anything. It preserves the multicast files in a separate directory and
attempts to undo the rollback if the configuration check fails.

```sh
sh <<'AL_ROLLBACK'
set -eu

CONFIG="/config"
TARGET="$CONFIG/custom_components/adaptive_lighting"
BACKUP="$CONFIG/.adaptive_lighting_original_1.34.1"
LOCK="$CONFIG/.al_mc_terminal.lock"
ORIGINAL="1.34.1"
VERSION="1.34.1-mc.1"

verify() {
    [ -d "$1" ] && [ ! -L "$1" ] &&
    [ -f "$1/manifest.json" ] &&
    tr -d '[:space:]' < "$1/manifest.json" |
        grep -Fq "\"version\":\"$2\"" &&
    tr -d '[:space:]' < "$1/manifest.json" |
        grep -Fq '"domain":"adaptive_lighting"'
}

mkdir "$LOCK" || {
    echo "Another operation is active, or a stale lock exists."
    exit 1
}
WORK=""
MC_BACKUP=""
SUCCESS=0

cleanup() {
    RC=$?
    trap - 0 INT TERM HUP
    set +e
    if [ "$SUCCESS" -ne 1 ] && [ -n "$MC_BACKUP" ] &&
       [ -d "$MC_BACKUP" ]; then
        echo "Restoring multicast files after failed rollback..."
        if [ -e "$TARGET" ]; then
            if [ -e "$BACKUP" ]; then
                echo "Backup conflict. Keep $WORK and $BACKUP."
                exit 1
            fi
            mv "$TARGET" "$BACKUP" || exit 1
        fi
        mv "$MC_BACKUP" "$TARGET" || exit 1
    fi
    if [ "$SUCCESS" -ne 1 ] && [ -n "$WORK" ]; then
        rmdir "$WORK" 2>/dev/null || true
    fi
    rmdir "$LOCK"
    exit "$RC"
}

trap cleanup 0
trap 'exit 130' INT
trap 'exit 143' TERM HUP

verify "$BACKUP" "$ORIGINAL" || {
    echo "Valid original backup not found."
    exit 1
}
verify "$TARGET" "$VERSION" || {
    echo "Unexpected installed version."
    exit 1
}

WORK="$(mktemp -d "$CONFIG/.al_mc_rollback.XXXXXX")"
MC_BACKUP="$WORK/adaptive_lighting"

mv "$TARGET" "$MC_BACKUP"
mv "$BACKUP" "$TARGET"
ha core check
SUCCESS=1

echo "Restored original $ORIGINAL on disk."
echo "Multicast files retained at $MC_BACKUP."
echo "Configuration check passed. Run ha core restart."
AL_ROLLBACK
```

After success, run:

```sh
ha core restart
```

If Core fails to start, use Terminal & SSH if accessible, or restore
your full Home Assistant backup through the recovery procedure.
Do not delete backup or staging directories when the script reports a
recovery error. An abrupt power loss or forced process termination may
require manual recovery; the lock is deliberately left in place on
recovery failure. Inspect the directories and confirm no operation is
running before removing a stale lock.

This is not an upstream release. Report reproducible problems with
software versions, relevant logs and a description of the eligible
devices. Remove secrets and identifying details before posting logs.
