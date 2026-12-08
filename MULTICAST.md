# Experimental Z-Wave multicast

This branch is an experimental fork of Adaptive Lighting 1.34.1.
It has not been validated against a physical Z-Wave network. Do not install
it on a critical lighting system without a current Home Assistant backup.

## Configuration

`zwave_multicast` defaults to false. Enable it per profile in Advanced
options, YAML, or the `adaptive_lighting.change_switch_settings` action.

```yaml
adaptive_lighting:
  - name: "Example"
    lights:
      - light.dimmer_one
      - light.dimmer_two
    interval: 59
    transition: 55
    zwave_multicast: true
```

Initially only ordinary periodic brightness-only adaptations are grouped.
Classic Z-Wave, non-secure (Security None), listening, ready, alive root
endpoint (0) Switch Multilevel (CC38) devices with transitionDuration
support are eligible. S0, S2, Long Range, other endpoints, color commands,
single targets, fractional durations and durations outside 1–127 seconds
use standard AL. No security changes are performed.

The group key is the config entry, target value (1–99), and duration.
Individual AL manual-control checks and redundant-command filters run first.
The group is revalidated before dispatch, and AL records a per-light
comparison target and transition timer. No additional refresh or immediate
retry is introduced. Existing detect_non_ha_changes polling remains.

A service exception disables multicast for that profile for future intervals.
Toggle zwave_multicast off and on or restart to reset the failure flag.
Service success is not proof that all physical nodes received the frame.
Z-Wave JS may use its own transmission and verification mechanisms.

## Test and rollback

Start with two dimmers. Enable info logging for
`custom_components.adaptive_lighting.zwave_multicast`. Look for
`AL MC:` in the Core log while both dimmers need an identical adjustment.
Test manual override, individual off, single eligible node, and concurrent
turn-off. A raw Z-Wave command may race with an in-flight multicast before
HA receives state reports; this is not an atomic per-light cancellation.

Set zwave_multicast to false to disable the feature. Before reinstalling
upstream, remove the option from YAML and any saved profile settings.
Preserve the adaptive_lighting integration domain and existing config
entries. Do not install two repositories with the same domain in parallel.

This branch is not an upstream release. Unit tests are included but must
be run in the upstream Home Assistant test environment before release.
