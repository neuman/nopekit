# nopekit: the architecture

Decided 2026-10-14, from an interview between the author and the agent, then
corrected the same day against the code (nine readers mapped every decision onto
`src/`, and the author answered what the mapping raised). This is the only plan. It
replaces `docs/PLAN.md`, `docs/PLAN-v0.14.md` and `docs/plan/`, retired at commit
`a00d0e5`; ids like `D-14`, `S-60`, `R-14` and `P2.5b` in code comments and contract
documents refer to that plan and resolve against git history at that commit.

Read it top to bottom once. Every decision has its reason beside it; a decision
without its reason should not survive a fresh context window. Section 8 lists the
details the agent decided during implementation, so the author can overturn any of
them in one place.

## 0. Settled by the author (2026-10-14)

1. **"Lenses" keeps its meaning.** The pack field `lenses` names the adversarial
   review prompts the agent uses to find claims it missed. The author's earlier
   "lenses" (a parts finder, a prior-art search, a generator) are **proposers**
   (decision 25). No rename.
2. **Return conditions are structured, with a text fallback.**
   `{"claim": "C1", "quantity": "margin" | "value" | "limit", "comparator": ">",
   "value": 0.02}` is evaluated by `check`. `{"text": "..."}` is shown and never
   evaluated, and reads as not machine-checkable.
3. **Round commits use an allow list.** The project's metadata lists its people.
   `nopekit round` commits only when git's configured identity is one of them;
   otherwise it warns and leaves the round uncommitted.
4. **Every proposer and evaluator declares its basis**: `established`, `sourced` or
   `model-only` (decision 38). The basis is shown; it changes no status and no
   qualification.
5. **The round record is written by `round` and `merge`, never by `check`**
   (decision 18). `check` keeps invariant 8 exactly as written. The live map still
   updates after every check, because `site serve --watch` rebuilds from the live
   resolution.
6. **Derivation is observed by perturbation** (decision 39): rebuild the model with
   each choice nudged, record what moved. Cached by the instructions' digest, run in
   the background at round end. It also gives amber: a pass that a ±10% error in an
   unconfirmed input would flip.
7. **Layout: the semantic work first.** Records move under `design/` (and
   `.nopekit/project.json` to `nopekit.json`) last, if budget remains. Project
   evaluators stay in `gates/` and `selftest/`, qualified against the project's own
   model; promoting one to a pack means writing a sealed baseline, not a move.
8. **METHOD.md may change in three places**: rule 9 (the representation comes first;
   the verdict sits in the map section right under it), section 0's chain
   (requirements come first; packs hold proposers and evaluators), and rule 1 (one
   set of instructions, whatever its layers, in place of one parametric model).
9. **People see the word "evaluator"** for anything that can settle a claim, on
   every human channel (CLI, report, site). "Proposer" and "falsifier" name the two
   kinds of pack contents in docs only; "gate" stays a code word (`GateSpec`,
   `gates/`).

Still open, not blocking: an electrical pack does not exist and the plugin
description promises PCBs; pack pins (decision 26) are deferred; records edited on
both sides of a candidate branch merge the ordinary git way.

## 1. What nopekit is

A system of record for a design's claims, the evaluators that have tested them, and
the history of both; plus packs that supply proposers and evaluators per domain;
plus renderers over the record. Five intentions, which are five interfaces to one
object:

1. Teach an agent the grounding-by-falsification method.
2. Give it a library of proposers and evaluators, extensible from other
   repositories, preferring established tools over LLM-built ones.
3. Interview the person, then iterate with them.
4. Keep the grounded design state in a form that reconstructs the same analysis and
   the same visualisation every time.
5. Build and keep a site that explains the state to the designer and to a newcomer.

The object is the grounded design state (paper §8): S = (T, F, L), the tradespace,
the falsification graph and the claim ledger. Everything else reads it or writes one
part of it.

## 2. Terms

