# Adversarial lenses — solid geometry

Run one lens at a time before cutting, printing, or ordering. Nominal single-pose CAD green describes a part that does not exist.

## 1. Assembly order
- **Swept path & last part:** Step through the build: does any swept path cross installed material? Can the last part enter, or is it boxed in?
- **Hold & tool access:** What holds each part while the next fits ("drops in" = falls out)? Check driver shaft and socket swing, not just fastener heads.
- **Yield & service:** Does any snap flex past yield (4 mm bend failing by unit 3)? Run sequence backwards for non-destructive repair.

## 2. Tolerance stack
- **Worst-case stack:** Sum mating tolerances in the hurting direction—still positive? Separate specified tolerances from unread process defaults.
- **Process & environment:** Account for anisotropic mould shrinkage, print first-layer growth, machined corner tool radii, thermal/moisture mismatch (20 C != 70 C clamp).
- **Clash != fit:** Pack mm^3 clash tolerance is tessellation noise, not clearance; nominal-only stackup has zero margin.

## 3. The pose you did not check
- **Travel & fault poses:** Check open, closed, mid-travel, over-travel, assembly pose, and fault stops (dropped lid, hard stop, taut cable)—not CAD default.
- **Swept volume & insertion:** Check swept volume, not 5 deg steps (skips 2 deg clash). Open docks/clamps widest and tilt largest item along entry.
- **Uncontrolled movers:** Account for cables, looms, compressed foam, and extruding gaskets.

## 4. What floats and settles under load
- **DOF & clearance holes:** List freedom/stops per non-rigid part; clearance holes let gravity, assembly force, and vibration walk parts to one extreme.
- **Compliant parts & slack:** Model gaskets/foam/springs/flexures compressed (allowlist gasket clash with reason; never raise global tolerance). Check worst slack cable route.
- **Deflection closes gaps:** Loaded cantilevers deflect toward neighbours; a gap positive at rest and zero under load does not exist.

## 5. What is held in place by nothing
- **Name the restraint:** Absences pass mesh/clash gates silently. Name the face, screw, shoulder, or bond holding each part—no noun means it floats.
- **Trace chains in CAD:** Walk every chain in geometry (servo->pushrod->tiller->stock->blade: missing stock/tiller left rudder 42.9 mm adrift with 34/37 gates green). Put fixes in CAD, not notes.
- **Declare contacts:** Invert `clash_allow` ("must these touch?") into `role: "required"`, `mating_pairs`, `assembly_chains`.

## 6. The kernel's tolerance budget
- **Boolean healing & warnings:** Check tolerance needed to close last boolean (near max = healed geometric error) and silent kernel warnings.
- **Export & upstream gaps:** Keep export tessellation identical between validated and fabricated files; fix the upstream miss behind any healed face.

## 7. What the gates cannot see
- **DFM & self-intersection:** Check draft, tool access, min internal radius, supports; closed self-intersecting meshes pass undetected.
- **Seating & unmodelled gaps:** `cad.assembly_connected` proves proximity, not shoulder seating. Budget finishes, coatings, labels, bought-in tolerances.
- **Vendor STEP:** Measure real parts; vendor STEPs are often marketing artifacts.
