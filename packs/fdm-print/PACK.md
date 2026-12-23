# fdm-print

Filament printability across eight gates: five instant tier-0 checks, two
tier-1 mesh checks, and optional OrcaSlicer 2.4.2 toolpath slicing (tier 2).

- **Frame and units:** **mm, mm², mm³, degrees, g, g/cm³, mm/s, hours**. Every
  gate judges **one printed part** (or each part of a print set) **in its print
  orientation with the bed at Z=0** — never assembly coordinates. Export a
  separate print set if assembly pose differs. Keys describe one part
  (`part_bbox_mm`) or per-part maps (`bbox_by_part_mm`), distinct from
  `cad-solid`'s `assembly_bbox_mm`.
- **Prerequisites:** Tier-0 gates need Python only. `fdm.overhang` and
  `fdm.bridge_span` need `trimesh` + `numpy`. `fdm.slice` needs `orca-slicer`
  2.4.2 on `PATH`, `slicer_presets`, and `max_bridge_mm`. Missing tools report
  **SKIPPED**.

## What this pack settles

`fdm.process_model_valid` is the prerequisite (`needs`) of every other gate. A
mesh-only project with no bounding box skips throughout until `part_bbox_mm` or
`bbox_by_part_mm` is published. Defaults live inline in `gates/printability.py`
and `gates/mesh.py`; every threshold is overridable from the projection.

| Gate | Tier | Basis | Needs | Summary |
|---|---|---|---|---|
| `fdm.process_model_valid` | 0 | `model-only` | — | Units/volume sanity, wall ≥1 bead, floor ≥1 layer, ratios |
| `fdm.bed_fit` | 0 | `model-only` | `fdm.process_model_valid` | Footprint vs bed − 2× brim (XY) and Z height (1 or set) |
| `fdm.min_wall` | 0 | `model-only` | `fdm.process_model_valid` | Thinnest XY wall vs 3 perimeters (1 part or map) |
| `fdm.layer_alignment` | 0 | `model-only` | `fdm.process_model_valid` | Utilisation derated by layer knockdown (`layer-alignment`) |
| `fdm.print_time_est` | 0 | `model-only` | `fdm.process_model_valid` | Est. hours & grams vs ceilings (`cost`, `print-time`) |
| `fdm.overhang` | 1 | `model-only` | `fdm.process_model_valid` | Solid check + area past limit + 0.5° tol (`supports_by_part`) |
| `fdm.bridge_span` | 1 | `model-only` | `fdm.process_model_valid` | Solid check + longest ceiling ≥1 bead² (bridge/cantilever) |
| `fdm.slice` | 2 | `model-only` | `fdm.process_model_valid` | Orca 2.4.2 refusals, warnings, pose, bridge runs (`slicer`) |

## What it does NOT settle

- **Print orientation:** this pack cannot tell whether a mesh is in assembly
  coordinates, nor choose an orientation (`references/orientation.md`).
- **Full toolpath validation:** `fdm.slice` checks refusals, warnings, pose,
  extents, and unsupported bridge runs — not dropped sub-nozzle fins, seams,
  cooling conflicts, or slicer-estimated time/mass.
- **Dimensional accuracy, warp, adhesion, or support removal:** tolerances need
  physical caliper checks (`sourcing.md`, `lenses.md`). `supports_by_part` is
  not checked against slicer presets or tool access for removal.
- **Strength or exact print time:** `fdm.layer_alignment` is a screen (9–13%
  optimistic near φ ≈ 45° vs Hankinson); `fdm.print_time_est` is ±30%;
  `fdm.min_wall` treats cosmetic fins and load paths alike; floors are held
  only to ≥1 layer; cantilever limits are rules of thumb, not sag models.
- **Plate layout or set completeness:** multi-part gates judge each part alone
  (no bed packing or combined time) and cannot spot omitted parts.
- **Mesh quality or non-FDM processes:** checks watertightness/winding only
  (no slivers or self-intersection); filament extrusion only (no resin/SLS).
  Full caveats, outcome ladder, and failure modes live in `references/guide.md`.

## Projection keys

Scope order (highest first): `fdm.<key>` (or `"fdm": {…}`), `fdm-print.<key>`,
then bare key (aliases left to right). **A set (`mesh_paths`) wins over
`mesh_path`.** Overhang angle is from vertical (0° wall, 90° ceiling);
`layer_alignment` uses its complement `phi` from the layer plane. Run
`nopekit doctor` to detect key collisions across packs.

