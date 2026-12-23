# pcb-kicad

Checks a KiCad 6–10 PCB and its schematic: DRC, connectivity, ERC, parity, pin
names, IPC-2221 trace heating, fab minimums, ngspice simulation, 3D enclosure
fit, land patterns, battery/fault/cutoff rules, mis-mating, USB-C termination,
and antenna keep-outs.

**Tools:** Tier-0 gates use stdlib only. Tier-1 needs `kicad-cli` (9.0.9 or
10.0.8); `pcb.spice` needs `ngspice`; `pcb.enclosure_fit` needs CadQuery;
`pcb.antenna_keepout` needs `kicad-cli` + `pcbnew` 9.0.9; `pcb.autoroute` needs
`pcbnew`, Java 21+, and Freerouting. Tier-1 gates are opaque. A Checked claim is
never a working circuit or passing RF/EMC.

## Gates and proposers

| Gate | Tier | Basis | Settles |
|---|---|---|---|
| `pcb.board_readable` | 0 | model-only | KiCad 6–10 board parses; every track names a defined net (guard) |
| `pcb.pin_names` | 0 | sourced | pins sharing a library name share one net (except `pcb_pin_names_series`) |
| `pcb.land_pattern` | 0 | model-only | each `pcb_land_drawings` footprint matches its drawing (rigid, no mirror) |
| `pcb.net_width` | 0 | sourced | tracks on named nets/routes stay within IPC-2221 temperature-rise limit |
| `pcb.drc` | 1 | established | `kicad-cli pcb drc` clean (stored + refilled) and `.kicad_dru` rules live |
| `pcb.unconnected` | 1 | established | KiCad finds zero unconnected netlist items |
| `pcb.erc` | 1 | established | `kicad-cli sch erc` finds no unexcluded violations |
| `pcb.parity` | 1 | established | zero board-vs-schematic build diffs (parts, values, footprints, pad nets) |
| `pcb.fab_rules` | 1 | sourced | KiCad DRC clean against the named fab's published minimums (stored + refilled) |
| `pcb.spice` | 1 | established | `ngspice -b` `.meas` result stays inside `pcb_spice_min` / `pcb_spice_max` |
| `pcb.enclosure_fit` | 1 | established | populated boards and 3D models/heights keep `enclosure-fit` clearance, zero overlap |
| `pcb.charge_temperature` | 0 | sourced | charging stops outside cell temp window at NTC/resistor/comparator corners (K) |
| `pcb.charge_limits` | 0 | sourced | max charge V/cell and current ratio <= 1.0, plus independent overcharge stop |
| `pcb.fault_current` | 0 | sourced | `pcb_conductors` guarded across interrupt, `I2 <= 1.45 Iz`, and IEC 60949 |
| `pcb.discharge_cutoff` | 0 | sourced | highest active per-cell discharge cutoff >= cell minimum voltage |
| `pcb.mismate` | 0 | model-only | no stated wrong mating shorts sources; reversed cells blocked; source connectors listed |
| `pcb.usbc_receptacle` | 0 | sourced | CC terminated per role, source VBUS switched, USB 2.0 D+/D- apart, pins bussed |
| `pcb.antenna_keepout` | 1 | sourced | zero tracks, vias, other pads, or pours on any copper layer in antenna keep-out |

`pcb.pin_names`, `pcb.net_width`, and `pcb.land_pattern` need
`pcb.board_readable`.

| Proposer | Command (settles nothing; adopt via decision) |
|---|---|
| `pcb.autoroute` | `nopekit propose pcb.autoroute -- --board <pcb> [--passes 20] [--rip-up]` (Freerouting) |
| `pcb.schematic_from_board` | `nopekit propose pcb.schematic_from_board -- --board <pcb> --symbols <json>` |
| `pcb.battery_record_draft` | `nopekit propose pcb.battery_record_draft -- --board <pcb> [--battery REF[:P,N]]` |

## What this pack CANNOT settle