| Term | Meaning |
|---|---|
| **choices** | the values a person or the agent picked: `spoke_count`, `arm_w`. In python, the model's `Config` fields. A value outside `Config` (a module table, a part number) is part of the instructions |
| **instructions** | how choices become the thing: the python, a parametric CAD file, a prompt, a Modelica model. Derived values (`duct_r_in = prop_r + tip_gap`) come from here |
| **outputs** | what the instructions produce: the mesh, the BOM, the build guide |
| **the design** | choices and instructions together. nopekit observes both; it owns neither |
| **record** | one fact in one file, read strictly, written by the agent or by a command |
| **verdict** | one evaluator's outcome on one set of inputs, keyed by the hash of what it read (ρ). Immutable |
| **resolution** | what the verdicts justify saying now: every claim's status, composed by the resolver. Computed live by every reader |
| **round record** | `.nopekit/round.json`: the resolution frozen at the end of a round, with the typed graph. Tracked. Written by `round` and `merge` only |
| **trace** | the observed derivation: which derived values move when each choice moves, and by how much. `.nopekit/trace/`, keyed by the instructions' digest |
| **grounded design state** | the checkout: records, the design, the verdict cache, the trace, the round record |
| **groundspace** | the sequence of states: the git history |
| **candidate** | a design that differs from HEAD by a set of choice overrides, with a disposition |
| **requirement** | what the person asked for, in their words. Ids `R1`, `R2`, ... |
| **claim** | a statement a mechanism can settle, derived from a requirement, with an acceptance condition |
| **mechanism** | what would settle a claim: how its evidence bottoms out, what would do it in words, and the evaluators the claim expects. Every claim names one |
| **evaluator** | anything that can settle a claim and has shown it can fail. The human-facing word (§0.9) |
| **proposer** | a tool the agent uses to produce options or evidence (a parts search, a layout optimiser). Its output is an input; it settles nothing |
| **basis** | where a proposer's or evaluator's answers come from: `established`, `sourced`, `model-only` |
| **round** | one unit of the agent's work: it ends when the agent's turn ends, with a commit |
| **pack** | one domain's proposers and evaluators, with skills, views and site partials |
| **board** | a named group of claims (any kind) the map draws as one board and the site explains as one section |
| **zone** | a named group of choices drawn as one band on the map's left |
| **station** | a derived value that several claim lines share on the map |
| **map** | the deterministic drawing of the resolution: the PETGasus transit pattern |
| **poster** | a board's section of the site: a generated floor plus the agent's chosen figures and prose |

## 3. What stays

1. **The invariants** in `CLAUDE.md` (numbered 1 to 16; 14 landed in phase 5 and 16 in
   phase 3b, see section 8) and the tests that hold them. Nothing below weakens one.
2. **Git is the groundspace.** A checkout is one state; commits are the history. No
   second history store, no snapshot per check. Reason: git already has parent
   pointers, authorship, signing and merges; a copy of that inside the tree is the
   duplication this design exists to avoid, and agents already speak git.
3. **One record per file, read strictly.** `results/` and `exports/` stay sealed and
   chained.
4. **The verdict cache** is the evidence ledger and the execution record. Nothing
   replaces it.
5. **Qualification**: controls, mutation testing for non-bundled evaluators,
   operating context, the human channel for results and ownership.
6. **Stdlib-only spine, no server, no database, no build step for the site.** A
   database does not diff in a pull request; `ledger.json` already is the query
   index.
7. **The site never computes truth.** Static, deployable as committed.
8. **Three-tier pack disclosure** and the pack admission bar.
9. **The model owns values and rationale** (METHOD rule 1). Records observe it
   (decision 10).

## 4. Decisions

### The state

10. **Records observe the design; they do not own its values.** The model owns every
    choice's value, units and rationale, and what lost to it (`PARAMS`).
    `params/<name>.json` keeps its role: the provenance the model cannot hold
    (`source`, `grounded_by`, `tags`). The observed view (value, units, rationale,
    what lost, choice or derived, derived from which choices, read by which
    evaluators) is computed from the model and the trace, shown live, and frozen in
    the round record. *Rejected:* values in records, the model reading them like
    Android string resources. Choices and instructions are not separable in practice
    (`plate_layout = "topopt"` is a choice that selects an instruction path), so
    records would hold the easy third of the state and claim to be its source, and a
    model reading files blinds the tracer. Each instruction layer needs an adapter
    that exposes its choices and provenance; python's `Config` docstrings and
    `PARAMS` are the first.
