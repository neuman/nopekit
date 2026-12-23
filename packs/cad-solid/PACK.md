# cad-solid

Solid-geometry validation for exported mechanical **assemblies** on triangle
meshes: solid validity, unintended part interference, minimum clearance, wall
thickness, envelope/CoM, and assembly connectivity.

- **Frame and units:** Z-up, right-handed; **mm, mm², mm³, degrees**. Meshes
  must already be placed in the **assembly frame** (never part-local origins).
  Keys describe the whole assembly (`assembly_bbox_mm`), not one printed part
  (`fdm-print`'s `part_bbox_mm`).
- **Prerequisites:** `cad.bounding` needs Python only (tier 0). Mesh gates
  need `trimesh` + `numpy`; `cad.wall_thickness` needs `scipy` or `networkx`
  (`rtree` or `embreex` recommended on large parts); `cad.clash` needs
  `manifold3d`, headless Blender, or OpenSCAD; `cad.clearance` needs
  `manifold3d`. Missing tools report **SKIPPED**.

## What this pack settles

Sweep order is registration order. A failed prerequisite (`needs`) skips
downstream gates so an open or inverted mesh cannot produce a false-green
boolean or ray cast.

| Gate | Tier | Basis | Needs | Summary |
|---|---|---|---|---|
| `cad.bounding` | 0 | `model-only` | — | Assembly bbox, volume, CoM vs `*_limit_*` |
| `cad.watertight` | 1 | `model-only` | — | Closed 2-manifold (0 open/non-manifold edges) |
| `cad.is_volume` | 1 | `established` | — | Positive signed volume and outward winding |
| `cad.degenerate_faces` | 1 | `model-only` | — | 0 duplicate verts (non-STL), 0 zero-area faces |
| `cad.wall_thickness` | 1 | `model-only` | `cad.watertight` | Inward ray per face vs part/box min (`wall`) |
| `cad.clash` | 1 | `model-only` | `cad.is_volume` | 0 overlaps (volume + depth; seated depth-only) |
| `cad.clearance` | 1 | `established` | `cad.is_volume` | Min gap on `clearance_pairs`, ≤10 mm (`clearance`) |
| `cad.assembly_connected` | 1 | `model-only` | `cad.is_volume` | Coverage (all parts held) + declared mates/chains |

## What this pack CANNOT settle

- **Design intent or projection sync:** `cad.bounding` reads projection
  numbers only and never opens meshes; stale numbers pass silently.
- **More than one pose:** `cad.clash`, `cad.clearance`, and
  `cad.assembly_connected` judge the exported pose only. Sweep moving
  mechanisms (`references/travel_sweeps.md`).
- **Clearance via `cad.clash`, or clashes on touching faces:** `cad.clash`
  checks shared material (coplanar bounding-box contact passes). Minimum gaps
  belong to `cad.clearance` (10 mm cap; chord sag inflates gaps on curves).
- **Intended mates or per-face contact:** without declarations,
  `cad.assembly_connected` proves every part touches *something*, not which
  partner or face. Declare `role: "required"`, `mating_pairs`, or
  `assembly_chains`.
- **Wall completeness or sliver quality:** `cad.wall_thickness` is a ray
  sampler (skips slivers <0.0057 mm altitude, edge-grazing rays, and
  `wall_exempt_parts`); `cad.degenerate_faces` ignores non-zero-area slivers
  and cannot find duplicate STL vertices (welded at 1e-4 mm); no
  self-intersection test exists.
- **Stress, thermal, tolerance stacks, or kernel healing:** see `lenses.md`,
  `references/tolerance_healing.md`, and `references/guide.md` for full limits.

## Projection keys

Scope order (highest first): `cad.<key>` (or `"cad": {…}`), `cad-solid.<key>`,
then bare key (aliases left to right). Meshes load unprocessed (except STL
weld). Omit populated PCBs (use `pcb-kicad`); a bare board body may be
included with `wall_exempt_parts`. Run `nopekit doctor` to spot collisions.

| Key (aliases) | Shape / units | Meaning |
|---|---|---|
| `meshes` (`solids`, `parts`) | `{name: path}` / `[path]` | Placed solids in assembly frame |
| `assembly_bbox_mm` (`bbox_mm`) | `[X, Y, Z]` mm | Whole assembly envelope (3-list) |
| `assembly_bbox_limit_mm` (`bbox_limit_mm`) | `[X,Y,Z]` / scalar mm | Envelope limit (`cad.bounding`) |
| `assembly_volume_mm3` (`volume_mm3`) | float mm³ | Summed solid volume |
| `assembly_volume_limit_mm3` (`volume_limit_mm3`) | float mm³ | Optional volume budget |
| `assembly_com_mm` (`com_mm`) | `[X, Y, Z]` mm | Assembly CoM (3-list) |
| `assembly_com_target_mm`, `assembly_com_tol_mm` (`com_*`) | `[X,Y,Z]`, float mm | Optional CoM target & tol |
| `process_min_wall_mm` (`min_wall_mm`) | float mm | Process min wall **limit** |
| `process_min_wall_mm_by_part` | `{name\|glob: mm}` | Per-part/pattern wall limit |
| `wall_exempt_parts` | `{part: reason}` | Exact part names skipped |
| `wall_exceptions` | `[{part,box_mm,min_mm,reason}]` | Assembly-frame local wall box |
| `clearance_pairs` | `[{pair:[a,b], reason}]` | Pairs for `cad.clearance` |
| `clash_allow` | `[{pair, reason, role?}]` | Overlap waiver; `role:"required"` |
| `bonded_joints` | `[{pair:[a,b], reason}]` | Waives volume; 0.05 mm depth |
| `organic_parts` / `sliding_fits` | `[part]` / `[[a,b]]` | Curved tol (3 mm³/0.05 mm); no allowlist |
| `clash_tolerance_mm3`, `clash_tolerances_mm3` | float / `{"a\|b":mm³}` | Optional volume tol overrides |
| `clash_depth_tol_mm`, `clash_depth_tols_mm` | float / `{"a\|b":mm}` | Optional depth tol overrides |
| `max_mating_gap_mm` (`mating_tolerance_mm`) | float mm | Gap limit (coverage floor 0.05) |
| `mating_pairs` (`assembly_joints`) | `[{pair,reason,tol_mm?}]` | Required non-interfering mates |
| `assembly_chains` (`mating_chains`, `linkages`) | `{name:{chain,reason,tol_mm?}}` | Ordered contact chains |
| `free_standing_parts` (`unattached_parts`, `context_parts`) | `[{part, reason}]` | Exempt from coverage |
| `mating_samples` | int (default 2000) | Surface samples per part/pair |

Wildcards (`"*"`), missing `reason`, unknown `role`, or `sliding_fits` in
`clash_allow` / `bonded_joints` **FAIL** the gate outright.

## Claim vocabulary

Use the narrowest tag that fits. `geometry` and `cad` bind every gate except
`cad.clearance`, which carries `clearance` only.

| Tag | Use it on a claim about | Gates that bear on it |
|---|---|---|
| `envelope` | the part fitting inside a stated bounding volume | `cad.bounding` |
| `packaging` | what has to fit around or inside what, at assembly level | `cad.bounding` |
| `wall` | a minimum or maximum material thickness | `cad.wall_thickness` |
| `clearance` | declared pairs of parts at least the claim's distance apart, at one pose | `cad.clearance` |
| `interference` | two named parts sharing material | `cad.clash` |
| `connectivity` | every part being held by something, and two named parts being in contact | `cad.assembly_connected` |
| `linkage` | a DECLARED drive or control chain being continuous end to end | `cad.assembly_connected` (only where the chain is declared) |
| `fit` | a mating pair going together as intended | `cad.clash`, `cad.assembly_connected` |
| `assembly` | the placed assembly as a whole, in its assembly frame | `cad.clash`, `cad.assembly_connected` |
| `mesh-validity` | the exported triangle mesh being a valid solid: closure, winding, degeneracy, and nothing else | `cad.watertight`, `cad.is_volume`, `cad.degenerate_faces` |
| `mesh` | the exported triangle mesh as a file: closure, winding, degeneracy | `cad.watertight`, `cad.is_volume`, `cad.degenerate_faces` |
| `manufacturability` | a process being able to make the thing as exported | `cad.watertight`, `cad.is_volume`, `cad.degenerate_faces`, `cad.wall_thickness` |
| `mechanical` | a physical-arrangement assertion that is not purely geometric | `cad.bounding`, `cad.clash`, `cad.assembly_connected` |
| `geometry` | broad; prefer a narrower tag above whenever one fits | every gate here but `cad.clearance` |
| `cad` | broad; the domain, not a quantity. Prefer a narrower tag | every gate here but `cad.clearance` |

## Where to look next

- `references/guide.md` — full caveats, seated layers, allowlist/bonded rules,
  connectivity algorithm, `assembly` view & `<part>__<body>` node names, wall
  exceptions, failure modes, baseline, and control matrices.
- `references/mesh_hygiene.md` — export settings, repair order, `process=True`.
- `references/tolerance_healing.md` — kernel tolerance inflation and drift.
- `references/travel_sweeps.md` — multi-pose sweeps for moving mechanisms.
- `references/swelling_allowance.md` — pouch-cell swelling as `cad.clearance`.
- `selftest/baseline.json` — worked passing projection with `_aliases`.
- `lenses.md` — adversarial review dimensions before fabrication.
- `sourcing.md` — exchange formats, tessellation, and quoting-tool pitfalls.
