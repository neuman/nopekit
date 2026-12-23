# firmware-ci

Replays the **CI job that builds the firmware** with `act` in its own containers,
on a copy of the files the next commit would hold, and settles four facts from the
job's outputs: build pass, region fit, deep-sleep wake, and maximum reachable BLE
transmit power setting. Serves any Linux GitHub Actions stack (Zephyr, NCS, ZMK,
ESP-IDF, Arduino, PlatformIO, Pico SDK, QMK, STM32). Units: bytes (addresses and
sizes), % of app region (flash use), dBm (TX setting).

**Tools:** `fw.ci_job` needs Python and PyYAML only. Tier-1 gates need `act`
v0.2.97 exactly (any other version skips), `docker`, `git`, and pre-pulled job
images (`references/installing.md`). Tier-1 gates share one replay per check
behind a per-user lock in `/tmp/nopekit-<uid>/`: a replay first tries the lock
without waiting. If it must wait, it prints on stderr which pid holds the lock and
what it replays, and then waits. Tier-1 gates are opaque (re-run on every check).

**`gate show` in shells without `act`:** `nopekit gate show fw.build` prints
`last verdict` as the spine's resolver reads it in the shell you run it in. Where
`act`, `docker`, or `git` is absent, a recorded pass reads
`[skip] fw.build : requires act (not on PATH)`, and `runnable here`, a few lines
above it in the same block, says NO. This is the spine's rule, not a lost verdict:
run `gate show` in a shell with those tools on PATH.

## What the gates settle

| Gate | Tier | Claim tags | Basis | Settles |
|---|---|---|---|---|
| `fw.ci_job` | 0 | `firmware-build`, `ci-build` | sourced (GitHub shell/masking docs) | workflow job/step has no error masking (`continue-on-error`, `\|\| true`, unguarded pipes, `set +e`); guard before container replay |
| `fw.build` | 1 | `firmware-build` | established (toolchain exit in container) | `act` v0.2.97 replay succeeds with no masked failure signatures and writes `firmware_image` |
| `fw.image_fits` | 1 | `flash-fit`, `memory-fit`, `ota-slot` | sourced (bootloader/datasheet/partitions) | image fits cited app region (within `flash-fit` headroom %, else 100%), vector table aligned, RAM segments inside stated banks |
| `fw.sleep_wake` | 1 | `deep-sleep`, `wakeup-source` | sourced (ESP-IDF/ZMK docs) | ESP-IDF deep-sleep entry links a real deep-sleep wake; ZMK deep-sleep/soft-off has `wakeup-source` (other stacks skip) |
| `fw.tx_power` | 1 | `ble-tx-power` | sourced (Kconfig & setter rules) | resolved `.config`/`sdkconfig` and runtime C setters stay at or below the grant-tested dBm limit (Zephyr LL, NCS SDC, ESP32-C3/S3) |

`fw.ci_job` guards the replay (`fw.build` errors on an unsupported job shape, skips
on a failed guard, and still replays when the guard skips an unreadable script or
action). The three readers require `fw.build`. Tool/infra faults (pre-build failure,
OOM, network, timeout, missing `apt-get update` in `act` images) read errored,
never failed.

## Model projection

Keys use scope `fw` (`fw.<key>` beats bare key). `fw.tx_power` reads no key of its
own; the claim holds the dBm limit.

| Key | Meaning |
|---|---|
| `firmware_ci_workflow` | Workflow path from project root (required; every gate skips without it). Repository root is above its `workflows/` parent. |
| `firmware_ci_job` | Job id (optional; auto-selected if one job runs a known build command). |
| `firmware_ci_step` | Build step handle (optional): its name, its `id:`, or, for a step with neither, the name act logs for it: its `uses:` value, else its run's first line. |
| `firmware_ci_matrix` | Single matrix entry `{key: value}` (`act --matrix`); required on matrix jobs or readers error. |
| `firmware_ci_timeout_s` | Replay wall-clock limit in seconds (optional, default 1800). |
| `firmware_image` | Flashed image glob in job workspace (e.g. `build/*.bin`; read back up to 64 MiB total with ELF/configs). |
| `firmware_elf` | ELF glob in job workspace. |
| `app_memory_map` | Cited app region (never from linker script/devicetree): address `{flash, app, ram?, other?}`, slot `{app: {size}}`, or ESP `{esp_partition_table, offset?}`. |
| `deep_sleep_wakes_by_reset` | Optional description of hardware reset wake (e.g. `"power button on EN"`). |