11. **Instructions are nodes.** Each file in the model's code closure carries its
    digest and a place on the map between choices and derived values; the trace
    gives the edges through it. A geometry edit reads as "this instruction changed,
    these stations moved." The granularity is a file.
12. **Requirements are records.** `requirements/<id>.json`: the person's words
    (`statement`) and where they came from (`source`: the interview, or an input
    id). Claims point at the requirements they serve with `requirements: [ids]`; a
    claim may serve several. A requirement's status is the worst status of its
    claims, in the composition's own order; a requirement no claim serves reads Gap.
    Readiness stays claims-only: milestones require claims. The map's left edge is
    this column.
13. **Every claim names its mechanism.**
    `"mechanism": {"by": "...", "how": "...", "evaluators": ["..."]}`.
    `by` is how the evidence bottoms out (today's `terminal` enum, validated against
    the kind, derived from the kind when absent); `how` says in words what would
    settle the claim (for a physical claim, the written test, today's `note`);
    `evaluators` names the evaluators the claim expects. That list is a cross-check,
    never coverage: coverage stays the registry's, because a claim file that held
    coverage was rewritten by `check` on every run (S-37). `check` and `doctor` warn
    when a named evaluator is not registered or does not cover the claim; no status
    moves. The sealed claim digest keeps its form (`terminal` is `by`, `note` is
    `how`), so every recorded physical pass stays bound. The old keys `terminal` and
    `note` are read as their mechanism equivalents. `gap` lists every claim whose
    mechanism has not run, physical and assumption claims included, and
    `gap --propose` searches with the `how` text. Reason: every claim is settleable;
    some are expensive. "Looks cool" is settled by a reddit post and a sentiment
    pass, latency one week. The status says the mechanism has not run, never that
    nothing can check it.
14. **Decisions get typed rejections and return conditions** (paper §7.4). Each
    `rejected` entry gains `type` (`infeasible`, `dominated`, `preferred_against`,
    `unevaluated`), `returns_if` (§0.2), and `input` when an input id is its source.
    `PARAMS` rejections in the model stay text. A `preferred_against` rejection is a
    person's preference: it counts only when that person records it with
    `nopekit prefer`, typed in their own shell (sealed, like an owner); until then it
    reads "preferred against, not recorded by <name>".
15. **Candidates are records.** `candidates/<id>.json`: `overrides` (choice values,
    or `"code"` when the candidate differs in instructions), `compared_against` (the
    round record digest at the merge), `disposition` (a rejection type, or
    `selected`), `why`, `returns_if`, and the tag `cand/<id>` by convention. The tree
    never holds a sha. `check` evaluates every return condition against the current
    resolution and prints a candidate that may return; it never changes the exit
    code. A condition on a claim that is not Checked and current reads "cannot be
    evaluated: C1 is <status>". `doctor` warns when a candidate's tag is missing,
    locally or on the remote. *Rejected:* a branch alone (says what, not why; cannot
    be acted on; one `git branch -D` from gone); a sha in the record (self-reference
    across the boundary, unstable under rebase).
16. **The state holds one candidate.** Several at once are branches. A sweep over
    fifty values is an evaluator's work and produces evidence on one claim, not fifty
    candidates. Heavy for set-based exploration of hundreds; fine for one agent and
    one person.
17. **Boards, zones and stations are records.** `groups/<id>.json`:
    `{"kind": "board" | "zone" | "station", "title", "line", "members": [...]}`. A
    board's members are claim ids of any kind; a zone's are choice names; a
    station's are derived-value names. A claim sits on at most one board; claims on
    none go to a board called "Other". Shared derived values without a station
    record become stations under their own names. Reason: the author's reference map
    groups claims, including assumptions and physical tests, onto boards.
18. **The round record is tracked.** `.nopekit/round.json`. Renamed from "the
    judgement", because the glossary's "judgment" is an expert's judgment. Written
    only by `nopekit round` and `nopekit merge`, never by `check`. It holds tokens,
    not words (status keys, ids, numbers, the typed graph), the digests of the
    records and the verdict cache it was computed from, and a digest of itself.
    Readers verify the self-digest and say "edited by hand" or "behind the records"
    when it fails. Never hand-merged: `merge` regenerates it. Not in the spine
    digest. Reason: a pull request that flips C1 from pass to fail shows as a
    one-line diff, and a rare history walk reads it with `git show` without
    re-judging under a newer nopekit.
19. **Edges are typed.** `reads` (evaluator to value, from verdict read sets),
    `settles` (evaluator to claim, registry coverage), `requires` (milestone to
    claim), `derives` (choice to derived value, from the trace), `sources` (input to
    choice, `params/<name>.json` `grounded_by`), `rests_on` (claim to assumption
    claim: its evaluators read a value derived from a choice an assumption sources),
    `resolves` (physical claim to the assumption it replaces: a `resolves: [ids]`
    field on the physical claim), `contradicts` (a physical fail to the evaluator
    that passed the claim) and `needs` (evaluator to prerequisite evaluator). The
    renderer never infers meaning from line style.

### The loop

20. **Only the agent edits records.** The human channel is the short list of actions
    that need a person: a physical result, ownership of an assumption, an expert
    judgment, a preference between candidates, going ahead over an unresolved claim.
    Records need to be readable by a person, not comfortable to edit.
21. **Interview first.** Product-manager style: extract requirements the person can
    state without technical vocabulary, ask for sketches, reference images, links,
    measurements, datasheets. Show the requirements for a yes; the person can always
    say skip. Then first light; claims appear beside the first verdicts, because most
    cannot be stated precisely before a model exists.
22. **Proposals are evidence.** A proposer's output goes through `ingest` and
    `extract`; the input records which proposer produced it. The options it found are
    kept or dropped in a decision record. No proposal record.
23. **`nopekit merge <branch>`.** Merges the branch through the writing half of
    `vcs.py`, tags each losing branch named with `--over` as `cand/<id>`, writes its
    candidate record (overrides from the two choice views, type and `returns_if`
    from the flags), regenerates the round record, commits, and pushes the tags when
    a remote exists (a failed push warns; the local merge stands). It refuses when
    `results/` or `exports/` changed on both sides: a sealed chain cannot be merged
    without re-sealing a person's entries. A `preferred_against` type is refused
    from an agent session; the person records it with `nopekit prefer`. A merge made
    without the command leaves the losers undisposed, not decided.
24. **Rounds are layered.** The map rebuilds after every `check` (through
    `site serve --watch`). The poster prose, the round record and the commit happen
    when the agent's turn ends: the plugin's Stop hook runs `nopekit round`, which
    runs a tier-0 check, starts the trace in the background when the instructions
    changed, builds the site when `site/` exists, writes the round record, stages the
    project's own paths (inside the project's directory only), and commits when the
    identity is allowed (§0.3), with the message `round N: <what changed>` and no
    attribution trailer. It prints its summary as the hook's `systemMessage` and
    exits 0: it never blocks the turn. The commit is history, not a quality gate: a
    round with failing claims still commits. *Rejected:* every write (half-states), a
    command the agent must remember, a state event (hours pass without one).

