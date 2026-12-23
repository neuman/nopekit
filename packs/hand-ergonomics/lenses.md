# Lenses: attacking hand ergonomics before printing

Run before printing or freezing controls — green reach covers only survey hands in the declared grip.

- **Designer bias:** Author == first tester fits one hand — check survey rank (`ergo.reach_envelope --tester-wtt-mm ... --tester-wcg-mm ...`); men's P70 can't feel women's P5.
- **Smallest hand & dataset:** Check limiting control and `reach_map.json` `outward_mm` (negative = move toward wrist); 1988 US Army 95% may under-cover smaller-hand markets.
- **Grip centre, posture & diameter:** Mark real middle-finger wrap on printed handle (moves every wrist point); `GRIP-POSTURE` relaxed (not tuned to pass); largest diameter = `perimeter / pi` at grip centre.
- **Slab escape:** Ensure `kind: slab` (flat/edge-held, uncounted, tester-settled) isn't dodging a handle fail.
- **Centre controls:** Between-hand controls fail reach first as width grows — check `grip_spacing.json`, or mark once-per-session controls regrip with reason.
- **Overall width:** No survey sets width — compare W/H/mass vs everyday reference device, bind via `cad.bounding`, hold full-width print (not handles alone).
- **Proud features:** Caps/sticks/modules through cutouts pass clearance at any protrusion — inspect user-eye and side renders first.
- **Largest insert:** Open docks/cradles/clamps widest, tilt largest insert along insertion path, export pose (cad-solid `references/travel_sweeps.md`), check finger room.
- **Two shipped products:** Check two shipped category products before inventing grip/mechanism/layout; if they agree, ask why — justify divergence + who held it.
- **Regrip audit:** Check each `regrip_reason` with its author — frequent control marked regrip hides a reach fault.