- **Circuit intent:** DRC/ERC check copper and pin types, never circuit correctness.
- **Schematic-less boards:** `pcb.erc`/`pcb.parity` skip; tag connectivity `copper-connectivity` (not `net-connectivity`). Generated schematics check only the writer's copy.
- **Vias, pads, pours, pulses:** `pcb.net_width` checks steady current in tracks only; use `{amps, from, to, rest_a}` on shared return nets.
- **Unstated mis-mates & mechanical fits:** `pcb.mismate` sees only stated `modes`/nets; `pcb.enclosure_fit` sees solids at one placement (no cables, flex, or tolerance stacks).
- **USB-C beyond termination:** No SuperSpeed, PD, VCONN, SBU, or firmware VBUS switching.
- **RF/EMC & off-board detuning:** `pcb.antenna_keepout` checks board copper only (no nearby metal/batteries/hand, edge placement, or copper graphics).
- **SPICE deck & partial `.kicad_dru` clauses:** Deck checked against schematic by a person; option values and `.meas ac`/`.meas dc` windows unchecked.
- **KiCad version ceilings:** Reader through KiCad 10; fit and keep-out skip KiCad 10 boards; keep-out requires measured `kicad-cli`/`pcbnew` pairs (9.0.9/9.0.9).
- **Land details & series waivers:** `pcb.land_pattern` checks centres only (no paste/collinear mirrors); `pcb_pin_names_series` trusts stated pairs.
- **Battery, fab DFM, built boards:** Battery rules trust datasheets (no NTC thermal coupling, firmware limits, JEITA mid-zones); `pcb.fab_rules` checks published minimums (bundled JLCPCB is FR-4 through-via); assembly/power-up are physical claims.

## Pointing a project at its board

| Key | Purpose / Shape |
|---|---|
| `pcb_board`, `pcb_schematic` | Main `.kicad_pcb` (and optional `.kicad_sch` for `pcb.erc`). Commit `.kicad_pro`, `.kicad_dru`, lib tables, `${KIPRJMOD}` libs; waive in `.kicad_pro`, never via severity. |
| `pcb_net_currents_a`, `pcb_temp_rise_limit_c`, `pcb_copper_oz_outer`/`_inner` | Net currents (`float` or `{amps, from, to, rest_a}`), rise limit (C), copper oz. |
| `pcb_fab`, `pcb_fab_service` | Fab id and service (e.g. `"jlcpcb"`, `"standard"`). |
| `pcb_spice_deck`, `pcb_spice_measure`, `pcb_spice_min`/`_max`, `pcb_spice_units` | ngspice deck, `.meas` name, bounds, explicit units. |
| `pcb_enclosure_step`, `pcb_board_placement`, `pcb_enclosure_fits`, `pcb_enclosure_contacts`, `pcb_model_dirs`, `pcb_part_heights_mm` | Enclosure STEP, placement (`x,y,z,rot_*_deg`, Y-up), multi-board fits, contacts, 3D model dirs, fallback heights; clearance from `enclosure-fit` claim (`>=`, mm). |
| `pcb_land_drawings`, `pcb_pin_names_series` | `{ref: drawing_json}` for land fit; `{ref: {pairs, source}}` for series pins. |
| `pcb_batteries`, `pcb_protectors`, `pcb_conductors`, `pcb_matings`, `pcb_usbc`, `pcb_rails` | ID-keyed power records bound to board ref/value/pins with `source` (`[min, max]` ranges; guaranteed bounds). |
| `pcb_antennas` | `{id: {board?, ref, value, keepout, own_nets?, source}}` (`"footprint"`, `{"drawing": path}`, `{"rule_area": ...}`, `"none"`). |

Each family skips when its keys are absent. Units: mm, A, C rise, K, V, ohm,
oz/ft^2 (board frame Y-down; enclosure STEP Y-up). Full JSON example:
`references/guide.md`.

## Claim tags

Gates list everything they bear on; a claim carries the narrowest tag that says
what it asserts.