### Packs

25. **A pack holds proposers and evaluators** for one domain, plus skills, views and
    site partials. Project evaluators stay in the project's `gates/` and `selftest/`,
    qualified against the project's own model; a pack copied into a project stays in
    `.nopekit/packs/`; `NOPEKIT_PACK_PATH` keeps its place in the search order.
    Promoting a project evaluator to a pack means writing a sealed baseline.
26. **Extension repositories** add a pack or extend one (`"extends": "sourcing"` in
    `pack.json`). An extension's evaluator ids use its own namespace; it may `need`
    its base's evaluators; it is demonstrated with its base loaded; an id that is
    already registered is refused (the registry does this today). An extension is
    qualified at the non-bundled bar. A registry file at this repository's root
    (`registry.json`) indexes known pack repositories by what they settle;
    `gap --propose` shows them as "not installed". Pins by source and version are
    deferred.
27. **Track records stay derived** from `results/` on every read: never a file of
    their own, so deleting the verdict cache cannot erase them.
    `nopekit gate track --export` writes the portable, project-free form on demand,
    for a pull request to a pack's repository. Upstream flow beyond that is
    deferred. Reason: the paper (§7.3) says a track record attaches to its operating
    context and transfer cannot be assumed.
38. **Proposers and evaluators declare a basis**, in a fixed order of preference.
    `established`: wraps an existing non-AI tool with its own track record (KiCad's
    layout optimizer or DRC, OpenModelica, trimesh). `sourced`: built by an LLM, and
    its answers come from an outside source it reads (a parts search over a
    catalogue, a datasheet lookup, a cited textbook formula). `model-only`: built by
    an LLM with no basis outside the model. Declared per evaluator (`GateSpec`),
    defaulting to the pack's `basis` in `pack.json`; a bundled pack must declare it
    (`pack validate`); an undeclared basis shows as "undeclared". An input records
    the proposer that produced it; its basis is looked up from that proposer, never
    stated by the input (a self-stated trust property would launder itself, the
    reason `independence` is a forbidden key). The agent uses the highest basis
    available and says why when it goes lower. The basis appears in `gate list`, the
    map and the report; it changes no status and no qualification. Reason: the
    author's rule is "existing trusted systems first, then LLM-built systems that
    source themselves, then LLM-built systems with no outside basis", for both
    phases.
