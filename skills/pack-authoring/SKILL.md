---
name: pack-authoring
description: Build a new nopekit pack — a reusable validation capability for a physical domain (CFD, FEA, thermal, chemical, optics, machining, sourcing). Use when a claim has no gate and the extension protocol has been followed, when wrapping a solver or analysis tool as a gate, when extracting existing validation code into a shareable pack, or when someone wants to contribute a capability back to nopekit.
---

# Authoring a nopekit pack

A pack turns a one-off project gate into a reusable, self-testing, contributable domain capability.
Read `${CLAUDE_PLUGIN_ROOT}/docs/PACK_FORMAT.md` for the full contract; this skill is the procedure.
(Where a host does not expand `${CLAUDE_PLUGIN_ROOT}`, use the directory two levels above this file.)

## Before you start

1. **Follow `${CLAUDE_PLUGIN_ROOT}/docs/EXTENSION_PROTOCOL.md` first.** A pack is step 7 — name the exact physical quantity, build a tier-0 analytic bound first, choose the standard open tool deliberately, and prove a negative control fires before packaging.
2. **One domain per pack.** If `pack.json`'s `description` needs multiple sentences or joins unrelated domains, split it.

## Procedure

### 1. Directory layout
No generator command exists — create an ordinary directory under `.nopekit/packs/<name>/` (or `packs/<name>/` in this repo): `pack.json`, `PACK.md`, `lenses.md`, `gates/`, `selftest/` (`baseline.json` + known-bad fixtures), `references/`, and optional `views/`, `proposers/`, `skills/<name>/SKILL.md`, `sourcing.md`.
Use lowercase hyphenated names that include the tool when it matters (`cfd-openfoam`, `pcb-kicad`, `fdm-print`).

