# thermal-analytic

Closed-form heat transfer and solar collection for solar thermal, electronics cooling,
heated enclosures, insulation, and sealed fanless handheld skins. Eleven tier-0 gates,
pure Python stdlib (**zero tools or packages required**), each running in under a
millisecond.

## Gates

| Gate | Tier | Basis | Settles (limit source) |
|---|---|---|---|
| `thermal.conduction` | 0 | sourced | Wall/enclosure U-value, W/m²K, incl. framing (`wall_u_limit_w_m2k`) |
| `thermal.convection` | 0 | sourced | Natural/forced `h`, W/m²K, + Ra/Re check (`h_required_w_m2k`) |
| `thermal.h_agreement` | 0 | model-only | Drift: `body_h_w_m2k` vs correlation (`h_agreement_tol`, default `0.10`) |
| `thermal.radiation` | 0 | sourced | Grey-body net radiant exchange, W, + `h_rad` (`rad_limit_w`, `rad_sense`) |
| `thermal.fin_efficiency` | 0 | sourced | Fin effectiveness (`fin_effectiveness_min`, default `2.0`) |
| `thermal.steady_state_temp` | 0 | sourced | Component temp, °C, from network (`temp_limit_c`) |
| `thermal.time_constant` | 0 | sourced | Biot licence (`biot_limit` `0.1`) + optional `tau` (`time_constant_limit_s`) |
| `solar.collector_output` | 0 | sourced | Flat-plate useful heat, W (`collector_output_min_w`) |
| `solar.stagnation` | 0 | sourced | No-flow absorber stagnation temp, °C (`stagnation_limit_c`) |
| `solar.irradiance` | 0 | sourced | Clear-sky POA irradiance, W/m² (`design_irradiance_min_w_m2`) |
| `thermal.skin_temperature` | 0 | sourced | Sealed handheld avg skin temp, °C (**claim** `average-skin-temperature`) |

No `needs` edges yet (`thermal.time_constant` binds broadly as the lumped-capacitance
policeman; Bi > 0.1 invalidates single-node results). Site view: `collector_curve`
(Hottel-Whillier output and stagnation crossing vs `T_inlet - T_ambient`).

## What this pack CANNOT settle

- **Multi-dimensional or transient conduction** beyond one lumped body (`Bi <= 0.1`).
- **Flow fields, ducts, plenums, two-stream heat exchangers, or pressure drop** (no
  recirculation, fan curves, impingement, or inlet re-ingestion).
- **Phase change or humidity** (condensation, boiling, freezing, dew point).
- **Real weather, annual yield, shading, or photovoltaics.** `solar.irradiance` is
  unobstructed clear-sky geometry only; clock-time-to-`solar_hour` is outside this pack.
- **Contact resistance from first principles, thermal stress/CTE, or non-grey/spectral
  radiation** (participating media, selective coatings).
- **Most duplicate-number agreement** beyond `thermal.h_agreement` (`body_h_w_m2k` vs
  convection correlation); `fin_h_w_m2k`, `surface_c`, sink `1/(h*A)`, and
  `irradiance_w_m2` are coupled by hand.
- **Temperature-varying `collector_ul_w_m2k`** (`solar.stagnation` errs conservatively hot).
- **Handheld peak skin temperature, vented/fan/pocketed shells, internal cell/junction
  transients or single-fault heating.** `thermal.skin_temperature` gives uncovered
  still-air **average** only; settle the peak via `claim physical` or a solver.
- **Charger temperature cutoffs.** Use `pcb-kicad`'s `pcb.charge_temperature` (and take
  linear charger `i_max_a` from `pcb.charge_limits`).

## Units, frames, projection keys, and claim tags

**SI throughout.** `*_c` keys are °C (kelvin internally); `m²·K/W` is per-area wall
resistance vs `K/W` absolute path resistance. Keep ambients separate: `ambient_c`
(enclosure/local air), `collector_ambient_c` (outdoor), `shell_ambient_c` (handheld room,
e.g. `25` for IEC 62368-1 TS1). Solar frames: `solar_hour` = solar time (noon on
meridian), `surface_azimuth_deg` = 0 south / +90 west / -90 east (180 north in S.
hemisphere), `latitude_deg` = north positive. Cold horizontal plates auto-swap
`horizontal_plate_hot_up`/`_hot_down`.

**`char_length_m` depends on geometry** (wrong rule scales Rayleigh by `L³`):

| Geometry | `char_length_m` |
|---|---|
| `vertical_plate` / `flat_plate` (forced) | plate height / streamwise length along flow |
| `horizontal_plate_hot_up` / `_hot_down` | **area / perimeter** (`a/4` for square of side `a`) |
| `horizontal_cylinder` / `cylinder_cross_flow` | diameter |
| Lumped body (Biot) | `body_volume_m3 / body_area_m2` |