39. **The trace observes derivation by perturbation.** `nopekit model trace`
    rebuilds the model in a temporary copy of the project with each choice nudged by
    -10% and +10% (a boolean or a string is skipped and says so), and records which
    derived values moved and by how much (a scalar by relative change, a structure
    by its digest). Keyed by the instructions' digest and the choices' values,
    tracked under `.nopekit/trace/`, never rewritten. `round` starts it in the
    background when the instructions changed; the map shows each derivation edge as
    traced at a named round. Amber: for a Checked claim that rests on an assumption
    no one has confirmed, the trace re-runs that claim's evaluators on the nudged
    projection (writing nothing, as a mutation pass does); a pass that a ±10% move of
    an assumption-sourced choice flips is amber, "passes if the estimates hold".
    Amber is shown beside Checked; it changes no status. Cost: one model build per
    nudge (PETGasus: about an hour per instruction change).

### The site

28. **Fixed outline:** name, representation, description, map (with the verdict
    sentence right under the representation), one section per board, next steps,
    made with nopekit. Today's panels (every claim, every verdict with its locators,
    parameters with what lost, evidence, gaps, decisions) move to `technical.html`.
    `index.html` stays the project's own; `site build` warns when it predates the
    outline. From decision 40 the outline is the engineering page's
    (`engineering/index.html`), and the root `index.html` sends a browser there.
29. **The map follows the author's transit pattern** (`PETGasus Grounding Map.html`):
    zones of choices on the left, claim lines riding shared stations, ending on
    boards; green for a pass, red for a fail, amber for a pass the trace can flip,
    dashed for stale, dotted for not yet checked. **Order is baked, geometry is
    rendered:** the map data holds nodes with kind, lane, board, status token and a
    stable order index, and typed edges; no x or y. The renderer is plain SVG (no
    d3), uses a layered layout, never a force layout, never reorders by default (a
    "failing first" sort as a viewer control is fine), and measures text after
    placement, never to decide topology. *Rejected:* baked pixel positions (wrong on
    a phone, presentation in data); the reference's hand-placed layout and its
    in-browser what-if (both compute in the browser).
30. **Per-board sections are a poster.** A generated floor (measured against limit
    for every numeric verdict, the evidence the evaluator wrote, copied into
    `site/assets/`), collapsed by default; then the agent's chosen figures and prose
    in `site/content/<board>.md`, stamped `as_of` by `nopekit site stamp <board>`
    and flagged when the resolution of that board's claims has moved since. A
    missing `as_of` reads stale. Every number in prose must match a baked number at
    the prose's precision; a scan enforces it. The agent judges what is compelling,
    as for a conference poster; a figure made in the figuring-out is best, a figure
    made to explain is allowed when cheap. This is where the site persuades, with the
    marketing page's story (decision 40), so the stamp matters most here and there.
