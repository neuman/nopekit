# fluids-analytic — reference guide

Deep reference for the `fluids-analytic` pack: gate mechanics, `fluid.flow_regime` guard
logic, negative-control design, the `righting_arm_curve` view, physical magnitudes, and
common failure modes.

## Gate mechanics, controls, and prerequisites

### Known-bad controls (`selftest/bad_hydrostatics.py`, `selftest/bad_flow.py`)

Every fixture solves for the value that misses, by 1.15×, the acceptance
`selftest/baseline.json` states — never a hardcoded literal that happens to exceed the
limit shipped today. A control calibrated to a typed number stops being a control the
moment someone relaxes the threshold, and nothing says so.

| Gate | Known-bad fixture | Perturbation |
|---|---|---|
| `fluid.buoyancy` | `overloaded` | loaded to 1.15× the allowed volume fraction |
| `fluid.freeboard` | `low_deck_edge` | gunwale dropped to 1/1.15 of the minimum |
| `fluid.metacentric` | `top_heavy` | `kg_m` raised until GM is 1/1.15 of the minimum |
| `fluid.righting_arm` | `masthead_load` | `kg_m` raised until GZ misses an **unchanged** demand |
| `fluid.drag` | `oversped` | 3× speed (~9× drag force) |
| `fluid.pipe_pressure_drop` | `pinched_bore` | 60% of the bore at the same flow |
| `fluid.flow_regime` | `transitional_line` | flow turned down into the 2300–4000 transition gap |

### `fluid.flow_regime` and prerequisites

`fluid.flow_regime` is the one gate here bound broadly, to every flow claim. It measures
no design quantity; it decides whether the other gates' numbers mean anything, the way a
slenderness check polices beam theory. When it trips, treat every other flow verdict in
the sweep as unproven. It checks three things:

1. The internal Reynolds number against the **2300–4000 transition gap**.
2. The external Reynolds number against the band its tabulated `Cd` was measured over.
3. On the roughness side, `ε/D` against the **0.05 ceiling** of the Moody chart, plus the
   resulting turbulent Darcy friction factor `f` against the **0.008–0.08** band a
   friction factor cannot physically leave.

Because it binds broadly, its *ability to reach a verdict* matters as much as its
verdict: an external-only project (a strut, a float, a hull with no piping) gets a
**valid** from it, not a skip.

`fluid.flow_regime` is the prerequisite (`needs`) of `fluid.drag` and
`fluid.pipe_pressure_drop`: outside their fitted bands the correlations still return a
confident number. Below it failing they are not run; their claims read Skipped,
`prerequisite failed: fluid.flow_regime`. The hydrostatics gates (`buoyancy`,
`freeboard`, `metacentric`, `righting_arm`) have no prerequisite: flow regime does not
guard them, and one hydrostatic analysis failing does not make another meaningless.

## Site view (`righting_arm_curve`)

| View | Kind | Payload | Addressed by |
|---|---|---|---|
| `righting_arm_curve` | `chart` | GZ from upright to the small-angle ceiling, with the required arm as the limit line and the design heel marked | series key `gz`, or an x value |

Stability is a question about a curve and `fluid.righting_arm` answers it at one angle.
GZ climbs with heel here, so a hull that clears its demand at 8° may be under it at 4°,
and a verdict about 8° says nothing at all about 4°.

- **Capped at `SMALL_ANGLE_MAX_DEG` (10°), stated in `meta.validity`.** `GZ = GM·sin(θ)`
  is the initial slope of the real righting-arm curve; past 10° the immersed shape has
  moved, the deck edge may be in the water, and closed form over-predicts. The gate SKIPS
  there; drawing the chart to 40° would commit the same lie more persuasively. Past 10°
  you need a tier-2 hydrostatic GZ curve at each angle.
- **Shared limit resolution.** Resolves `min_righting_arm_m`, else the arm demanded by
  `heeling_moment_nm`, else 1% of beam — matching the gate. With none of the three, no
  chart is drawn.
- **Disclosed approximations.** Any fallback that produced GM (wall-sided draft,
  rectangular waterplane — which is OPTIMISTIC for a finer hull) rides in
  `meta.approximations`.
- **Design point marker.** Marked only when the model states a heel inside the 10°
  ceiling (cases where `fluid.righting_arm` skips get no marker).

No gate in this pack emits locators: buoyancy, freeboard, GM, and GZ are whole-body
properties and this pack never sees geometry it could point at.

## Units and frames details

