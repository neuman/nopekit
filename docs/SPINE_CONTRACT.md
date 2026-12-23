# Spine contract

Internal map of where facts live, what each module under `src/nopekit/` owns, and
the explicit limits of what the spine cannot see. For exact public surfaces and
record fields, read the module directly (`models.py` first).

## Where facts live

Each fact has one home, and every other place that shows it is an output of that
home (METHOD rule 1). The layout, the writer, the strict reader and the index are
`store.py`'s section below; the verdict cache is `verdicts.py`'s; what `check` writes
is `cli.py`'s.

| Fact | Home | Git | Written by |
|---|---|---|---|
| a claim, a decision, an enriched need, an input's record, a param's provenance, a declared view | `claims/`, `decisions/`, `needs/`, `inputs/<id>.json`, `params/`, `views/*.json` — one file per record | tracked | a human or the agent, editing the file; the shims `ingest`, `extract`, `decide` |
| project meta, the model entry, the live packs, the people a round may commit as (phase 6) | `.nopekit/project.json` | tracked | the same; `init` (`people` from git's identity, when the strict reader reads it back); `packs add` |
| a physical result, and an owner's or an authority's attribution (P2.5a) | `results/<claim-id>.json`, append-only, every entry sealed and chained | tracked | `claim physical`, typed in a person's own shell — never by hand |
| a parameter's value, units, rationale and what lost to it | the model (`model/*.py`: `Config`, its docstrings, `PARAMS`) | tracked | the model's author |
| a gate's verdict, and its control's | `.nopekit/verdicts/<gate id>/`, one file per rho, never rewritten | tracked | `check`, `gate selftest` |
| every record, in one read | `.nopekit/ledger.json` — the **index**, generated | ignored | every command but `doctor`, `init` and `--no-record` runs |
| statuses, counts, the worst claim, the parameter view, as the last full check saw them | `.nopekit/cache/last_check.json` | ignored | a full recorded `check` |
| what a run cost, when it ran | `.nopekit/obs/` | ignored | every recorded run of a gate or a control |
| a crash or a self-skip, remembered — never evidence | `.nopekit/cache/last_outcomes.json` | ignored | `check`, `gate selftest` |
| time savers: file digests, re-verified fixtures | `.nopekit/cache/digests.json`, `controls.json` | ignored | `check`; losing either costs a re-hash or a fixture run, never a verdict |
| gate scratch and evidence | `.nopekit/out/` (a control's: `out/controls/<gate id>/`) | ignored | gates |
| which bytes a recorded run cited as its evidence, per entry it wrote (issue #15) — never a verdict | `.nopekit/cache/evidence/<gate id>/<rho16>-<out8>.json` | ignored | a recorded `check` (and `export`'s re-runs), beside each entry it writes; never `--no-record`, a control or a mutation |
| a milestone: a named spend and the claims it requires (P2.5b) | `milestones/<name>.json` | tracked | a human or the agent, editing the file |
| a requirement: what the person asked for, in their words (architecture phase 1) | `requirements/<id>.json` (`R1`, `R2`, …); a claim names the ones it serves (`"requirements"`) | tracked | a human or the agent, editing the file |
| an export: what was required, checked, re-run, decided and built (P2.5b) | `exports/<name>.json`, append-only, sealed and chained | tracked | `export <milestone>` |
| a person's preference against a rejected alternative (architecture phase 2) | `preferences/<decision-id>.json`, append-only, sealed and chained | tracked | `prefer <decision>`, typed in the person's own shell — never by hand |
| a rejected alternative's type, its person, its return condition, its input (architecture phase 2) | `decisions/<id>.json`'s `rejected` | tracked | the agent, or `decide`'s flags |
| which proposer produced an input (architecture phase 2) | `inputs/<id>.json`'s `proposer` — its basis is looked up from the proposer, never stated | tracked | `propose`, `ingest --proposer` |
| the readiness report (P2.5b; was `docs/readiness.md`) | `REPORT.md` at the root | ignored | `report --write` |
| a milestone's package: what the spend gets (P2.5b) | `out/<milestone>/` at the root | ignored | `export <milestone>` |
| the round record: the resolution at the end of a round, as tokens, with the typed graph and the digests it was computed from (architecture phase 3a) | `.nopekit/round.json` — an output, never read for truth | tracked | `round` (`rounds.write`); from phase 4 `merge`; never `check` |
| the trace: which derived values each choice moved at ±10% (architecture phase 3b) | `.nopekit/trace/<k16>.json`, one per traced design, keyed by its instructions, choices and the data its build read, never rewritten | tracked | `model trace` (`derivation.run`); `round` only starts it |
| amber: each automated claim's evaluators on designs an assumption-sourced choice moved | `.nopekit/trace/<k16>.amber.<s16>.json`, one per evaluation, never rewritten | tracked | `model trace` |
| a trace's progress, resumable; a background trace's log; its lock | `.nopekit/cache/trace/<k16>/`, `.nopekit/out/trace.log`, `.nopekit/trace.lock` | ignored | `model trace` |
| a figure a bound viewgen drew from one verdict entry, with its sidecar (`<view>.view.json`: each file's sha256, the recipe digest, the caption, the colour scale) (issue #15) | `site/assets/figures/<gate id>/<rho16>-<out8>/` | tracked | `site build` (`site._bound_pass`), once the spine checked it |
| a bound figure's 3D file for an entry no export re-ran, and a bound viewgen's scratch (issue #15) | `site/assets/live/<gate id>/<entry>/`, `.nopekit/out/figures/<gate id>/<entry>/<view>/` | ignored | `site build`; the live file is named only in `site/data/build.json`'s `live_figures` |
| a detached live server: its pid, address and URL; the lock it holds for its life; its log (the acceptance run after phase 3b) | `.nopekit/out/serve.json`, `.nopekit/out/serve.lock`, `.nopekit/out/serve.log` | ignored | the server `site serve --detach` starts, which removes its record as it stops; `site serve --stop` removes a stale one |
| the spec's pinned packs: each pack's repository and commit (Eddy milestone 0; `docs/EDDY_CONTRACT.md`) | `spec/packs.json` — `{"schema": 1, "packs": {"<name>": {"repo", "commit"}}}`, read strictly by `receive.packs_problems`; NOT a record: no digest moves with it and the index never lists it; the fourth entry of the spec tree beside `claims/`, `requirements/` and `milestones/` | tracked | the agent, editing the file; the hook holds it to `.nopekit/project.json`'s `packs` at every push (E34, E35) |
| Eddy's pre-receive hook: `nopekit validate --stdin` with the quarantine handed over, a crash read as a refusal (Eddy milestone 0) | `server/pre-receive` in this repository; installed by Eddy's image as `<bare>/hooks/pre-receive`; writes nothing in the repository it judges; refuses any push without a quarantine but a delete-only one (git builds none when it unpacked nothing), which it judges against the main store with `GIT_DIR` set | tracked | nopekit's authors; never a project's |

The index and `last_check.json` are the whole project in two reads (D-06); neither
is read for truth by any spine code, and the index never holds a status, a coverage
or a verdict. There is no run history: git and the verdict cache are the history.

## Module map

Python sources under `src/nopekit/` are the single source of truth for exact
signatures, `__all__`, and dataclass fields (do not mirror them by hand here).
See [`docs/INVARIANTS.md`](INVARIANTS.md) for invariants and [`docs/PACK_FORMAT.md`](PACK_FORMAT.md)
for the pack author's surface.

### `models.py`

Type contract: record dataclasses (`Claim`, `Requirement`, `Decision`, `Milestone`, `ExportRecord`, `PreferenceRecord`, `Group`, `Need`, `InputRecord`, `PhysicalResult`, `PackManifest`, `Verdict`, `GateSpec`, `NegativeControl`, `Acceptance`, `Ledger`) and enums. Read `src/nopekit/models.py` directly for exact fields.

### `util.py`

Shared stdlib helpers: `NopekitError`, canonical JSON, atomic writes, content digests, and HMAC/SHA seals (`seal`).

### `store.py`

Record persistence: strict per-file JSON reader/writer for `RECORD_DIRS`, generated `.nopekit/ledger.json` index, `records_digest`, and legacy single-file migration.

### `modelio.py`

Parametric model loading (`load_model`, `load_path`), `CONFIG` projection, file/source digests, and parameter provenance extraction.

### `gates.py`

Gate registry (`Registry`, `@gate`, `GateContext`, `NegativeControl`), admission refusal of loggers/cycles/tier inversions, and execution plumbing.

### `claims.py`

Pure claim composition (`compose`, `unresolved`, `cross_check`, `margin`, `requirement_statuses`, `unseen_gates`) — single source of truth for every reader.

### `verdicts.py`

Per-gate verdict cache, read tracing (`ParamTrace`, `LedgerView`, `ModelProxy`, audit hook), `spine_digest`, control & mutation qualification, exported articles, `resolve`, `sweep`, and `last_check.json`.

### `milestones.py`

Spend boundary (`export`): milestone closure, re-execution and disagreement refusal, sealed `exports/<name>.json`, test cards, and package emission.

### `decisions.py`

Decision records, typed rejections (`preferred_against`), return-condition evaluation, and `why` history traversal.

### `artifacts.py`

Ingested evidence (`ingest`, `inputs`, `extract`), content hashing, and artifact staging.

### `packs.py`

Three-tier pack discovery (`pack.json`, `PACK.md`, `references/`), validation, gate/proposer loading, and `skills/` lookup.

### `vcs.py`

Single git boundary: clean-env read helpers, `init_repo`/`add`/`commit`, and transactional candidate ref updates (`write_tree`, `commit_tree`, `update_refs`).

### `receive.py`

Standalone push/repo validator (`validate_push`, `RULES`, `NOTES`, `fingerprint`): validates refs, trailers, candidate/spec trees, state file, and object scan without executing tree code.

### `derivation.py`

±10% sensitivity trace in isolated copies, inferred derivation edges, amber computation, and background trace launch.

### `graph.py`

Typed falsification graph (nodes, edges, status tokens) consumed by `round.json` and the site map.

### `rounds.py`

Tracked `.nopekit/round.json` digesting, serialization, and currency/tamper state checks.

### `report.py`

Human-readable readiness report, status table, `REPORT.md`, JUnit XML, and shared status/human vocabulary.

### `site.py`

Site scaffolding (`site init`), baked `state.json`/`views`, content-bound evidence/figures, vendoring, and local live server.

### `page.py`

Engineering & marketing page data baking (`map.json`, `page.json`, floor, next steps, stamps) and Invariant 14 verification (`status_problems`).

### `prose.py`

Agent prose under `site/content/`: front-matter stamps, markdown subset, baked-number verification, and ASD-STE100 style scans.

### `scores.py`

Empirical falsifier trust scoring (cold-start tiers, `score_bar`, contradiction tracking, post-manufacture updates).

### `coverage.py`

4-step falsifier escalation ladder records (`coverage/<claim>.json`) and enforcement checks.

### `interview.py`

Post-manufacture physical interview drafting (`interview draft`) and human-channel confirmation (`interview confirm`).

### `cli.py`

CLI command handlers, argument parser, detached live server control, `doctor` diagnostics, and `main()` entrypoint.

## Limits: what the spine cannot see, named

- **What the hook cannot see (Eddy milestone 0; `docs/EDDY_CONTRACT.md` says each in
  full).** `receive` judges a push without executing anything from the tree, so: a
  **forged PASS at the honest rho** — `check` run, its FAIL's reads copied, the outcome
  flipped, digest and name recomputed, `round` run — proves malformed, misnamed,
  wrong-digest, rho-inconsistent and tree-disagreeing entries wrong and lets this one
  through, since `reads.params`, `reads.model` and `code.digest` need the model and the
  gate modules executed; regenerating the state file reproduces the forged tokens byte
  for byte. Closed only by `export`'s re-execution (invariant 12) and by a renderer that
  runs `check --force` at tier 0 in a sandbox (milestone 1); until then the UI labels
  every token "run by the agent". A **resealed round record with true digests** passes
  the hook (seal and both digests hold); the renderer's whole-bytes regeneration catches
  it. The **sealed chains** (`results/`, `exports/`, `preferences/`) extended by a
  process that recomputes the seal pass the prefix rule, as this page's own limit says;
  nothing binds the pusher to the `who` of an entry (`NOPE_PUSHER` is reserved and
  recorded, no rule). A **project's own evaluators are not in the contract**: `gates/`,
  `selftest/`, `params/` and `model_entry` sit outside the four spec entries, so a
  candidate rewrites the gate that judges a claim without the spec moving; in milestone
  0 only pack evaluators pinned by `spec/packs.json` are accepted evaluators, and folding
  `gates/` and `selftest/` into `SPEC_ENTRIES` is a one-constant change. The state file
  is **machine-dependent where the resolution is** (a solver present on the agent's
  machine and absent from the image); the renderer must mark, never refuse. **Two
  outcomes at one rho** are noted (N04), never refused. **Secrets by content** under an
  innocent name pass (names only, `rounds.py`'s documented choice). **Growth across
  pushes** is bounded per push (`MAX_BLOB_BYTES`, `MAX_PUSH_BYTES`), never per
  repository. **Trace and amber files** are admitted by name shape and their reader's
  strict parse; their key needs the model. **Acts' own path** (`update-ref` inside the
  bare repository) has no hook and no test in milestone 0. **A line that predates the
  hook** has unvalidated commits below its tip. **Trailer heuristics drift** between git
  versions surfaces as E16 refusals of honest commits — loud, not silent. **A push of
  several refs** is all-or-nothing and an object new to two refs is scanned twice: over-
  refusing or over-scanning, never an acceptance of something unscanned.

- **`people` guards against surprise, not against the agent (architecture phase 6).**
  It is a key of `.nopekit/project.json`, which the agent edits like every record: it
  stops a round committing under an identity the project never named (a CI runner, a
  colleague's checkout, an unset or invented identity), and the skill tells the agent
  to change it only when the person asks, with the name and email they give.
- **A round's commit carries the person's identity though the agent made the change.**
  Nothing reads commit authorship as a person's act: results, owners, judgments and
  preferences take `vcs.ident` at the moment of the act, typed in the person's own
  shell (invariant 11), never a commit's author.
- **A commit hook that runs a nopekit command in the project meets the build lock the
  round holds**, and fails; git's refusal is quoted and the round's files are left
  staged. Releasing the lock before the commit was rejected: a writer could land
  between the staging and the commit.
- **gpg signing that waits for a pinentry runs into `vcs.VCS_WRITE_TIMEOUT_S`**, and
  the round reads "did not finish"; the Stop hook has no terminal to ask from.
- **A project directory its outer repository ignores reads "nothing to commit"**: git
  lists no change there, and a round cannot tell that from a round that moved nothing.
- **`changed_paths` sees what git sees, and the project's ignore files decide.** A file
  git ignores is never staged and never named; one it does not ignore is committed at
  the next turn's end — an environment (`.venv/`, `node_modules/`), downloads or scratch
  the agent left unignored among them (`init`'s blocks name none of them; the skill tells
  the agent to ignore them). The cap and the names are the only other guards.
- **A secret is known by its name, never by its content.** A credential in a file named
  otherwise (`config.yaml`, a CSV) is committed like any file; a design file whose name
  matches (`secret-sauce.md`, a Keynote `.key`) is named, never staged, and the person
  commits it by hand.
- **A file listed and gone before the round stages it fails the whole `git add`**
  (git refuses a pathspec that matches nothing, and the round reads "did not stage"): a
  process outside nopekit writing temporary files in the project at a turn's end is the
  one source, since every nopekit writer takes the build lock the round holds.
- **The detached server's witness is `flock`.** On a network filesystem whose `flock`
  is emulated or absent the probe cannot tell, and a server on another machine reads
  `elsewhere` from its record alone. `--stop` signals the server's pid alone, so a
  `site build` its watch had started finishes as an orphan.

- **The trace sees one point at ±10% (architecture phase 3b).** A nonlinear model is
  seen locally only: a `max()` hides a dependence there (the bracket's
  `thickness -> bbox_max`). Not seen to move never means independent. `after` is
  inferred: the two-mover floor drops single-mover evidence, and values the same
  choices move tie and cannot be ordered; two values that share their inputs without
  one feeding the other are ordered too (the bracket's slenderness before its bounding
  box), so the map draws a stop the order puts before a claim's reads faded, and the
  phone list names it apart. A move under 0.1% (`FAINT`) draws its edge and does not
  count toward the order. Choices outside `Config`, and yes/no and word choices, are not
  moved; a structure is compared by digest; a file a value names and a mesh or array are
  compared by their bytes, any other object by its type. The key holds the files the
  base build opened to read through Python (`_data_read`): a C extension's read, an
  environment variable and the network are not in it. Writes by a C extension or a
  subprocess of the build are not audited (a worker watches every thread of its own
  process).
  Amber's currency leaves out the spine digest, and a tool missing on one machine makes
  amber unclear there, so two machines can write different amber files for one design
  (an add/add conflict, resolved by keeping either); two people tracing one design at
  different rounds conflict on its `round`. A snapshot leaves out `.git`, `out/`,
  `site/`, `.nopekit/{out,obs,cache,trace}`, bytecode and environments. A background
  trace outlives the agent's turn; its lock is pid-checked.

- **The site's number scan is a floor, not a proof (architecture phase 5).** It is
  sign-insensitive (prose says "40% past the limit" over a margin of −0.3994); blind to
  number words, unit conversions and code spans; and small integers match counts. A
  stamp guards age, never correctness, and qualitative prose ("the arm is stiff") is
  never scanned: the floor sits under the prose so a reader sees the data beside it.
- **Evidence over 2 MiB is not copied to the page**, and a viewgen that writes a clock
  into its asset breaks the page's byte stability: every build then rewrites it.
- **A forged evidence manifest is the forged-cache class (issue #15).** The manifest is
  scratch under `.nopekit/cache/`, a plain sha256 per file: a process that writes one
  naming the bytes now in `.nopekit/out/` makes the build copy them as that entry's
  evidence. `export` re-runs the gates a spend requires, which rewrites the manifest
  from the re-run; nothing re-checks a copy an earlier build published. A copy made
  before the manifest existed, or on another computer, is kept as it is: the build
  binds what it copies, never what it keeps.
- **A bound figure is bound by bytes, never by what it draws (issue #15).** The spine
  checks a figure's evidence, its inputs, its format, its size, its chart's numbers,
  its colour range's ends and its caption's words. It cannot see whether a scene draws
  what its caption says, or whether the pixels follow the scale; the pack's renderer
  control and the real-tool tests hold that. A viewgen runs in process and is trusted
  to read only `ctx.entry.files` and what it bound: one that opens `.nopekit/out/`
  itself reads whatever run is there. A sidecar and its files forged with matching
  bytes, under an entry the cache holds, read as drawn (the forged-cache class);
  `export` re-runs the gates, never the renders. The caption check reads whole words,
  so a caption that says "gap" or "open" in their plain sense is refused too.
- **The watcher polls size and mtime over a fixed set of directories**
  (`site.WATCH_DIRS`): an edit outside them, or one that keeps both, is not seen until
  the next build.
- **Zone and station members are judged by doctor and the build, never by the index**:
  whether a name is a choice or a derived value needs the model.
- **A forger who reseals a page and keeps its tokens can still change its words.**
  `page.status_problems` compares tokens, *ready*, steps and marks with the
  resolution; a word, a hint or a value text edited by hand and resealed reads
  current until the next build writes it again. A view file edited by hand, its new
  digest written into `meta.views` and the page resealed, reads current too, and a
  build without that viewgen's tool keeps it, where its numbers vouch for prose.

- **A resealed round record reads as no hand edit (architecture phase 3a).** Its
  self-digest is tamper evidence against a hand edit, not a lock: anyone who can write
  the file can recompute it. Resealed, a forged token still reads behind the records,
  naming the resolution (what it holds is not what `round` would write now); one
  resealed with a greater `schema` reads `newer` and is neither compared nor rewritten.
  Nothing reads it for truth — every status is the resolver's — so a forgery changes
  what `git log -p` shows about a past round, never what any command decides now.
- **The round record is machine-independent only where the resolution is.** A missing
  tool (an evaluator Skipped here and not there), a remembered crash in the ignored
  cache, and an input's basis looked up over the user's packs each move its tokens by
  machine. They are shown, never normalised away (invariants 1 and 2).
- **A Stale evaluator's `reads` edges come from the entry the resolver stands on** —
  what it read last time, not what it would read now.
- **Instruction nodes inherit the code closure's known misses** (SPEC decision 11): a
  sibling loaded by `spec_from_file_location` and imported lazily (PETGasus's
  `topopt.py`) is no node, and a file `build()` reads is none.
- **`rests_on` is a direct read until the trace (phase 3b).** C1 rests on C6 because
  `bracket.deflection` read `load_n`; a claim whose evaluator reads a derived value
  computed from an assumption-sourced choice rests on nothing until `derives` edges
  exist.
- **"Behind" sees inputs, not nopekit.** An upgrade that changes a composition moves
  no digest the record holds, so the record reads current until `round` writes it
  again; `TheCommittedRoundRecordIsCurrent` is what catches it for the bracket.
- **`gates` and `read_by` can differ.** `ParamView.gates` follows the last executed
  run (`obs/`), `read_by` the entry the resolution stands on; after a fresh clone the
  first is empty and the second is not.

- **A re-sealed preference is a forgery the seal does not catch (architecture phase
  2),** as a results file's (below): `preferences/<id>.json` is sealed and chained
  with a plain sha256, and a process that recomputes it, calls `store.append_sealed`
  in process, or opens a pty with the agent markers unset mints a person's preference.
  P3's permission rule is the lock.
- **`ingest --proposer` is the agent's word (architecture phase 2).** It records which
  proposer produced a file the agent ran by hand; nothing ran it, so the basis it
  shows can be claimed for a file no proposer wrote. Display only: a basis moves no
  status.
- **`propose`'s guard is a stat of the project (architecture phase 2).** A proposer
  that writes outside `$NOPEKIT_PROPOSAL_DIR` is refused, each moved path named, when
  any file in the project but its ignored outputs and scratch (`cli._project_files`:
  `.git/`, `.nopekit/out/`, `cache/`, `obs/`, the index, `/out/`, `/REPORT.md`,
  bytecode) changes size or mtime, appears or goes — records, `model/`, `gates/`,
  evidence bytes and the verdict cache included. Detected, never undone. A write
  outside the project, into the ignored scratch, or one that puts a file's size and
  mtime back is not seen. (Review of phase 2: the guard was the records digest, and a
  proposer that edited `model/` was ingested silently.)
- **A basis is declared, never verified (architecture phase 2).** `sourced` says the
  logic follows a cited source; nothing reads the citation. Review reads it.
- **A `value` or `limit` return condition reads the claim as it is now (architecture
  phase 2).** It has no units of its own: an acceptance condition restated in other
  units changes what it compares, silently but visibly (`why` prints the units).

- **A mechanism's `how` is words, and nothing checks it (architecture phase 1).** It
  says what would settle a claim, and for a physical claim it is the written test a
  pass needs; nothing reads it for sense, so "looks fine" is a test as far as the spine
  can tell. Review reads it.
- **A mechanism's `evaluators` is a cross-check (architecture phase 1).** Coverage
  stays the registry's id-or-tag rule, so a broad tag still files an adjacent evaluator
  under a claim whatever its mechanism names; the list only warns about the evaluators
  it names.
- **A requirement's words are the person's only as the agent wrote them (architecture
  phase 1).** Nothing records that the person said them until the interview (phase 6);
  a `source` of `"interview"` is the agent's word.

- **Ready on `status` and the page is as last evaluated (P2.5b).** It reads the
  verdict cache, which the inner loop never re-executes and can be forged (below);
  only `export` re-runs what a spend requires. Every milestone line says so, and so
  does every *ready* sentence but the boundary's (review of P2.5b): `report`,
  `report --milestone` and its JSON (`milestone.last_evaluated`), `status`. The page
  is P5's.
- **A generator whose bytes move on every run (review of P2.5b).** Supersession
  compares what two exports printed (`_built_seal`); a generator that writes a clock
  or a random id differs from itself, so a reprint of the object that failed would
  read as another object. The bracket's is deterministic by design (its docstring
  says so); nothing enforces it.
- **An export records an intent to build, not a build (P2.5b).** The article is what
  the generator read and the package what it wrote; nothing sees the slicer, the
  printer or which package a person printed. A result binds to an article by its hash
  (`--article`), which the person types from the package.
- **An untraced generator's article over-predicts (P2.5b).** A generator that reads
  something opaque, has no recorded code or uses the model gets the whole design as its
  article, so any change predicts its rebuild. A traced one names only what it read —
  and a read the tracer cannot see (the environment, a module-level memo; the edges
  below) is not in it.
- **A milestone names its own requirements (P2.5b).** Anyone who edits
  `milestones/<m>.json` can shrink what a spend requires, and an export after the edit
  is ready by the new list; the edit is in git and in the export record's `requires`.
  P3's permission rule on `milestones/` is the lock.
- **A re-sealed export is a forgery the seal does not catch (P2.5b),** as a results
  file's (below): `exports/<m>.json` is sealed and chained with a plain sha256.
- **A generator's writes during `--dry-run` are refused and named, not undone
  (P2.5b).** It runs in the scratch directory; a write outside it is reported as the
  refusal and left where it landed, since undoing a write is a second writer.

- **A re-sealed forgery counts (P2.5a).** A seal is a plain sha256: a process that
  writes `results/<id>.json` with `channel: interactive` and recomputes the seal, calls
  `store.append_signed` in process, or opens a pty with the agent markers unset mints
  an entry indistinguishable from a person's. The seal catches drift and a helpful
  agent's shortcut — a hand edit, a fail flipped, an entry removed — nothing more
  (D-13); P3's permission rule on `results/` (W9) is the lock. Tail truncation is not
  detectable by a chain; git is (the file is tracked).
- **The article is the design at recording, not the object (P2.5a).** A person who
  records a result on a part printed from an older revision binds it to the current
  design; the prompt shows the revision and any uncommitted model edits for that reason.
  And it is the whole design: any value change moves every recorded article (the
  rebuild prediction over-predicts). P2.5b's `export` records build-time articles.
- **An evaluator a prerequisite keeps from running (review of P2.5a).** A pass waits
  until every registered evaluator has run here once, so the files each reads are in
  its article — except one pruned behind a prerequisite that is not established: it
  cannot run before the print is tested, and the files only it reads join an article
  recorded from its first run on.
- **A new agent marker (review of P2.5a).** The markers are matched by exact name;
  a session marker a later Claude Code, Codex or Cursor adds under a new name reads as
  a person's shell until it is added to `cli.AGENT_MARKERS`. Codex's markers
  (`CODEX_CI`, `CODEX_TOOL_CALL_ID`) are read from its source, not a documented
  contract, and Cursor's `CURSOR_AGENT` has gone missing from one of its CLI builds
  before; a host that drops one reads as a person's shell until a pipe says otherwise.
- **An institution as an authority (P2.5a).** The authority's git identity must be
  theirs; an institution with no person's identity cannot record its judgment until
  named delegates exist (on the check-in batch).

- **A limit no run visits (P2.4, as its review restated it).** The qualification moves
  each limit a qualification run read — x0.1, x0.5, x2, x10, each limit of a band alone
  — where it was read, and requires the gate's value unmoved. A gate may still lie at
  EVERY limit the runs do not visit: between those points or past them — below 0.04
  where the runs looked at 0.05, at the live 0.37 exactly — as a gate keyed to a
  parameter value the walk never visits does; and a limit read only on a branch no
  qualification run takes is never moved, so it is never exempt (it reads
  `channels:ledger` whenever it differs from the known-good design's). The earlier
  wording here, "a gate that lies only at one exact goalpost", understated it: the
  review planted gates lying over an open range of limits (`acc.limit < 0.2`), over
  every band of another ratio, and at every `limit_hi` on a one-sided claim, and each
  passed x0.5 and x2. No tool catches a lying value but an independent evaluator.
  *Rejected:* substituting the live limit into the known-good design (a record per live
  value, and a control that re-keys on every limit edit); random points (a qualification
  must be reproducible); more fixed points (each a run, and none closes the residual).

A verdict is keyed by what its gate was SEEN to read (rho), a control counts only when
it was SEEN to fail, and a record is read strictly from its file. Each of those has an
edge, and an edge nobody wrote down is where the next false PASS comes from (PLAN §18:
a limit must be visible, not just true). Phase 1 closes with these, each stated where
a reader of the output meets it:

- **Environment reads.** A gate that reads `os.environ` or `os.getenv` fires no audit
  event, and rho does not key a variable's value (it differs per machine and per
  shell). A read inside a window is NAMED instead — the opaque channel `env:<NAME>`
  (`env:*` for the whole environment), recorded by the class `os.environ` gets with
  the hook — so the entry is never Fresh and `status` says why. What slipped through
  (review round 1, `probe.env`): the read was recorded nowhere, and a plain check
  served the PASS after the variable moved. A module-level `LIMIT = os.getenv(...)`
  read at import, before any window, is still seen by nothing; `doctor`'s `env-reads`
  row is a static detector over every registered gate's closure (zero hits on the
  bundled corpus when it landed). *Rejected:* a proxy OBJECT put in place of
  `os.environ` — it changes what a subprocess started inside a gate inherits; the
  class change keeps the object, its data and its `putenv`s.
- **Module-level memos.** A memo hit opens nothing, so no trace sees what it served.
  functools' memos are emptied before every gate, fixture and known-good run
  (`modelio.clear_caches`); any other memo held at module level cannot be emptied from
  outside, and `doctor`'s `memos` row is a static detector for it (zero bundled hits
  when it landed). Not reached: a memo held on a module-level INSTANCE (a
  `cached_property`, a dict attribute), and one inside a third-party library the gate
  calls.
- **Modules loaded at run time.** A helper `load_path` loads while a gate, a fixture or
  `known_good.context` runs is keyed — its code and what it read at import are reads of
  that run, whether it ran or was served. A module the STOCK import system loads then
  (`importlib.import_module(name)`, a lazy `import`) is keyed only by the run that
  first loads it in a process, and runs from a `__pycache__` that still validates (a
  same-size, same-second edit runs the old bytecode, S-26 by the stock loader): its
  literal name is in the code closure by the static pass, and `doctor`'s
  `dynamic-imports` row names every name a value decides. Load a helper with
  `modelio.load_path`, which compiles the bytes on disk and keys it on every run. Not
  keyed: the `nopekit.*` modules outside the spine digest that such a helper imports.
- **`ctx.model is None` is not recorded.** A gate that branches on whether a model is
  loaded at all is invisible to rho on that branch; `ModelProxy` records a real use of
  the model, never its absence. No bundled gate reads `ctx.model`, and an evaluator not
  from the bundled packs is handed none on any run — its check run, its controls, its
  walk (`verdicts._no_model`) — so the branch is the same branch everywhere for it
  (review of P2.3: `if ctx.model is not None: passed = True` read Checked).
- **A qualification run is told apart from a check run by what nothing keys.** A
  project evaluator's check run is handed nothing its qualification runs were not —
  no model, and a verdict that read ledger values no qualification run read does not
  count (`verdicts._ledger_unseen`). What stays visible to an evaluator that looks: the
  path of its `ctx.out_dir` (a control's is under `.nopekit/out/controls/`, a walk
  run's is a temp directory outside the project, as invariant 15 requires; a check
  run's is `.nopekit/out`, where the evidence a cached pass cites lives), the call
  stack (`inspect.stack()` names `mutation_walk`), the clock. A gate that branches on
  them is a forger the controls cannot see. *Rejected:* one path for every run (the
  walk must write outside the project, the check run's evidence inside it); recording
  a read of the `out_dir` string as opaque (`os.path.join(ctx.out_dir, …)` reads it,
  so every gate that writes evidence would never be Fresh). On the check-in list
  (review of P2.3, `br8`).
- **Admission outside `check` is static.** `status`, `report` and `site build` judge a
  control from its entry's static part, its recorded files and host reads, and its
  fixture closure's digests — none of them runs a fixture. When a fixture's code moved
  they count the control **pending**, with a note (`<k> evaluator(s) to re-qualify —
  control inputs moved …`), until the next `check`, `gate selftest` or `check --force` re-verifies it
  by the values it feeds its gate. So a model edit that defuses a bracket control is
  caught at the next `check` and is never counted as demonstrated in the meantime
  without that note; CI and P2's `export` re-run it (R-9).
- **Opaque gates are never Fresh.** openmodelica's `checks`, `compiles` and `simulates`
  do their reading inside `omc`, a subprocess the audit hook cannot see into
  (`subprocess:omc`). They re-run on every `check` where omc exists (about 0.6–1.0 s
  each, their controls too), skip where it does not, and read STALE (`opaque inputs`)
  in `status` between checks — the honest price of an input the tracer cannot see. A
  project that points `modelica_result_csv` at another gate's output under `out/`
  makes `modelica.result_claim` opaque too (`out:<rel>`). `doctor`'s `opaque-inputs`
  row lists them.
- **Instruments are not in rho, but are in the entry's bytes.** Two machines with
  different trimesh or numpy versions that record the same rho and outcome write one
  path with different bytes: an add/add merge conflict where either copy is correct
  (equal outcomes). `doctor`'s `instruments` row notes the mismatch; staleness never
  depends on it (Q1.3, M11.5).
- **A gate registered from Python is keyed by its defining file.** Values its function
  closes over (a lambda over a local variable) are not in that digest. The CLI never
  registers one; `doctor`'s `code-digest` row names every gate keyed this way.
- **A pack fixture's host reads are keyed only when the host is live.** SEALED
  (invariant 5) is enforced by the seal detector (`packs.seal_findings`, `doctor`'s
  `sealed-fixtures`, `pack validate`), not by substituting a clean host.
- **The committed bracket cache is held to the running spine unconditionally.**
  `BracketCacheIsCurrent` compares every committed entry's spine digest with this
  interpreter's; if the canonical AST walk is not portable to 3.10 or 3.13, CI goes red
  there at that test and at `SpineDigestIsPortable` together — the true state, since
  the committed cache would then be stale for those users. Only 3.12 was available
  where this phase was built.
- **Spines older than this layout are not guarded.** An nopekit from before the
  records layout reads `.nopekit/ledger.json` as the records and may rewrite it;
  nothing written now can stop it. `project.json`'s `schema` refuses NEWER layouts,
  going forward only. The README says so.
- **The tracked cache is forgeable in the inner loop.** An entry's `digest` is
  integrity (a hand edit is ignored as `hand-edited entry`), not authentication:
  a hand-made entry with a matching digest is served until something re-runs it. R-9
  is the defence — `check --force` in CI, and from P2.5b `export`, which re-runs every
  evaluator a milestone requires and refuses when the re-run and the records disagree —
  never the cache.
- **A concurrent writer during a gate run is not detected.** File digests are taken
  after the gate returns, so a file rewritten while the gate read it keys the rewrite.
- **Smaller edges, named in their sections:** an explicit `dict.__getitem__` call on
  `ctx.params` is not recorded, and a mutable non-JSON leaf is handed out by reference
  (`ParamTrace`); an `os.open` or `os.stat` relative to a `dir_fd` is not resolved,
  and a name bound to `os.stat` before the spine was imported is not probed (the audit
  hook, the stat probes); an existence question outside the project is not an input,
  and a decision on an mtime is not keyed (`Reads.from_trace`); a subprocess's own
  reads are opaque, never covered.