31. **History is rare and outside the daily build.** `site build` reads the
    checkout. A history walk (stills, frames, a video beside the representation) is
    one on-demand tool that reads each commit's round record with `git show`. It is
    the lowest priority, and anything it needs beyond the standard library stays out
    of `src/nopekit/`.
32. **Baked versus rendered.** Baked: written by `site build` under `site/data/` and
    `site/assets/`. Rendered: what the browser does with a baked file. Every number,
    status, word and order on the page exists in a baked file; the browser maps data
    to DOM and handles hover, selection, filters and theme. Never in the browser: a
    status, a margin, readiness, a sensitivity. The build time and each verdict's age
    go to `site/data/build.json`, which git ignores, so a rebuild that judged nothing
    new changes no tracked byte.
33. **Live versus published.** Local: `nopekit site serve --watch` watches the
    records, the model, the verdict cache, the trace and `site/content/`, rebuilds,
    and the page polls `data/build.json`. Published: Pages serves `site/` as
    committed, or CI builds it. Same baked files either way.
40. **Two pages: `/engineering/` (the default) and `/marketing/`** (decided
    2026-10-20, from the author's request). Each is a directory with an `index.html`
    whose `<head>` opens with `<base href="../">`, so both read the same baked files at
    the same paths; the root `index.html` is a redirect to `engineering/` that keeps
    the query and the fragment (so a `#claim=` link still opens its drawer), and that
    names `engineering/index.html` in full when opened from the disk, where a folder
    address lists the folder (review of this decision). The
    engineering page is the outline (28). The marketing page follows a reference
    product page: the product in a viewer the person can colour, explode, spin and
    isolate at the top, then the story behind it (`site/content/story.md`, stamped
    like an intro), what it must do (each requirement with its chip), and the choices
    that went into it (each decision with its claims' chips and what lost, newest
    first). A menu near the top of each page links to the other, and each ends with
    the Made-with-nopekit section. Every rule of the site holds on both: the verdict
    headline, the tally, the stale notice and the limits line sit above the fold at
    every width, the viewer under them on a phone (invariant 12), every chip carries
    its claims' marks (`amber` and `disagree`), a preference reads "Preferred against, not recorded by <name>"
    until the person records it (invariant 13), and every word, chip and order is
    baked by `page.bake_page` and held by `page.status_problems` (invariant 14). The
    customizer changes how the page shows the design, never the design: a colour is
    the person's browser's alone, and the page says so. *Rejected:* flat
    `engineering.html` and `marketing.html` (Pages serves `/engineering` from
    `engineering.html`, and `python3 -m http.server`, what `site serve` runs, does
    not, so the addresses the author asked for would answer 404 on the person's own
    machine); the engineering page at `/` with `/engineering` sending a browser back
    to it (the author asked for the page to live at `/engineering`); one page with a
    script router (a reload at `/marketing` is a 404 on a static host with no rewrite
    rules); a `../` baked into every path for the pages in a directory (it breaks
    every baked path and the evidence links, and a shell at the root would need a
    second set); the reference page's build (Vite and TypeScript are a build step,
    which the site may not have, 32); a free-form marketing shell with words of its
    own (words no scan holds, and a status no checker sees); a what-if customizer that
    moves a choice in the browser (29: it computes in the browser, and the verdict
    covers one candidate, 16); decisions oldest first (the page would open on tooling
    and superseded history before the design as it stands).

### Style

