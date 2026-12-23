# hand-ergonomics

Judges **the device as the user holds it, in the device frame**: x right across
the face, y toward the top edge, z out of the face toward the user (mm). On handle
grips, `ergo.digit_reach` counts subjects in ANSUR 1988 (2,208 women, 1,774 men,
aged 17–51, shipped subject-by-subject in `gates/data/`) whose thumb or index
finger reaches every control without a regrip. `ergo.layout_agrees` holds that
declared layout to the exported 3D scene.

**Tools:** `ergo.digit_reach` uses stdlib only (tier 0). `ergo.layout_agrees`
needs `trimesh`, `numpy`, and `manifold3d` (tier 1; skips without them).

## Gates and proposer

| Item | Tier | Measures / Produces | Limit / Notes |
|---|---|---|---|
| `ergo.digit_reach` | 0 | worst-sex share of ANSUR 1988 subjects reaching every judged control (%) | `digit-reach` claim (`>=` or `>`, %); floored to 0.01%; baseline passes at 97.96% women / 99.71% men |
| `ergo.layout_agrees` | 1 | worst cap offset (mm) or structural disagreement count (missing/extra `ctl-<id>`, thick handle, off-axis grip) | pack constants: 0.5 mm (caps & handle grip centres), declared diameter + 1.0 mm; covers `digit-reach` and `control-layout` |
| `ergo.reach_envelope` (proposer) | — | `reach_map.json`, `design_range.json`, `grip_spacing.json`, `fit_counts.json`, `reach_map.svg` | `nopekit propose ergo.reach_envelope -- --layout layout.json --pitch 15 --face=-75,75,-40,20` (settles nothing) |

**Operating context:** `hand_grip_diameter_mm` 25–50 mm and
`hand_user_age_min_years` >= 17. Outside it, a pass does not count (Gap, or
Assumed under an owned `fallback`), while a fail still counts. `ergo.digit_reach`
skips on missing layout or slab grips and errors on malformed grips/controls,
unknown keys, hand axis > 20 deg off perpendicular to handle, or controls behind
the grip centre. Full guard rules and physics: `references/guide.md`.

## What this pack CANNOT settle

- **Comfort, width, height, and mass:** Reach at full extension is not comfort;
  use `cad.bounding` for size and a printed mockup for feel and balance.
- **Slab grips.** No public survey locates the wrist behind a phone/e-reader/flat
  device held at its edges. Declare `kind: slab` (no `hand_grip_diameter_mm`):
  `ergo.digit_reach` skips and REACH reads Skipped. Settle reach with physical
  testing (REACH-HELD in `scaffold/`, `skills/reach-testing/SKILL.md`).
  `ergo.layout_agrees` still checks controls/caps, but without REACH it covers no
  claim and its fail moves no status unless you add a claim tagged
  `control-layout` (below).
- **Children, older joint range, other populations, gloves, force, fatigue, drop
  risk:** Survey is US Army 1988 (age >= 17); younger users need an owned
  `fallback` or another dataset.
- **A wide cap:** A control is a point (below); space bars are judged at centre.
- **Missing scene or mesh libraries:** `ergo.layout_agrees` skips without a scene,
  `ctl-<id>` parts, or `trimesh`/`numpy`/`manifold3d`, holding `digit-reach`
  Skipped until published and installed.
- **Real grip posture & handle mesh artifacts:** Where the hand actually holds
  stays GRIP-POSTURE (settled by testers); uneven tessellation or sharp edges
  skew section diameter (square reads +11% thicker; tilted handle reads thicker).
- **A slab declared as a handle.** Declaring a flat device `kind: handle` fails
  reach and axis checks. Do not declare a real handle `kind: slab` to escape a
  fail: REACH reads Skipped, REACH-HELD does not settle it, and milestones
  requiring REACH stay unready.
