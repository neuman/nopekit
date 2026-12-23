# cfd-openfoam — reference guide

Deep reference for the `cfd-openfoam` pack: how the gates run OpenFOAM, dictionary
subset rules, guard reporting semantics, site pictures/scales, Poiseuille physics, and
troubleshooting.

## How the gates run OpenFOAM

The tier-0 gates (`cfd.case_readable`, `cfd.regime`) read the case with this pack's own
dictionary reader (`gates/_foam.py`, standard library only), so they run without
OpenFOAM, CI included. The reader accepts only a strict subset of what OpenFOAM accepts,
the subset it can read exactly as OpenFOAM does: a directive, a macro or a file it would
not evaluate is a fail, never a guess.

The tier-1 and tier-2 gates copy the case's `0/`, `constant/` (not its mesh) and
`system/` under the gate's out directory and run OpenFOAM there. On that copy the pack
writes its own residual targets and its own function objects (two planes; in
`cfd.pressure_drop` also OpenFOAM's `mag` of `U` and its static pressure in Pa, which the
site's pictures draw), and removes the case's: the numbers come from the pack, never from
the project's `controlDict`.

Before the run:
- OpenFOAM's own reading of the copy (`foamDictionary -expand`) must hold exactly the
  pack's function objects and residual targets and the case's `nu`, and the solver's log
  must report the pack's convergence criteria; any difference is an error.
- Every tool runs with a private `HOME` that holds only a `controlDict` turning off
  `allowSystemOperations` (anything else found there is removed before the run: OpenFOAM
  reads `etc` files from it before the install's) and with floating-point trapping forced
  on; a log whose banner does not show both is an error.
- Each log the pack writes keeps no detail of the machine (`_tool.kept`): a path reads
  from `<out>` (the gate's out directory) or `<install>`, and the banner's date, time,
  host and PID read `<date>`, `<time>`, `<host>` and `<pid>`; the checks read what the
  tools printed.

**Opaque subprocess gates.** These gates read inside a subprocess, so they are **opaque**:
they re-run on every check where OpenFOAM exists (the baseline's six gates take about
10 s in all). Between check runs their claims read Stale with the cause *unseen inputs*:
nopekit cannot see the inputs OpenFOAM reads, so only a check run can show that a result
is current. `check` says this on the line after its *ready*; `nopekit doctor` lists every
input. Each gate runs its own meshes: nothing is shared between gates, because the spine
empties caches before every run.

**Exit codes decide nothing here.** `checkMesh` exits 0 on a failed mesh and `simpleFoam`
exits 0 when it runs out of iterations. The gates read the text. A run that dies on a
signal (`SIGFPE` is divergence), exits non-zero or never prints `End` is an error; a
timeout is a skip.

## Guard values, limits, and historical changes

Each guard gives its value in the units of its own calculation, against its own limit, so
the site shows e.g. `"20 Re against a limit of 2300 Re, 99% inside the limit"`:

| Gate | Value | Limit |
|---|---|---|
| `cfd.regime` | `Re = U Dh / nu` in `Re` (`cfd_velocity_m_s`, `cfd_length_m`, case `nu`), or `Mach = U / c` in `Mach` when nearer its limit | `< 2300` Re (pipe transition onset) / `< 0.3` Mach |
| `cfd.mesh_quality` | worst non-orthogonality (`deg`), skewness (`skewness`), or aspect ratio (`aspect ratio`) nearest its limit | `cfd_max_non_ortho_deg`, `cfd_max_skewness`, `cfd_max_aspect_ratio` |
| `cfd.converged` | estimated remaining change in pressure drop, `%` | `<= 0.1 %` |
| `cfd.mesh_independence` | fine-grid GCI, `%` of pressure drop | `cfd_gci_max_pct` |

A gate that judges more than one value gives the value nearest its limit, so a pass never
shows more margin than the gate has, and a fail gives the value that failed. A gate gives
no value when it fails for a non-numeric reason (`cfd.converged` stopping short, or
`cfd.mesh_quality` failing a check while all three metrics are inside limits). The detail
of `cfd.converged` gives the iteration the run converged at.

Each gate that runs `simpleFoam` writes the pressure drop's history as a CSV file beside
its `summary.json`, one per mesh, and the summary holds the estimated remaining change as
`iterative_error_pct`. A chart of the history calculates nothing
(`references/running-openfoam.md`, "What the evidence holds").

Why broad tags (`cfd`, `fluid-dynamics`, `internal-flow`) bind no gate, and why
`cfd_dp_max_pa` is gone: in earlier versions broad tags bound every gate here, so a claim
tagged `cfd` with its own 0.5 Pa limit read Checked at 0.52 Pa because `cfd.pressure_drop`
judged the 5 Pa `pressure-drop` claim; similarly a parameter `cfd_dp_max_pa` beside the
claim's limit caused pass/condition disagreements. Remove `cfd_dp_max_pa` from models and
state the limit only in `claims/`.

## Case subset, planes, and refinement cost

**Strict case subset:**
- Exactly `system/{controlDict,fvSchemes,fvSolution,blockMeshDict}`,
  `constant/{transportProperties,turbulenceProperties}` and `0/{U,p}`
  (`system/decomposeParDict` may sit beside them; `constant/polyMesh` is ignored). No
  other file or directory.
- No directives except `#includeEtc "caseDicts/setConstraintTypes"` as the first entry of
  `boundaryField` (what ESI's own `0/` files carry).
- Macros (`$name`) only in `blockMeshDict`, never a whole dictionary expanded in place
  (`$name;`).
- Quoted (regular-expression) keywords only under `boundaryField`, `solvers`, `equations`,
  or `fields`.
- No `#calc`, `#codeStream`, `coded*`, or `libs`.
- Boundary conditions with explicit case values (`fixedValue`, `zeroGradient`, `noSlip`,
  `slip`, `inletOutlet`, `totalPressure`, ...; never `expr*` or a `uniformFixedValue`
  table).
- Laminar `Stokes` only, `momentumPredictor` on. A 2D case must be planar, one cell thick
  across its `empty` patches (wedges are refused). Expand other cases with
  `foamDictionary -expand` first, and set `endTime` (with `deltaT 1`) high enough for
  every ladder level.

**Planes on cell faces or centres at every level:** OpenFOAM's sampled value is exact on
a cell face or centre and ~1% off a quarter-cell away, an error the ladder would read as
convergence. Each plane must be normal to an evenly graded direction of the blocks it
crosses (straight edges); `cfd.mesh_independence` fails, naming the plane and level, when
it falls elsewhere. With `r = 2` or `3`, a plane on a face or centre of the first mesh
stays on one; the baseline's planes (at 12.5 and 37.5 cells of 50) fail at `r = 1.5`.

**Refinement ratio cost:** At `r = 2` the finest of three meshes has 16× the cells of the
first in 2D and 64× in 3D (a 200k-cell 3D case solves a 12.8M-cell mesh). `r = 3` is 81×
and 729×; Celik et al. ask for at least `1.3`.

## Pictures on the site

Each picture is of `cfd.pressure_drop`'s result, shown beside the claim; pictures change
no status.

| View | What it shows | Tool |
|---|---|---|
| `cfd-openfoam.ladder` | pressure drop on each mesh vs cell size, zero-cell-size extrapolation, GCI band | none |
| `cfd-openfoam.settle` | per-iteration pressure-drop change on each mesh, tolerance, estimated remaining change | none |
| `cfd-openfoam.speed` | OpenFOAM's `mag(U)` on the finest mesh, cut at mid-thickness | `pvbatch62` |
| `cfd-openfoam.pressure` | OpenFOAM's `static(p)` in Pa on the same cut + 3D viewer | `pvbatch62` |

A chart draws only the result's numbers. On `ladder`, the site adds the claim's limit and
a ring at the judged value (top of the GCI band). `settle` is a percent change, so it has
no limit or ring. In stills, each cell shows its own value with the two measuring planes
drawn and named; OpenFOAM computes each field and ParaView only colours it.

- **Which cut:** Stills show planar 2D cases only, cut across the `empty` patches'
  `thin_normal` at mid-thickness so every finest-mesh cell appears, with flow upstream to
  downstream left-to-right. Stills missing cells or with reversed planes are refused. 3D
  cases get the two charts and no stills. A picture is at most as tall as it is wide.
- **Colour scales (pack constants, never the claim limit):** Map is ParaView `Viridis`,
  magenta above scale, grey below.
  - Speed: `0` to `2 ×` upstream mean speed (developed laminar peak is `1.5×` between
    plates, `2×` in a pipe).
  - Static pressure: `p_downstream - 1·Δp` to `p_downstream + 2·Δp` (holds outlet at
    `-0.5 Δp` and inlet at `+1.5 Δp` on baseline; inlet corners > scale are magenta).
- **What git keeps:** `round` commits the two stills (~4 KB each on baseline) and chart
  files. The 3D file (~940 KB) stays gitignored until `nopekit export` re-runs the
  result, after which the next build commits it.
- **"From another run":** Stills bind field sha256s in `summary.json`. If a check of
  another design overwrote the local files, `site build` warns and draws no new picture.
  Re-solve with `nopekit check --force --only cfd.pressure_drop` then `nopekit site build`.
- **Without ParaView:** Needs ParaView 6.2.0 via `pvbatch62` on PATH
  (`references/rendering.md`); a renderer control runs once before the first still.
  Without it, charts still render, stills/3D are skipped, and no status moves.

## The physics, in one paragraph

Between parallel plates a gap `h` apart, developed laminar flow has a parabolic profile
and a pressure gradient `dp/dx = 12 mu U / h^2`, `U` the mean velocity (`12 nu U / h^2`
in OpenFOAM's kinematic pressure). The baseline's 10 mm channel of 10 cSt oil at 10 mm/s
loses `6.0e-4 m^2/s^2` (0.522 Pa) over 50 mm. The finite-volume answer on `Ny` cells
across is exactly `dp / (1 + 2 / Ny^2)`: 2% low at 10 cells, 0.125% at 40, falling as
`Ny^-2`, which is why the observed order is 2. The flow develops within about one channel
height of the uniform inlet (measured: the planes at 2.5 and 7.5 heights read the
developed answer to `3e-6`), so they see none of the entrance. A pressure in `m^2/s^2`
read as Pa is off by the density, 870 times for this oil: check the units first.
