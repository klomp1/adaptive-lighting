# Adaptive Lighting 1.36.1-mc.9.1

**Experimental prerelease for Home Assistant.** This fork builds on
[Adaptive Lighting v1.36.1](https://github.com/basnijholt/adaptive-lighting/tree/v1.36.1)
by the Adaptive Lighting contributors. It uses the same `adaptive_lighting`
domain. Install only one implementation at a time.

## Changes in this distribution

The MC series adds optional Z-Wave JS Multilevel Switch multicast for eligible
brightness updates, per-profile brightness tolerances, synchronized schedules,
coordinated startup and optional end times for brightness transitions.
Multicast is off by default. The [configuration guide](MULTICAST.md) explains
the eligibility checks, fallback behavior and test procedure.

This revision preserves explicit transitions for single-light apply, including
zero. It uses the reported state as a missing comparison baseline when redundant
updates are skipped, including at scheduled endpoints. This keeps subsequent
external changes detectable without sending an extra command.

## Install, verify and roll back

1. Back up Home Assistant, the existing integration directory and configuration.
   Test on a separate instance first. Avoid automatic updates from other
   distributions that use the same domain.
2. Download the [tagged source archive](https://github.com/klomp1/adaptive-lighting/archive/refs/tags/1.36.1-mc.9.1.zip).
   Extract it outside the active integration directory. Replace only
   `custom_components/adaptive_lighting` as a complete directory.
   Keep the existing mc.8 or mc.9 configuration and entity IDs.
3. Check the configuration and review warnings before restarting Home Assistant.
   Verify the loaded integration version, profile settings and startup status.
   Confirm device behavior separately. A completed service call cannot prove
   delivery to each physical device.
4. To roll back, restore the previous component directory with its matching
   configuration. Recheck the configuration, then restart and verify the version.

## Credits and licensing

This release contains a modified distribution of Adaptive Lighting.
The MC changes are described above. The integration manifest points to this
distribution's documentation and issue tracker. The original contributor
credits are retained. See the [Apache License 2.0](LICENSE) and
[translation license](custom_components/adaptive_lighting/translations/LICENSE.md).
