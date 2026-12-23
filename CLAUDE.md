# Working on nopekit

nopekit takes a design from a sketch to a validated physical thing:

```
requirements  ->  claims  ->  gates  ->  packs  ->  readiness report
```

Read [`METHOD.md`](METHOD.md) first — ten rules, and everything in `src/` exists to make one of them mechanical.
**Using** nopekit (rather than working on it)? Start in `skills/nopekit/SKILL.md` and `nopekit doctor`.

## Run it

```sh
PYTHONPATH=src python3 -m nopekit --help
PYTHONPATH=src python3 -m tests.fast       # fast invariant tier in parallel (~35-65 s): run each iteration
PYTHONPATH=src python3 -m tests.run        # full 3,650-test suite in parallel: run before checkpoints & commits
PYTHONPATH=src python3 -m unittest discover -s tests   # serial stdlib discovery (CI compatibility)
cd examples/bracket && PYTHONPATH=../../src python3 -m nopekit check
```

No install step and no dependencies. `trimesh` + `numpy` are optional for mesh packs (without them those gates report SKIPPED, which is tested).

**Committed bracket outputs (`examples/bracket`):**
- **Verdict cache**: any code edit (not comments/docstrings) to `models.py`, `gates.py`, `modelio.py`, or `verdicts` (or the bracket's model/gates/selftest) must regenerate the bracket's verdict cache (`examples/bracket/README.md` -> "The committed cache"). `tests/test_bracket_cache.py` goes red until updated.
- **Round record (`.nopekit/round.json`)**: a change that moves cache, composition (`claims.py`), `graph.py`, `rounds.py`, `report.requirement_statuses`, `_disagreement`, or bracket records must end with `PYTHONPATH=../../src python3 -m nopekit round` in `examples/bracket`.
- **Trace (`.nopekit/trace/`)**: a change to the bracket's model, to how the trace observes (`derivation.HARNESS`), to a gate that covers C2 or C3, or to their acceptance condition runs `nopekit model trace` and then `nopekit round`, in that order, in the foreground.

## Invariants — do not break these

All 16 mechanical honesty invariants and their exact `INVARIANT_CLASSES` test mapping live in [`docs/INVARIANTS.md`](docs/INVARIANTS.md) (enforced by `tests/test_meta.py`). Read it before editing the spine, verdict cache, channels, or site truth checker. Summary:

1. Skipped gate is never a pass.
2. Errored gate is never a pass (and reads louder than skipped).
3. Registry refuses a gate with no negative control (proposers are separate).
4. Report never lists a claim Checked unless every gate passed, is qualified, and meets `ctx.acceptance` in its own units.
5. Pack fixtures are SEALED (`selftest/baseline.json`, never host `ctx.params`).
6. Every pack ships a passing baseline so its controls actually run in CI.
7. Stale verdicts, moved articles, behind round records, and mismatched traces are never served as current.
8. Index never disagrees with records; no command writes a record it was not asked to write.
9. Verdicts count only from evaluators qualified at their current version (known-good + known-bad + mutations for project gates + operating context).
10. Unestablished prerequisites (`needs`) are never a pass downstream.
11. Physical results, owners, and expert judgments count only through the human shell channel (sealed, chained; fails never lose power to fail except on a distinct exported article).
12. No reader says more than `claims.compose` / `claims.unresolved`; `export` re-executes everything a spend requires.
13. Preferences (`prefer`) count only through the human shell channel, sealed and bound to what the person read.
14. Site never says more than the resolution; browser computes no truth; stamped prose and content-bound figures flag drift.
15. Mutation passes, trace builds, and amber runs write nothing in the project and never overstate inconclusive runs.
16. Sensitivity trace says only what it observed (never marks untraced choices independent; partial traces never written).

## House rules

- **`src/nopekit/` is standard library only.** Zero third-party imports (AST-checked in CI).
- **Generated files are outputs, not sources.** Never hand-edit outputs; fix the model or records.
- **Every constant carries its provenance** — why this value, and *what was tried and rejected*.
- **The site renders records and cache; it never computes truth.** Plain HTML/CSS/ES modules, no build step.
- **Comments say what slipped through.** Name the failure a guard exists to stop.
- **No reference to the parent project** outside [`docs/ORIGINS.md`](docs/ORIGINS.md) (test-enforced).
- **Self-linting superset repo format:** nopekit repos stay Eddy-compliant (`receive.py`, `validate`, `candidate`, `hook`) independently of any server.

## Where facts live

Each fact has one home; everything else is an output. See [`docs/SPINE_CONTRACT.md`](docs/SPINE_CONTRACT.md) for full details and limits.

- **Records** (tracked, strict JSON, one file per record): `requirements/<id>.json`, `claims/<id>.json`, `params/`, `decisions/`, `needs/`, `inputs/<id>.json`, `results/<claim-id>.json` (sealed/chained, human channel), `views/*.json`, `milestones/<name>.json`, `exports/<name>.json` (sealed/chained, `export`), `preferences/<decision-id>.json` (sealed/chained, `prefer`), `groups/<id>.json`, and `.nopekit/project.json`.
- **Model & site text** (tracked): `model/*.py` owns parameter values/units/rationale; `site/content/` holds agent prose stamped by `site stamp`; `spec/packs.json` pins packs for `validate`.
- **Tracked caches & outputs**: `.nopekit/verdicts/<gate id>/`, `.nopekit/trace/`, `.nopekit/round.json` (written only by `round`), `site/data/` and `site/assets/` (baked by `site build`).
- **Ignored outputs**: `.nopekit/ledger.json` (rebuilt index — never truth), `.nopekit/cache/`, `.nopekit/obs/`, `.nopekit/out/`, `REPORT.md`, `out/<milestone>/`, `site/data/build.json`, `site/assets/live/`.

## Layout

| Path | What |
|---|---|
| `src/nopekit/` | stdlib-only spine (`models.py` types, `store.py` records, `claims.py` composition, `gates.py` registry, `verdicts/` cache & resolver, `cli/` commands, `report.py`, `site.py`/`page.py`/`prose.py`, `receive.py`/`vcs.py` self-linting, `derivation.py`/`graph.py`, `packs.py`, `milestones.py`, `rounds.py`, `scores.py`/`coverage.py`/`interview.py`) |
| `packs/` | 14 bundled domain packs (`pack.json`, ~150-line `PACK.md`, `references/`, `gates/`, `proposers/`, `selftest/`) |
| `skills/` | `nopekit` and `pack-authoring` skills across Claude Code, Codex, Cursor, Antigravity |
| `hooks/`, `server/` | Stop hook (`stop.py`), local `cand/*` lint hook (`lint_ref.py`), Eddy `server/pre-receive` wrapper |
| `examples/bracket/` | zero-dep reference project with committed cache, round record, and trace |
| `tests/` | honesty invariants, pack controls, and parallel stdlib runner (`tests/run.py`, `tests/fast.py`) |
| `docs/` | `INVARIANTS.md`, `SPINE_CONTRACT.md`, `EDDY_CONTRACT.md`, `SITE_CONTRACT.md`, `PACK_FORMAT.md`, `EXTENSION_PROTOCOL.md`, `SPEC.md`, `ORIGINS.md` |

## Adding a pack

Read `docs/PACK_FORMAT.md` and `skills/pack-authoring/SKILL.md`: `pack.json` (tier 1, ~20 words), `PACK.md` (tier 2, ~150 lines), `references/` (tier 3, loaded on demand), gates with negative controls, and `selftest/baseline.json`. Validate before merging:

```sh
PYTHONPATH=src python3 -m nopekit packs validate <name>
PYTHONPATH=src python3 -m nopekit gate selftest --pack <name> --junit <file>.xml
```
