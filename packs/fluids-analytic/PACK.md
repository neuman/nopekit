# fluids-analytic

Closed-form hydrostatics, initial stability, external drag, and internal pipe flow. Seven
tier-0 gates, pure Python stdlib (**zero tools or packages required**), each running in
under a millisecond. Settle everything here and let the design stop moving before
installing a CFD solver.

## Gates

| Gate | Tier | Basis | Settles (limit source) |
|---|---|---|---|
| `fluid.buoyancy` | 0 | sourced | Displaced / watertight volume fraction (`max_volume_fraction`, default `0.90`) |
| `fluid.freeboard` | 0 | sourced | Deck edge above waterline, m (`min_freeboard_m`, else 15% of `hull_depth_m`) |
| `fluid.metacentric` | 0 | sourced | Initial transverse `GM = BM − BG`, m (`min_gm_m`, else 5% of `waterline_beam_m`) |
| `fluid.righting_arm` | 0 | sourced | Small-angle `GZ` at `heel_angle_deg <= 10`, m (`min_righting_arm_m`, else `heeling_moment_nm`, else 1% of beam) |
| `fluid.drag` | 0 | sourced | Submerged form drag force, N (`max_drag_force_n` / `thrust_available_n`) |
| `fluid.pipe_pressure_drop` | 0 | sourced | Single-line Darcy-Weisbach + minor Δp, Pa (`max_pressure_drop_pa`, else `ρ·g·(available_head_m − static_lift_m)`) |
| `fluid.flow_regime` | 0 | sourced | Guard: internal Re out of 2300–4000 gap, external Re in `Cd` band, `ε/D <= 0.05`, `f` in `0.008–0.08` |

**Prerequisites (`needs`):** `fluid.flow_regime` guards `fluid.drag` and
`fluid.pipe_pressure_drop` (dependents skip if it fails). Hydrostatics gates have no
prerequisite.

**Site view:** `righting_arm_curve` plots `GZ = GM·sin(θ)` from upright to 10°
(`SMALL_ANGLE_MAX_DEG`) with the resolved limit line and design heel marked.

## What this pack CANNOT settle

- **Planing.** Hydrostatic only; past Froude number ~0.4 dynamic lift changes waterline
  and draft.
- **Wave-making resistance.** `fluid.drag` is submerged form drag only; surface-piercing
  wave drag near hull speed is omitted.
- **Free-surface effects.** Slack fuel/bilge tanks subtract `i/V` from GM (`lenses.md`).
- **Dynamic stability.** Static GM and small-angle GZ only — no roll resonance, righting
  energy, or gust knockdown.
- **Trim and longitudinal stability.** Everything is **transverse** and assumes a level
  hull (`T = V/Awp`, no LCG/LCB balance or longitudinal GM); trim lowers actual freeboard.
- **Pump duty point.** Takes supplied head as given at this flow; does not intersect a
  falling pump curve with the system curve.
- **Pipe networks.** Single bore, length, and `ΣK` only — no branches, manifolds, or
  loops.
- **Slamming, sloshing, vortex shedding, yaw at speed, cavitation, water hammer,
  two-phase, or compressible flow** (`references/what_this_pack_cannot_tell_you.md`).
- **Seaworthiness or commissioning.** Passing means closed-form arithmetic holds at one
  loading condition, at rest, in still water.

## Units, frames, projection keys, and claim tags

**Unprefixed SI only:** `m`, `kg`, `s`, `m²`, `m³`, `m⁴`, `kg/m³`, `Pa`, `N`, `N·m`;
angles in `deg` at the parameter interface.
- `pipe_roughness_m` is in **metres** (drawn plastic `1.5e-6`, not `0.0015`).
- State viscosity explicitly as `kinematic_viscosity_m2_s` (`ν`) or
  `dynamic_viscosity_pa_s` (`μ`).
- Measure `kg_m`, `kb_m`, `draft_m`, and `hull_depth_m` from one **common vertical datum**
  (keel / lowest point).
- `available_head_m` (`pump_head_m`) is **supply**; `static_lift_m` is **demand**
  (positive upward, subtracted before comparison).
- `Cd` table uses **frontal** area (`frontal_area_m2`), except `cube_edge_on` (uses plain
  face `a²`).
- `heel_angle_deg` has **no default**; state `<= 10` or `fluid.righting_arm` skips.
- `fluid.pipe_pressure_drop` never reads free-stream `flow_velocity_m_s`; pass
  `flow_rate_m3_s` or `pipe_velocity_m_s`.

| Subsystem | Exact primary projection keys (`selftest/baseline.json` lists `_aliases`) |
|---|---|
| Fluid properties | `fluid_density_kg_m3`, `kinematic_viscosity_m2_s` (or `dynamic_viscosity_pa_s`) |
| Hydrostatics & stability | `mass_total_kg`, `hull_volume_m3`, `hull_depth_m`, `waterline_length_m`, `waterline_beam_m`, `waterplane_area_m2`, `waterplane_inertia_m4`, `kb_m`, `kg_m`, `heel_angle_deg`, `heeling_moment_nm`, `max_volume_fraction`, `min_freeboard_m`, `min_gm_m`, `min_righting_arm_m` |
| External drag | `flow_velocity_m_s`, `drag_shape_class` (or `cd`), `diameter_m`, `frontal_area_m2`, `max_drag_force_n` (or `thrust_available_n`) |
| Pipe flow | `pipe_diameter_m`, `pipe_length_m`, `pipe_roughness_m`, `flow_rate_m3_s` (or `pipe_velocity_m_s`), `minor_loss_k_total`, `available_head_m`, `static_lift_m`, `max_pressure_drop_pa` |

| Claim tags | Bound gates |
|---|---|
| `buoyancy`, `flotation`, `displacement` | `fluid.buoyancy` |
| `freeboard`, `reserve-buoyancy` | `fluid.freeboard` |
| `stability`, `metacentric-height` | `fluid.metacentric` |
| `righting-arm`, `stability-margin` | `fluid.righting_arm` |
| `drag`, `resistance` | `fluid.drag`, `fluid.flow_regime` |
| `pressure-drop`, `head-loss`, `pipe-flow` | `fluid.pipe_pressure_drop`, `fluid.flow_regime` |
| `flow-regime` | `fluid.flow_regime` |

## Where to look next

- `references/guide.md` — flow-regime guard details, derived controls, `righting_arm_curve`
  contract, unit pitfalls, physics summary, and common failure modes.
- `selftest/baseline.json` — annotated passing projection and `_aliases`.
- `references/drag_coefficients.md` — `Cd` table with valid Reynolds bands.
- `references/pipe_roughness.md` — absolute roughness by material, ageing, and fitting K-factors.
- `references/worked_hull.md` — complete hull and pipe line run through all seven gates.
- `references/what_this_pack_cannot_tell_you.md` — omissions paired with higher-tier tools.
- `lenses.md` / `sourcing.md` — adversarial review lenses and procurement constraints.
