# beam-analytic — reference guide

Deep reference for the `beam-analytic` pack: gate mechanics, Euler-Bernoulli validity
theory, negative-control design, the `deflection_curve` view, physical intuition, and
common failure modes.

## Gate mechanics and `beam.model_validity`

`beam.model_validity` is the most valuable gate in the pack. **Five** of the other gates
are Euler-Bernoulli (`deflection`, `deflection_ratio`, `bending_stress`, `shear_stress`,
`buckling`), which ignores shear deflection; that is excellent for a slender member and
progressively wrong as the member gets stubby, the support case gets stiff, or the
material's shear modulus falls away from the isotropic value — and **the error is silent
and in the optimistic direction**. `beam.bearing` is the one gate it does not guard:
`P/(n*d*t)` is not beam theory and does not care how slender the member is.

`beam.model_validity` applies two criteria and reports the worse as a utilisation:

1. **L/h >= 5.** For a rectangular metal cantilever that corresponds to an omission of
   about 3%. It is the generous end of the range — many texts want L/h >= 10 — and is
   set there so the gate refuses only where the omission is unambiguous.
2. **The omission itself <= 10%**, computed as
   `(k_s/k_d) * alpha * (E/G) * I/(A*L^2)`.

The second criterion exists because the first is not sufficient and shipping only the
first was a real defect. `k_s/k_d` runs from 3 (cantilever) to 48 (fixed-fixed) and `E/G`
from 2.6 (any metal) to 12-16 (wood), so a birch plywood beam on simple supports at a
perfectly respectable L/h of 6 clears the slenderness test and omits about **32%** of its
deflection. A gate that printed that number and passed would be a logger.

It follows — worked out in `references/formulae.md` section 3 — that for every material
and case in this pack's table, the region where shear STRESS governs lies entirely inside
the region where shear DEFLECTION exceeds 10%. Wherever `beam.shear_stress` binds, the
deflection numbers are already untrustworthy.

