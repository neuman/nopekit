# Adversarial lenses — thermal

Run before building against worst-case conditions the steady model excludes; answer every item with a number.

## 1. Worst-case ambient
- **Local air & site:** Sealed boxes sit 15-25 K above room air after 1 h full load; check roof, south wall, parked car, rack exhaust.
- **Sky, derating & altitude:** Clear-night sky sits 15-25 K below air (aids radiators, causes frost). Check derating onset (batteries, fan bearings, electrolytics, adhesives) and convection drop at 2000 m.

## 2. Stagnation and flow loss
- **No-flow solar peak:** Absorber reaches `T_amb + tau_alpha*G/U_L` (area/flow-independent, *worse* with better insulation)—check seals, glazing gaskets, coatings, fluid, pipe insulation, sensors.
- **Glycol & steam:** Glycol degrades/acidifies above ~120-140 C (dump load, drain-back, cover, or change interval). If fluid flashes, size expansion vessel for vapour displacement, not liquid expansion.
- **Stopped fan & low flow:** Compute natural-convection steady temp and time constant (decides if shutdown beats failure); check clogged filters, fouled pipes, half-speed quiet modes.

## 3. Thermal expansion at joints
- **Differential shear:** `dalpha*dT*L` shears bonds/fasteners (Al-steel ~12, Al-polymer ~100 um/m/K)—slot joints or they yield.
- **Glazing, pipes & TIMs:** Size glazing gap for *stagnation*; copper grows ~1.7 mm/m per 100 K (keep expansion loops where fitters leave them); stack expansion shifts clamp pressure and TIM resistance.

## 4. Freeze protection
- **Coldest spot & trade-offs:** Check outdoor runs, roof penetrations, wall vents. Glycol cuts `c_p`/raises viscosity; drain-back forces continuous fall; trace heat dies with power.
- **Power-cut survival:** Freezes hit during power cuts (pump/trace heat off); water's ~9% freeze expansion ignores pipe ratings.

## 5. Coating and surface degradation
- **EOL optics & soiling:** Selective coatings (alpha 0.95/eps 0.05 new) drift up in eps under UV/heat/humidity; shallow-tilt glazing soils without rain wash (assign cleaning interval/owner).
- **View factor, dust & outgassing:** Black anodising does nothing inside a metal box seeing itself; dust insulates/bridges tight fins; verify nothing outgasses onto optics at stagnation.

## 6. When the pump stops (sequence)
- **Fault sequence:** Trace stop -> climb -> expand -> boil -> vapour displacement -> cool -> liquid return onto hot surface; find worst component per step.
- **Flow proof, shock & thermosiphon:** Commanded relay != flow; misplaced sensors blind control. Delay restart until cooled (avoid glazing shock/steam hammer); fit low-flow-closing check valve against night reverse thermosiphon.

## 7. Transient and startup
- **Startup peaks & lag:** Check cold-start inrush, late fan spin-up, full-duty heater before thermowell probes catch up (minutes of lag oscillate control).
- **Duty cycle:** Short-burst over-steady arguments hold only when Biot number confirms uniform temp.

## 8. Sensor and control placement
- **Limit vs. probe:** Record thermal resistance between datasheet limit (junction/case/surface/air) and probe; averages hide hot spots.
- **Fault mode:** Open, shorted, or detached sensors must fail safe, not full power.

## 9. Handheld skin and dissipation
- **Worst state & corner:** Usually charging + full load. Linear loss `(vin_max - vout_min)*i_max` (5.5 V USB VBUS, fast-charge entry `vout`, max-tol `i` ~ 2x nominal 5 V/3.7 V); pull `i_max_a` from charger config, not a manual copy.
- **Peak & emissivity:** `thermal.skin_temperature` is uncovered average; 2 mm polymer spreads heat ~6 mm—thermocouple-test peak (`claim physical`). Radiation >50% of loss: bare metal (eps 0.10) runs ~10.5 K hotter than plastic (eps 0.90); glossy metallic paint acts near bare metal.
- **Coverage, room, sun & internals:** Covered grip/strap/desk gets zero credit. State 25 C for IEC 62368-1 TS1 (pockets/bags/bedding leave still air); add solar `alpha*G*A_proj` (`solar.irradiance`). Rate cells, adhesives, polymers at 35-50 C skin temp.