| Tag | Bound by |
|---|---|
| `pcb` | every gate here (too broad for a claim: use a narrower one) |
| `design-rules`, `copper-clearance` | `pcb.drc` |
| `pcb-manufacturability` | `pcb.drc`, `pcb.fab_rules` |
| `fab-limits` | `pcb.fab_rules` |
| `circuit-simulation` | `pcb.spice` |
| `enclosure-fit` | `pcb.enclosure_fit` |
| `net-connectivity` | `pcb.unconnected`, `pcb.parity` |
| `copper-connectivity` | `pcb.unconnected` |
| `netlist` | `pcb.unconnected`, `pcb.pin_names`, `pcb.erc`, `pcb.parity` |
| `land-pattern` | `pcb.land_pattern` |
| `battery-safety` | `pcb.charge_temperature`, `pcb.charge_limits`, `pcb.fault_current`, `pcb.discharge_cutoff`, `pcb.mismate` |
| `charge-protection`, `charge-temperature` | `pcb.charge_temperature` |
| `charge-limits`, `charge-voltage`, `charge-current` | `pcb.charge_limits` |
| `overcurrent-protection` | `pcb.fault_current` |
| `deep-discharge` | `pcb.discharge_cutoff` |
| `mismate`, `connector-keying` | `pcb.mismate` |
| `usb-c`, `charging-interface` | `pcb.usbc_receptacle` |
| `antenna-keepout`, `rf-layout` | `pcb.antenna_keepout` |
| `schematic`, `electrical-rules` | `pcb.erc` |
| `schematic-parity` | `pcb.parity` |
| `pin-map`, `short-circuit` | `pcb.pin_names` |
| `trace-width`, `current-capacity` | `pcb.net_width` |
| `power-integrity` | `pcb.net_width`, `pcb.spice` |
| `pcb-model-validity` | `pcb.board_readable` |

## Tags this pack no longer lists

Five shared words moved to pack-specific tags so claims do not bind other packs'
gates. Retag old claims:

- `clearance` (cad-solid's `cad.clearance`): `design-rules` or
  `copper-clearance` for `pcb.drc`;
- `manufacturability` (cad-solid's mesh gates, every fdm-print gate, sourcing's
  `bom.process_rules`): `pcb-manufacturability` for `pcb.drc` and
  `pcb.fab_rules`, or `fab-limits` for `pcb.fab_rules` alone;
- `connectivity` (cad-solid's `cad.assembly_connected`): `net-connectivity` for
  `pcb.unconnected` and `pcb.parity`, `copper-connectivity` for
  `pcb.unconnected` alone, or `schematic-parity` for `pcb.parity` alone (the
  board against its schematic);
- `packaging` (cad-solid's `cad.bounding`): `enclosure-fit` for `pcb.enclosure_fit`;
- `interference` (cad-solid's `cad.clash`): `enclosure-fit` for
  `pcb.enclosure_fit`.

## Where to look next

- `references/guide.md`: gate mechanics, stored vs. refilled zones, antenna keep-out, proposers, full JSON example, library/exclusions, IPC-2221 physics.
- `references/ipc-2221.md`: trace-heating formula, fitted range, route currents, why not IPC-2152.
- `references/kicad-cli.md`: DRC/ERC flags, exit codes, reports, parity.
- `references/fab-limits.md`: fab rules, JLCPCB numbers, adding a fab.
- `references/enclosure-fit.md`: frames, rotations, multi-board fits, contacts, heights, model dirs.
- `references/spice.md`: what `pcb.spice` runs, refuses, and reads.
- `references/battery.md`: power record schemas, NTC math, IEC 60949, sources.
- `references/mismate.md`: mis-mate modes, hazards, coverage rule, reversed cells.
- `references/usb-c.md`: Type-C roles, Rd/Rp tables, EU common-charger scope.
- `references/antenna-keepout.md`: module discovery, rule areas, drawings, refills, stock survey.
- `references/what-slipped-through.md`: defects caught and which gate answers each.
- `references/installing.md`: `kicad-cli` (9/10), ngspice, CadQuery, `pcbnew`, Java, Freerouting.
- `lenses.md`: adversarial review lenses before ordering a board.
