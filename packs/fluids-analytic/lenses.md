# Adversarial lenses — fluids

Run one lens at a time before building. Run `fluid.buoyancy`, `fluid.freeboard`, `fluid.metacentric` at every loading condition, not just design load.

## 1. Loading condition
- **Empty vs. full:** Empty hull can be *least* stable (bilge payload gone -> higher KG). Full load includes all tanks/lockers/crew plus late mass (cable, fasteners, sealant, paint, wet foam, mud)—weigh it.
- **Swamped & asymmetric:** Check sealed-reserve flotation only ("won't flood" = unrecorded assumption) and off-centreline mass (all crew one side, one tank full/empty).

## 2. Free surface
- **Width^3 GM loss:** Slack liquid (tanks, bilge, sumps, under-floor voids, wet battery boxes) shifts CG downhill on heel, cutting GM by `~i/V` (`~width^3`, fill-independent: 20 L ~ 200 L; wide shallow >> narrow deep).
- **Manual correction & baffles:** `fluid.metacentric` reports solid GM only—subtract free-surface loss by hand. Dividing a tank into `n` longitudinal cells cuts effect by `n^2`.

## 3. Static vs. dynamic stability
- **GZ & deck edge:** Positive GM proves infinitesimal righting only. Peak GZ, vanishing angle, and deck-edge immersion (waterplane collapses; high-GM hulls can immerse earlier) need full hydrostatics.
- **Energy, roll & inversion:** Area under GZ resists gusts; high GM gives short violent roll periods (dangerous near wave period). Recovery from 90 deg or inverted is outside this pack.

## 4. Real centre of mass and trim
- **KG provenance & creep:** Weight study or guess? Re-run for moved batteries, commissioning ballast, standing crew, on-deck payload, and upward additions (mast, light bar, canopy, sensors, bigger motor).
- **Datum & weighing:** State zero datum in words so KG and draft match; weigh build (15% first-build mass error moves draft and KG).
- **Longitudinal trim:** Pack assumes level flotation (one draft). Sum moments for LCG vs. LCB: trim drops one deck edge below reported freeboard -> early downflooding.

## 5. When it takes water
- **First compartment & seals:** Survive worst compartment flooded on isolated reserve only. Cable glands, vents, foam hatches, printed seams, submerged fasteners are holes until wet-tested (`PHYSICAL` claim).
- **Flooded capsize & deck water:** Unbaffled floodwater often capsizes before sinking; drain decks (100 L trapped = 100 kg high).
- **Reserve type:** Choose sealed air (single puncture loses all) vs. closed-cell foam (graceful, slow water uptake).

## 6. Flow regime and correlation limits
- **Re & crossings:** Check Re over full operating range (Re 3e5 cruise starts from rest; throttled pumps enter transition)—wrong regime shifts Cd/f ~10x.
- **Area & shape:** `fluid.drag` uses frontal area (not wetted/planform); fairings, wakes, walls, free surfaces invalidate tabulated Cd.
- **Roughness & Moody limit:** `eps` in metres (mm = silent 1000x error). Colebrook/Moody stop at `eps/D ~ 0.05`; `fluid.flow_regime` refuses past it and outside turbulent `f` 0.008-0.08.

## 7. The system around the number
- **Pump curve & static lift:** Operating point is pump-curve x system-curve crossing. `static_lift_m` subtracts from pump head (10 m pump lifting 8 m leaves 2 m for friction); wrong sign fakes margin.
- **Networks, minor losses & fouling:** One-pipe gates cannot sum branched/parallel legs. Short runs are dominated by fittings/valves/strainers (`sumK = 0` = red flag). Check aged roughness and clogged strainers.
- **Cost of 30% error:** Slightly slower boat -> ship; pump that won't prime -> spend the day.
