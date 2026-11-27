# AGENTS Guide: Rotorflight Firmware

## Project Identity

Rotorflight is flight controller firmware for RC helicopters, based on Betaflight 4.3. It does not
support multirotors or airplanes.

Reference: [README.md](README.md)

## Project Components

Rotorflight is split across several repositories under <https://github.com/rotorflight>:

| Repository | Purpose |
| --- | --- |
| [rotorflight-firmware](https://github.com/rotorflight/rotorflight-firmware) | Flight controller firmware (this repository) |
| [rotorflight-targets](https://github.com/rotorflight/rotorflight-targets) | Board configurations (custom defaults) applied on top of the unified targets |
| [rotorflight-configurator](https://github.com/rotorflight/rotorflight-configurator) | Desktop/web app for flashing and configuring the FC over MSP |
| [rotorflight-blackbox](https://github.com/rotorflight/rotorflight-blackbox) | Blackbox Explorer for analysing flight logs |
| [rotorflight-lua-scripts](https://github.com/rotorflight/rotorflight-lua-scripts) | Transmitter Lua scripts for EdgeTX |
| [rotorflight-lua-edgetx-suite](https://github.com/rotorflight/rotorflight-lua-edgetx-suite) | Lua suite for EdgeTX |
| [rotorflight-lua-ethos](https://github.com/rotorflight/rotorflight-lua-ethos) | Transmitter Lua scripts for FrSky Ethos |
| [rotorflight-lua-ethos-suite](https://github.com/rotorflight/rotorflight-lua-ethos-suite) | Lua suite for FrSky Ethos |
| [rotorflight-presets](https://github.com/rotorflight/rotorflight-presets) | Parameter presets loaded by the Configurator |
| [rotorflight-artifacts](https://github.com/rotorflight/rotorflight-artifacts) | Firmware builds mirrored for the web configurator |
| [rotorflight-documentation](https://github.com/rotorflight/rotorflight-documentation) | Documentation website (<https://doc.rotorflight.org/>) |
| [rotorflight-ref-design](https://github.com/rotorflight/rotorflight-ref-design) | Flight controller reference hardware designs |
| [rotorflight](https://github.com/rotorflight/rotorflight) | Wiki material, media, changelogs and example files |

The Configurator and all Lua scripts talk to the firmware over MSP, so MSP changes here affect all of them.

## Guidance for Agents

### Keep Stable Interfaces Stable

- Do not renumber BOX permanent IDs unless an explicit migration plan exists.
- Preserve MSP and CLI backward compatibility where possible. MSP changes must stay in step with
  [rotorflight-configurator](https://github.com/rotorflight/rotorflight-configurator) and the Lua scripts.

### Never Bump the MSP API or Firmware Version

Agents must not change these. The maintainers bump them manually when a new version is released, which keeps
version changes to a minimum:

- MSP API version: `API_VERSION_MAJOR` / `API_VERSION_MINOR` in
  [src/main/msp/msp_protocol.h](src/main/msp/msp_protocol.h).
- Firmware version: `FC_VERSION_MAJOR` / `FC_VERSION_MINOR` / `FC_VERSION_PATCH_LEVEL` in
  [src/main/build/version.h](src/main/build/version.h).

MSP changes made between releases belong to the upcoming API version. List them in the PR under **Compatibility**
so they are covered by the release bump and the Configurator can pick them up.

Parameter groups are the exception: bump the PG version (last argument of `PG_REGISTER*`, e.g.
`PG_REGISTER_WITH_RESET_TEMPLATE(pidConfig_t, pidConfig, PG_PID_CONFIG, 3)`) in the same change whenever the
parameter group changes: fields added, removed, reordered or resized, array lengths, default values or value ranges
changed. This makes stored settings from older builds reset to the current defaults instead of being misread or
keeping stale defaults. The version is 4 bits (0–15).

### Mixer, Governor and PID Work Is Safety-Critical

- Treat changes in [src/main/flight/mixer.c](src/main/flight/mixer.c),
  [src/main/flight/governor.c](src/main/flight/governor.c), [src/main/flight/pid.c](src/main/flight/pid.c) and
  [src/main/flight/servos.c](src/main/flight/servos.c) as high risk.
- Validate arming interactions and override behavior in [src/main/fc/core.c](src/main/fc/core.c).

### Document Behavior, Not Only Intent

- If a setting is renamed, keep aliases where practical and record it in [Changes.md](Changes.md).
- User-facing documentation lives on <https://doc.rotorflight.org/>. Note in the PR when a behaviour change needs
  a matching docs update.
- **Developer and internals documentation** (building, coding style, parameter groups, configuration and
  Blackbox formats, governor and SmartFuel internals, hardware debugging) is in the Technical Reference under
  Contributing on the same site: <https://doc.rotorflight.org/contributing/tech/>.
- **`docs/` in this repository** holds only a README that points at the docs site. Do not add documents there; add
  them to rotorflight-documentation, and link to them by URL from source comments.

## Build and Test

The ARM toolchain does not need to be installed by hand: `make arm_sdk_install` downloads the version the
Makefile expects into `tools/`.

Rotorflight builds **unified targets**, one firmware per MCU family: `STM32F405`, `STM32F411`, `STM32F7X2`,
`STM32F745`, `STM32G47X`, `STM32H743` (see [make/targets_list.mk](make/targets_list.mk)). Board-specific pin
mappings and defaults are not in this repository; they live in
[rotorflight-targets](https://github.com/rotorflight/rotorflight-targets) and are applied as a config on top of
the unified firmware.

Prefer `STM32F7X2` for test builds.

```
make arm_sdk_install          # once: installs the ARM toolchain under tools/
make TARGET=STM32F7X2         # preferred test target; `make unified` builds all
```

`make help` lists the options. Extra defines go in `OPTIONS="USE_SOMETHING"`. CI runs the GitHub Actions
workflows in `.github/workflows`.

`src/main/build/version.h` requires `FC_VERSION_STRING` to stay under 30 bytes, so a long `FC_VER_SUFFIX` fails
the build with `fc_version_string_too_long`.

Unit tests exist for PID, setpoint and maths. The governor, mixer, servos, rescue and leveling have none, so
changes there need extra care and, where possible, a new test.

## Issues and Pull Requests

Maintainers and users read these, so keep them short and precise. No filler, no restating the diff.

**Issues**

- Title: the symptom in one line.
- Body: firmware version and target, steps to reproduce, expected vs actual behaviour. Attach CLI `diff all` or a
  Blackbox log when relevant.

**Pull requests**

- Title: imperative, under ~70 characters (e.g. "Fix governor spool-up overshoot").
- Body, a few lines each:
  - **What**: the change and why it is needed. Link the issue (`Fixes #123`).
  - **Compatibility**: MSP, CLI or setting changes, and whether the Configurator or Lua scripts need updating.
  - **Testing**: what was built and run (unit tests, SITL, bench, flight).
- One topic per PR. Leave out file-by-file change lists and generated summaries.

## Local Build and Flash Safety (AK700)

This fork carries AK700-specific firmware changes plus a local board config. Builds and flashing happen on
the developer's machine, not in CI.

### Build

- Toolchain: `%USERPROFILE%\.dsh\toolchains\xpack-arm-none-eabi-gcc-12.2.1-1.2\bin`, make:
  `%USERPROFILE%\.dsh\toolchains\mingw64\bin` (both moved out of the checkout on 2026-11-20; the
  `rotorflight-firmware-build` skill's `get-toolchain.ps1` installs them there).
  `make/local.mk` points `ARM_SDK_DIR` at it; `downloads/build.ps1` sets PATH and builds.
- Board identity comes from `rotorflight-targets/configs/FDRC-FLYDRAGON_V2_2.config`, base target
  `STM32F7X2`. GitHub Actions builds only the `unified` target, which does **not** contain that config,
  so a CI artifact is never a drop-in replacement for the firmware on this aircraft.

### Workspace layout (2026-11-20)

Only source, releases and the small build helpers are tracked. Local data is kept only if it is needed
to build or worth keeping as evidence — nothing else should accumulate in the checkout:

- `src/`, `lib/`, `docs/`, `make/`, `AK700/` — tracked: firmware, upstream libs, docs, releases.
- `downloads/` — local: build/CLI helpers, `dfu-util/`, test harnesses (`gov_sim/`,
  `battery_cell_test/`, `gov_fix_20261109/`, `patches/`), reference copies, `_archive/` (old
  deliverables, one-off scripts and images) and `_import/` (downloaded archives, delete after
  extracting).
- `logs/` — local: November 2026 `.bbl` logs plus every review report and script. Generated
  CSV/NPZ intermediates are deleted after each session. October 2026 logs were pruned on 2026-11-20.
- `obj/` — build output; safe to delete at any time.
- Toolchains live outside the checkout, in `%USERPROFILE%\.dsh\toolchains`.
- Historic deliverables (old release zips, configurator installer, SD card backup, the 11-10
  full-repo backup manifest) live in `C:\project\rf-archive`.

### Flashing: non-negotiable rules

A flashing session on 2026-11-19 left the aircraft with a blank flash and no USB enumeration because the
first two rules below were violated. Read this before touching a DFU device.

1. **dfu-util does not parse Intel HEX.** Passing a `.hex` to `-D` makes dfu-util treat it as a raw binary:
   the file length is added to the start address and the write runs off the end of flash (observed:
   `0x08000000 + 1381524 = 0x08151493`). The device then reports
   `status(10) = "Device's firmware is corrupt"` and **subsequent writes silently do nothing**.
   Convert the hex to binary first.
2. **Never trust `EXIT=0` or "File downloaded successfully".** After the failed attempt above, three
   separate `-D` writes each returned success while nothing was written; `0x08000000` read back as 32 bytes
   of `0xFF`. Every write must be followed by a read-back of the **whole 512 KB**, compared byte for byte
   with the image that was written. `downloads/flash.ps1` does this unconditionally (step 5/7) and the
   check has **no off switch** — a build that does not read back identical is never started. A quick
   spot check while debugging: `dfu-util -a 0 -d 0483:df11 -s 0x08000000:16 -U probe.bin`; the first four
   bytes must be `00 00 01 20` (SP = 0x20010000) on this board, `FF FF FF FF` means empty.
3. **Flash one complete 512 KB image, not several segments.** Segmented writes are what failed silently.
   Compose it as: vector table + defaults at `0x08000000`, the existing config region at `0x08004000`
   copied through untouched, firmware from `0x08008000`, everything else padded with `0xFF`.
   Write with `-v`.
4. **Do not pass `:leave` on the first write.** Write, then read the whole chip back and compare, and only
   then restart. To restart, write the same verified image once more with `:leave` — the STM32 ROM
   bootloader rejects `-e` with `can't detach`, so replugging USB is the other way out. `flash.ps1` steps
   4→5→6 are exactly this sequence.
5. **Always take a full 512 KB backup before flashing:**
   `dfu-util -a 0 -d 0483:df11 -s 0x08000000:0x80000 -U AK700/firmware/AK700_flash_full_512k_<date>.bin`
   On 2026-11-19 this backup is what recovered the aircraft.
6. **The chip cannot be bricked.** The STM32F7 ROM DFU lives in system memory, outside the flash being
   written. Holding BOOT0 while plugging in USB always brings it back as `0483:df11`.

### Flash layout (STM32F7X2, 512 KB)

| Range | Size | Content |
| --- | --- | --- |
| `0x08000000-0x08003FFF` | 16 KB | vector table and build defaults |
| `0x08004000-0x08007FFF` | 16 KB | parameter storage (PG config); never erase it without a backup |
| `0x08008000-0x0807FFFF` | 480 KB | firmware code (4.7.0 merge uses 488516 B, 3004 B free) |

### Parameter migration across a version change

PG versions changed in 4.7.0 (battery 5 to 6, pid 0 to 1, feature 1 to 2, telemetry 6 to 8), so settings
stored by 4.6.0 reset to defaults. Never restore a config-sector-only dump across a version change; flash
the firmware, then paste a migrated CLI `diff all`. `AK700/config/AK700_cli_restore_4.7.0.txt` is the
migrated file for this aircraft (the five per-profile battery settings became 6-element arrays).

### Before flying a freshly flashed build

Verify on the bench, in this order: `version` shows the expected firmware and MSP API; cell count detects
correctly for each pack (14S / 13S / 7S); governor spool-up, droop recovery and overspeed protection engage;
rescue collective rate limiting behaves; low-voltage warning thresholds match the pack. These four areas
carry the local changes and have no unit tests.