- **Percentiles added or one builder's hand:** Never add/subtract percentiles in
  prose (women's P5 reach beyond grip is 42 mm, not 48 mm); let the gate count
  subjects.

## Keys, units and frames

Read under scope `ergo` first (`ergo.hand_grips`), then bare key. Unknown keys on
grips or controls are refused.

| Key | Shape & rules |
|---|---|
| `hand_grips` | `[{id, kind, centre, hand_axis, handle_axis}]`. `kind` required: `handle` (fist round handle) or `slab` (flat/edge; `handle_axis` optional). `centre` on handle axis (mm); `hand_axis` wrist-to-hand (controls at/beyond it); `handle_axis` within 20 deg of perpendicular. |
| `hand_controls` | `[{id, at, normal, operated_by, regrip_reason}]`. `at`: pressed top centre (mm); `normal`: outward press axis; `operated_by`: `[{grip, digit}]` (`thumb`, `index`, `other`); empty list requires `regrip_reason`. |
| `hand_grip_diameter_mm` | Largest handle's perimeter / pi at grip centre (mm); omit on slab-only devices. |
| `hand_user_age_min_years` | Youngest expected user (years, survey min 17). Use the product label/listing age or youngest target user, and cite the source in the reach claim's `rationale`; do not state 17 just to pass. |
| `hand_layout_scene` | GLB/glTF in device frame (mm), nodes `<part>__<body>`, controls named `ctl-<id>__0`. Optional if `meshes` is published. |
| `meshes` | cad-solid mesh map (`{part: path}`, aliases `solids`, `parts`) used when `hand_layout_scene` is absent. Publish `cad.meshes` or `hand_layout_scene` if `fdm-print` is also live. |

**A control is a point.** `at` is the pressed top centre. If a wide cap fails at
its centre, the fail stands even if its near end actuates: REACH-HELD does not clear
REACH (it resolves GRIP-POSTURE only). Move the cap toward the wrist, or record a
person's go-ahead at spend (`nopekit export <milestone> --proceed --why "..."`).
`extent` is refused.

## Tag vocabulary

| Tag | Covers |
|---|---|
| `digit-reach` | Population reach claim; bound by both `ergo.digit_reach` and `ergo.layout_agrees` (use this, never broad `ergonomics`). |
| `control-layout` | Declared-vs-drawn layout claim; bound by `ergo.layout_agrees` alone (needed on slab devices). |

## Claims and milestones to start from

Find `<pack>` via `nopekit packs list --verbose`, check for filename clashes, and
copy interactively so existing records are never overwritten:

```sh
ls <pack>/scaffold/claims/ <pack>/scaffold/milestones/ claims/ milestones/
cp -i <pack>/scaffold/claims/*.json claims/
cp -i <pack>/scaffold/milestones/*.json milestones/
```

- `claims/REACH.json` (measurable, >= 95% per sex).
- `claims/GRIP-POSTURE.json` (assumption: set `owner` and record via `nopekit claim physical GRIP-POSTURE assume`; leave `mechanism.by` unset/none because `by: human` makes it an expert judgment requiring `authority` instead of `owner`).
- `claims/REACH-HELD.json` (physical, resolves GRIP-POSTURE; protocol in `skills/reach-testing/SKILL.md`).
- `milestones/reach-first-print.json` (REACH) and `milestones/reach-board-order.json` (REACH + REACH-HELD; add board claims before spend).

**On a slab device**, copy GRIP-POSTURE and REACH-HELD and omit REACH. In
GRIP-POSTURE, replace "handle" with "edge" and rewrite its `rationale` (before
the owner records it) to explain what the grip marks mean without a reach count.
Remove REACH from milestones (or omit the first-print milestone and record
REACH-HELD directly on the design: `skills/reach-testing/SKILL.md`, step 2), and
add `claims/LAYOUT.json` tagged `control-layout` only to the board order (run
`nopekit check --tier 1`):

```json
{"statement": "Every drawn control is declared, every declared control is drawn, and each cap is within 0.5 mm of its declared position",
 "kind": "measurable",
 "acceptance": {"quantity": "declared layout agreement", "comparator": "<=", "limit": 0.5, "units": "mm"},
 "rationale": "the testers press the controls that the layout declares, so a drawn control that the layout leaves out is never pressed",
 "tags": ["control-layout"],
 "mechanism": {"how": "ergo.layout_agrees reads the exported scene: each declared control is drawn as part ctl-<id>, each drawn ctl-* part is declared, and each cap top lies within 0.5 mm of its declared at",
               "evaluators": ["ergo.layout_agrees"]}}
```

## Open questions

- Is 20 deg the right tolerance between hand axis and handle axis for oblique power grips?
- Worst sex (current) vs. a stated pooled sex mix?
- A slab-grip anchor from the 2014 functional-area model once reproduced (`references/reach-model.md`).
- Highlighting disagreeing controls on cad-solid's `assembly` view without dangling locators.

## Where to look next

- `references/guide.md`: full layout guard mechanics, scene/node naming, proposer walkthrough, physics, common failure modes, and full scope limits.
- `references/anthropometry.md`: ANSUR 1988 definitions, percentile pin, and ANSUR II cross-check.
- `references/reach-model.md`: wrist anchor, girth term, error bounds, and slab grips.
- `references/what-slipped-through.md`: why this pack exists.
- `skills/reach-testing/SKILL.md`: measuring testers, running REACH-HELD, and recording results.
- `gates/data/PROVENANCE.json`: URLs, hashes, and derivation of the shipped ANSUR table.
- `lenses.md`: adversarial ergonomics review lenses.
