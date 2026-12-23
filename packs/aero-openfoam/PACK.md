# aero-openfoam

Steady, incompressible external aerodynamics in **ESI OpenFOAM v2606** (`blockMesh` +
`snappyHexMesh` + `simpleFoam`, k-omega SST) settling **drag area** (`CdA` in m²) on a
three-mesh ladder behind eight guards. A Checked claim shows the steady RANS equations
were solved well on the stated geometry and box — never that the model or body matches
reality (`lenses.md`).

**Tools required:** `openfoam2606` (tiers 1–2; tier-0 guards run without OpenFOAM via the
stdlib reader `gates/_foam.py`), optional `pvbatch62` (ParaView 6.2.0) for site pictures
and 3D views. Solver gates are **opaque** (re-run on every `check`; Stale *unseen inputs*
between runs).

## Gates

| Gate | Tier | Basis | Settles |
|---|---|---|---|
| `aero.case_readable` | 0 | model-only | Strict-subset case, `simpleFoam` + RAS k-omega SST, Newtonian `nu`, no coded/extra FOs, pinned surface sha256 |
| `aero.reference` | 0 | model-only | Inlet `fixedValue (U 0 0)` matching `aero_u_inf_m_s`; body patches literal, wall, `noSlip` |
| `aero.regime` | 1 | sourced | `aero_ref_length_m <=` body length along flow, `Re >= 5e5`, `Mach < 0.3` |
| `aero.domain` | 1 | sourced | Inlet `5 H`, outlet `15 H`, sides/top `5 H`; blockage `<= 3%`, directional `<= 17%` |
| `aero.mesh_quality` | 1 | established | `snappyHexMesh` clean and under cell cap; `checkMesh -meshQuality` has 0 error faces |
| `aero.converged` | 2 | established | Base mesh finished on all ranks, no climbing residuals, last-100-iter `U_I <= aero_iter_unc_max_pct` |
| `aero.wall_treatment` | 2 | sourced | `y+ <= 300` on `>= 90%` of body area (Spalding wall function); area & mean `y+` match OpenFOAM to `1e-4` |
| `aero.mesh_independence` | 2 | sourced | 3-mesh ladder (`r_eff >= 1.3`), each clean & converged, monotonic `p >= 0.95`, fine `U_I <= 0.1*Δ`, GCI `<= aero_gci_max_pct` |
| `aero.drag_area` | 2 | established | Top of finest band `CdA*(1 + GCI) + U_I` (m²) `<=` claim limit (`drag-area`) |

**Prerequisites (`needs`):** `case_readable` → `reference`, `regime`, `domain`,
`mesh_quality` → `converged` → `wall_treatment` & `mesh_independence` → `drag_area`.
`aero.drag_area` reuses the in-process ladder record written by `aero.mesh_independence`.

**Site views:** `aero.history`, `aero.ladder` (Vega-Lite); `aero.hero`,
`aero.surface_cp`, `aero.wake`, `aero.wake_cuts`, `aero.wall` (`pvbatch62`, Turbo map).

## What this pack CANNOT settle

- **Measured drag.** Wind-tunnel or coast-down `CdA` is a physical claim (Pending build).
- **Turning wheels, moving riders, crosswinds, or yaw.** Still body in `+x` stream only.
- **Transient / vortex-shedding flow.** Steady RANS only; unsteady wakes hit limit cycles.
- **Laminar-turbulent transition.** No transition model; flow above `Re = 5e5` is
  modelled fully turbulent.
- **Omega bounding, slow mean drift, and layer coverage.** Reported in detail, not gated.
- **Low `y+ < 30` outside Spalding.** Body `0/nut` must be `nutUSpaldingWallFunction`
  (errors pre-solve otherwise; ground may use `nutkWallFunction`).
- **More than three meshes or oscillatory ladders.** Celik 3-mesh GCI only; oscillating
  ladders fail rather than being least-squares fitted.
- **Lift, side force, or moments.** Written by `forceCoeffs` but no gate reads them.
- **Whether the meshed surface is the intended design.** Pinned by sha256; person checks.

## Units, frames, projection keys, and claim tags

**Units & frame:** SI (`m`, `m/s`, `m²/s`, `m²`). Flow enters along **+x** on the low-x
face of `blockMeshDict`'s single axis-aligned box; drag is `(1 0 0)`, lift `(0 0 1)`.
Body = all `refinementSurfaces` in `aero_body_group`. `H` = body top above ground wall
(or body height in free air).

| Key | Read by | Default |
|---|---|---|
| `aero_case` | all gates | required (case dir relative to project root) |
| `aero_geometry`, `aero_geometry_sha256` | all gates (surface file) | required if surface file (`$FOAM_TUTORIALS/...` allowed) |
| `aero_body_group` | reference, converged, wall, ladder | required |
| `aero_u_inf_m_s` | reference, regime, converged | required |
| `aero_ref_length_m`, `aero_sound_speed_m_s` | regime | required |
| `aero_gci_max_pct` | mesh_independence | required (max fine-grid GCI %) |
| `aero_rho_kg_m3` | drag_area | optional (for drag force in detail only) |
| `aero_ranks`, `aero_max_global_cells`, `aero_timeout_s` | tier 1+ | `8`, `2e7`, `3600 s` `[pack default]` |
| `aero_iter_unc_max_pct`, `aero_ladder_ratio` | converged / ladder | `1` (%), `1.5` (range `1.1–2`) `[pack default]` |

**Claims:** Only `aero.drag_area` reads `ctx.acceptance`; write `"quantity": "drag area"`,
`"comparator": "<="`, `"units": "m^2"`, tag `"drag-area"`. Each guard covers its own tag
only and reaches `drag-area` via `needs`:

| Claim tag | Exact `acceptance.quantity` | Bound gate |
|---|---|---|
| `drag-area` | `drag area` | `aero.drag_area` (behind all guards via `needs`) |
| `case-readable` / `flow-reference` | `aero case readability` / `aero flow reference` | `aero.case_readable` / `aero.reference` |
| `flow-regime` / `domain-size` | `aero flow regime` / `aero domain size` | `aero.regime` / `aero.domain` |
| `mesh-quality` / `convergence` | `aero mesh quality` / `aero solver convergence` | `aero.mesh_quality` / `aero.converged` |
| `wall-treatment` / `mesh-independence` | `aero wall treatment` / `aero mesh independence` | `aero.wall_treatment` / `aero.mesh_independence` |

## Where to look next

- `references/guide.md` — shared ladder record, sandboxing, known-bad controls, site
  pictures/scales, drag-area physics, and common failure modes.
- `references/domain.md` — domain limits with citations and motorBike comparison.
- `references/meshing.md` — `snappyHexMesh` settings, quality limits, cell cap, ranks, ladder.
- `references/convergence.md` — ITTC iterative uncertainty, drift, Celik/Eca-Hoekstra GCI.
- `references/wall-treatment.md` — `y+`, Spalding wall function, bands, P0 measurements.
- `references/rendering.md` — ParaView 6.2 (`pvbatch62`), renderer checks, Turbo scales.
- `references/motorbike.md` — motorBike geometry provenance, licence, sha256, bounds.
- `references/selftest.md` — real-tool selftest landings, baseline ladder, and timings.
- `references/open-work.md` — remaining open items (demo C7, unmerged run store, slow tests).
- `lenses.md` — adversarial review dimensions to run before building from a result.