## Claim tags

- `firmware-build`: CI job builds this tree's firmware cleanly.
- `ci-build`: CI job is replayable with no error masking (`fw.ci_job` alone).
- `flash-fit` (`{"quantity": "flash use", "comparator": "<=", "limit": 85,
  "units": "%"}`): sets `fw.image_fits`'s headroom limit (state once; conflicting
  limits error). `memory-fit` and `ota-slot` are covered without reading limits.
- `deep-sleep`, `wakeup-source`: image arms a deep-sleep wake (a wake on real
  hardware is a physical claim).
- `ble-tx-power` (`{"quantity": "bluetooth le transmit power setting",
  "comparator": "<=", "limit": <dBm>, "units": "dBm"}`): grant-tested transmit
  setting (never measured EIRP/output; never Wi-Fi, LoRa, or Thread).

## What this pack CANNOT settle

- **Hardware wake & sleep current:** Cannot verify wake-capable pin routing (RTC
  GPIO/WKUP), actual sleep current, or that every code path arms wake before sleep.
- **`app_memory_map` accuracy:** A person confirms the cited bootloader, datasheet,
  or partition table source.
- **GitHub vs. `act` differences:** Empty apt lists in `act` images, missing
  secrets/caches/Node, `if:` contexts, symlinks outside the repo, or unreplayable
  CI (Docker-in-Docker, non-Linux runners, ZMK reusable `build-user-config`). Use
  a single-entry template from `references/ci-templates.md` recorded via
  `nopekit decide`.
- **Opaque build wrappers:** `fw.ci_job` skips builds inside `uses:` actions or
  non-shell scripts (naming what it could not read).
- **Untracked ignored files & live fetches:** Only tracked files (including
  `git add -f`) and non-ignored files enter the replay copy; live-fetched
  dependencies can drift between runs.
- **Runtime memory & boot safety:** Stack/heap usage, OTA signing/rollback,
  overlapping partitions, watchdogs, and brown-out thresholds.
- **Conducted/radiated RF & indirect TX setters:** Judges Kconfig/C-source setting
  against setting only — not EIRP, antenna gain, external libraries/modules, raw
  `bt_hci_cmd_create`, or byte-copied structs. Conducted measurement is a physical
  claim (`nopekit claim physical`).
- **Uncommitted signatures & non-baseline profiles:** PlatformIO, Arduino, QMK,
  and generic GCC design lines error until log excerpts are committed; non-baseline
  profiles are qualified by unit tests on recorded inputs.

## Where to look next

- `references/guide.md`: full per-gate rules, tool-fault handling, `app_memory_map`
  shapes, replay timing/caps/cleanup, full scope limits, and baseline details.
- `references/installing.md`: `act` v0.2.97 checksum, container images, and smoke
  test.
- `references/ci-templates.md`: self-contained Linux workflows per stack (each
  marked replayed or not).
- `references/memory-maps.md`: stating `app_memory_map` for each bootloader.
- `references/wake-rules.md`: ESP-IDF and ZMK deep-sleep wake rule tables.
- `references/signatures.md`: closed failure-signature lists with committed log
  excerpts.
- `references/tx-power.md`: BLE TX power profiles, ceiling rules, and C setter
  scanner.
- `references/what-slipped-through.md`: real firmware CI faults this pack was built
  to catch.
- `lenses.md`: adversarial review lenses for a firmware build.