### 2. Write `pack.json` (Tier 1)
Every agent sees `pack.json` at discovery time:
- Keep `description` to one clear line and populate `settles` with phrases humans actually say (`"overhang angle"`, `"righting moment"`).
- State `origin` honestly (extracted from real hardware, validation benchmark, paper).
- Declare `basis` honestly at pack level and on `@gate(..., basis=...)`: `established` (external non-AI tool's own verdict), `sourced` (cited standard/textbook/datasheet in `references/`), or `model-only` (custom logic, even over library primitives). Never `grounded`.
- Declare tools that only emit options or evidence under `provides_proposers` (`{"id", "basis", "description", "run"}` under `proposers/`). Proposers write into `$NOPEKIT_PROPOSAL_DIR` and need no control.

### 3. Write gates for the traced context (start with tier-0)
Ship at least one cheap tier-0 analytic gate before expensive solvers (or explain why none exists under `PACK.md`'s "cannot settle" section).

Every gate receives an isolated traced `GateContext` (`ctx`) whose reads key the verdict cache:
- **Gate IDs:** `<scope>.<what>` (no `/`, `\`, `..`, `:`, or case-only duplicates).
- **Read-only inputs:** Never mutate `ctx.params` (`GateInputWriteError` — call `ctx.params.copy()` if needed). `ctx.extra` is private to one gate. Share parsed files across gates via `ctx.load_file(path, loader=fn)` (module-level loader; copy before mutating) so every caller records the file read.
- **Keep off sweep internals & global caches:** Never touch `ctx.memo` (except `ctx.memo is None`) or `ctx.trace`. Keep no module-level dict caches (`nopekit doctor` flags them under `memos`); load local helpers via `nopekit.modelio.load_path(path)` or string-literal `importlib.import_module("...")` so edits re-key the cache.
- **File existence is a read:** `os.path.isfile`, `exists`, `isdir`, `getsize`, `pathlib`, and literal `glob` under the project/pack are traced; never decide on mtime or paths outside the project.
- **Declare dependencies & alternatives:** Use `requires_tools`, `requires_python`, and `requires_one_of` (`["python:manifold3d", "tool:openscad"]`) on `@gate` instead of probing and skipping inside the body.
- **Acceptance limits live in claims, never gate code:** Read claims via `ctx.ledger.claim(id)` and limits via `ctx.acceptance(claim_or_tag)`. Return `passed=acc.holds(value)`, `limit=acc.limit`, `comparator=acc.comparator.value`, and **the units your arithmetic actually computes in** (never echo `acc.units`). Round before comparing so a fail never prints `0.5 mm (limit 0.5 mm)`. Never branch on the limit value itself (qualification scales limits `x0.1/x0.5/x2/x10`).
- **Verdict fields:** Always pass bool `passed=True|False` and read verdicts via `Verdict.outcome` (`"error" | "skipped" | "pass" | "fail"`). Set `comparator` whenever returning a finite `limit`, and set `settles` on the spec to match claim quantities. Leave `Verdict.rho`, `Verdict.cpu_s`, `Verdict.unqualified`, `Verdict.blocked_by`, and `Verdict.blocked_kind` to the spine (`run_gate` overwrites/clears them).
- **Operating context:** Declare `operating_context={"key": (lo, hi)}` (using `None` for open ends) whenever a correlation has a fitted validity range. Every pass must read every declared key; outside the range, a pass becomes Gap while a fail still counts.
- **Amber safety:** `nopekit model trace` runs gates in a temp copy — read everything via `ctx` (`ctx.root`), never hardcoded repo paths.

### 4. Negative controls, known-good controls, and qualification
Every gate must prove it can fail on a **physically realistic defect** in the exact quantity it checks (deleted mesh face, 1.5x part scale, 0.5 mm clash, 1/4 beam depth — never corrupt/empty garbage).
- **Seal every fixture:** Build from `selftest/baseline.json` (with `_claims` for gates reading `ctx.acceptance`), never by mutating the host project's `ctx.params`:
  ```python
  return dataclasses.replace(ctx, params={**_baseline(), "kg_m": 0.62})
  ```
- **Paired channels (`good=`):** A gate must both pass its known-good control and fail its known-bad control through the same channel. If the negative control injects inputs via `ctx.extra`, declare `good="module:fn"` on `NegativeControl` delivering the baseline via the exact same `ctx.extra` keys.
- **Mutations (project / non-bundled packs):** Qualification also pushes each numeric input until the measured value lands 15% past `limit` and requires those runs to fail. Always report `measured` against `limit`.
- Test single gates fast with `nopekit gate selftest --only <gate-id>`.

### 5. Views, locators, and tags
- **Views (`views/*.py`):** Register `@viewgen(id=..., kind=ViewKind.MODEL3D|IMAGE|CHART, ...)` returning byte-stable assets (no timestamps/random IDs) and emit `Locator(view=..., target=..., label=..., value=...)` from gates only where coordinates/nodes are certain. Document node names in `PACK.md`, return evidence files from `ctx.out_dir` in `evidence=[...]`, and check locator warnings with `nopekit site build`. Contract: `${CLAUDE_PLUGIN_ROOT}/docs/SITE_CONTRACT.md`.
- **Claim tags & validity guards (`needs`):** Gates list all tags they bear on; claims use narrow tags. Ship a **validity guard** (e.g., slenderness, Biot number, Reynolds regime) and declare `needs=["<pack>.<guard>"]` on dependent gates when: (1) every guard failure invalidates the dependent, (2) the guard passes the dependent's negative control (isolated — checked by `packs validate`), (3) the guard's tier is `<=` the dependent's, and (4) both gates are in the same pack.

### 6. Three-tier documentation & review assets
- **`PACK.md` (Tier 2 — <= 150 lines):** Concise gate table, **"What this pack CANNOT settle"** (required), units/frames, projection keys, claim tags, and a `Where to look next` index pointing to `references/`. Never let `PACK.md` exceed ~150–200 lines.
- **`references/` (Tier 3 — loaded on demand):** Deep essays, worked examples, solver settings with rule-3 rationale, failure-mode catalogues, and vendor process tables.
- **`lenses.md`:** Short, sharp adversarial review checklist (concrete failure questions, not vague advice).
- **`skills/<name>/SKILL.md` (optional):** Domain how-tos (meshing, reading solver logs) printed by `nopekit packs skills`; every `skills/<name>/` dir must contain a `SKILL.md`.
- **`sourcing.md` (optional):** Procurement/MOQ/finish rules not found in datasheets.

### 7. Validate and attach admission evidence
```sh
nopekit packs validate <name>
nopekit gate selftest --pack <name> --junit <file>.xml
```
`packs validate` checks layout, tier-2 `PACK.md`, and tiers 0–1 controls (including seal and channel parity). `gate selftest --pack` runs every tier and writes JUnit admission evidence for the PR (note any skipped controls explicitly).

## Extracting a pack from an existing project
1. Locate existing assertions, threshold checks, and DRC/validation scripts; map each to `claims` and `settles`.
2. Separate project parameters from reusable domain defaults (keep defaults overridable).
3. Add a sealed negative control that proves the extracted check actually fails.
4. Carry the "what slipped through" comments into `references/`.

## Anti-patterns
- No tier-0 gate (nobody runs a 20-minute loop during iteration).
- Returning a number without judging against `ctx.acceptance` (logger, not a gate).
- Hard-coding one project's constants or leaking host `ctx.params` into fixtures.
- Skipping negative controls because a check "obviously works."
- Putting Tier-3 essays into `PACK.md` (keep `PACK.md` <= 150 lines; push depth to `references/`).