Note what `beam.model_validity` does *not* need: no modulus, no yield — only the RATIO
E/G, which cancels E. Where the material is unknown or is not a known metal and no
`e_over_g` is given, it assumes isotropy, **says so on its verdict line**, and its number
is then a stated lower bound. Same for `alpha` on an explicit section, where 1.2 (the
rectangle's) is assumed and a thin web's true factor is 3-6x that. A validity check has
to keep working on the half-specified models where it is needed most, and the price of
that is disclosing every assumption it made to do so.

`beam.input_sanity` is the eighth gate and the only one that FAILS rather than skips: its
inputs are wrong, not missing. It catches a load carrying a sign (the ordinary
downward-negative convention used to produce a full sweep of PASSes reading `util -0.65`
and `L/inf`) and a modulus, stress or span whose magnitude says it is in the wrong unit.
It is the root of this pack's prerequisites, so on a signed load it is the one red line,
and every other gate is not run and reads Skipped, `prerequisite failed:
beam.input_sanity` — each blank names the cause.

### Prerequisites rationale

`beam.model_validity` is the prerequisite (`needs`) of `beam.deflection`,
`beam.deflection_ratio`, `beam.bending_stress` and `beam.buckling`: each of those numbers
is Euler-Bernoulli's, and every way the guard fails — L/h under its floor, or the shear
share the theory omits past its limit — is a beam where they do not apply.
`beam.input_sanity` is the prerequisite of `beam.model_validity`, `beam.shear_stress` and
`beam.bearing`: a load with the wrong sign or a length in metres makes their arithmetic
meaningless. Below a failed guard the dependents are not run, and a claim bound only to
one reads Skipped, `prerequisite failed: beam.model_validity` — a claim tagged only
`deflection` used to read Checked on a beam whose guard reported 32% of the deflection
omitted. The guard keeps its broad tags too, so a claim tagged `stiffness` still reads
Failing through it.

No edge from `beam.shear_stress` to the slenderness guard: its own control,
`shear_governed` (L/h 6.0), fails the guard, which would pre-empt the control; and
transverse shear does not rest on the no-shear assumption. None from `beam.bearing`:
bearing stress is F/(d·t·n), whatever the beam model.

## Negative controls (`selftest/bad_beams.py`)

All negative controls live in `selftest/bad_beams.py`, each of which takes the documented
known-good `BASELINE` beam (`selftest/baseline.json`) and moves **one physically
meaningful thing** — which is one key for seven of the eight. `shear_governed` needs
three (material, support case, load), because for a solid metal section there is no
single number that makes shear govern; that is a fact about the physics, not a liberty
taken with the fixture, and its docstring says so with the arithmetic.

Every fixture **derives** its bad value from the threshold it has to beat — 15% past the
limit the baseline itself carries — rather than hardcoding a number that happens to
exceed the limit as shipped. A literal would be a second copy of the threshold with a
different date on it, and the selftest would still read green after it drifted. 15% is
deliberately small: these gates are deterministic closed form, so a control 60x past the
limit would still fire if the threshold were wrong by a factor of ten, and one 15% past
fires only if the limit is where the pack says it is.

| Gate | Known-bad fixture | Perturbation |
|---|---|---|
| `beam.deflection` | `shallow_section` | depth 10 -> 8.17 mm, delta 15% past the limit |
| `beam.deflection_ratio` | `long_span` | span 60 -> 66.4 mm, L/157 vs L/180 — **and no other gate fires** |
| `beam.bending_stress` | `overloaded` | 300 -> 529 N, stress is linear in load |
| `beam.shear_stress` | `shear_governed` | plywood on simple supports under a UDL at L/h 6, load derived — **bending still passes** |
| `beam.buckling` | `slender_strut` | column 60 -> 471 mm, P_cr goes as 1/L^2 |
| `beam.bearing` | `thin_flange` | bearing thickness 6 -> 0.47 mm |
| `beam.model_validity` | `stubby` | span 60 -> 43.5 mm, L/h 4.35 vs a floor of 5 |
| `beam.input_sanity` | `negated_load` | every load key flipped — the ordinary downward-negative convention |

Two fixtures fire more than one gate and say so in their own docstrings, because the
baseline cannot be moved past one limit without passing another: `shallow_section` and
`overloaded` also trip the deflection-ratio gate, since the baseline's 0.5 mm limit on a
60 mm span is already L/120, tighter than L/180. `shear_governed` also trips
`beam.model_validity`, which is not contamination but a theorem (see above).
`selftest/bad_beams.py` also ships `si_units`, a runnable (not declared) fixture that
restates the whole baseline in metres and pascals.

## Site view (`deflection_curve`)

| View | Kind | Payload | Addressed by |
|---|---|---|---|
| `deflection_curve` | `chart` | deflection swept across the dimension that drives it, with `deflection_limit_mm` as the limit line and the current design marked | series key `deflection`, or an x value |

A verdict answers at one point: *0.31 mm, under the 0.5 mm limit*. What it cannot say in
one line is whether that is a design in the flat part of the curve or one perched where
the next half-millimetre of section costs it everything — and *how far inside a limit* is
the question every review asks. The chart is that answer.

- **The swept dimension is derived**, and it is the one the design can actually change:
  the section depth for a rectangle, the diameter for a round bar or tube, and the span
  for a section this pack has no formula for (an explicit `I_mm4`).
  `deflection_sweep_param` overrides it; a name the formula does not read is refused
  rather than swept, because overriding a key nothing looks at draws a flat line and
  calls it a sensitivity study.
- **The bracket is ×0.5 to ×2** of the current value, widened once to ×0.25–×4 if the
  limit is not crossed inside it. A chart with no crossing on it cannot answer the
  question it exists for.
- **The limit line** is `deflection_limit_mm`, falling back to the serviceability ratio
  `L/N` that `beam.deflection_ratio` uses — pack default included and disclosed in the
  label, exactly as the gate discloses it.
- **The arithmetic is `_beam_analytic_lib`**, the gates' own. A chart drawn from a second
  copy of `delta = k·P·L³/(E·I)` can disagree with the verdict beside it, and a reader
  has no way to tell which is the project's status.
- **`meta.agreement` checks that it does not.** The curve's value at the design point is
  compared against the ledger's recorded `beam.deflection` measurement; they came from
  one formula and one projection, so a disagreement means the site was built from a
  projection the sweep never saw (method rule 6).

No gate in this pack emits locators. Every one of them measures a scalar over a whole
member — there is no part to blame and no point to pin, and a marker placed at "the root"
would be a position nothing here computed.

## The physics in one paragraph

A loaded beam curves; the far side of the section stretches and the near side squashes,
and the stress in each fibre is proportional to its distance from the neutral axis. That
gives `sigma = M*c/I` and `delta = k*P*L^3/(E*I)`, with `k` set entirely by how the ends
are held. Two consequences do all the work: stiffness goes as the **cube** of depth, so
20% more depth is 70% more stiffness and moving material away from the neutral axis is
always the cheapest thing you can do; and deflection goes as the **cube** of span, so
doubling a span is eight times the sag while only doubling the stress. Shear is different
in kind — it does not care about span at all — so as a member gets shorter the moment
shrinks and the shear does not, until shear governs. A compressive member has a third
failure mode with no relation to strength: it goes unstable at `pi^2*E*I/(K*L)^2`, which
depends on stiffness and length and end fixity and **not at all** on how strong the
material is. If a result here surprises you, check that ratio-of-cubes intuition first; it
is right far more often than the model is.

## Common failure modes

- **Passing on a coupon number.** The single most common way an FDM part passes analysis
  and snaps in service. Published polymer datasheet values are injection moulded or
  printed in-plane and overstate a printed part's layer-normal strength by roughly
  30-50%. See `references/materials.md`.
- **A "fixed" end that is not.** A bolt in a slot is a pin. Taking K = 0.5 for a joint
  that behaves as K = 1.0 overstates the buckling load by four; treating a pinned bracket
  as built in understates a cantilever's deflection by four.
- **Measuring the span from the drawing.** The free span is where the part is actually
  restrained, which is frequently further out than intended.
- **A stubby member analysed as a beam.** `beam.model_validity` FAILs — and the right
  reading of that verdict is "these numbers are not trustworthy", not "the part is weak".
  It is usually stronger than reported, and the honest answer is that this pack does not
  know by how much.
- **Depth and width transposed.** Verdicts print `b x h`; read it.
- **A thicker part with an unchanged joint.** Thickening fixes deflection and bending and
  does nothing whatever for the bolt, so `beam.bearing` becomes the binding constraint
  and nobody notices because the other four went green.
- **A load carrying a sign.** Downward-negative is an ordinary convention and it used to
  produce seven PASSes reading `util -0.65`, `tau -3.75 MPa` and `L/inf`. Now the
  analysis gates SKIP and `beam.input_sanity` FAILs. If your model really means tension,
  this pack does not settle it — a tension member needs a net-section check nothing here
  provides.
- **Metres and pascals.** Utilisation, L/delta and L/h are all scale-invariant, so an SI
  projection reads completely normal to anything scanning verdict status.
  `beam.input_sanity` bands the two quantities that cannot be scale-free (modulus and
  stress) plus their ratio, which is the only thing that catches gigapascals beside
  megapascal stresses.
- **Solid-metal shear crossover.** For a solid metal section, `beam.shear_stress` cannot
  bind anywhere inside `L/h >= 5` (crossover is `L/h` 0.43 for a cantilever and 2.60 at
  most). It earns its place on wood (shear strength ~1/10 of bending), thin-webbed
  explicit sections, and bond lines/print layers (`references/formulae.md` section 3). Do
  not read a green shear verdict on an aluminium bracket as evidence of anything.
- **Initial column bow or eccentricity.** `beam.buckling` assumes a perfectly straight,
  concentrically loaded member; the secant formula or a code column curve typically costs
  10-25% of the capacity this gate reports (`references/formulae.md` section 4).
