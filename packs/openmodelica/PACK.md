# openmodelica

General-purpose validation for acausal, multi-domain **Modelica** DAE models and their
recorded simulation runs. Five tier-0 gates (pure Python stdlib, **no tools required**)
validate source hygiene, variable addressability, recorded CSV runs, claim values, and
independent-mirror agreement; three tier-2 gates require **`omc`** (OpenModelica
compiler) and skip visibly when `omc` or a required library is absent.

## Gates

| Gate | Tier | Basis | Settles |
|---|---|---|---|
| `modelica.source_hygiene` | 0 | model-only | Every model parameter carries a description and (if physical) a `unit=` |
| `modelica.claims_addressable` | 0 | model-only | Every claimed variable resolves in `.mo` source or recorded CSV columns (drift check) |
| `modelica.solution_valid` | 0 | model-only | Recorded run reached `stopTime`, monotonic time, no NaN/Inf, required vars present, settled if requested |
| `modelica.result_claim` | 0 | established | Extracted value (`final`, `min`, `max`, `mean`, or at time) meets claim acceptance |
| `modelica.mirror_agrees` | 0 | model-only | Recorded run agrees variable-by-variable with an independent mirror within tolerance |
| `modelica.checks` | 2 | established | `omc` `checkModel` reports equations == unknowns |
| `modelica.compiles` | 2 | established | `omc` `buildModel` produces an executable |
| `modelica.simulates` | 2 | established | Simulation reaches `stopTime` without firing an `assert` |

**Prerequisites (`needs`):** `modelica.solution_valid` guards `modelica.result_claim` and
`modelica.mirror_agrees` (tier 0); `modelica.compiles` guards `modelica.simulates`
(tier 2). `modelica.solution_valid` binds broadly across simulation tags so a bad run
drags every extracted claim down with it.

## What this pack CANNOT settle

- **Whether the physics is right.** A balanced, compiling, converged model of the wrong
  equations still passes; nothing here evaluates physical validity.
- **Silent index-reduction drift.** High-index DAEs reduced silently by `omc` can drift on
  the constraint manifold without triggering a structural singularity error.
- **Physical initialisation.** `start` values are guesses unless `fixed = true`; the
  initialisation solve can land on a mathematically valid but physically absurd branch.
- **Event chattering.** Rapid threshold crossings complete with huge CSVs and duplicated
  time instants whose values are event-handling artefacts.
- **Tolerance independence.** Run a solver tolerance sweep (e.g. `1e-6` → `1e-8`) if any
  claim margin is within a few multiples of `modelica_tolerance`.
- **Equation dimensional consistency.** `source_hygiene` checks declarations only;
  dimensional checking requires `omc --unitChecking` (off by default).
- **Physical hardware claims.** No simulation proves a physical part or seal works.
- **Full Modelica semantics in the tier-0 scanner.** Resolves classes, components,
  `extends`, and short class definitions — not expressions, unprovided libraries, or
  `redeclare` (reported as unresolved, never absent).

## Units, projection keys, and claim tags

**Units:** **SI, absolute.** `Temperature` = kelvin, `Pressure` = Pa absolute, `Angle`
= radians, **time = seconds** everywhere (`stopTime`, tolerances, timeouts). This pack
never converts units; result columns and claim limits must match. Declare dimensionless
parameters as `Real x(unit = "1")`, never bare `Real`.

**Projection keys** (no separate config file; paths resolve against project root; pass
**package roots** in `modelica_sources` so `package.mo` and sub-classes resolve):

| Category | Exact keys |
|---|---|
| Model & `omc` | `modelica_sources` (list of package roots/files), `modelica_class`, `modelica_load_libraries`, `modelica_tolerance`, `modelica_number_of_intervals`, `modelica_omc_timeout_s`, `modelica_simulate_timeout_s` |
| Source hygiene | `modelica_max_bad_parameters`, `modelica_unitless_ok` |
| Recorded run | `modelica_result_csv`, `modelica_start_time_s`, `modelica_stop_time_s`, `modelica_stop_time_tol_frac`, `modelica_required_variables`, `modelica_steady_state_tol`, `modelica_steady_state_vars` |
| Claims & mirror | `modelica_claim_variables` (`[{"claim": "C4", "variable": "tank.T", "reducer": "max"}]` — reads limit from claim; add `comparator`/`limit` only if no claim yet), `modelica_mirror_csv`, `modelica_mirror_source`, `modelica_mirror_variables`, `modelica_mirror_rel_tol`, `modelica_mirror_abs_tol` |

Tag claims with the **narrowest** tag (avoid broad `modelica` on value claims):

| Claim tags | Use for | Bound gates |
|---|---|---|
| `modelica-source`, `model-hygiene`, `parameter-provenance` | Declarations, units, descriptions | `modelica.source_hygiene` (`modelica-source` also binds `claims_addressable`) |
| `claim-coverage`, `model-drift` | Claim variables still exist | `modelica.claims_addressable` |
| `simulation-result`, `steady-state`, `dynamic-response`, `transient` | Recorded run validity / settling | `modelica.solution_valid` (`simulation-result` also binds `result_claim`, `simulates`) |
| `result-extraction` | Number read off a run | `modelica.result_claim`, `modelica.solution_valid` |
| `cross-representation`, `model-agreement`, `mirror-agreement` | Model vs independent mirror | `modelica.mirror_agrees`, `modelica.solution_valid` |
| `equation-balance`, `model-structure` | Equations == unknowns | `modelica.checks` (`model-structure` also binds `compiles`) |
| `model-compiles` / `simulation-runs` | Builds / simulates under `omc` | `modelica.compiles` / `modelica.simulates` |

## Where to look next

- `references/guide.md` — tier-0/tier-2 split, negative controls, MSL install caveat,
  prerequisite rationale, and DAE physics.
- `selftest/baseline.json` — complete annotated projection with `_notes` per key.
- `references/installing.md` — installing `omc`, pinned versions, MSL, and smoke test.
- `references/driving-omc.md` — `.mos` scripting API and exact scripts the gates generate.
- `references/result-formats.md` — CSV/`.mat` format, duplicate event times, recording runs.
- `references/failure-modes.md` — failure catalogue, terminal symptoms, and gate verdicts.
- `lenses.md` — adversarial review dimensions for equation-based modelling.