34. **Human-facing text on the site follows ASD-STE100** (Simplified Technical
    English): the site template, the words the build bakes, `site/content/` prose,
    the README block nopekit writes, and every skill's example output. Short
    sentences (about 20 words), one approved word for one thing, present tense,
    imperative for instructions, no contractions, no synonyms for variety. CLI output
    and `REPORT.md` keep the glossary and `test_vocabulary` as their rule. Record
    text (a claim's statement, a requirement's words, an evaluator's detail) is
    exempt. The PETGasus front page (commit `08c6783` in that repository) is the
    reference rewrite.
35. **No LLM register on the site.** Banned: em-dash asides, "not X but Y", lists of
    three for rhythm, rhetorical questions, "delve", "robust", "seamless",
    "crucial", "honest" as self-description, a closing line that restates the
    paragraph. "Checked does not mean true" appears once per page. A scan over the
    template and the generated content holds the list.
36. **The badge.** Every project nopekit creates shows the Made-with-nopekit badge,
    linked to `github.com/neuman/nopekit`: the last section of the site (the badge
    ships in the template) and a marked block at the bottom of the README, which
    `init` writes. The mascot (`docs/img/nopey.png`, Nopey the honey badger) belongs
    on this repository's README only.

### The plugin

37. **The skill shrinks** to the method plus a command table. A pack's skills are
    read, not installed: `nopekit packs skills` prints the skill files of the live
    packs that can run here, and the main skill tells the agent to read them. Paths
    use `${CLAUDE_PLUGIN_ROOT}` (braced; the unbraced form is not substituted, and
    the variable is not in the Bash tool's environment). The Stop hook lives in
    `hooks/hooks.json`. No `bin/`: hosts other than the CLI refuse a plugin that has
    one.

## 5. Layout

Now, through phase 7:

```
my-project/
  .nopekit/project.json     name, model entry, nopekit version, packs, people
  model/                    the instructions: owns every choice's value and rationale
  gates/  selftest/         the project's own evaluators and their controls
  views/  generators/       viewgens and the builders milestones name
  requirements/ claims/ decisions/ candidates/ inputs/ results/
  params/ needs/ milestones/ exports/ groups/ views/*.json     one record per file
  out/                      the outputs export builds; ignored
  .nopekit/
    verdicts/               tracked: every verdict by ρ, every control run
    trace/                  tracked: observed derivation, by instructions digest
    round.json              tracked: the round record
    packs/                  packs copied into this project
    ledger.json cache/ obs/ out/     ignored, rebuilt
  site/
    index.html              a redirect to engineering/; the project's own, never regenerated
    engineering/index.html  the outline (28); the project's own
    marketing/index.html    the product, its story and its choices (40); the project's own
    content/<board>.md      agent prose per board, stamped as_of (and intro, next, story)
    annotations.json        authored pins on the representation
    img/made-with-nopekit.png
    data/  assets/          baked by `site build`; data/build.json ignored
```

Last (phase 8, if budget remains): every record directory moves under `design/`
(`exports/`, `needs/` and the `views/*.json` records with them), and
`.nopekit/project.json` becomes `nopekit.json` at the root, through a second one-time
migration under invariant 8's carve-out. Evidence bytes in `inputs/<bucket>/` move
with them only if the migration can keep every verdict and article bound.

## 6. Known risks

Named here so the first person to hit one knows it was seen.

- **Overrides drift from their base.** A candidate was judged against HEAD as it
  stood then. The record carries what it was compared against; the return condition
  applies to that comparison.
- **Return conditions reference claims that get edited.** A condition on a claim that
  is not Checked and current says so; it never silently fails to fire.
- **Claim ids collide across branches.** Two candidates each add the next id; `merge`
  refuses and names both.
- **The round record will be read for truth.** It carries its self-digest and a
  header saying what it is; nothing in the spine reads it as input.
- **The round runs mid-thought.** It commits what is there; the next round commits
  the rest.
- **The agent can run `git merge` without the command.** The candidate record is what
  carries the decision; an unrecorded merge leaves candidates undisposed.
- **Stamped prose ages within minutes.** The stale flag fires on a change to that
  board's claims, not on any change.
- **The floor is a wall of identical bars.** Collapsed by default.
- **A compelling figure can be wrong.** The stamp guards age, not correctness; the
  number scan is the only guard.
- **A slow model makes the trace slow.** It runs in the background and the map labels
  each derivation edge with the round that traced it.
- **A choice outside `Config` is invisible to the trace.** It shows as part of the
  instructions until the adapter exposes it.
- **The documents and tests are the real cost.** The glossary, the spine contract and
  the site contract describe the old shape, and about 1,700 tests hold it. Each
  decision is a document rewrite and a test rewrite before it is code.

## 7. Sequence

Each phase runs on branch `architecture`: understand, design (a judge panel),
implement in a worktree, review (three refuters per finding), fix, all four CI checks
green, commit. Smallest and safest first.

1. **Claims say how they settle** (done: e138fc8). The plugin paths (37, part), the
   mechanism (13), requirements (12), `gap` over every unsettled claim, the vocabulary
   (§0.9), METHOD.md's three edits (§0.8).
2. **Decisions keep their losers** (done: 7a1338c). Typed rejections and return
   conditions (14), `nopekit prefer` (a sealed preference, invariant 13), basis on
   evaluators, proposers and inputs (38), proposers in packs (22, 25).
3. **The graph and the round record** (3a). The typed graph (19), the round record
   (18), `nopekit round` without its hook and commit.
4. **The site** (5). Boards, zones, stations (17); the map data and the transit
   renderer (29); the outline and `technical.html` (28); the poster and `site stamp`
   (30); `build.json` and `serve --watch` (32, 33); the STE and register scans (34,
   35); the README badge (36).
5. **Rounds and the plugin** (6). The Stop hook and the round's commit (24), the
   people allow list (§0.3), the skill rewrite and pack skills (37).
6. **The trace** (3b). Derivation by perturbation, derives edges, amber (39).
7. **Candidates and merge** (4). Candidate records (15, 16), return conditions in
   `check`, the writing half of `vcs.py`, `nopekit merge` (23).
8. **Packs in the world** (7). `extends`, the registry file (26), the track export (27).
9. **The design/ move** (section 5) and **a replay** (a sandboxed agent with no shared
   priors runs the PETGasus requests through the new nopekit), if budget remains.

The order changed after phase 2 (2026-10-15): the author capped this refactor at 40%
of a week's usage, and two phases cost about ten points, so the work that shows (the
graph, the site, the live round) comes before the work that refines it (the trace,
candidates, packs in the world). Phase labels in parentheses are the ones commits
and section 8 use.

**Done when** (the author's stop rule, 2026-10-15): a fresh agent with no shared
priors, in the bench's sandbox, using the plugin as a person would install it, (1)
installs and starts cleanly; (2) given a person's short request, interviews them,
writes requirements in their words, reaches first light and hands over a live site URL;
(3) builds a page that tells the story; and (4) commits every round by itself.

**The acceptance run** (2026-10-15, release 1925e98, the author's verbatim drone request,
a persona playing the person, opus at high effort): (1) met: the plugin loaded both skills
and ran from `${CLAUDE_PLUGIN_ROOT}`; (2) met: six interview questions before any design,
ten requirements in the person's words, 23 claims with verdicts, a live URL; (3) met: the
page named the thing, showed its 3D model, the verdict and a grounding map from the
requirements to six boards, with prose whose unmatched numbers were marked; (4) met in
part: three rounds committed themselves, but the round staged only nopekit's own
directories, so the agent's `bom/` and `build/` never reached git. Fixed after the run
(the round stages the project's whole directory less what git ignores, secret-looking
names and files over 50 MiB), with `site serve --detach` for a live site that outlives a
background task, and the skill's guidance for zones and plainly titled stations.

`examples/bracket` stays the reference project at every phase, its committed cache
regenerated whenever the spine moves.

## 8. Decided during implementation

Detailed phase-by-phase build notes (Phases 1–6, general-packs holdout rounds 1–3, and
Eddy milestone 0) live in git history (`git log -- docs/SPEC.md`, archived in full at
commit `9696c52`). Active invariants are in [`docs/INVARIANTS.md`](INVARIANTS.md) and
repo-format rules in [`docs/EDDY_CONTRACT.md`](EDDY_CONTRACT.md).

## 9. Retired

`docs/PLAN.md`, `docs/PLAN-v0.14.md`, `docs/plan/phase-1.md` to `phase-5.md`,
`docs/plan/slipped.md`, and the two test classes that read the plan's gap-map rows
(`ClosedRowsResolve`, `ClosedRowsStayClosed` in `tests/test_contracts.py`). All at
commit `a00d0e5`. Phase 1's canonical `claims/C1.json` moved into
`tests/test_records.py`.