| Key (aliases) | Shape / units | Meaning |
|---|---|---|
| `part_bbox_mm` (`bbox_mm`, `bbox`, `footprint_mm`) | `[x, y, z]` mm | Single-part extent in print pose |
| `part_volume_mm3` (`volume_mm3`, `solid_volume_mm3`) | float mm³ | Single-part solid volume (+ opt. `surface_area_mm2`) |
| `part_min_wall_mm` (`min_wall_mm`, `thinnest_wall_mm`, …) | float mm | Measured thinnest XY wall across layers |
| `part_min_floor_mm` (`min_floor_mm`, `thinnest_floor_mm`) | float mm | Opt. measured thinnest Z floor/web |
| `mesh_path` (`stl_path`, `part_mesh`, `geometry_path`) | path | Single-part mesh, bed at Z=0 (`part_name` opt.) |
| `mesh_paths` (`parts`, `part_meshes`, `mesh_path_by_part`) | `{name: path}` / `[path]` | Multi-part set (wins over `mesh_path`) |
| `bbox_by_part_mm` (`print_bbox_by_part_mm`, …) | `{name: [x,y,z]}` mm | Per-part print extents (`bed_fit`, guard) |
| `part_min_wall_by_part_mm`, `part_min_floor_by_part_mm` | `{name: mm}` | Per-part XY walls (`min_wall`) & Z floors |
| `part_volume_by_part_mm3`, `surface_area_by_part_mm2` | `{name: mm³/mm²}` | Per-part volumes (`print_time_est`) & areas |
| `bed_x_mm`, `bed_y_mm`, `bed_z_mm` (`bed_xy_mm`), `brim_mm` | float mm | Build volume & brim/side (default 5 mm) |
| `nozzle_d_mm`, `extrusion_width_mm`, `layer_height_mm`, `perimeters` | mm / int | Process params (default 3 perimeters) |
| `print_speed_mm_s`, `infill_fraction`, `filament_density_g_cm3` | mm/s, 0–1, g/cm³ | Speed & material (0.20, 1.24 PLA) |
| `max_print_time_h`, `max_filament_g` | h, g | Time & single-spool mass ceilings |
| `build_axis` (`layer_normal`, `print_axis`) | `[x,y,z]` / `"z"`/`"-y"` | Build direction (default `[0, 0, 1]`) |
| `load_axis` (`primary_load_axis`, `load_direction`) | `[x,y,z]` / `"z"`/`"-y"` | Load axis (`utilisation`, `utilisation_kind`) |
| `overhang_limit_deg`, `overhang_tessellation_tol_deg` | deg | Overhang limit (45°) & tess tol (0.5°) |
| `max_bridge_mm`, `max_cantilever_mm`, `min_ceiling_area_mm2` | mm, mm² | Span limits & ceiling floor (1 bead²) |
| `supports_by_part` (`print_supports`) | `{part:{supports,reason}}` | `tree \| normal \| none` (exterior only) |
| `slicer_presets` | `{machine,process,filament,…}` | Orca 2.4.2 preset paths (+ `<part\|glob>`) |

## Claim tags

Each gate carries a narrow tag; broad tags stay on the printability gates.

| Tag | Use it on a claim about | Gates that bear on it |
|---|---|---|
| `bed-fit` | the part fitting the build volume with its brim | `fdm.bed_fit` |
| `perimeters` | the thinnest wall carrying three perimeters | `fdm.min_wall` |
| `overhang` | faces the machine prints without support (or on stated support) | `fdm.overhang` |
| `bridge-span` | ceilings bridged or cantilevered | `fdm.bridge_span` |
| `slicer` | the part slicing clean on the named presets | `fdm.slice` |
| `layer-alignment` | the primary load not carried across the layer bonds | `fdm.layer_alignment` |
| `print-time` | print time and filament mass | `fdm.print_time_est` |
| `process-validity` | the pack's own rules applying at all | `fdm.process_model_valid` |
| `printability`, `fdm`, `additive`, `manufacturability` | the part printing at all | `fdm.bed_fit`, `fdm.min_wall`, `fdm.overhang`, `fdm.bridge_span` and the guard |
| `structural` | load paths (shared with structural packs) | `fdm.layer_alignment` and the guard |
| `cost` | money and machine time | `fdm.print_time_est` |

`fdm.process_model_valid` keeps broad tags as every gate's prerequisite.

## Where to look next

- `references/guide.md` — full caveats, multi-part verdict format & outcome
  ladder, `print_part` view & `<part>__<body>` node names, `supports_by_part`
  rules, `fdm.slice` guard matrix & preset groups, physics, failure modes, and
  0.3.0 migration.
- `references/slicer.md` — installing OrcaSlicer 2.4.2 and writing presets.
- `references/orientation.md` — trading off strength, finish, support, and time.
- `references/geometry_rules.md` — holes, threads, clearances, and full keys.
- `selftest/baseline.json` — worked passing projection with `_aliases`
  (`selftest/baseline_mesh.py` builds the solid).
- `gates/fdm_print_fold.py` — shared multi-part fold and locator budget.
- `sourcing.md` — filament materials: temps, warp, UV/moisture, tolerances.
- `lenses.md` — adversarial review dimensions before printing.
