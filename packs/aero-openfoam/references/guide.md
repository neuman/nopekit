# aero-openfoam — reference guide

Deep reference for the `aero-openfoam` pack: ladder sharing, sandboxing and dictionary
rules, known-bad controls, site pictures and colour scales, aerodynamic physics, and
common failure modes.

## Execution model, sandboxing, and the shared ladder

**One ladder, judged twice.** `aero.mesh_independence` solves its three meshes and writes
a record of what the tools wrote, keyed on every byte they read (`gates/aero.py`,
`_Record`). `aero.drag_area` runs after it in the same check run and judges that record:
the same solves, read through the same code. A record is read only by the process that
wrote it, so every `check`, `export` and `gate selftest` solves each ladder at least
once, and a file left under `.nopekit/out` never stands in for a solve. Alone,
`aero.drag_area` solves its own ladder.

**Tier-0 reader vs OpenFOAM runs.** The tier-0 gates (`aero.case_readable`,
`aero.reference`) read the case with the pack's own stdlib dictionary reader
(`gates/_foam.py`, copied byte-for-byte from `cfd-openfoam` under a drift test), so they
run without OpenFOAM. So does `aero.regime` for a body stated in the dictionary (a sphere
or box); for a surface file it runs `surfaceCheck`. The reader accepts a strict subset of
OpenFOAM syntax: a directive, a macro outside `blockMeshDict`, a coded condition, a
duplicate keyword in one dictionary, or an unknown file is a fail.

The tier-1 and tier-2 gates copy the case under the gate's out directory and run OpenFOAM
there. On that copy the pack writes its own dictionaries (`gates/_fo.py`): mesh-quality
limits for `snappyHexMesh` and `checkMesh`, the cell cap, decomposition, write precision,
and every function object. Before any run, OpenFOAM's own `foamDictionary -expand` must
match the reader's view. Every tool runs with a private `HOME` disabling
`allowSystemOperations` and with `FOAM_SIGFPE` forced on; every parallel run first probes
each rank for its `HOME` and `FOAM_SIGFPE` (`_par.rank_probe`). Kept logs redact machine
details (`_tool.kept`: `<out>`, `<install>`, `<date>`, `<time>`, `<host>`, `<pid>`).

These gates read inside a subprocess, so they are **opaque**: they run again on every
check where OpenFOAM exists, and between check runs their claims read Stale with cause
*unseen inputs*.

## Known-bad controls (`selftest/bad_cases.py`)

One edit each to the baseline spheroid; each control that gives a value lands at least
15% past its limit, while `coded_inlet` and `narrow_ladder` fail with no value:

