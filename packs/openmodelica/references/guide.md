# openmodelica — reference guide

Deep reference for the `openmodelica` pack: split tier-0/tier-2 architecture, negative
controls, library loading caveats, prerequisites rationale, and DAE physics.

## Tier-0 / tier-2 architecture

Modelica is an acausal, equation-based language for multi-domain physical models
(thermal, fluid, mechanical, electrical, and control in one system of relations rather
than assignments). This pack is therefore a **general modelling capability** rather than
a single physical domain — and the textbook pattern for `docs/EXTENSION_PROTOCOL.md`: a
heavy tier-2 solver (`omc`) wrapped so it degrades to BLOCKED visibly when absent, backed
by a tier-0 stdlib half that catches most real defects on every edit.

The tier-0 result gates (`solution_valid`, `result_claim`, `mirror_agrees`) read recorded
result *files*, not live simulations: record a run once on a machine that has
OpenModelica, commit the CSV, and gate claims against it everywhere else.
`modelica.solution_valid` is what stops a committed CSV from becoming a lie.

## Negative controls (`selftest/bad_modelica.py` and `assets/bad/`)

| Gate | Known-bad control |
|---|---|
| `modelica.source_hygiene` | `stripped_declarations`: pack's `.mo` with descriptions deleted and `unit=` renamed to `displayUnit` |
| `modelica.claims_addressable` | `renamed_variable`: one claim still names the pre-rename spelling |
| `modelica.solution_valid` | `run_truncated`: run cut at half its `stopTime` (second fixture `nan_injected`: one `NaN` cell) |
| `modelica.result_claim` | `claim_exceeded`: claimed column shifted past its own limit |
| `modelica.mirror_agrees` | `mirror_drifted`: mirror offset just past tolerance |
| `modelica.checks` | `assets/bad/UnbalancedTank.mo`: one unknown too many |
| `modelica.compiles` | `assets/bad/WillNotCompile.mo`: call to an undefined function |
| `modelica.simulates` | `assets/bad/AssertFires.mo`: assert firing at 3% of `stopTime` |

### `modelica.solution_valid` as the broad validity guard

`modelica.solution_valid` binds broadly on purpose (`modelica`, `simulation-result`,
`result-extraction`, `cross-representation`, `model-agreement`, `mirror-agreement`,
`steady-state`, `dynamic-response`, `transient`, `equation-model`). When it trips, every
number extracted from that run is untrustworthy, so dragging the whole domain down is the
correct behaviour.

### Tier-2 `omc` and Modelica Standard Library caveat

The three tier-2 gates (`checks`, `compiles`, `simulates`) SKIP wherever `omc` is absent,
and their claims resolve BLOCKED. Their fixtures are real `.mo` files that `omc`
genuinely rejects, so those controls fire wherever `omc` is installed
(`references/installing.md`).

They also SKIP when a library named in `modelica_load_libraries` fails to load: `omc` is
present, the library is not, so nothing was learned about the model. **This pack's
selftest cannot tell you whether a library is installed.** Its fixtures load no library
on purpose so the controls fire on a bare `omc` — including the `-minimal` docker image
which ships no Modelica Standard Library. See `references/installing.md` for the one-time
MSL install and check.

### Prerequisites rationale

`modelica.solution_valid` is the prerequisite (`needs`) of `modelica.result_claim` and
`modelica.mirror_agrees` (all tier 0): a value read off a run that stopped early,
diverged, or never initialised means nothing. `modelica.compiles` is the prerequisite of
`modelica.simulates` (both tier 2): nothing simulates without compiling. Below a failed
guard the dependent is not run and reads Skipped naming the guard.

There is intentionally no edge from `result_claim` to `simulates` (a tier-0 gate cannot
wait on a tier-2 gate; the registry refuses tier inversions) and none from `compiles` to
`checks` (`compiles`'s own control fails `checkModel` too).

## Claim bindings and unit discipline

- **`modelica_sources` expects package roots, not single files:** the scanner resolves
  `tank.T` by finding what `tank` is an instance of, and cannot resolve a class from a
  file it was never shown. Paths resolve against the project root; a directory containing
  `package.mo` yields its whole tree with `package.mo` first.
- **Claim acceptance binding:** When a claim in the ledger already carries an acceptance
  condition, a `modelica_claim_variables` entry needs only
  `{"claim": "C4", "variable": "tank.T", "reducer": "max"}` so the limit lives in one
  place. Supply `comparator` and `limit` in the binding only when no claim exists yet.
- **No unit conversion:** The pack compares the result column directly against the
  claim's limit, so both must already be in the same SI absolute unit (`K`, `Pa` abs,
  `rad`, `s`). A Celsius value in a kelvin slot is `273.15` out and looks plausible; a
  gauge pressure in an absolute slot is 1 atm out and looks plausible. Declare genuinely
  dimensionless parameters as `Real x(unit = "1")`, not a bare `Real`.

## The physics, in one paragraph

Modelica models are differential-algebraic systems. You write relations —
`C*der(T) = Q - qLoss`, `qLoss = UA*(T - T_amb)` — and the tool decides what solves for
what. The system is solvable only when the number of equations equals the number of
unknowns, which is why `checkModel`'s one-line balance report is the single most valuable
structural check in the language and why an extra declared-but-unconstrained variable is
the classic defect. From there the tool flattens the hierarchy, eliminates aliases,
reduces the index where a constraint forced it above 1, matches equations to variables,
tears the algebraic loops, generates C, compiles it and integrates with a variable-step
stiff solver (DASSL by default). A sane result has the right order of magnitude,
conserves what it should conserve, and does not depend on the tolerance. Check all three.