- **Roughness in millimetres.** Every published pipe-roughness table is in mm or feet;
  this pack wants `pipe_roughness_m` in **metres** (drawn plastic is `1.5e-6`, not
  `0.0015`). A 1000× slip shifts `f` by ~3× and looks normal.
- **Dynamic vs kinematic viscosity.** `ν` (`m²/s`) and `μ` (`Pa·s`) differ by `ρ` (~1000×
  for water). State which you mean via `kinematic_viscosity_m2_s` or
  `dynamic_viscosity_pa_s`.
- **Vertical datum.** `kg_m`, `kb_m`, `draft_m`, and `hull_depth_m` must all share one
  datum (the keel / lowest point). Mixing datums produces a confidently positive GM for a
  boat about to roll over.
- **Head supply vs demand.** `available_head_m` / `pump_head_m` is supply (`ρ·g·h`
  becomes friction allowance). `static_lift_m` / `elevation_head_m` / `static_head_m` is
  elevation lifted (demand, positive upward, negative downhill), subtracted before
  comparison. Stating only a lift skips. Reading 5 m of lift backwards invents 49 kPa of
  non-existent allowance.
- **Reference area.** Every `Cd` in this pack's table is referenced to **frontal** area
  except `cube_edge_on`, which is referenced to the cube's plain face `a²` (not the
  `√2·a²` presented when yawed — using `√2·a²` overstates drag by 41%). Automotive and
  aerofoil sources often use planform or wetted area; mixing references is a silent
  factor-of-several error.
- **Heel angle.** No default: `GZ` is a function of heel, so defaulting to 10° would sit
  on the small-angle ceiling (maximum arm). State `heel_angle_deg <= 10` or
  `fluid.righting_arm` skips.

## The physics in one paragraph

A floating body displaces its own mass of fluid (`V = m/ρ`), so the useful question is
what fraction of watertight volume that consumes. Tilt it and the centre of buoyancy
shifts sideways by roughly `(I_waterplane/V)·θ`, putting the metacentre at `BM = I/V`
above the centre of buoyancy; the body is upright-stable if `GM = BM − BG > 0`, with
righting arm `GZ ≈ GM·sin θ` while small-angle theory holds. Push a body through fluid
and it feels `½ρv²·Cd·A`, where `Cd` is a function of `Re = vL/ν`, not a shape constant.
Push fluid through a pipe and it loses `(f·L/D + ΣK)·½ρv²`, where `f = 64/Re` in laminar
flow and the Colebrook-White root in turbulent flow.

Sanity anchors: fresh water `998 kg/m³`, sea water `1025 kg/m³`; water `ν` at 20 °C is
`1.0e-6 m²/s`; turbulent `f` lies in `0.01–0.08` (`fluid.flow_regime` refuses outside
`0.008–0.08`); `ε/D > 0.05` is off the Moody chart and refused; a GM of tens of metres
means `waterplane_inertia_m4` is in the wrong units.

## Common failure modes

- **No acceptance threshold.** `fluid.drag` computes drag and skips, naming the key to
  add; a measurement without a limit settles nothing.
- **`Cd` quoted outside its Re band.** `[skip] fluid.drag : Cd 0.47 for 'sphere' is
  tabulated for Re 1.0e3-2.0e5 and this flow is at Re 3.0e6`. Refusing to extrapolate `Cd`
  across drag crisis prevents the domain's commonest silent error.
- **Flow in the 2300–4000 transition band.** `[FAIL] fluid.flow_regime` — Darcy-Weisbach
  still returns a number there, off by up to 2×.
- **Small-angle stability asked at > 10°.** `fluid.righting_arm` skips; needs a tier-2 GZ
  curve.
- **Quantity from the wrong subsystem.** `fluid.pipe_pressure_drop` refuses to read a
  free-stream/cruise velocity as bulk pipe velocity; it skips and names `flow_rate_m3_s`
  or `pipe_velocity_m_s`.
- **Approximation tags on marginal verdicts.** Watch for `[T=V/Awp, wall-sided]`,
  `[I=Awp*B^2/12, rectangular waterplane, OPTIMISTIC for a finer shape]`, and
  `[KB=T/2, box section]`; supply the real hull property whenever margin is tight.

## Accepted key aliases

Every quantity accepts several spellings; missing ones skip and name the accepted keys.
The full alias lists live at the top of `gates/_fluids_analytic.py` and `gates/flow.py`,
and in `selftest/baseline.json` (`_aliases`).
