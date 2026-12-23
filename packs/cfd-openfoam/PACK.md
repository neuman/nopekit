# cfd-openfoam

Steady, laminar, incompressible internal flow in **ESI OpenFOAM v2606** (`blockMesh` +
`simpleFoam`) settling static pressure drop between two planes behind five guards. A
Checked claim shows the laminar equations were solved well on the `blockMeshDict`
geometry — never that the equations or geometry match reality (`lenses.md`).

**Tools required:** `openfoam2606` (tiers 1–2; tier-0 guards run without OpenFOAM using
the stdlib reader `gates/_foam.py`), optional `pvbatch62` (ParaView 6.2.0) for site field
stills/3D views. Solver gates are **opaque** (re-run on every `check`; Stale *unseen
inputs* between runs).

## Gates

| Gate | Tier | Basis | Settles |
|---|---|---|---|
| `cfd.case_readable` | 0 | model-only | Case parses in strict subset (`simpleFoam`, laminar Newtonian, `blockMesh`, no code/external files) |
| `cfd.regime` | 0 | sourced | Hydraulic-diameter `Re < 2300` and `Mach < 0.3` |
| `cfd.mesh_quality` | 1 | established | `checkMesh` prints `Mesh OK.` and non-orthogonality, skewness, aspect ratio are inside limits |
| `cfd.converged` | 2 | established | `simpleFoam` converged to pack residuals, iterative error `< 0.1%`, inlet carries stated velocity |
| `cfd.mesh_independence` | 2 | sourced | 3-mesh ladder converges monotonically (`p in [0.95, formal+0.05]`), fine GCI `<= cfd_gci_max_pct`, planes on faces/centres |
| `cfd.pressure_drop` | 2 | established | Finest-mesh static Δp raised by GCI `<=` claim limit (`pressure-drop`, in `Pa`) |

**Prerequisites (`needs`):** `case_readable` → `regime` & `mesh_quality` → `converged` →
`mesh_independence` → `pressure_drop`. Exit codes decide nothing (gates read solver text;
signals/non-zero/missing `End` error; timeout skips).

**Site views:** `cfd-openfoam.ladder` and `cfd-openfoam.settle` (charts, no extra tool);
`cfd-openfoam.speed` and `cfd-openfoam.pressure` (2D planar stills + 3D, `pvbatch62`).

## What this pack CANNOT settle

- **Turbulent, transient, compressible, or heated flow.** Laminar, Newtonian, isothermal
  `simpleFoam` only; anything else fails `cfd.case_readable`.
- **Source terms, porosity, or moving reference frames.** Extra dicts (`fvOptions`,
  `MRFProperties`, `fvModels`, ...) fail `cfd.case_readable`.
- **CAD geometry (`snappyHexMesh`).** `blockMesh` only; verifying blocks match the design
  is for a person (`lenses.md`).
- **Quantities other than plane-averaged static Δp.** Each plane cuts the whole mesh
  (averaging all crossed branches); no total pressure, peaks, forces, or flow splits.
- **Model appropriateness.** Cannot verify that flow is truly laminar, 2D represents 3D,
  or `cfd_length_m` is the real hydraulic diameter.
- **Features no block resolves.** Refinement scales existing block counts only.
- **Deceptive iterative-error histories.** Eca-Hoekstra (2009) can be fooled by an
  overshoot turning point (up to 29% in measured set), slow mode under fast oscillation,
  late deceleration, or drift `< 1e-8/iter` (`references/running-openfoam.md`).
- **Measured hardware pressure drop.** A physical claim, Pending build until recorded.

## Units, projection keys, and claim tags

**Units:** SI (`m`, `m/s`, `kg/m³`, `Pa`, `s`). OpenFOAM incompressible `p` is kinematic
(`m²/s²`); `cfd.pressure_drop` multiplies by `cfd_density_kg_m3` to report `Pa`.

| Key | Required / default | Meaning |
|---|---|---|
| `cfd_case` | required | Case directory relative to project root |
| `cfd_dp_planes` | required | `[{"point": [x,y,z], "normal": [nx,ny,nz]}, ...]` (upstream, downstream) |
| `cfd_velocity_m_s` | required | Mean velocity through the upstream plane |
| `cfd_length_m` | required | Hydraulic diameter (`4 * area / wetted perimeter`) |
| `cfd_sound_speed_m_s` | required | Fluid speed of sound (for Mach check) |
| `cfd_density_kg_m3` | required | Fluid density (converts kinematic `p` to Pa) |
| `cfd_gci_max_pct` | required | Maximum allowed fine-grid GCI (%) |
| `cfd_max_non_ortho_deg`, `cfd_max_skewness`, `cfd_max_aspect_ratio` | `[pack default]` | `checkMesh` quality limits |
| `cfd_residual_target`, `cfd_refinement_ratio`, `cfd_timeout_s` | `[pack default]` | Solver target, ladder ratio (`r >= 1.3`), timeout (`600 s`) |

**Case & plane rules:** Case must hold only `system/{controlDict,fvSchemes,fvSolution,blockMeshDict}`
(optional `decomposeParDict`), `constant/{transportProperties,turbulenceProperties}`,
`0/{U,p}` — no directives except `#includeEtc "caseDicts/setConstraintTypes"`, macros
only in `blockMeshDict`, no `#calc`/`coded*`/`expr*`/`libs`, planar 2D or 3D, laminar
`Stokes` with `momentumPredictor` on. Place each plane on a cell face or centre at
**every** ladder level (normal to evenly graded straight blocks).

**Claims & acceptance:** `cfd.pressure_drop` reads its limit **only** from the single
claim tagged `pressure-drop` (never a parameter; remove any legacy `cfd_dp_max_pa`).
Write `"quantity": "pressure drop from cfd"`, `"comparator": "<="` (or `<`), `"units": "Pa"`.
Broad tags `cfd`, `fluid-dynamics`, and `internal-flow` bind **no gate** (claims read Gap).

| Claim tag | Exact `acceptance.quantity` | Bound gates |
|---|---|---|
| `pressure-drop` | `pressure drop from cfd` | All 6 gates (guards bind it too) |
| `flow-regime` | `cfd flow regime` | `cfd.regime` |
| `mesh-quality` | `cfd mesh quality` | `cfd.mesh_quality` |
| `convergence` | `cfd solver convergence` | `cfd.converged` |
| `mesh-independence` | `cfd mesh independence` | `cfd.mesh_independence` |

(`cfd.case_readable` quantity: `cfd case readability`.)

## Where to look next

- `references/guide.md` — subprocess execution, sandboxing, strict case subset, plane
  placement, refinement scaling cost, site pictures/scales, and Poiseuille physics.
- `references/installing.md` — installing and checking ESI OpenFOAM v2606.
- `references/rendering.md` — ParaView 6.2.0 (`pvbatch62`) setup and renderer control.
- `references/running-openfoam.md` — tool invocation, evidence files, and failure modes.
- `references/gci.md` — Celik et al. (2008) procedure, traps, and verification cases.
- `references/channel.md` — the baseline Poiseuille case and known-bad controls.
- `lenses.md` — how to attack a CFD result before anyone builds from it.
