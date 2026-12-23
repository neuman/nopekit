# thermal-analytic — reference guide

Deep reference for the `thermal-analytic` pack: gate mechanics, sealed controls, honest
gaps, the `collector_curve` view, physical magnitudes, and common failure modes.

## Gate mechanics, controls, and honest gaps

Fixtures live in `selftest/bad_thermal.py`, one function per gate, each changing one
physically meaningful quantity. Run `nopekit gate selftest` to verify all eleven fire.

| Gate | Fails its known-bad fixture because |
|---|---|
| `thermal.conduction` | the highest-resistance layer's `k` is raised until insulation is gone |
| `thermal.convection` | driving velocity (or driving dT) collapses |
| `thermal.h_agreement` | `body_h_w_m2k` is left stale after the flow changed |
| `thermal.radiation` | coating degrades in whichever direction `rad_sense` says hurts |
| `thermal.fin_efficiency` | fin is moulded in polymer and its ceiling drops under the floor |
| `thermal.steady_state_temp` | interface node goes dry, or a dry interface is inserted where none was named |
| `thermal.time_constant` | body is moulded in polymer and Bi passes the 0.1 licence |
| `solar.collector_output` | back insulation waterlogs and `U_L` rises |
| `solar.stagnation` | collector is *improved* — `U_L` falls and it stagnates hotter |
| `solar.irradiance` | array is mounted facing away from the sun |
| `thermal.skin_temperature` | pocket remake: the same electronics in the shell at half scale |

**Fixtures are sealed, and their severity is derived** — two properties, both needed.
*Sealed*: each fixture builds its projection from `selftest/baseline.json` and inherits
nothing from the host project, so an honest value in your model cannot defuse a control.
*Derived*: each computes its perturbation from **the limit the gate will compare
against**, read out of the baseline, and applies the worse of that and the physically
named fault. The named fault runs on the shipped baseline; on any other set of limits the
fixture escalates until the gate must refuse. A fixture holding a literal only ever
falsifies the thresholds the pack happened to ship with.

### Two honest gaps, stated rather than hidden

1. `thermal.time_constant` enforces Biot *and*, when `time_constant_limit_s` is
   projected, `tau` — and the shipped control attacks Biot only. It cannot do otherwise:
   `tau = rho*V*cp/(h*A_s)` does not contain the body's conductivity. If you lean on the
   tau limit, add a local fixture raising `body_h_w_m2k` until tau passes its ceiling.
   (When tau is the failing branch the verdict reports tau and its limit in seconds, not
   Biot.)
2. The clock-time-to-`solar_hour` conversion is deliberately outside this pack, so **no
   gate anywhere can catch a sign error in it** — and it is the most common silent error
   in solar geometry work. `references/solar-model.md` has the formula, its convention
   and three worked sites. Check it by hand.

Stagnation used to be a third entry here, as a second inequality inside
`solar.collector_output`. It is now its own gate, because the fixture that falsifies
output raises `U_L`, which makes stagnation *safer* — see `references/collector-example.md`
step 4.

### Two limit conventions and handheld tagging

The first ten gates read their limit from a parameter (`temp_limit_c`,
`wall_u_limit_w_m2k`, ...): they were written before a limit had a home in `claims/`, and
moving them is a migration of its own. `thermal.skin_temperature` reads its limit from
the claim it covers (`ctx.acceptance`), as a new gate must: write the claim with quantity
`average skin temperature`, comparator `<=` or `<`, units `degC`, and the tag
`average-skin-temperature`. Another side or other units is an error. A missing shell key
is a skip that names it, before the claim is read, so a project with no handheld never
reads errored. Its fixture hands the baseline's own claim `TH1` (`_claims`), never the
host's.

For a sealed, fanless handheld (controllers, remotes, keyboards, watches, sensor tags,
power banks, e-readers): `thermal.skin_temperature` computes the **average** skin
temperature over the uncovered shell in still air. Inside the range its biases were
measured in, they err hot: a PASS there is the conservative verdict, and a FAIL can be a
false fail. Some biases err cold outside that range or on a downward-facing surface. The
peak over a heat source (e.g. a 2 mm polymer wall spreads heat ~6 mm, so the skin over a
charger is much hotter than the average) stays a physical claim or a solver's
(`references/handheld.md`, `references/limits.md` section 9).

Write the peak touch claim apart from the average skin claim, with its own tags:
`average-skin-temperature` is the only tag the skin gate covers, so a peak claim never
reads Checked on an average. A charger-junction claim through `thermal.steady_state_temp`
must be tagged `cooling` alone, or state a lumped body: `thermal.time_constant` also
covers `component-temperature` and `steady-state-temperature`, and skips without the
`body_*` keys, so the claim would read Skipped.

### Unreconciled cross-representation pairs

`thermal.h_agreement` reconciles one pair — `body_h_w_m2k` against the convection
correlation — and that is the whole of method rule 6 here. Unreconciled pairs, each
silently breakable by a user:

- `fin_h_w_m2k` (usually a different fluid on a different surface, so agreement would be
  *wrong*, not merely unchecked);
- `surface_c` against `thermal.steady_state_temp`'s network;
- the sink node against `1/(h*A)`, whose area is nowhere in the projection;
- `irradiance_w_m2` against `solar.irradiance` for the same roof.

The baseline couples all of those by hand. `scaffold/reference_params.py` loads
`selftest/baseline.json` and exposes it as `PARAMS` — a view, not a second copy, so the
two cannot drift.

### Charger temperature cutoffs

