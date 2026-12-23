# Adversarial lenses — FDM printing

Run these five lenses independently before slicing; catch hour-nine print failures while moving numbers is free.

## 1. Part orientation
- **Load vs. layers:** Orientation trades strength, finish, support, and time. Name the layer plane where load breaks it—and what that choice cost.
- **Visible faces:** Bed face (glossy/textured, best accuracy) vs. upward curves (stair-stepped)—check stepping at real layer height.
- **Bed fit & wobble:** Confirm `fdm.bed_fit` used *print* orientation, not CAD default; tall towers risk hour-six nozzle knock-off.
- **Split option:** Split along a clean plane to eliminate supports instead of forcing one piece.

## 2. Support removal access
- **Tool reach & cavities:** Name tool, opening, and angle per supported zone; `fdm.overhang` cannot separate reachable faces from trapped cavities.
- **Functional scars:** Support scarring shifts dimensions ~0.1-0.2 mm unpredictably—unacceptable on sealing, bearing, or mating faces.
- **Design out or soluble:** Use 45 deg chamfers/teardrops on horizontal holes. Soluble support is a process change (dual extruder, material, bath, hours), not a slicer toggle.

## 3. First-layer adhesion and warp
- **Footprint & corners:** Shrinkage levers corners by part length (150 mm ABS lifts where PLA holds); add 3-5 mm corner radii or mouse-ears.
- **Tall footprints & brim:** Tall narrow parts catch the nozzle on hour-four travels; verify `fdm.bed_fit` carries honest `brim_mm`.
- **Elephant foot & warp:** Expect 0.1-0.3 mm bottom squish eating clearances; decide if warp breaks cosmetics, a seal, or an uncontrolled fit.

## 4. Post-processing
- **Operations & cost:** Total time for support/brim trim, drilling, tapping, inserts, sanding, vapour, paint, annealing; log reprint cost before rev 2.
- **Holes & threads:** Printed holes arrive undersize/out-of-round (carry drill allowance). Coarse printed threads last 1-2 uses; inserts need tapered bosses and controlled iron temp.
- **Heat & bonding:** Annealing (PLA shrinks unevenly), vapour, and insert heat move dimensions; layer lines bond poorly and PETG resists most adhesives.

## 5. Printable without supports — or wrong process?
- **6-axis & diagonal audit:** Check all six orientations plus diagonals; opposing overhangs or horizontal holes > bridge limit require supports (lens 2), chamfers, or a split.
- **Enclosed voids:** Fully enclosed voids cannot be supported or cleaned.
- **Split vs. process switch:** Price cleanup/scarring vs. a two-piece split—or admit early if tight tolerances, heavy supports, and outdoor load need machining or moulding.
