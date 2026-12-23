# Lenses: attacking a board before ordering

A green DRC answers none of these.

- **IC pinouts:** Check every IC pad vs datasheet; hand-typed maps are unchecked (vs KiCad library symbols).
- **Netlist & parity:** Schematic + ERC or script dict (`pcb.erc`/`pcb.parity` skip without schematic)? Sync via "Update PCB from Schematic", never hand-edits.
- **Power nets:** Name every power net in `pcb_net_currents_a`; unnamed nets go unjudged.
- **Internal ties & flow-through:** Repeated pins (ESD, regulator tab+pin, multi-GND MCUs) on one net (blind on non-library parts)? Data line through protector, not bypassed?
- **Widths & loop R:** Grep board for real track widths — script constants, unapplied net classes, or unpassed rules ship default width. Sum power-loop R (tracks, connector, fuse, ribbon); one narrow track can be 1/3 of charge-loop R.
- **DRC severity & staleness:** Run all severities (error-only misses clipped silk, refdes on pads, tiny text); confirm this run wrote the report.
- **Waivers:** Audit `.kicad_pro` exclusions and `.kicad_dru` rules — a shield-pad rule matching GND waives all GND.
- **Mismating, fuses & abs-max:** What else fits (narrower ribbon, reversed plug, prior-rev cable) and where does power land? Put all in `pcb.mismate` `modes`; fuse cell-to-mismatable pins; check `pcb.mismate` source-on-signal evidence (unjudged) vs abs-max.
- **Custom footprints:** Author, drawing, real-part check (mirrored pads = legal copper); real courtyards, not optimistic ones hiding collisions.
- **3D fit, motion & proud parts:** Bought 3D model (or seated max + real courtyard for `pcb.enclosure_fit`); check plugs, buttons, swelling cell, flexing lid. Wide openings/declared contacts read clear at any reach — check protrusion and re-verify contacts after moves.
- **SPICE vs schematic:** Match nodes/values to schematic (solving != matching); check guessed parasitics (cable R, regulator Z_out).
- **NTC & cutoff:** NTC on cell or board (`pcb.charge_temperature` ignores place — chamber-test edges or record coupling judgment)? Check timer/termination under load.
- **Back-feed & protectors:** Can another rail charge a lithium coin cell via leakage/back-feed (UL 1642: two blocking elements; unchecked)? Trace DO/CO to FET gates; `pcb.discharge_cutoff` misses unrecorded protectors.
- **Antenna metal & hand:** `pcb.antenna_keepout` checks board copper only — measure clearances to battery, frame, shield, coin cell, hand; close with closed-case, final-battery, in-hand range test (`nopekit claim physical`).
- **Antenna edge, bodies & art:** Vendor edge/cutout placement (gate ignores location)? Check all layers for housings, shield cans, copper text/logos (omitted by KiCad keep-outs).
- **Metal screws in keep-out holes:** `pcb.antenna_keepout` lists copper-free NPTH/mounting holes as "not counted", yet a metal screw/standoff detunes the antenna — use nylon or move the hole.
- **Fab, DFM & stock:** Recent `pcb_fab` date? Fab DFM preview + rotations (KiCad != every fab)? Thin stock risking stalls?