This pack does not compute charger temperature cutoffs. `pcb-kicad`'s
`pcb.charge_temperature` does, off the board: the temperatures at which charging is still
allowed, at the tolerance corners of the comparator's trips, the NTC (its R/T table, else
its B equation) and every resistor in the network, against the cell's charge window, as
headroom in K. It counts a stop in the charger, in a protector or BMS that acts on the
charger, or in the pack, and skips a window set by firmware. It does not judge how well
the NTC follows the cell: settle that with `claim physical` at the window's edges. Take
the linear charger's `i_max_a` from `pcb.charge_limits`' detail line, the charger's
current at its worst corner, so a PROG change moves both verdicts.

### Prerequisites rationale

None yet, on purpose. `thermal.time_constant` holds the Biot check that guards lumped
capacitance, but it also fails on a time constant over `time_constant_limit_s` — a
measurement, which says nothing about the steady-state node — so making it
`thermal.steady_state_temp`'s prerequisite would hide that gate's number behind an
unrelated fail. The edge lands once the Biot half is its own evaluator.
`thermal.h_agreement` compares two representations rather than guarding one, and
`thermal.convection`'s own control (`fan_stopped`) fails it. `thermal.skin_temperature`
measures and guards nothing; Churchill-Chu has no Rayleigh band, and a film outside the
air table is its own refusal.

`thermal.time_constant` is the policeman: it is the only gate here bound broadly, and
deliberately. Biot above 0.1 means the body does not have *a* temperature, so the
single-node result from `thermal.steady_state_temp` and the time constant are both
describing a fiction.

### Convection sign swap

**The sign of the temperature difference chooses a correlation.** A *cold* plate facing
up traps its plume exactly as a *hot* one facing down does, so the two
`horizontal_plate_*` forms are swapped automatically when the surface is the colder one,
and the substitution is named in the verdict. Without it a chilled plate declared
hot-face-up gets `h` 2x too high using nothing but correct correlations
(`references/correlations.md`). `thermal.convection` also echoes the expected
`char_length_m` definition for the chosen geometry into its verdict line.

## Site view (`collector_curve`)

| View | Kind | Payload | Addressed by |
|---|---|---|---|
| `collector_curve` | `chart` | Hottel-Whillier useful output against `T_inlet − T_ambient`, with `collector_output_min_w` as the limit line, the design point marked, and the stagnation crossing where the line reaches zero | series key `useful`, or an x value |

Hottel-Whillier is a straight line and everything a flat-plate collector does sits on it.
The intercept is the optics, the slope is the losses, and **the point where the line
reaches zero is stagnation** — `dT = tau_alpha·G/U_L`, which is exactly the rise
`solar.stagnation` measures. Two gates read the one line from opposite ends:
`solar.collector_output` wants the design point high enough, `solar.stagnation` wants the
zero crossing low enough. Better insulation gives a shallower slope, which reaches zero
further right: *the better the collector, the hotter it stagnates*.

Three markers appear: the design point (with its efficiency and share of required
output), the stagnation crossing (with absorber temperature), and `stagnation_limit_c` on
the same axis when stated. The series stops at the crossing rather than running into
negative output. `meta.validity` notes one irradiance and one constant `U_L`; real `U_L`
climbs with absorber temperature, so the crossing shown is a conservative bound.

No gate in this pack emits locators: every one measures a scalar over a named path or
surface with no geometry in the projection (`resistance_path_k_w` names its nodes for a
future `diagram` view).

## The physics in one paragraph

Heat moves three ways and they add. Conduction is `q = kA*dT/L`, so resistances add in
series and conductances add in parallel — that is the whole of the wall stack and the
whole of the component network. Convection is `q = hA*dT`, where `h` is not a material
property but the output of a correlation `Nu = f(Ra or Re, Pr)` fitted to one geometry
over one range; in air, natural convection gives 2-25 W/m²K and forced 10-200, and a
number outside that for air is wrong. Radiation is `q = eps*F*A*sigma*(T1^4 - T2^4)` in
ABSOLUTE temperature; it is comparable with natural convection at small dT and dominant
at large dT, and its linearised `h_rad` for a black surface near room temperature is
about 5-6 W/m²K. Transients are governed by `tau = rho*V*cp/(h*A)` provided `Bi = hL_c/k`
stays below 0.1. If a result violates any of those magnitudes, suspect the input before
the arithmetic.

## Common failure modes

- **`skip` naming a key.** Designed behaviour, not breakage: add the key to the model,
  not a default to the gate.
- **`FAIL` saying "outside the validated band".** Ra or Re left the correlation's fitted
  range, or the film temperature left the property table. Usually the wrong geometry, or
  a flow that does not exist.
- **`FAIL` on `thermal.time_constant` with Bi > 0.1.** Treat every other lumped result as
  void until the body is subdivided or moved to a solver.
- **Effectiveness below 1 on `thermal.fin_efficiency`.** The fin is a liability. Check
  the reported ceiling `sqrt(kP/(hA_c))` before adding length — when the ceiling binds, a
  taller fin changes nothing.
- **`solar.collector_output` green and `solar.stagnation` red.** Correct and expected:
  stagnation is `tau_alpha*G/U_L` and ignores area and flow. Do not fix it by making the
  collector worse.
- **`thermal.h_agreement` red with every other gate green.** `body_h_w_m2k` drifted after
  a velocity, length, or surface temperature edit. Re-derive `body_h_w_m2k`.
- **A U-value that looks too good.** Almost always a wall stack modelled without framing.
  Use the `parallel` layer shape.
- **`thermal.skin_temperature` errored, naming a field.** Malformed record or claim: a
  string where a number goes, both/neither of `w` and `linear`, a source with no
  `source`, a linear stage with `vin_max_v <= vout_min_v`, or a claim not `<=`/`<` in
  `degC`.
- **`thermal.skin_temperature` green and the device hot in the hand.** The gate gives the
  average; the hand feels the peak over the charger or processor. Settle the peak as a
  physical claim.
