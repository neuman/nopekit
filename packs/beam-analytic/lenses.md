# Adversarial lenses — structural, closed form

Run one lens at a time before building. Log what moved and what was rejected/why (Method rule 3), then run tier-0 checks.

## 1. Load path
- **Entry & exit:** Trace load from entry (point/pad/lip) to the *last* part before ground (usually unanalysed).
- **Parasitic paths & preload:** Cover acting as shear web or cable as tie? Check interference-fit, bolt-torque, or warped-panel preload.
- **Abuse & impact:** Rated load vs. leaning, drops, or handle grab? Catching 3 kg after 30 mm fall != 30 N static.

## 2. The real boundary condition
- **Fixed vs. pin (4x errors):** Slotted bolt = pin; single bolt in thin ear = spring pin; backing-panel flex adds root rotation to tip deflection.
- **Span & bracing:** Measured from fastener/contact face or drawing edge? Unbraced column length with removable panel off? Deep thin beams roll sideways first.
- **Hinge test:** Re-run as a hinge; if answers differ by > safety factor, the joint is the design, not the beam.

## 3. Stress concentrations
- **Peak-moment features:** Pack stresses are nominal; parts fail at holes near peak moment (cantilever root), untapered steps, threads, keyways, grooves, and tension-face stamps.
- **Real radii & print seams:** Can tool/printer hold the modelled inside radius? Check infill transitions, wall junctions, and support scars in tension.
- **Kt rule:** Radiused hole ~2.2x; sharp inside corner >=3x (unbounded as r->0); 0.5 nominal utilisation there is >=1.5.

## 4. Fatigue vs static
- **Cycles & reversal:** All gates here are static. Life of 10^3/10^6/10^8 cycles? Reversing >> pulsating; Al and most polymers have **no endurance limit**.
- **Alternating peak & relaxation:** Peak *alternating* stress != peak static. Check fretting, creep/preload loss (bolts, polymers, detents), and surface finish/residual stress.

## 5. Off-axis and eccentric loading
- **Shear centre & eccentricity:** Open sections (channel/angle/C) loaded off shear centre twist; off-centre bolts or 1% column bow add `P*e` moment.
- **Side load, torsion & layers:** Load 30 deg off-axis? Closed tubes take torsion; open sections almost none. Keep print layers aligned with principal tension after support re-orientation.

## 6. The joint, not the span
- **Unchecked modes & edge distance:** Pack checks 1 of 5 (bearing, shear-out, tear-out, net section, bolt shear); edge distance <2x bolt dia tears out first.
- **Sharing, prying & threads:** Stiff 4-bolt plates overload outer bolts; flange-edge bolts see prying multiples; check preload drift and thread strip in thin plate/polymer.
- **Preferred failure:** Choose first failure: visible joint yield beats sudden beam snap.

## 7. Units and sign convention
- **Scale invariance:** Confirm mm, N, MPa (m/Pa passes utilisation, L/delta, L/h unchanged). `beam.input_sanity` bands E, stress, span, E/yield—not kN vs. N.
- **Signs, depth & UDL:** Negative loads refused (negative axial = tension, no buckling). Swapping `height_mm`/`width_mm` shifts I by `(b/h)^2`. `*_udl` expects total `W = w*L`.
- **Modulus source:** Mill cert vs. typical vs. validator table—only a cert is evidence (`sourcing.md`).
