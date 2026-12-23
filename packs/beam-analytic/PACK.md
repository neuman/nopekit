# beam-analytic

Closed-form structural screening for **prismatic, linear-elastic, statically loaded**
members in a principal plane. Eight tier-0 gates, pure Python stdlib (**zero tools or
packages required**), running in microseconds. Run this before FEA: utilisation 0.05 or
1.4 settles the question without a solver; FEA is for the band between and the geometry
these formulae cannot see.

## Gates

| Gate | Tier | Basis | Settles |
|---|---|---|---|
| `beam.input_sanity` | 0 | model-only | Refuses negative loads and out-of-band units (modulus, stress, span) |
| `beam.model_validity` | 0 | sourced | Euler-Bernoulli guard: `L/h >= 5` and omitted shear deflection `<= 10%` |
| `beam.deflection` | 0 | sourced | Max deflection `delta` (mm) vs `deflection_limit_mm` (skips if absent) |
| `beam.deflection_ratio` | 0 | sourced | Span/deflection `L/delta` vs `deflection_ratio_limit` (default 180, disclosed) |
| `beam.bending_stress` | 0 | sourced | Nominal bending utilisation vs `yield / safety_factor` |
| `beam.shear_stress` | 0 | sourced | Transverse shear utilisation vs `shear allowable / safety_factor` |
| `beam.buckling` | 0 | sourced | Euler/Johnson column utilisation on `I_min` vs `P_cr / safety_factor` |
| `beam.bearing` | 0 | sourced | Bolt-hole bearing utilisation on `n * d * t` vs `yield / safety_factor` |

**Prerequisites (`needs`):** `beam.input_sanity` guards `beam.model_validity`,
`beam.shear_stress`, and `beam.bearing`; `beam.model_validity` guards `beam.deflection`,
`beam.deflection_ratio`, `beam.bending_stress`, and `beam.buckling`. Below a failed
guard dependents skip and name the guard.

**Site view:** `deflection_curve` sweeps deflection across the driving section dimension
(depth, diameter, or span; override via `deflection_sweep_param`) against the limit line.

## What this pack CANNOT settle

- **Geometry and stress concentrations.** Reads projection scalars only; every stress is
  **nominal** (no holes, fillets, notches, steps, keyways, or layer boundaries).
- **Fatigue.** Static only; cyclic loading and endurance limits are not covered.
- **Combined or off-axis loading.** Single-axis bending only — no biaxial bending,
  torsion, bending+axial interaction, lateral-torsional buckling, or local wall buckling.
- **Large deflections.** Small-deflection theory; drifts optimistic past ~10% of span.
- **Non-prismatic, curved, built-up, wide-flange (shear lag), or composite/laminate**
  members. Strength/stiffness are isotropic except `E/G` in `beam.model_validity`.
- **Full joint design.** `beam.bearing` checks hole bearing only — not shear-out,
  tear-out, net-section tension, bolt shear, thread stripping, preload, prying, or load
  sharing.
- **Material certification.** Ships an order-of-magnitude table (flagged in every verdict
  that uses it); not a mill cert or coupon test.
- **Real load magnitudes.** `beam.input_sanity` checks sign and modulus/stress unit
  bands, not whether rated load, impact factor, or duty cycle are real (N vs kN is
  indistinguishable on load alone).
- **Shear failure in solid metal.** Inside `L/h >= 5`, shear cannot govern solid metal;
  `beam.shear_stress` binds only on wood, thin webs, bond lines, or print layers.
- **Column bow or eccentricity.** `beam.buckling` assumes straight concentric loading;
  real columns lose ~10-25% capacity.

## Units, projection keys, and claim tags

**Units:** **mm, N, MPa (N/mm²), mm⁴, degrees.** No conversions (`P*L³/(E*I)` is mm
directly). **All loads are positive magnitudes** (`load_n`, `axial_load_n` compression,
`bearing_load_n`); negative values fail `beam.input_sanity`. `height_mm` is depth in the
bending direction; `load_n` is total load (`W = w*L` for `*_udl`); `span_mm` is free
span. For explicit `I_mm4` sections, `beam.buckling` skips unless `i_min_mm4` is stated.

| Category | Exact keys |
|---|---|
| Required physical (skip if absent) | `span_mm`, `load_n`, `section` (`rect` with `width_mm`+`height_mm` \| `circle` with `dia_mm` \| `tube` with `dia_mm`+`wall_mm`) or `I_mm4`+`area_mm2`+`c_mm`, `modulus_mpa` \| `material`, `yield_mpa` \| `material`, `deflection_limit_mm`, `axial_load_n`, `column_length_mm`, `column_k` \| `column_end_condition`, `bolt_dia_mm`, `plate_thickness_mm`, `bearing_load_n` |
| Policy (disclosed defaults) | `safety_factor` (`2.0`), `deflection_ratio_limit` (`180`), `beam_case` (`cantilever_end`), `n_bolts` (`1`), `min_slenderness` (`5.0`), `max_shear_deflection_fraction` (`0.10`), `poisson` (`0.33` or material row) |
| Optional (stop assumptions) | `e_over_g` \| `shear_modulus_mpa` (else isotropic), `alpha_shear` \| `shear_area_mm2` (else `1.2`), `i_min_mm4` (explicit section buckling) |
| `beam_case` values | `cantilever_end`, `cantilever_udl`, `simply_supported_centre`, `simply_supported_udl`, `fixed_fixed_centre`, `fixed_fixed_udl`, `propped_cantilever_udl` (+ aliases) |

Tag each claim with the **narrowest** matching tag (`model-validity` and `input_sanity`
bind broadly on purpose):

| Claim tag | Asserts | Bound gates |
|---|---|---|
| `deflection` | Sag in mm or span fraction | `beam.deflection`, `beam.deflection_ratio` |
| `serviceability` | Visible/acceptable sag | `beam.deflection_ratio` |
| `stiffness` | Member stiffness | `beam.deflection`, `beam.deflection_ratio`, `beam.model_validity`, `beam.input_sanity` |
| `stress` | Normal bending stress | `beam.bending_stress` |
| `shear` | Transverse shear stress | `beam.shear_stress` |
| `strength` | Does not break under load | `beam.bending_stress`, `beam.shear_stress`, `beam.model_validity`, `beam.input_sanity` |
| `buckling` | Critical column load | `beam.buckling` |
| `stability` | Column stability | `beam.buckling`, `beam.input_sanity` |
| `joint` / `fastener` | Bolt/hole bearing | `beam.bearing` (+ `beam.input_sanity` on `fastener`) |
| `model-validity` | Beam theory applies | `beam.model_validity`, `beam.input_sanity` |
| `structural` | Broad structural adequacy | Every gate in the pack |

## Where to look next

- `references/guide.md` — `beam.model_validity` shear-deflection theory, negative-control
  fixtures, `deflection_curve` view contract, physics intuition, and failure modes.
- `selftest/baseline.json` — complete annotated projection CI passes all eight gates on.
- `references/formulae.md` — coefficients, shear crossover tables, column eccentricity.
- `references/materials.md` — material table, printed-polymer derating, `e_over_g` column.
- `references/when_to_use_fea.md` — decision rule for leaving closed form for FEA.
- `lenses.md` — seven adversarial review dimensions to run before building.
- `sourcing.md` — stock sizes, mill certs, and non-physics procurement constraints.