| Gate | Control | Perturbation / landing |
|---|---|---|
| `aero.case_readable` | `coded_inlet` | `codedFixedValue` inlet |
| `aero.reference` | `wrong_speed` | inlet at 23 m/s against 20 m/s |
| `aero.regime` | `thick_air` | Re `4.35e5` (< `5e5`) |
| `aero.domain` | `short_wake` | outlet `13.0 H` behind the body (< `15 H`) |
| `aero.mesh_quality` | `cell_cap` | `aero_max_global_cells` `20000` (`snappyHexMesh` hits cap yet prints success) |
| `aero.converged` | `cut_short` | `endTime 110` (`U_I` `11.1%`) |
| `aero.wall_treatment` | `no_layers` | `addLayers false` (`y+ <= 300` on only `35.6%` of body) |
| `aero.mesh_independence` | `narrow_ladder` | `aero_ladder_ratio 1.3` (effective ratios `1.237`, `1.308`, refused pre-solve) |
| `aero.drag_area` | `bigger_body` | radii `1.125×` (top of band `0.00530 m²` vs B1's `0.0044 m²`) |

See `references/selftest.md` for the real-tool run and timings.

## Pictures on the site

`aero.converged` writes the picture data with OpenFOAM's own function objects at the last
iteration on the base mesh:
- body with `Cp` (`static(p)_coeff`), `CpT` (`total(p)_coeff`), and speed (`mag(U)`);
- wake surface `CpT = 0`;
- three wake cuts behind the body (at `0.12`, `0.6`, and `1.35` body lengths);
- two rakes of stream tracks (`streamLine`, `postProcessing/sets/`).

Its `summary.json` names each file with its sha256 (`fields`), the body box, ground, and
flow direction, and no limit: a viewgen binds those digests so each figure draws this run
and no other. Figures bound to `aero.converged` still show beside the claim's status even
when a later gate fails.

Views (`views/flow3d.py`, colour map `Turbo`):
- `aero.hero` — body by `Cp`, stream tracks by speed, lit, with 3D file (`pvbatch62`)
- `aero.surface_cp` — `Cp`, unlit so each pixel matches the key (`pvbatch62`)
- `aero.history` — drag area per iteration and judged window (Vega-Lite)
- `aero.wake`, `aero.wake_cuts` — `CpT = 0` wake and three wake cuts (`pvbatch62`)
- `aero.wall` — body `y+` in four bands from `aero.wall_treatment` (`pvbatch62`)
- `aero.ladder` — drag area per mesh, zero-cell-size extrapolation, and GCI band from
  `aero.mesh_independence` (Vega-Lite)

Without ParaView (`pvbatch62`), 3D/surface pictures are left out and no status moves.

## The physics, in one paragraph

Drag force `F_D = 1/2 rho U^2 CdA`. `CdA` is the force over the dynamic pressure, so it
does not need a frontal area: `forceCoeffs` with `Aref 1` writes it as its `Cd` column. A
streamlined body has a `CdA` much smaller than its frontal area (the spheroid baseline:
`0.0044 m²` against `0.049 m²` frontal); a bluff body is near its frontal area (a car
about `0.6–0.8 m²`, a motorcycle and rider about `0.3–0.6 m²`; the motorBike tutorial
reads `0.305 m²`). `Re = U L / nu`: about `1.9e6` for the motorBike at 20 m/s. A `CdA`
that doubles when the mesh is refined, or a negative `CdA`, is a broken run, not a
design.

## Common failure modes

- **A domain too small.** Flow squeezes past the body (blockage) or hits the outlet
  before recovering (short wake). `aero.domain` fails and names the distance; the
  motorBike tutorial's own domain fails four distances.
- **A mesher that gave up.** Reaching `aero_max_global_cells` or failing to snap yields a
  mesh that is not what was requested. `aero.mesh_quality` fails, naming the cap or faces
  in error.
- **A stated speed that is not the run's.** `aero.reference` fails because every
  coefficient is non-dimensionalised by `aero_u_inf_m_s`.
- **A limit cycle.** A steady run of an unsteady wake swings about a mean forever.
  `aero.converged` fails when the swing half-range `U_I` exceeds `aero_iter_unc_max_pct`;
  a longer run does not help (P0: motorBike L2 swings `1.0–1.7%` from iter 1000 to 1500).
  Slow mean drift between windows is reported in `detail` (P0: `+0.59%` on motorBike L0
  while `U_I` read `0.27%`).
- **Oscillatory mesh ladder.** MotorBike drag areas go `0.3075`, `0.2964`, `0.3007 m²`
  coarse to fine (P0): non-monotonic, so `aero.mesh_independence` fails and
  `aero.drag_area` does not run. Base-mesh pictures still render.
- **Finest mesh not settled.** Every ladder level must pass `aero.converged`'s rule.
- **Run cut short.** `simpleFoam` exits 0 and prints `End` at `endTime`; `aero.converged`
  fails on an unfilled or start-up window.
- **Rank hang.** Parallel runs enforce `aero_timeout_s` across all ranks; a timeout is a
  skip.
- **Non-Spalding body wall function.** `aero.wall_treatment` accepts `y+ < 30` only under
  `nutUSpaldingWallFunction` on the body (`nutkWallFunction` stays allowed on the ground)
  and errors pre-solve otherwise.
- **Reported but unjudged diagnostics.** `omega` bounding count (motorBike L0 clips every
  iteration) and layer extrusion percentage (motorBike L0: `56.5%`) are reported in
  detail rather than gated; `y+` is what `aero.wall_treatment` judges.