**Projection keys** (missing physical keys skip and name the key; see `selftest/baseline.json`):

| Family | Exact keys |
|---|---|
| Conduction | `wall_layers` (supports `parallel` framing), `wall_area_m2`, `surface_film_r_m2k_w`, `wall_u_limit_w_m2k` |
| Convection | `convection_mode`, `convection_geometry`, `char_length_m`, `velocity_m_s`, `fluid`, `surface_c`, `ambient_c`, `h_required_w_m2k` |
| Radiation | `rad_surface_c`, `rad_surround_c`, `rad_area_m2`, `emissivity`, `emissivity_surround`, `view_factor`, `rad_sense`, `rad_limit_w` |
| Fin | `fin_k_w_mk`, `fin_thickness_m`, `fin_length_m`, `fin_width_m`, `fin_h_w_m2k`, `fin_effectiveness_min` |
| Steady & lumped | `power_w`, `resistance_path_k_w`, `temp_limit_c`; `body_volume_m3`, `body_area_m2`, `body_density_kg_m3`, `body_cp_j_kgk`, `body_k_w_mk`, `body_h_w_m2k`, `biot_limit`, `time_constant_limit_s`, `h_agreement_tol` |
| Solar | `collector_area_m2`, `collector_fr`, `collector_tau_alpha`, `collector_ul_w_m2k`, `irradiance_w_m2`, `collector_inlet_c`, `collector_ambient_c`, `collector_output_min_w`, `stagnation_limit_c`; `latitude_deg`, `day_of_year`, `solar_hour`, `surface_tilt_deg`, `surface_azimuth_deg`, `ground_albedo`, `clearness_number`, `design_irradiance_min_w_m2` |
| Handheld skin | `shell_area_m2`, `shell_length_m`, `shell_emissivity`, `shell_covered_fraction`, `shell_cooling`, `shell_ambient_c`, `heat_sources` |

**Limit & claim-tag rules:** The first 10 gates read parameter limits; `thermal.skin_temperature`
reads `ctx.acceptance` — write the claim with `quantity: "average skin temperature"`,
comparator `<=` or `<`, `units: "degC"`, and tag `average-skin-temperature` (keep peak
touch claims on separate tags). Tag handheld charger-junction claims `cooling` alone
unless `body_*` keys are supplied (otherwise `thermal.time_constant` also binds
`component-temperature`/`steady-state-temperature` and skips).

| Claim tags | Bound gates |
|---|---|
| `conduction`, `u-value`, `insulation`, `envelope` | `thermal.conduction` |
| `convection`, `heat-transfer-coefficient`, `airflow` | `thermal.convection` (+ `thermal.h_agreement` on first two) |
| `radiation`, `emissivity`, `radiative-loss` | `thermal.radiation` |
| `fin`, `heatsink`, `fin-effectiveness`, `extended-surface` | `thermal.fin_efficiency` |
| `cooling` / `steady-state-temperature`, `component-temperature` | `thermal.steady_state_temp` (+ `thermal.time_constant` on latter two) |
| `transient`, `time-constant`, `thermal-response`, `lumped-capacitance` | `thermal.time_constant` (+ `thermal.h_agreement` on `thermal-response`) |
| `cross-representation` | `thermal.h_agreement` |
| `solar-thermal`, `collector-output`, `useful-heat` / `collector-stagnation`, `stagnation-temperature`, `material-limit` | `solar.collector_output` / `solar.stagnation` (`solar-thermal` binds both) |
| `irradiance`, `solar-resource`, `siting`, `orientation` | `solar.irradiance` |
| `average-skin-temperature` | `thermal.skin_temperature` |

## Where to look next

- `references/guide.md` — controls, honest gaps, unreconciled pairs, `collector_curve`, physics, failure modes.
- `selftest/baseline.json` — annotated passing projection (`scaffold/reference_params.py` wraps it).
- `references/materials.md` — conductivity, density, specific heat, emissivity.
- `references/correlations.md` — correlations and valid Ra/Re bands.
- `references/collector-example.md` — flat-plate collector worked end to end.
- `references/solar-model.md` — clear-sky model, error band, solar-time conversion.
- `references/handheld.md` — handheld skin model, linear-stage worst corner, IEC 62368-1 TS1.
- `references/limits.md` — what closed form cannot answer and tier-2 tools to reach for.
- `lenses.md` / `sourcing.md` — adversarial review lenses and procurable thermal parts.
