---
name: nopekit
description: Design, validate and fabricate real physical things — hardware, enclosures, PCBs, mechanisms, RC vehicles, solar thermal, chemical processes, printed parts. Use when someone wants to turn a sketch, spec, photo or discussion into something buildable; asks to design, model, simulate, validate, gate, fabricate, 3D print, machine, order boards for, or check the feasibility of a physical object or system; or has an existing CAD/hardware project that needs validation. Also use for "is this design actually going to work", bills of materials, sourcing, manufacturability, tolerance stacks, and readiness reports for physical builds.
---

# nopekit

nopekit takes what a person asks for to a physical thing they can build, and keeps an
honest account of what has been checked and what has not. Its chain is:

```
requirements -> claims -> test rig (packs/evaluators) -> model -> readiness & build
```

A **requirement** is what the person asked for, in their words. A **claim** is what must
be true for the design to work. An **evaluator** settles a claim, has shown it can fail,
and carries an empirical trust **score** (0-100). A **pack** holds one domain's evaluators
and proposers. Keep that chain honest: never let an unvalidated design look validated.

Read `${CLAUDE_PLUGIN_ROOT}/METHOD.md` before design work: ten rules (it says *gate*
where this skill says *evaluator*; `gates/` is where an evaluator's code lives).

## Make it runnable

The spine is standard library only. From the plugin, prefix every call — each shell call
starts fresh, so shell state set once is gone by the next one. Where no host filled
`${CLAUDE_PLUGIN_ROOT}` in (Codex, Antigravity), it is the directory two above this file:

```sh
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/src" python3 -m nopekit --version
```

Below, `nopekit …` is that form. Confused? `nopekit doctor`. Read commands take `--json`.

## 1. Interview first

Before any model, interview the person in their own words: what it is for, who uses it
and where, what it must survive and fit, what it may cost, and what done looks like. Ask
three to six questions at a time, never a form.

Ask for evidence early: sketches, photos of reference objects, links, measurements with
tolerances, datasheets, part numbers, existing CAD. `nopekit ask` lists what is missing.
Take files in with `nopekit ingest`, then `nopekit extract` what was read out of them.

Run `nopekit init` (starts a git repository, installs the local lint hook, lists git's
identity in `.nopekit/project.json`'s `people`, sets `score_bar: 40`, and scaffolds
`.github/workflows/pages.yml`). Write each requirement as `requirements/R1.json`, …:

```json
{"statement": "It holds the pump without sagging", "source": "interview"}
```

Show the list back and ask for a yes. The person may say skip; then mark your guesses as
assumption claims so they stay visible.

## 2. Claims and test rig

Write `claims/<id>.json` before modeling, with acceptance, mechanism, narrow `tags`, and
requirements:

```json
{"statement": "Tip sags no more than 0.5 mm at rated load", "kind": "measurable",
 "acceptance": {"quantity": "tip deflection", "comparator": "<=", "limit": 0.5, "units": "mm"},
 "rationale": "past ~0.5 mm the droop is visible against a level shelf edge",
 "tags": ["stiffness"],
 "mechanism": {"by": "closed_form", "how": "Euler-Bernoulli tip deflection",
               "evaluators": ["beam.deflection"]}, "requirements": ["R1"]}
```

| Kind | Settled by | `by` | The person it names |
|---|---|---|---|
| `measurable` | automated evaluator from the model/artifacts | `closed_form`, `solver`, `datasheet` | `owner` when it carries a `fallback`; otherwise none |
| `physical` | measurement on a built article, or authority judgment | `measurement`, `human` | under `measurement`, whoever records the result, and `owner` with a `fallback`; `authority` under `human` |
| `assumption` | accepted for now, with reason and human owner | `none`, `human` | `owner` under `none` (or no `by`); `authority` under `human` |

**4-step falsifier escalation ladder** (strict order for every measurable claim):
1. **Existing nopekit packs** — run `nopekit packs list` and `nopekit gap --propose`;
   add matching bundled packs (`nopekit packs add <name>`), then **run
   `nopekit packs skills --index`** to see each live pack's `PACK.md`, `lenses.md`,
   skills, and Tier-3 `references/`, and read one domain at a time with
   `nopekit packs skills --pack <name>` (or open only the `references/` files you
   need) before working in that domain. Next
   search unofficial packs on GitHub (`gh search repos --topic nopekit-pack <terms>`),
   pinning `{repo, commit}` in `spec/packs.json` and validating locally.
2. **Trusted open-source project** — validated library/tool to base a new pack on.
3. **Trusted domain solver** — KiCad, OpenFOAM, gmsh, Elmer, etc. to wrap in a pack.
4. **From scratch** — ONLY when steps 1-3 have no match. Record the search with
   `nopekit coverage record <claim> --tier from-scratch ...` (`nopekit candidate` under
   Schema 2 refuses local falsifiers without `coverage/<claim>.json`).

Cold-start scores start mechanically by source (`from-scratch` 20, `sourced-pack` 45,
`solver-project` 50, `solver-pack` 55). Generic Python libraries (`numpy`, `scipy`,
`trimesh`, `manifold3d`) stay `from-scratch` (20) on project gates; only external solver
binaries or domain-solver libraries (like `openwind`) start at 50. Under `score_bar: 40`,
passing checks below the bar read Gap (`low-score`) or Assumed (`provisional` when signed
by the person). If you install a solver in a project `.venv`, run all `nopekit` commands
with `.venv/bin/python` so solver checks stay runnable.
**Pause and show the test rig — claims, packs, scores, solver costs, and any from-scratch
checks — for the person's sign-off BEFORE writing the model.**

## 3. Model, iterate and live site

Write the model (`CONFIG` dataclass + `build(config) -> dict`, recorded as `"model_entry"`
in `.nopekit/project.json`), `selftest/known_good.py`, and run `nopekit check`. Start the
live site as its own process (`--detach` returns at once; never run it as a
background task, which stops within hours and keeps `claude -p` from ending your turn):

```sh
nopekit site init
nopekit site serve --watch --detach   # prints the running URL; --stop stops it
```

**Give the person both URLs in the first few minutes**: `<url>engineering/` (claims,
scores, evidence) and `<url>marketing/` (story, choices). Draw the map in `groups/<id>.json`
and run `nopekit site build`: `{"kind": "board", "title": "...", "members": ["C1"]}`,
`zone` per part, `station` per shared value.

During iteration:
- **Verdict-bound scientific visuals for every custom falsifier (enforced by linter rule
  `E46` and `nopekit doctor`):** every measurable claim covered by a project-local
  falsifier (`gates/*.py`) MUST produce a visualization directly from that falsifier's
  output — either write a PNG/SVG into `ctx.out_dir` and return it in `evidence=[...]`
  (recommended), OR write solver data to `ctx.out_dir` and bind
  `@viewgen(..., evidence_of="<gate_id>")` in `views/*.py` (`ViewKind.IMAGE`,
  `ViewKind.CHART`, or `ViewKind.MODEL3D`). **Prefer native visuals generated directly by
  the external solver or scientific library** (OpenFOAM/ParaView fields, OpenWInD
  impedance spectra, `scipy`/`matplotlib` frequency/FFT plots, CalculiX stress contours,
  `kicad-cli` renders, `trimesh` meshes) over custom hand-drawn SVGs — visual continuity
  is unimportant; the engineering page should feel like a **scientific poster**. Unbound
  `views/*.py` alone will NOT satisfy `E46`; Schema-2 `nopekit candidate` refuses commits
  missing bound falsifier visuals. Every bound visual and measured-vs-limit gauge renders
  inside the grounded state diagram's claim popup and the board below. For marketing/story
  extras, also include `site/thumb.png`, 1–3 figures in `story.md`/`intro.md`, or optional
  `site/boxes/<id>/box.json` (`about`: `<claim-or-gate-id>`).
- **Inspect first**: `nopekit why <claim|value|decision>` before changing a number.
- **Keep losers**: `nopekit decide` with `--type` and `--returns-if`.
- **Proposers**: `nopekit propose <id>` files options as inputs; `extract` and `decide`.
- **Trace & review**: run `nopekit model trace` after gate/limit edits; review against
  each live pack's `lenses.md`; emit linted milestones with `nopekit candidate`.

## 4. Publish and rounds

**Encourage pushing and deploying to GitHub during iteration.** Every `nopekit init`
project ships `.github/workflows/pages.yml` so pushing `main` publishes `site/` on GitHub
Pages — viewable in any browser or nopekit viewer. Mark candidates with `nopekit mark`
(`candidates/marks.json`).

When your turn ends, the Stop hook runs `nopekit round --hook`: tier-0 check, site build,
round record, and a commit of every file git does not ignore (files over 50 MiB or
named like a secret are named instead) when git's identity is in `people`. Put scratch and
downloads in `.gitignore`. Never commit rounds yourself.

**Before your turn ends:**
1. Run `nopekit check`, so the page holds fresh results.
2. Read `site/content/<board>.md`, `intro.md`, `next.md`, and `story.md` (under 400 words,
   baked numbers only) and rewrite stale claims in ASD-STE100.
3. Run `nopekit site stamp --all`.
4. Leave no record half-written.
5. Whenever a candidate or milestone lands, remind the person to push to GitHub so
   `.github/workflows/pages.yml` deploys their live `site/` to GitHub Pages.

## 5. Post-manufacture interview

Empirical falsifier scores move **ONLY** from physical post-manufacture interviews with
the person — never from digital reckoning. After a part is built and tested:
1. Interview the person on each claim's real outcome (`pass` / `fail`) and, on failure,
   the cause (`falsifier`, `assumption`, or `manufacturing` — only `falsifier` changes
   the falsifier's score).
2. Draft the interview: `nopekit interview draft --item C1:pass:falsifier:"..."`
3. Give the person ONE command in their own shell to seal results and update scores:

```sh
nopekit interview confirm .nopekit/out/interview-latest.json
nopekit claim physical C5 pass --evidence photos/c5.jpg --detail "<what was seen>"
nopekit claim physical C6 assume                     # human owner signs an assumption
nopekit prefer <decision>                            # human records a preference
nopekit export <milestone> --proceed --why "..."     # human proceeds over unresolved claims
```

## Rules that must not bend

- **Never call a skipped or errored gate a pass.** Never hide `low-score` checks either.
  A Skipped claim is a call to action, and its reason says which action:
  - `skipped: <gate> : requires <tool> (…)` — the tool is missing here. Run
    `nopekit packs show <pack>`, install the tool, and re-run (ask first if heavy/root).
  - `skipped: <gate> : <its own words>` with the tool present — the gate skipped itself on
    its input (usually a missing model param). Add it; installing changes nothing.
  - `skipped: <gate> : prerequisite failed: <evaluator>` — a validity guard failed;
    installing changes nothing. Fix what that evaluator failed and re-run.
  - `skipped: <gate> : prerequisite not established: <evaluator> (<why>)` — clear that
    evaluator by `<why>`: `(skipped)` check `requires <tool>` vs missing input;
    `(unqualified)` run `nopekit gate selftest` and fix the evaluator/control;
    `(not registered)` install the pack or drop the edge.
  What you must not do is leave the claim Skipped and move on.
- **Never move a limit in gate code.** Limits live in `claims/<id>.json` (`ctx.acceptance`).
- **Never record a person's act** or hand-edit sealed files (`results/`, `preferences/`,
  `exports/`) or generated files (`site/data/`, `.nopekit/round.json`, `REPORT.md`).
- **Every evaluator must be able to fail.** Declare `negative_control` and `selftest/known_good.py`
  and verify with `nopekit gate selftest`. Avoid pure `ctx.params` circularity.
- **Say ready only when `nopekit export <milestone> --dry-run` says `would write`.**
  Never simulate a physical claim.

## Commands
```
nopekit init                    # project layout, git repo, lint hook, score_bar, Pages workflow
nopekit status                  # project readiness, scores and staleness in one screen
nopekit check                   # run tier-0 evaluators; --tier 2 before any spend
nopekit round                   # end a round; --commit commits it, --hook is the Stop hook's
nopekit ask                     # what evidence to ask the person for
nopekit ingest <files> --kind sketch --desc '...'   # file evidence into inputs/
nopekit propose                 # list or run pack proposers
nopekit inputs                  # list evidence; --unextracted shows unread files
nopekit extract <id> --what '...' --grounds <param>   # record facts read from an input
nopekit claim list              # every claim and its status
nopekit coverage record <id> --tier <tier> ...  # record 4-step falsifier ladder search
nopekit gap --propose           # claims whose mechanism has yet to run, packs and search queries
nopekit gate list               # registered evaluators and scores; gate show <id> for details
nopekit gate selftest           # prove each evaluator fails its negative control
nopekit report --write          # generate REPORT.md
nopekit export <milestone> --dry-run   # re-run everything a spend requires
nopekit why <name>              # trace a value, claim, requirement or decision
nopekit decide --title '...'    # record a decision with rejected alternatives
nopekit prefer <decision>       # human-only: record a preference against an alternative
nopekit interview draft         # draft post-manufacture interview; confirm seals & updates scores
nopekit mark <name> <status>    # mark candidate selected|proposal|not-selected in candidates/marks.json
nopekit packs skills            # read live packs' PACK.md, lenses and skills
nopekit model [trace]           # inspect model parameters or sensitivity trace
nopekit site serve --watch --detach   # live site in its own process; --stop stops it
nopekit doctor                  # diagnose project health without writing
nopekit candidate <name> --line <line> --model <id> -m '<why>'  # linted candidate commit
nopekit hook install            # install local cand/* lint hook
nopekit validate <repo> <ref> <old> <new>  # validate a push against the nopekit rules
```

## Reference

- `${CLAUDE_PLUGIN_ROOT}/METHOD.md` — the ten rules. Read this.
- `${CLAUDE_PLUGIN_ROOT}/docs/EXTENSION_PROTOCOL.md` — when a claim has no evaluator.
- `${CLAUDE_PLUGIN_ROOT}/docs/PACK_FORMAT.md` — the pack contract.
- `${CLAUDE_PLUGIN_ROOT}/docs/SITE_CONTRACT.md` — the site: groups, text, `state.json`.
