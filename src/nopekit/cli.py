# SPDX-License-Identifier: Apache-2.0
"""nopekit.cli — the command surface, and the only place that reads the clock.

Everything below is an edge. The spine's logic lives in the other modules and is
pure; this file resolves a project root, stamps a timestamp, takes a lock, calls
one or two functions, and renders the result. When a command here starts
computing something, that computation belongs in `claims`, `report` or `gates`
instead — a rule that has a cost and is worth it: a status line derived in the
CLI is a status line that cannot be tested and that will eventually disagree
with the report.

Four conventions hold across every command:

* **Terse and greppable by default.** One line per verdict, one line per claim,
  one line per gate. `[ok  ] beam.deflection : 0.700 mm at 15 N` is a line you
  can `grep FAIL` and a line an agent can hold fifty of. Anything longer is
  behind `--json` or in `REPORT.md`.
* **`--json` on every read command.** Not a pretty-printer switch: the JSON is
  the same data the human output renders, so an agent never has to parse
  columns. When `--json` is given, nothing but JSON goes to stdout.
* **`NopekitError` -> `error: <msg>` on stderr, exit 2.** No traceback: a stack
  trace teaches a user nothing about a missing file. Anything else keeps its
  traceback, because by construction it is a bug in the spine.
* **The clock is read here and nowhere else** (contract rule 3). `utcnow_iso()`
  is called in this file and the string is passed down. Every function it calls
  takes `when`/`added` as a plain argument precisely so a run can be replayed.

Exit codes, which are the actual product for the two commands anyone puts in
CI:

    0   fine
    1   a gate-level verdict says stop  — `check` with a blocking critical claim,
        `gate selftest` with a control that did not fire, a pack gate that
        failed its own baseline, or no control exercised at all (unless
        `--allow-empty`), `doctor` with a hard failure, `validate` with a push
        a rule refuses. This is what makes
        `nopekit check` usable as a pre-spend gate: it exits non-zero *while
        anything critical is unproven*, not only when something failed.
    2   the user did something the tool cannot act on (NopekitError, bad args);
        `validate` could not judge the push at all — git did not answer (E07),
        a malformed line, no such repository — and the hook declines on it too
    130 interrupted

One design note worth stating because it is load-bearing and not obvious: gates
reach a project from two places. Packs the ledger opted into (`meta.packs`) come
first, and then `<root>/gates/*.py` — the project's OWN gates, which is how the
reference project in `examples/bracket` ships six gates with no pack at all. The
spine contract describes pack loading only; project-local gates are implemented
here because a project that cannot write a gate without publishing a pack would
never write the first one.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import difflib
import importlib.util
import io
import json
import math
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, NamedTuple

from . import __version__
from . import (artifacts, claims, coverage, decisions, derivation, gates, graph, interview,
               milestones, modelio, packs, page, prose, receive, report, rounds, scores, site,
               store, vcs, verdicts)
from .models import (
    ArtifactKind,
    Claim,
    ClaimKind,
    ClaimStatus,
    Extraction,
    Ledger,
    PhysicalResult,
    ProjectMeta,
    REJECTION_TYPES,
    Tier,
    Verdict,
    sha256_file,
)
from .util import (
    NopekitError,
    FileDigests,
    FileLock,
    _HOST,
    _pid_alive,
    atomic_write_json,
    atomic_write_text,
    human_bytes,
    human_duration,
    printable,
    read_json,
    rel,
    seal,
    short_hash,
    utcnow_iso,
)

__all__ = ["main", "build_parser"]

#: Project-local gates: `<root>/gates/*.py`, imported exactly like a pack's, but
#: with no manifest and no pack name. The reference project uses this and so does
#: every project before it has a pack worth extracting.
PROJECT_GATES_DIR = "gates"

#: A pack's viewgens and a project's own, symmetrically with `gates/`:
#: `packs/<name>/views/*.py` and `<root>/views/*.py`. Same name in both places
#: for the same reason `PROJECT_GATES_DIR` exists — a project that had to
#: publish a pack before it could draw its own assembly would never draw it.
VIEWGEN_DIR = "views"

#: Default bind address for `site serve`. LOOPBACK, deliberately: the page
#: carries an unreleased design, its rejected alternatives and its failing
#: claims, and a default of 0.0.0.0 hands all of that to whatever network the
#: laptop happens to be on. `--host 0.0.0.0` is one flag away when it is wanted.
SERVE_HOST = "127.0.0.1"

#: `python3 -m http.server`'s own default, because `site serve` IS that server
#: and a different number would be a gratuitous thing to have to remember.
SERVE_PORT = 8000

#: How long `site serve --detach` waits for the server it started to record
#: where it listens. The server binds before its first build, so this is a
#: process start and an import — about a second; 30 s covers a loaded machine.
#: *Rejected:* returning before the server listens (the URL printed could be one
#: nothing ever serves: a port in use is found only by the bind).
SERVE_DETACH_WAIT_S = 30.0

#: How long `site serve --stop` waits after SIGTERM before SIGKILL. A server
#: stops between requests, and one in its first build finishes the build first
#: (a build killed half-way leaves its lock and a temporary file behind).
SERVE_STOP_WAIT_S = 15.0

#: How often a detached server checks that it still owns its place
#: (`_serve_lease`); a lost lease stops it within this many seconds.
SERVE_LEASE_S = 2.0

#: The lock every write-side command takes, for the whole operation. Two
#: `nopekit check` runs in one project would otherwise interleave their
#: read-modify-write of the ledger and the second would silently drop the first's
#: verdicts.
LOCK_NAME = "build.lock"

#: Tier ceiling meaning "everything". Tier is an IntEnum topping out at 3
#: (EXTERNAL); this is deliberately past it so a pack that invents a higher
#: number is still swept rather than silently skipped.
ALL_TIERS = 99


# --------------------------------------------------------------------------- #
# output
# --------------------------------------------------------------------------- #
def _say(text: str = "") -> None:
    """Print one line to stdout, flushed.

    Flushed because `check` streams a line per gate and a tier-2 sweep can sit
    for minutes between them; a buffered stdout turns "watch the gates land" into
    "watch nothing, then get everything at once", which is the same experience as
    no streaming at all.
    """
    print(text, flush=True)


def _warn(text: str) -> None:
    """A caveat that must not pollute stdout.

    Warnings go to stderr so `nopekit gate list | ...` and `--json` stay clean.
    A warning printed into a JSON document is a parse error at the other end.
    """
    print(text, file=sys.stderr, flush=True)


def _dump(obj: Any) -> None:
    """Write one JSON document to stdout: sorted keys, indent 2.

    Sorted and indented for the same reason the ledger is — this output gets
    diffed and eyeballed as often as it gets parsed.
    """
    print(json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False, default=str),
          flush=True)


def _tag(kind: str) -> str:
    """`[ok  ]`-style tag, padded to the width `Verdict.render` uses.

    Same four-character field as a verdict tag so a `doctor` line and a `check`
    line align in the same terminal and the same grep.
    """
    return f"[{kind:<4}]"


def _split_csv(value: str | None) -> list[str]:
    """`"a, b ,c"` -> `["a", "b", "c"]`. Empty pieces dropped.

    Used for every comma-separated flag (`--grounds`, `--tags`, `--gates`).
    Repeating the flag works too; this is for the spelling people actually type.
    """
    return [piece.strip() for piece in (value or "").split(",") if piece.strip()]


def _collect(values: Iterable[str] | None) -> list[str]:
    """Flatten a repeatable flag whose values may themselves be comma-separated."""
    out: list[str] = []
    for value in values or ():
        out.extend(_split_csv(value))
    return out


def _age(when: str, *, now: float | None = None) -> str:
    """`"4m 12s ago"` for an ISO stamp, or `""` if it cannot be read.

    Ages are rendered here rather than stored because a stored age is wrong one
    second later. An unparseable stamp returns empty instead of raising: a
    hand-edited `when` is a cosmetic problem, and refusing to print `status` over
    it would be a wildly disproportionate response.
    """
    try:
        stamp = datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return ""
    reference = datetime.fromtimestamp(now, tz=timezone.utc) if now is not None \
        else datetime.now(timezone.utc)
    seconds = (reference - stamp).total_seconds()
    if seconds < 0:
        # A clock that moved, or a stamp from another machine. Saying "in the
        # future" is more useful than a negative duration nobody can act on.
        return "in the future"
    return f"{human_duration(seconds)} ago"


# --------------------------------------------------------------------------- #
# project plumbing
# --------------------------------------------------------------------------- #
def _root(args: argparse.Namespace) -> str:
    """The project root for this invocation, or an NopekitError saying there is none.

    `-C/--dir` sets where the search STARTS, not where it ends: like git, the
    walk goes up until it finds a project marker (`.nopekit/project.json`, or a
    legacy `.nopekit/ledger.json`) and stops at the repository's `.git`, so
    running from `model/` or `inputs/cad/` hits the same project (S-64: any
    `.nopekit/` used to count, and `~/.nopekit/packs/` made all of `~` one).
    """
    return store.require_root(getattr(args, "dir", None))


def _lock(root: str) -> FileLock:
    """The build lock for `root`, as a context manager.

    Held around every command that writes. The failure it prevents is concrete:
    two runs that both load the ledger, both add verdicts and both save will lose
    one set entirely, with nothing anywhere saying so.
    """
    return FileLock(os.path.join(store.nopekit_dir(root), LOCK_NAME))


def _registry(root: str, ledger: Ledger, *,
              strict: bool = True) -> tuple[gates.Registry, list[str]]:
    """Load every gate this project can see. Returns `(registry, problems)`.

    Packs first (in `meta.packs` order, which is gate-id precedence), then the
    project's own `gates/`.

    **A fresh `gates.Registry` per command** (spec §3.5, cli:H6). This used to
    load into the module-level `gates.REGISTRY` on the argument that "a CLI
    process serves exactly one project" — which stopped being true the first
    time a test, a `site build` after a `check`, or an agent called `main` twice
    in one process: the second load found the first one's gates already
    registered and refused them ("already registered"), or handed the second
    project the first one's. The loaders serve a module whose bytes have not
    moved from their content-keyed cache and re-adopt its gates into whichever
    registry asks, so a fresh one costs a lookup, not a re-import.
    `gates.REGISTRY` stays what `@gate` decorates into outside a load.

    `strict=False` turns a broken pack into a *reported* problem instead of an
    exception, and only the readers use it. The distinction matters: `doctor`
    exists to tell you your pack is broken, so it must survive a broken pack;
    `check` must not, because a sweep that silently ran two packs out of three
    would publish an UNCLAIMED section that is an artefact of an import error
    rather than a statement about the design.
    """
    registry = gates.Registry()
    problems: list[str] = []
    for label, load in (
        ("packs", lambda: packs.load_all_gates(packs.installed(root, ledger=ledger),
                                               registry, root)),
        ("project gates", lambda: gates.load_project_gates(root, registry)),
    ):
        try:
            load()
        except NopekitError as exc:
            if strict:
                raise
            problems.append(f"{label} did not load: {exc}")
    return registry, problems


def _projection(root: str, ledger: Ledger, *, entry: str | None = None) -> tuple[Any, dict | None]:
    """Load the model and build its projection, or `(None, None)` if there is none.

    A project with no `meta.model_entry` is a normal, early state — claims and
    evidence come before the model — so that case returns None rather than
    raising. A model entry that IS recorded and does not load is a different
    thing entirely and propagates: the model is the single source of truth, and a
    check run against a model that failed to import proves nothing about
    anything.
    """
    target = (entry or ledger.meta.model_entry or "").strip()
    if not target:
        return None, None
    model = modelio.load_model(root, target)
    return model, modelio.project(model)


def _entry_edit(root: str) -> str:
    """Where a project's model entry is recorded, as the file edit that records it.

    `.nopekit/project.json` owns it (checkpoint 1.3); a legacy project keeps it
    in its ledger's `meta` until a check or a shim migrates it. What slipped
    through: four messages — `init`'s next step, `check`'s warning, `model`'s
    refusal, `doctor`'s row — named `model --set-entry`, a flag PLAN A-8
    removed: a command whose only job was to write one key of one record, which
    the human and the agent edit as a file like every other record.
    """
    if store.is_legacy(root):
        return (f'"model_entry" under "meta" in {store.NOPEKIT_DIR}/{store.LEDGER_NAME} '
                f"(the legacy layout, until a check migrates it)")
    return f'"model_entry" in {store.NOPEKIT_DIR}/{store.PROJECT_NAME}'


def _no_entry(root: str) -> str:
    """The one sentence every command says when no model entry is recorded."""
    return (f'no model entry recorded — set {_entry_edit(root)} to the model file, '
            f'e.g. "model/<thing>.py"')


def _projection_safe(root: str, ledger: Ledger) -> tuple[Any, dict | None, str]:
    """`_projection`, with the failure returned instead of raised.

    For `status` and `doctor`, which have to keep working on a project whose
    model is mid-edit — that is precisely when someone runs them.
    """
    try:
        model, projection = _projection(root, ledger)
    except NopekitError as exc:
        return None, None, str(exc)
    return model, projection, ""


# --------------------------------------------------------------------------- #
# the one resolver, at the edge
# --------------------------------------------------------------------------- #
#: What slipped through before this section existed (S-28, cli:H3): the CLI kept
#: its own copy of "is this verdict current?" — one hash of the whole projection
#: against the last sweep's, in `_staleness` — and its own `_flat_params`, each
#: "kept byte-for-byte in sync" with a twin in `site.py` by a comment. Nine
#: readers then took `ledger.verdicts` as the truth, so a verdict was as current
#: as the last `check` had left the ledger, `--only` could freeze a PASS forever
#: (S-20), and `--no-record` read a fresh pass as STALE (S-32). Now there is one
#: judgement, `verdicts.resolve`, one flattening, `modelio.flat_params`, and one
#: place every command meets them: `_resolved`.


def _param_gates(ledger: Ledger, read_sets: Mapping[str, Iterable[tuple]],
                 registry: gates.Registry | None) -> dict[str, list[str]]:
    """`{param name: [gate ids]}` — which registered gates read each parameter
    when they last executed (`verdicts.last_read_sets`). Feeds `Param.gates` and
    `why`, never rho.

    Why the field is filled at all: `Param.gates` — "which gate protects this
    number", the fourth thing rule 3 asks a constant to carry — was declared and
    never assigned, so `nopekit why <param>` told every reader "GATES (0) —
    none: no gate would notice if this value went wrong" about parameters three
    gates read on every sweep; an agent that believed it went off to write a gate
    the project already had.

    A parameter counts as read when its name is one of the first two keys of a
    recorded path: `ctx.params["thickness"]` and `ctx.params["config"]
    ["thickness"]` are the two spellings gates use (the reference project uses
    the second for seven of its reads). Deeper keys are not followed: a sourcing
    gate walking a BOM would otherwise attribute itself to every line item that
    shares a parameter's name — a false positive in the generous direction.
    Names that are not ledger parameters are dropped: a gate asking for
    `span_mm` on a model with no such field says the gate wants it, not that the
    project has it.

    What slipped through before (S-30): the attribution was recorded by a wrapper
    on the sweep's `ctx.params`, so a gate that did not execute — its tool
    missing here — recorded nothing, and every full sweep erased the parameters
    it protects. A read set comes from the gate's last EXECUTED entry now, and a
    skip leaves it where it was. Only registered gates are named: a gate this
    project cannot load protects nothing here.

    The honest limit, stated because the field reads stronger than it is: this is
    a DIRECT read. `bracket.deflection` reads the derived `deflection`, which
    protects `arm_length` in physical fact, but a read set names the key read,
    not what `build()` computed it from — so `arm_length` lists no gate. An empty
    `Param.gates` means "no gate reads this value by name", weaker than "nothing
    would notice if it changed" (which gates go stale when it moves is what
    `status` says, from rho).
    """
    reads = _registered_reads(read_sets, registry)
    found: dict[str, list[str]] = {}
    for name in sorted({param.name for param in ledger.params}):
        gates_of = modelio.param_readers(name, reads)
        if gates_of:
            found[name] = gates_of
    return found


def _registered_reads(read_sets: Mapping[str, Iterable[tuple]],
                      registry: gates.Registry | None) -> dict[str, Iterable[tuple]]:
    """`read_sets` for the gates `registry` registers (all of them with no
    registry): a gate this project cannot load protects nothing here. The
    attribution itself is `modelio.param_readers`, the one copy of the rule."""
    registered = set(registry.ids()) if registry is not None else set(read_sets)
    return {gate: paths for gate, paths in read_sets.items() if gate in registered}


def _swept(resolution: verdicts.Resolution, result: verdicts.SweepResult,
           registry: gates.Registry) -> verdicts.Resolution:
    """`resolution` with this sweep's rows standing in for the gates it selected.

    A row the sweep produced is current by construction — it ran, was served
    from a Fresh entry, or was refused — while `resolve` after the sweep would
    re-judge it from disk: under `--no-record` nothing reached disk, so the run's
    own results would be invisible, and an entry with an opaque channel (omc's
    subprocess) reads Unknown the instant it is written. So `check` judges what
    it just did from what it did, and every gate it did not select — above the
    ceiling, outside `--only` — from the resolver, stale or not (S-20: those can
    go stale now, because nothing but their inputs decides it).

    The one exception is a row the sweep itself served stale
    (`SweepRow.stale_reason`: a costlier tier's entry whose path no current
    control shows, which this sweep's ceiling cannot demonstrate, or a
    dependent marked under such a prerequisite). It stays in `stale_gates` with
    the sweep's reason on its resolution row, `fresh` False. What slipped through (review,
    `repro_undemonstrated`): the sweep served that gate as a skip and this
    dropped it from the stale set, so `check --junit` exited 0 ready while
    `status` read the claim STALE.

    Then the prerequisite rule again, over the merged view
    (`verdicts.apply_prerequisites`, P2.2-D8). `resolve` applied it to what it
    read from disk; the sweep may have learned more — a guard it just refused
    or saw fail, under `--no-record` (nothing reached disk), or an entry with an
    opaque channel that reads Unknown the moment it is written. Without this an
    unselected dependent — above the ceiling, outside `--only` — reads Checked
    beside a guard this same command found not established: exit 0, JUnit
    green, and `status` stricter than `check` (critique of the P2.2 design;
    `UnselectedDependentFollowsTheSweep`). The rule is monotone, so it only
    ever downgrades here. Its two under-generous corners, each stricter than
    `status` and never more generous: a dependent `resolve` already pruned
    stays pruned in this view when the sweep's reading of its root passes (a
    `--no-record --only <root>` after a fix); and an opaque root reads Unknown
    once written, so its dependents read Stale here — as `status` shows them.
    """
    rows = {row.verdict.gate: row for row in result.rows}
    resolved = {verdict.gate: verdict for verdict in resolution.verdicts}
    order = [spec.id for spec in registry.specs()]
    merged: list[Verdict] = []
    for gate_id in order:
        if gate_id in rows:
            merged.append(rows[gate_id].verdict)
        elif gate_id in resolved:
            merged.append(resolved[gate_id])
    registered = set(order)
    merged += [v for v in resolution.verdicts if v.gate not in registered]
    served_stale = {gid: row for gid, row in rows.items() if row.stale_reason}
    by_gate = dict(resolution.rows)
    for gate_id, row in served_stale.items():
        held = by_gate.get(gate_id) or verdicts.Row(gate_id, "fresh", cached=row.cached)
        by_gate[gate_id] = dataclasses.replace(held, fresh=False,
                                               stale_reason=row.stale_reason)
    merged_view = dataclasses.replace(
        resolution, verdicts=merged, rows=by_gate,
        stale_gates=frozenset([*(g for g in resolution.stale_gates if g not in rows),
                               *served_stale]))
    return verdicts.apply_prerequisites(merged_view, registry)


def _resolved(root: str, ledger: Ledger, registry: gates.Registry | None,
              projection: dict | None, model_error: str, *, now: str,
              model: Any = None, sweep: verdicts.SweepResult | None = None
              ) -> tuple[Ledger, verdicts.Resolution]:
    """`(view, resolution)`: the ledger as every reader must show it.

    `resolution` is `verdicts.resolve`'s — the ONE effective-verdict producer
    (R-5): per registered gate its effective verdict (served from a Fresh,
    admitted entry; skipped where its tool is missing; errored where a crash
    superseded it; stale with its reasons otherwise), then orphans. It never runs
    a gate or a fixture. `sweep`, from `check` only, lays that sweep's own rows
    over the gates it selected (`_swept`).

    `view` is `ledger` with three in-memory fields filled, and nothing else:
    `verdicts` from the resolution; `Claim.gates` from `claims.effective_gates`
    (registry coverage over the records' cached opinion, so `claim show` stops
    reading UNCLAIMED for a claim three gates cover, cli:H5); `Param.gates` from
    `last_read_sets` (S-30). `claims`, `report`, `site` and `decisions` stay pure
    functions of a `Ledger`, and every reader — `status`, `claim list/show`,
    `report`, `site build`, `gate show`, `why`, `doctor`, `check` and its JUnit —
    renders this one.

    **The view is never saved.** It holds cache verdicts, and coverage and read
    sets the records do not own; a whole-ledger save of it would write them into
    the tracked ledger (cli:H3). `tests/test_check_cache.py` walks this file's AST
    and refuses any `store.save(` argument that flows from here. `model_error`
    joins the resolver's "the model does not load" reason; `now` is the
    command's one clock stamp.
    """
    resolution = verdicts.resolve(root, registry, projection, ledger,
                                  model_error=model_error, now=now, model=model)
    if sweep is not None and registry is not None:
        resolution = _swept(resolution, sweep, registry)
    cover = claims.effective_gates(ledger, registry)
    reads = _param_gates(ledger, resolution.read_sets, registry)
    # `verdicts.view` lays the verdicts and each claim's standing (P2.5a-D13);
    # then this command's coverage and read sets.
    judged = verdicts.view(ledger, resolution)
    view = dataclasses.replace(
        judged,
        claims=[dataclasses.replace(claim, gates=list(cover.get(claim.id, [])))
                for claim in judged.claims],
        params=[dataclasses.replace(param, gates=list(reads.get(param.name, [])))
                for param in judged.params],
    )
    return view, resolution


def _stale_summary(resolution: verdicts.Resolution) -> str:
    """`gate: reason; gate: reason` for every stale gate, in the resolution's
    order — the `stale_reason` a JSON reader gets beside `stale_gates`. `""` when
    nothing is stale: what it replaced said "unchanged since the last sweep",
    which was one project-wide hash's opinion, not a fact about any gate."""
    named = [(gid, row.stale_reason) for gid, row in resolution.rows.items()
             if gid in resolution.stale_gates]
    named += [(gid, "") for gid in sorted(resolution.stale_gates - {g for g, _ in named})]
    return "; ".join(f"{gid}: {why}" if why else gid for gid, why in named)


def _stale_gate_list(resolution: verdicts.Resolution) -> list[str]:
    """The stale gates, in the resolution's order (then any without a row)."""
    listed = [gid for gid in resolution.rows if gid in resolution.stale_gates]
    return listed + sorted(resolution.stale_gates - set(listed))


def _seconds_between(earlier: str, later: str) -> float | None:
    """Seconds from one nopekit timestamp to another, or None if either does
    not parse — an age nobody can compute is unknown, never 0."""
    try:
        a = datetime.strptime(earlier, "%Y-%m-%dT%H:%M:%SZ")
        b = datetime.strptime(later, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return (b - a).total_seconds()


def _last_check(root: str) -> dict:
    """`.nopekit/cache/last_check.json` as `verdicts.write_last_check` left it,
    or `{}` when there is none or it cannot be read. For `status`'s `last check:`
    line only: `check` never reads it (it would be trusting its own summary of a
    previous run), and nothing decides a verdict from it. The path is spelled
    from the writer's own constants, so the two can never disagree about where
    the file lives."""
    path = os.path.join(store.nopekit_dir(root), verdicts._CACHE_DIR, verdicts._LAST_CHECK)
    try:
        data = read_json(path, None)
    except NopekitError:
        return {}
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------------- #
# the records, at the edge: migrate once, write one, keep the index current
# --------------------------------------------------------------------------- #
#: What slipped through before checkpoint 1.3: every writing command loaded the
#: WHOLE project and saved the whole project. `decide` asked to record one
#: decision rewrote every claim and parameter beside it; `check`, a sweep, rewrote
#: the records on every run — parameters re-synced from the model, grounding
#: back-references written by `_link_grounding`, coverage written into
#: `claim.gates` by `_refresh_coverage` — so a claim a human edited between two
#: commands was put back by the second from its in-memory copy, `claim edit
#: --gates X` was silently reverted by the next check (S-37), and a deleted
#: extraction's grounding lived on in the parameter it had been copied into
#: (S-36). A record is a file now and a command writes the ONE record it was asked
#: to (`store.write_record`, `store.write_project`); coverage and grounding are
#: derived where they are read; `tests/test_shims.py` walks this file's AST and
#: refuses any reference to `store.save`, the whole-ledger writer, which stays for
#: tests and the migration only.


def _migrate(root: str, *, apply: bool, now: str) -> Ledger:
    """The project's records, migrating a legacy `ledger.json` first. Under the lock.

    `check` and the shims are the migration's triggers (spec Q1.5): with `apply`
    a legacy project becomes record files here, once, and the one notice —
    ending in the `git rm --cached .nopekit/ledger.json` line, because the spine
    runs no git — goes to stderr, never into `--json`'s stdout. Without `apply`
    (`check --no-record`) the same pure function runs in memory, writes nothing,
    and says the project will migrate on the next check. On a migrated project it
    is `store.load`, silently.

    What the model STATES is read statically (`modelio.static_param_prose`: it
    parses the entry and never imports or runs it), so a migration can drop a
    param record's rationale or units only where the model already says them —
    and a model that does not load cannot wedge the migration.
    """
    plan = store.migrate_legacy(root, apply=apply, when=now,
                                model_prose=modelio.static_param_prose)
    if plan.notice:
        _warn(plan.notice)
    return plan.ledger


def _load(root: str) -> Ledger:
    """The project's records for every command that does not migrate them:
    `store.load`, with the reader `_migrate` migrates with, so a legacy project
    reads as the very plan its next `check` will write — the same refusals, and
    no others.

    What slipped through: every reader called `store.load(root)`, which planned
    the migration with no `model_prose`, while `check` planned it with the
    static reader. On a model stating `D` and `d`, `status`, `why`, `report`
    and the rest refused with "rename one" — a case collision between two
    files `check` never writes — and `check` migrated cleanly; after a
    migration killed half way, they blamed a `params/thickness.json` that was
    byte for byte what `check` would write, and told the user to move it aside.
    *Rejected:* `_migrate(apply=False)` here (it prints the "will migrate"
    notice on every read); keeping the calls and fixing the store's default (the
    store must not import `modelio`, spec §3.1)."""
    return store.load(root, model_prose=modelio.static_param_prose)


#: Commands after which the index is NOT rebuilt. `doctor` reports on the
#: project and never writes a byte of it (it compares the index with the records
#: instead). `init` never writes a `ledger.json` (spec §3.15): a new project's
#: first index comes from its first command, like every later one. `validate`
#: (Eddy milestone 0) runs against a repository, bare or not, that is no
#: project of the cwd's: nothing to index, and nothing it may write.
_INDEX_UNTOUCHED = frozenset({"doctor", "init", "validate", "hook"})

#: How many times `_touch_index` rebuilds when the records move underneath it.
#: The rebuild takes no lock — `status` must stay usable while a tier-2 `check`
#: holds the build lock for an hour — so a shim that writes a record between this
#: command's build and its write would leave an index one record behind, written
#: AFTER the shim's own correct one. Re-reading `records_digest` catches that; three
#: rounds is the writers racing twice in a row. *Rejected:* taking the build lock
#: (a read command blocked by a sweep); one round (the race above lands silently).
_INDEX_ROUNDS = 3


def _touch_index(root: str, *, quiet: bool = False) -> None:
    """Rebuild `.nopekit/ledger.json` from the records, best-effort.

    Run at the end of every command on a MIGRATED project (`main`, minus
    `_INDEX_UNTOUCHED`, and never under `--no-record`), so an agent reading the
    one generated file after any command reads what the record files say —
    including an edit a human made by hand since the last command (invariant 8:
    the index never disagrees with the records). Never on a legacy project, where
    `ledger.json` IS the records until `check` or a shim migrates it. Rewritten
    only when its bytes change (`store.write_index`), so a read command that finds
    it current writes nothing.

    Best-effort: a record that does not read, or a read-only checkout, leaves the
    index as it was with one stderr line (none when `quiet`: the command already
    failed and said why), and never changes the command's exit code — the records
    are the truth, and a command whose own work succeeded must not fail on its
    output's output.
    """
    try:
        if store.is_legacy(root) or not os.path.isfile(store.project_paths(root)["project"]):
            return
        for _ in range(_INDEX_ROUNDS):
            before = store.records_digest(root)
            store.write_index(root)
            if store.records_digest(root) == before:
                return
    except (NopekitError, OSError) as exc:
        if not quiet:
            _warn(f"warning: the index {store.NOPEKIT_DIR}/{store.LEDGER_NAME} was not "
                  f"rebuilt ({exc}); the records are unchanged and are still the truth")


def _after(args: argparse.Namespace, *, quiet: bool = False) -> None:
    """`_touch_index` for the project this command ran in, when it should run —
    never twice: the Stop hook rebuilds it under its own redirect, so nothing
    reaches stdout after its one JSON object (`_index_done`)."""
    if getattr(args, "command", None) in _INDEX_UNTOUCHED or getattr(args, "no_record", False) \
            or getattr(args, "_index_done", False):
        return
    try:
        root = store.find_root(getattr(args, "dir", None))
    except (NopekitError, OSError):
        return
    if root is not None:
        _touch_index(root, quiet=quiet)


def _skip_digest(skipped: list[Verdict], *, width: int = 96) -> list[str]:
    """Collapse a wall of `[skip]` lines into one line per distinct REASON.

    `nopekit check` is the inner-loop command, and once a few packs are
    installed it was measured at 37 lines carrying seven informative verdicts:
    26 skip lines repeating five reasons verbatim, because every gate in a pack
    skips for the same missing field. An agent reading that scrolls past the one
    FAIL it ran the command for. The reason is the actionable half ("add
    `volume_mm3` to the model"), and it is identical across the group, so it is
    printed once with the gate ids behind it.

    Sorted by group size descending, then by reason, so the biggest single thing
    to fix is the first line you read. The reason text is NOT truncated: it names
    the field to add, and a digest that drops that is a digest that sends the
    reader back to the un-collapsed output.

    A reason with exactly one gate behind it renders as the ordinary verdict
    line. Grouping a group of one cost a second line to say "1 gate" and made
    the digest LONGER than the wall it replaced — measured at 43 lines against
    the original 37 before this branch existed.
    """
    groups: dict[str, list[str]] = {}
    for verdict in skipped:
        reason = (verdict.skip_reason or verdict.detail
                  or verdict.error or "no reason recorded").strip()
        groups.setdefault(reason, []).append(verdict.gate)

    lines: list[str] = []
    for reason, gate_ids in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(gate_ids) == 1:
            lines.append(f"{_tag('skip')} {gate_ids[0]} : {reason}")
            continue
        lines.append(f"{_tag('skip')} {len(gate_ids)} gates — {reason}")
        lines.append(textwrap.fill(", ".join(gate_ids), width=width,
                                   initial_indent="       ", subsequent_indent="       ",
                                   break_long_words=False, break_on_hyphens=False))
    return lines


def _context(root: str, ledger: Ledger, model: Any, projection: dict | None,
             tier: int, *, quiet: bool = False) -> gates.GateContext:
    """Build the one argument every gate receives.

    `model` is the `modelio.LoadedModel`, not the bare module: it carries the
    module, the resolved config, the entry path and the params, and a gate that
    only wants the module reaches it as `ctx.model.module`. Handing over the
    richer object costs nothing and saves the gate from re-deriving what the
    loader already resolved.

    `log` goes to stderr so a gate's progress chatter never lands inside `--json`
    output, and is silenced entirely under `--json` because a caller parsing
    stdout is usually not reading stderr either.

    `params` is `modelio.flat_params(projection)` — the one flattening, the same
    one `verdicts.freshness` recomputes a gate's reads against, so a value is
    compared in exactly the shape a gate was handed it (S-28). A plain dict:
    `gates.run_gate` hands each gate its own traced, read-only view of it, and
    that trace — not a wrapper here — is what records which parameters a gate
    read. `extra` starts empty; each gate gets its own copy.
    """
    params, conflicts = modelio.flat_params(projection)
    for conflict in conflicts:
        _warn(f"warning: model and build() disagree on {conflict} — "
              f"gates read the config value")
    # A DEFENSIVE COPY, not the live ledger. Gate code is third-party: a pack is an
    # ordinary directory anyone can drop in, and `cmd_check` saves the ledger after
    # the sweep. Handing over the real object let a gate append its own Verdict —
    # for a gate that never ran — or clear a critical claim, and the save wrote it
    # straight to disk. The only writes that reach the ledger are the verdicts
    # `run_all` RETURNS, which `run_gate` has already stamped with the true gate id,
    # tier and claims, so a gate cannot forge a row for anything but itself.
    #
    # Gates legitimately need to READ the ledger (a sourcing gate reads the BOM
    # claims, a report gate reads the decisions), so it stays available — just not
    # as a writable handle on the thing about to be persisted.
    return gates.GateContext(
        root=root,
        ledger=Ledger.from_dict(ledger.to_dict()),
        model=model,
        params=params,
        out_dir=store.out_dir(root),
        tier=int(tier),
        log=(lambda message: None) if quiet else (lambda message: _warn(f"    {message}")),
        extra={},
    )


def _verdict_row(verdict: Verdict, *, cached: bool | None = None, fresh: bool | None = None,
                 stale_reason: str = "", executed: bool = True) -> dict[str, Any]:
    """One verdict as JSON. `ok` is included because `passed` alone is not the answer.

    `passed` is True on a verdict that was skipped or errored only if a gate set
    it that way, and consumers reach for the obvious field. `ok` is
    `passed and not skipped and not error` — the single field that answers "did
    this prove anything", spelled out so nobody downstream has to reimplement the
    three-way distinction and get it wrong in the generous direction.

    Optional fields that are empty are OMITTED. `nopekit check --json` on a
    project with five packs installed measured 20,207 characters, most of it
    `"detail": "", "error": "", "evidence": [], "skip_reason": "", "units": ""`
    repeated once per gate — thousands of tokens of an agent's context spent
    carrying the absence of information. An absent key and an empty string say
    the same thing to a reader and one of them is free.

    `measured` and `limit` are dropped only when they are None, never when they
    are falsy. A gate that measured exactly 0.0 measured something, and dropping
    that row would turn a real reading into "this gate reported no number" —
    the generous-direction misread this file spends most of its comments
    refusing.

    From 1.2 a row says where it came from (spec §3.13): `cached` (a cache
    entry's verdict, as recorded) and `fresh` (a pass or fail keyed at the
    current inputs) when the caller knows, `stale_reason` when it is not
    current, `rho` when the verdict has one. `duration_s` and `cpu_s` only when
    `executed`: a cached row replaying the cost of the run that wrote it would be
    a measurement of nothing, and a latency reader would average it in
    (cli:H12, `CostIsKept`) — the cost lives in obs.

    From P2.4 every row carries its margin (D-17, P2.4-D8): `margin` —
    `claims.margin`, the one function, to 6 significant figures — or
    `margin_why`, why there is none (`no-value` included: critique 15 of the
    design — a row that said nothing left the reason to the renderer). A
    renderer draws it; none computes it. `comparator` and `settles` join the
    drop-if-empty keys.
    """
    row = verdict.to_dict()
    for key in ("detail", "error", "evidence", "skip_reason", "units", "rho", "unqualified",
                "blocked_by", "blocked_kind", "comparator", "settles"):
        if not row.get(key):
            row.pop(key, None)
    for key in ("measured", "limit"):
        if row.get(key) is None:
            row.pop(key, None)
    found = claims.margin(verdict)
    if found.fraction is not None:
        row["margin"] = float(f"{found.fraction:.6g}")
    else:
        row["margin_why"] = found.why
    if executed:
        # 4dp is ~0.1 ms. A tier-0 gate reports `1.6689300537109375e-05` otherwise,
        # which is 22 characters saying "instant" in the least readable way available.
        row["duration_s"] = round(float(row.get("duration_s") or 0.0), 4)
        row["cpu_s"] = round(float(row.get("cpu_s") or 0.0), 4)
    else:
        row.pop("duration_s", None)
        row.pop("cpu_s", None)
    if cached is not None:
        row["cached"] = bool(cached)
    if fresh is not None:
        row["fresh"] = bool(fresh)
    if stale_reason:
        row["stale_reason"] = stale_reason
    row["ok"] = verdict.ok
    # Set by hand, like `ok`: `to_dict` serialises dataclass fields and `outcome`
    # is a property, so without this line it is silently missing. It is the one
    # four-way answer — "pass" | "fail" | "error" | "skipped" — that the tag and
    # the claim status are read from, so a consumer never re-derives it from the
    # three flags and gets the precedence wrong (PLAN R-5).
    row["outcome"] = verdict.outcome
    return row


def _resolved_row(verdict: Verdict, resolution: verdicts.Resolution) -> dict[str, Any]:
    """A reader's row: `_verdict_row` with the resolution's `cached`, `fresh`
    and `stale_reason` for that gate. A reader executed nothing, so no row it
    prints carries a duration."""
    found = resolution.rows.get(verdict.gate)
    return _verdict_row(verdict, cached=bool(found and found.cached),
                        fresh=bool(found and found.fresh),
                        stale_reason=found.stale_reason if found else "", executed=False)


# --------------------------------------------------------------------------- #
# parameters and grounding, read where they are shown
# --------------------------------------------------------------------------- #
def _param_views(root: str, ledger: Ledger, model: Any, model_error: str, *,
                 read_sets: Mapping[str, Iterable[tuple]] | None = None
                 ) -> list[modelio.ParamView]:
    """`modelio.param_view`, plus — when the model does not load — one bare view
    per parameter the model's TEXT states and no record holds. `read_sets`
    (registered gates only) fills each view's `gates`; without it they are `()`.

    Why the second half: from checkpoint 1.3 a parameter the model states
    entirely has no record (`check` stopped copying the model into the records,
    and the migration writes a param record only for what the model cannot
    hold), so with the model mid-edit `param_view` knew nothing of `thickness`,
    and `why thickness` answered "no parameter named thickness" about the
    number the bracket's failing claim turns on. The names come from
    `modelio.static_param_prose` — the entry parsed, never imported or run —
    and each view says why it has no number (`model_error`), never a cached one
    (S-39)."""
    views = modelio.param_view(ledger, model, model_error=model_error, read_sets=read_sets)
    if model is None and model_error:
        held = {view.name for view in views}
        error = " ".join(model_error.split())
        stated = modelio.static_param_prose(root, ledger.meta.model_entry)
        views += [modelio.ParamView(
                      name=name, model_error=error,
                      gates=tuple(modelio.param_readers(name, read_sets or {})))
                  for name in stated if name not in held]
    return views


def _shown_params(root: str, ledger: Ledger, model: Any, model_error: str,
                  resolution: verdicts.Resolution,
                  registry: gates.Registry | None, *,
                  projection: Any = None) -> list[modelio.ParamView]:
    """The parameters as `status`, `report`, the page and `doctor` show them:
    `_param_views` with each view's gates read off the resolution's read sets.

    What slipped through (review, checkpoint 1.3): those four took a parameter's
    value and rationale from `ledger.params` — the records, which from 1.3 the
    model owns and which hold only what it cannot. The migrated bracket's page
    showed no parameter; a record holding only `"source"` made `status` and the
    report call `thickness` undefended (the report at value `None`) while
    `doctor`, reading the model alone, said every parameter carried a rationale;
    and a field nobody explained was flagged by `doctor` and nothing else. One
    view, one rule (`modelio.undefended_params`), every reader. `site build`
    and the page-staleness judgement (`_site_judgement`) both take theirs from
    here, so a page built from it reads current against it. From architecture
    phase 3a each view carries `read_by` and `sourced_from` (`graph.observe`):
    the served entries' readers and what sources the value, beside `gates`;
    ``projection`` names the derived values a read of the whole `ctx.params`
    reads (`graph.derived_names`) — without it such a read reads the choices."""
    return graph.observe(
        _param_views(root, ledger, model, model_error,
                     read_sets=_registered_reads(resolution.read_sets, registry)),
        ledger=ledger, resolution=resolution, registry=registry, choices=_choices(model),
        derived=graph.derived_names(projection))


def _why_text(root: str, ledger: Ledger, registry: gates.Registry, model: Any,
              model_error: str, view: Ledger, resolution: verdicts.Resolution,
              name: str, *, projection: Any = None) -> str:
    """`decisions.why` with all four of its inputs from where they live now
    (spec §3.10, U29): each parameter from `param_view` (the model's value, and
    what lost in both homes); a claim's gates from registry coverage
    (`claims.effective_gates`); a parameter's gates from what each gate read when
    it last executed (`verdicts.last_read_sets`, registered gates only); every gate
    line from the resolver's effective verdicts; and grounding from the
    extractions (`artifacts.value_grounding`). Nothing here is a stored copy: a record may no
    longer hold `gates`, `value` or a grounding back-reference at all."""
    registered = set(registry.ids())
    read_sets = {gate: reads for gate, reads in verdicts.last_read_sets(root).items()
                 if gate in registered}
    views = _param_views(root, ledger, model, model_error)
    grounds = artifacts.value_grounding(ledger, views)
    views = [dataclasses.replace(v, grounded_by=tuple(grounds.get(v.name, ())))
             for v in views]
    # Architecture phase 3a (SPEC 10, 19): what reads each value, what sources
    # it, and what each claim rests on — from the graph, the one producer.
    bases = _input_bases(root, ledger)
    views = graph.observe(views, ledger=ledger, resolution=resolution, registry=registry,
                          choices=_choices(model), derived=graph.derived_names(projection))
    found_trace = _trace_for(root, model, projection, resolution)
    built = graph.of(root, view, resolution, registry, projection=projection, model=model,
                     views=views, bases=bases, trace=found_trace.trace)
    shown = dataclasses.replace(
        view, claims=[dataclasses.replace(claim, grounded_by=list(grounds.get(claim.id, ())))
                      for claim in view.claims])
    # A requirement's status from the view as `status` judges it (SPEC
    # decision 12): the caller's compositions, never the raw opinion.
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    # SPEC 14, 38: each rejection's condition and preference from the same
    # view and compositions, and each input's basis from its proposer.
    # Architecture phase 5: each prose file's stamp state, for a board's line.
    prose_states: dict[str, str] = {}
    found = graph.tokens(view, resolution, registry, composed=composed,
                         gate_scores=gate_scores)
    if os.path.isdir(page.content_dir(root)):
        prose_states = {row["subject"]: row["stamp"]
                        for row in page.stamp_states(root, view, found) if row["subject"]}
    # Architecture phase 3b: what the trace observed, and amber, beside the
    # status — never instead of it.
    amber = _amber_for(root, view, registry, built, found.claims, found_trace)
    return decisions.why(shown, name, view=views,
                         coverage=claims.effective_gates(ledger, registry),
                         read_sets=read_sets, verdicts=resolution.verdicts,
                         composed=composed, rows=claims.rejection_rows(view, composed),
                         bases=bases, graph=built,
                         entry=ledger.meta.model_entry or "", prose=prose_states,
                         trace=found_trace.trace, amber=amber)


def _input_bases(root: str, ledger: Ledger) -> dict[str, str]:
    """`{input id: basis token}` for every input a proposer produced — looked
    up from the proposer's declaration in any discoverable pack, `undeclared`
    when none declares it now (SPEC 38: never stated by the input)."""
    found = None
    out: dict[str, str] = {}
    for artifact in ledger.inputs:
        pid = getattr(artifact, "proposer", "") or ""
        if not pid:
            continue
        if found is None:
            found = packs.proposers(root)
        out[artifact.id] = packs.proposer_basis(found, pid)
    return out


# --------------------------------------------------------------------------- #
# init
# --------------------------------------------------------------------------- #
def _trace_for(root: str, model: Any, projection: Any,
               resolution: verdicts.Resolution | None = None) -> derivation.TraceRead:
    """The trace for the current design, and only for it (architecture phase
    3b, invariant 7): `derivation.trace_for` over the resolution's anchors.
    Every `graph.of`/`graph.build` call takes its ``trace`` from here, so the
    map, `why`, `doctor` and the round record draw one derivation. Never
    raises: a key that cannot be computed reads ``unrecorded``."""
    try:
        return derivation.trace_for(root, model, projection,
                                    derivation.anchors_for(root, resolution))
    except (NopekitError, OSError, ValueError, TypeError):
        return derivation.TraceRead("unrecorded", None, None, (), ())


def _amber_for(root: str, view: Ledger, registry: Any, built: Any,
               tokens_: Mapping[str, str], found: derivation.TraceRead
               ) -> dict[str, derivation.Amber]:
    """Amber now (`derivation.amber_states`) for every Checked claim that rests
    on an unconfirmed assumption — display only, beside the status the
    resolver composed (invariant 12). The current digests of each claim's
    acceptance condition and evaluators are read only when there is a trace
    to compare them with."""
    return derivation.amber_now(root, view, registry, built, tokens_, found)


def _amber_record(states: Mapping[str, derivation.Amber]) -> dict:
    """The round record's ``amber`` key: claim ids by state."""
    out: dict[str, list[str]] = {"flips": [], "holds": [], "unclear": [], "not_current": [],
                                 "untraced": []}
    for cid, found in states.items():
        out[found.state.replace("-", "_")].append(cid)
    return {k: sorted(v, key=store._natural) for k, v in out.items()}


def _readme_bytes(root: str) -> bytes | None:
    try:
        with open(os.path.join(root, "README.md"), "rb") as fh:
            return fh.read()
    except OSError:
        return None


_PAGES_WORKFLOW_REL = ".github/workflows/pages.yml"
_PAGES_WORKFLOW_YAML = """name: Deploy nopekit site to GitHub Pages

on:
  push:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  deploy:
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: site
      - id: deployment
        uses: actions/deploy-pages@v4
"""


def _ensure_pages_workflow(root: str) -> str | None:
    """Scaffold ``.github/workflows/pages.yml`` when absent so every project can
    publish its static ``site/`` to GitHub Pages during iteration."""
    path = os.path.join(root, *_PAGES_WORKFLOW_REL.split("/"))
    if os.path.exists(path):
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_text(path, _PAGES_WORKFLOW_YAML)
    return _PAGES_WORKFLOW_REL


def cmd_init(args: argparse.Namespace) -> int:
    """Create the records layout, start a git repository when there is none, and
    print the next four steps.

    Born migrated (checkpoint 1.3): `store.init` writes `.nopekit/project.json`
    LAST, the empty record directories, the input buckets, and the three marked
    ignore/attribute blocks — and no `ledger.json`. What slipped through before:
    `init` wrote the whole project into a `ledger.json`, the layout 1.3 migrates
    away from, so every new project was a legacy one, migrated by its first
    `check` with a `git rm --cached` notice about a file git had never tracked
    (phase-1.md's V row: `init` then `status` prints no notice). The index is a
    command's output, never `init`'s (`_INDEX_UNTOUCHED`).

    Architecture phase 6: `people` is git's configured identity, when one is set
    (the person a round may commit as, SPEC §0.3), and a project that sits in no
    repository gets one (`vcs.init_repo`, after `store.init`, so a refused init
    starts none) — a first session must not stall on git, and every round
    commits into it. Inside an existing repository nothing about git changes.
    `--no-git` starts none.

    The last part is not decoration. `init` that prints "initialised." leaves a
    new user staring at empty directories with no idea which one is theirs. The
    steps are decision 21's order, the skill's: interview the person and write
    their requirements in their words, write the model, reach first light and
    hand over the live site's URL, and only then write claims beside the first
    verdicts — most claims cannot be stated precisely before a model exists.
    The model step names the file edit that records the model's entry:
    `project.json` is the one home of the entry.
    """
    root = os.path.abspath(getattr(args, "dir", None) or os.getcwd())
    name = (args.name or os.path.basename(root.rstrip(os.sep)) or "project").strip()
    os.makedirs(root, exist_ok=True)
    # `git var` answers outside a repository too, so the identity is known
    # before one exists.
    person = rounds.person_of(vcs.ident(root))
    # Listed only when the strict reader will read it back. What slipped
    # through (review of phase 6): git accepts `user.email = "a b@x.org"`, init
    # listed it, and every later command refused the project.json init wrote.
    unlisted = (store.people_problem([{"name": person.name, "email": person.email}],
                                     "git's identity") if person else None)
    if unlisted:
        person = None
    score_bar = getattr(args, "score_bar", scores.DEFAULT_SCORE_BAR)
    if not isinstance(score_bar, int) or isinstance(score_bar, bool) or not 0 <= score_bar <= 100:
        raise NopekitError(f"--score-bar must be an integer 0..100, got {score_bar!r}")
    meta = ProjectMeta(
        name=name,
        summary=(args.summary or "").strip(),
        created=utcnow_iso(),
        revision=(args.revision or "v0.1").strip(),
        model_entry=(args.model or "").strip(),
        packs=_collect(args.pack),
        spine_version=__version__,
        people=[person] if person else [],
        score_bar=score_bar,
    )
    readme_before = _readme_bytes(root)
    ledger = store.init(root, meta)
    # A repository is started only on git's positive "no repository here"
    # (`vcs.in_repository`): `is_repo` reads every failure as "no", and a
    # refused or slow git answer started a nested repository inside an
    # existing one (review of phase 6). `inside` is None when git did not say.
    inside, unanswered = vcs.in_repository(root)
    git_info = {"started": False, "inside": inside, "why": "", "ignored": False}
    if inside is None:
        git_info["why"] = f"git did not answer: {unanswered}"
    elif not inside and not getattr(args, "no_git", False):
        made = vcs.init_repo(root)
        git_info.update(started=made.ok, why=made.why)
        # The repository is nopekit's own making, so its lint hook goes in with
        # it (standalone lint); a repository that was already there is someone's,
        # and gets one only when asked (`nopekit hook install`).
        if made.ok:
            git_info["hook"] = _hook_install(root).state
    elif not inside:
        git_info["why"] = "--no-git"
    else:
        # Inside a repository that ignores the project, no round ever lists a
        # change (`_round_ignored`): said now, at the start, not on every turn.
        git_info["ignored"] = _round_ignored(root)
    # SPEC 36: `store.init` writes the Made-with-nopekit block at the bottom of
    # README.md; said here only when it wrote.
    readme = "README.md" if _readme_bytes(root) != readme_before else None
    project = rel(store.project_paths(root)["project"], root)
    # Every groundspace opens its own site from the editor (site.ensure_launch). Written
    # only when absent, so `init` in an existing repo leaves the person's own untouched.
    launch = site.ensure_launch(root, name)
    pages_workflow = _ensure_pages_workflow(root)
    entry = ledger.meta.model_entry
    model_step = (f"write {entry} — a dataclass CONFIG plus build(config) -> dict" if entry
                  else f"write model/<thing>.py — a dataclass CONFIG plus build(config) -> "
                       f"dict — then record it as \"model_entry\": \"model/<thing>.py\" in "
                       f"{project}")
    # `--json`'s steps, each one line: the commands in code spans, as every
    # printed command a reader may copy (test_docs_commands reads them so).
    steps = [
        "interview the person in their words; write each thing they ask for as "
        "requirements/R1.json: {\"statement\": \"...\", \"source\": \"interview\"}, and show "
        "the list for a yes. Ask for sketches, photos, links, measurements, datasheets: "
        "`nopekit ingest <files> --kind sketch --desc '...'`",
        "write claims/C1.json, walk the 4-step falsifier ladder (bundled packs -> GitHub "
        "`nopekit-pack` -> OSS -> solver -> from-scratch), record `nopekit coverage record`, "
        "and pause for the person's sign-off on the test rig before modeling",
        model_step + "; run `nopekit check`, then `nopekit site init` and "
        "`nopekit site serve --watch --detach` — give the person the URL it prints",
        "emit linted candidates with `nopekit candidate` and push to GitHub so Pages "
        "publishes your live site during iteration",
        "after physical manufacture, interview the person and seal empirical results with "
        "`nopekit interview draft` and `nopekit interview confirm`",
    ]
    people = ledger.meta.people

    if args.json:
        _dump({
            "root": root,
            "project": project,
            "meta": ledger.meta.to_dict(),
            "launch": launch,
            "pages_workflow": pages_workflow,
            "readme": readme,
            "git": git_info,
            "people_refused": unlisted or None,
            "next": steps,
        })
        return 0

    _say(f"initialised nopekit project {name!r} at {root}")
    _say(f"  {project:<24} the project: its name, model entry, packs and people")
    _say(f"  {'requirements/':<24} one file per thing the person asked for, in their words")
    _say(f"  {'claims/':<24} one file per claim — what must be true")
    _say(f"  {'inputs/':<24} evidence you put in by hand ({len(store.INPUT_BUCKETS)} buckets),"
         f" one record per artifact")
    _say(f"  {'model/':<24} the parametric model: the only source of truth")
    _say(f"  {'docs/':<24} generated readiness report and decision log")
    if launch:
        _say(f"  {launch:<24} Run and Debug: builds and opens this project's site")
    if pages_workflow:
        _say(f"  {pages_workflow:<24} GitHub Pages workflow: deploys site/ on push to main")
    if readme:
        _say(f"  {readme:<24} Made-with-nopekit badge, at the bottom")
    if git_info["started"]:
        _say(f"  {'.git/':<24} a new git repository: each round commits here")
    _say("")
    if people:
        _say(f"people: {people[0].name} <{people[0].email}> — a round commits only as a "
             f"person listed in {project}")
    elif unlisted:
        _say(f"people: none — {unlisted}; rounds make no commit until git's identity is "
             f"fixed and the person is listed in {project}")
    else:
        _say(f"people: none — git has no user.name and user.email here; rounds make no "
             f"commit until they are set and the person is listed in {project}")
    if not inside and not git_info["started"]:
        _say(f"git: no repository started ({git_info['why'] or 'git did not answer'}) — "
             f"rounds make no commit until the project is in one")
    if git_info["ignored"]:
        _say("git: the enclosing repository ignores this directory — rounds make no commit "
             "until it is un-ignored there, or the project has a repository of its own")
    _say("")
    _say("next, in this order:")
    _say("  1. interview the person in their words; write each thing they ask for as")
    _say('     requirements/R1.json: {"statement": "...", "source": "interview"}, and show')
    _say("     the list for a yes. Ask for sketches, photos, links, measurements, datasheets:")
    _say("     nopekit ingest <files> --kind sketch --desc '...'")
    if entry:
        _say(f"  2. write {entry} — a dataclass CONFIG plus build(config) -> dict")
    else:
        _say("  2. write model/<thing>.py — a dataclass CONFIG plus build(config) -> dict —")
        _say(f'     then record it as "model_entry": "model/<thing>.py" in {project}')
    _say("  3. first light: nopekit check, then nopekit site init and")
    _say("     nopekit site serve --watch — give the person the URL it prints")
    _say("  4. write claims/C1.json beside the first verdicts, each naming its requirements")
    return 0


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #
#: An instrument note as `verdicts.resolve` words it (`<gate> — recorded under
#: <module> <a>; here <b>`): the one kind of resolution note `status` prints one
#: line each. The others — opaque channels, defining-file digests, hand-edited
#: entries — are `doctor`'s rows, where each says what to do about it.
_INSTRUMENT_NOTE = re.compile(r"^\S+ — recorded under \S+ \S+; here \S+$")

def _never_run(resolution: verdicts.Resolution, registry: gates.Registry | None) -> list[str]:
    """Registered gates with nothing to show — *unrun*: no row, or only an
    availability skip over no entry. A remembered crash is not unrun (S-68),
    and neither is an evaluator refused at its version: `resolve` says that
    refusal (`unqualified`, its claim a Gap), so it has something to show.
    What slipped through (review of P2.1, whose D5 said it closed this): a gate
    refused at its first check has a `never` row, and this asked only `state`,
    so `status` printed `gates: 6 ran, 1 unqualified` and two lines below
    `(6 verdicts current, 1 unrun)` — one evaluator, two words."""
    ids = registry.ids() if registry is not None else []
    out = []
    for gate_id in ids:
        row = resolution.rows.get(gate_id)
        if row is not None and row.admission is not None \
                and row.admission.state == "not-admitted":
            continue
        if row is None or (row.state == "never" and not any(
                str(note).startswith("remembered ") for note in row.notes)):
            out.append(gate_id)
    return out


def _stale_lines(resolution: verdicts.Resolution, registry: gates.Registry | None, *,
                 model_error: str = "", spend: bool = False) -> list[str]:
    """`status`'s `invalidated:` block (spec §3.13): one line per gate whose
    verdict is not current, with its reasons, continuation lines indented under
    the head, and the counts on the last — `(N verdicts current[, n unrun])`, a
    verdict being current when it is a Fresh entry whose control is admitted or
    pending. `invalidated: none` with the counts when nothing moved.

    In GLOSSARY §6's words from P2.1: a verdict whose read set moved is
    *invalidated* (§6.2's operation) and only its claim reads *Stale*; a gate
    with no verdict is *unrun* and its claim *Open*. What slipped through: the
    block was headed `stale:`, counted `checks current` and `never run`, three
    status words one screen below the claim rows they were not about.

    One line per gate, always. What slipped through while wiring it: with the
    model broken, the resolver's reason for every gate that reads it carries the
    whole import traceback (`the model does not load: <error>`), and the block
    printed it once per gate — twenty lines of the same traceback between the
    reader and the counts. The error is `model:`'s line, printed once below."""
    current = sum(1 for row in resolution.rows.values() if row.fresh)
    never = _never_run(resolution, registry)
    counts = (f"   ({current} verdicts current"
              + (f", {len(never)} unrun" if never else "") + ")")
    stale = _stale_gate_list(resolution)
    if not stale:
        return [f"invalidated: none{counts}"]
    # Issue #15, D1: the gates not current only for a channel nopekit cannot
    # see share ONE line in their own words — a count and one example, the
    # full channel list being `doctor`'s. What slipped through: one line per
    # gate, each its whole channel list, ~2 KB above the counts, every one
    # under "invalidated" for a design nobody had touched.
    unseen = claims.unseen_gates(resolution)
    lines = []
    for gate_id in [g for g in stale if g not in unseen]:
        row = resolution.rows.get(gate_id)
        why = (row.stale_reason if row is not None else "") or "invalidated"
        if model_error:
            why = why.replace(f": {model_error}", "")
        why = (why.splitlines() or ["invalidated"])[0]
        lines.append(f"{'invalidated: ' if not lines else '             '}{gate_id} — {why}")
    if unseen:
        lines.append(report.unseen_words("status", resolution, unseen, registry=registry,
                                         spend=spend))
    lines[-1] += counts
    return lines


def _pending(resolution: verdicts.Resolution) -> tuple[list[str], str]:
    """`(gates, moved)`: the gates whose control is pending re-verification, and
    the files that moved under their fixtures, merged — one sentence for all of
    them, which `status`'s note and `doctor`'s row both print."""
    pending = [row.gate for row in resolution.rows.values()
               if row.admission is not None and row.admission.state == "pending"]
    files: list[str] = []
    for gate_id in pending:
        # Structured (P2.3-D18): what `_PENDING_REASON` parsed back out of the
        # spine's prose, the admission now carries.
        for name in resolution.rows[gate_id].admission.moved:
            if name and name not in files:
                files.append(name)
    return pending, ", ".join(sorted(files)) or "fixture code"


def _pending_sentence(count: int, moved: str) -> str:
    """GLOSSARY §9's words for controls whose fixture code moved: they count, and
    the next check run re-qualifies their evaluators. What slipped through: it
    said "N control(s) pending" on `status`'s screen, the Open status's
    Never-say beside the claim rows (review of the P2.1 design)."""
    return (f"{count} evaluator(s) to re-qualify — control inputs moved ({moved}); "
            f"the next check run re-qualifies them")


def _note_lines(resolution: verdicts.Resolution) -> list[str]:
    """`status`'s `note:` lines: one per instrument mismatch, then at most one
    for every control pending re-verification, its moved files merged."""
    lines = [f"note: {note}" for note in resolution.notes if _INSTRUMENT_NOTE.fullmatch(note)]
    pending, moved = _pending(resolution)
    if pending:
        lines.append(f"note: {_pending_sentence(len(pending), moved)}")
    return lines


def _freshness_rows(resolution: verdicts.Resolution,
                    registry: gates.Registry | None) -> dict[str, dict[str, Any]]:
    """`status --json`'s `freshness`: per registered gate (then any orphan with a
    row), its cache state, why it is not current, how its control stands and the
    resolver's notes. `state` is `"never"` for a gate with no row."""
    out: dict[str, dict[str, Any]] = {}
    ids = list(registry.ids()) if registry is not None else []
    ids += [gid for gid in resolution.rows if gid not in set(ids)]
    for gate_id in ids:
        row = resolution.rows.get(gate_id)
        if row is None:
            out[gate_id] = {"state": "never", "reasons": [], "admission": None, "notes": []}
            continue
        out[gate_id] = {
            "state": row.state,
            "reasons": [row.stale_reason] if row.stale_reason else [],
            "admission": row.admission.state if row.admission is not None else None,
            "notes": [str(note) for note in row.notes],
        }
    return out


#: How many pack names `status`'s packs line spells before "and N more": eight
#: fit one terminal line beside the count. *Rejected:* six with no "more" (the
#: count and the names disagreed: "7 available" over six names).
_PACKS_NAMED = 8


def _names(names: list[str], cap: int = _PACKS_NAMED) -> str:
    """`a, b, c` — or the first ``cap``, then `, and N more`."""
    shown = ", ".join(names[:cap])
    more = len(names) - cap
    return shown + (f", and {more} more" if more > 0 else "")


def cmd_status(args: argparse.Namespace) -> int:
    """The one-screen answer to "where is this project".

    `report.render_terminal` does the claim/gap/gate half, from `_resolved`'s
    view. Then, in a fixed order (spec §3.13), the facts that live outside the
    readiness report, each with its source:

    * `invalidated:` — each gate whose verdict is not current, with what moved
      (`config.bed_xy 220.0 -> 250.0`), and on the last line how many verdicts
      are current and how many gates are unrun; `invalidated: none` when nothing
      moved. What it replaced said "model <hash> -> <hash>": that SOMETHING
      moved, never which check it touched (M11.7). (Headed `stale:` until P2.1.)
    * `last check run:` — when `check` last swept the whole project
      (`last_check.json`), with its age; `never` before the first.
    * `round record:` — whether `.nopekit/round.json` is current with the
      records, the verdict cache and the design, behind them (naming what
      moved), edited by hand, unreadable or a newer nopekit's (architecture
      phase 3a, `_round_state`). Never what it holds: every status above is the
      resolver's.
    * `note:` — an entry recorded under another library version (provenance,
      never staleness, Q1.3), and at most one line for controls whose fixture
      code moved since they were demonstrated (they count; the next check run
      re-qualifies their evaluators).
    * `model:` — only when the model does not load, because then no verdict
      that reads it is current and the reader must know why first.

    Then the packs, the site, the names (not counts) of unread evidence and
    undefended parameters, and load problems. It never runs a gate or a fixture,
    and never writes: it reads the cache (M11.11).

    Never fails on a broken pack or an unloadable model — both are reported as
    lines. `status` is what you run when something is wrong.
    """
    root = _root(args)
    ledger = _load(root)
    registry, problems = _registry(root, ledger, strict=False)
    model, projection, model_error = _projection_safe(root, ledger)
    now = utcnow_iso()
    view, resolution = _resolved(root, ledger, registry, projection, model_error,
                                 now=now, model=model)
    stale_gates = resolution.stale_gates

    installed = packs.installed(root, ledger=ledger)
    available = packs.available(root)
    unread = artifacts.unextracted(view)
    params = _shown_params(root, ledger, model, model_error, resolution, registry,
                           projection=projection)
    undefended = modelio.undefended_params(params)
    unseen = claims.unseen_gates(resolution)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    summary = claims.summarise(view, registry, stale_gates=stale_gates, gate_scores=gate_scores)
    composed = claims.compositions(view, registry=registry, stale_gates=stale_gates,
                                   unseen_gates=unseen, gate_scores=gate_scores)
    resolved = {cid: c.status for cid, c in composed.items()}
    stale_reasons = _stale_reasons(resolution)
    site_info = _site_state(root, resolved=(view, registry, resolution, params, model,
                                            projection))
    last = _last_check(root)
    last_when = str(last.get("when") or "")
    last_age = _seconds_between(last_when, now) if last_when else None
    # The round record's STATE only (architecture phase 3a): current, behind,
    # edited by hand. Never its statuses or readiness — nothing reads it for
    # truth, and the statuses above are the resolver's.
    traced = _trace_for(root, model, projection, resolution)
    round_state = _round_state(root, ledger, model, projection, resolution, registry, view,
                               model_error=model_error, shown=params, traced=traced)
    # Architecture phase 3b: the trace's state and amber, beside the statuses
    # — amber never changes one (invariant 12).
    amber: dict = {}
    if model is not None and traced.state in ("current", "none"):
        built_ = graph.of(root, view, resolution, registry, projection=projection, model=model,
                          views=params, bases=_input_bases(root, ledger), trace=traced.trace)
        amber = _amber_for(root, view, registry, built_,
                           {cid: graph._token(c.status, c.errored)
                            for cid, c in composed.items()}, traced)

    if args.json:
        _dump({
            "root": root,
            "meta": view.meta.to_dict(),
            "summary": summary,
            # `claims` keeps the enum values (P2.1-D12: JSON values move only in
            # the rename pass, GLOSSARY §7); the words are under `statuses`.
            "claims": {cid: str(status) for cid, status in resolved.items()},
            "statuses": _status_views(view, composed, stale_reasons),
            "errored": [cid for cid, c in composed.items() if c.errored],
            "gaps": [need.to_dict() for need in claims.find_gaps(view, registry)],
            "stale": bool(stale_gates),
            "stale_reason": _stale_summary(resolution),
            "stale_gates": _stale_gate_list(resolution),
            "freshness": _freshness_rows(resolution, registry),
            "last_check": {"when": last_when or None, "age_s": last_age},
            "model": {
                "entry": view.meta.model_entry,
                "loaded": projection is not None,
                "error": model_error,
                "hash": modelio.model_hash(projection) if projection else "",
                "undocumented_params": undefended,
            },
            "packs": {"installed": installed, "available": available},
            "inputs": {
                "total": len(view.inputs),
                "unextracted": [a.id for a in unread],
            },
            "site": _site_brief(site_info),
            "problems": problems,
            # P2.5a-D16: the rebuild prediction, additive (P2.1-D12).
            "rebuild": summary["rebuild"],
            # SPEC decision 12, additive: each requirement, its status from the
            # one producer over the compositions above.
            "requirements": _requirement_rows(view, composed, registry),
            # Architecture phase 3a, additive: the round record's state, never
            # what it holds.
            "round": {"state": round_state.state, "round": round_state.round,
                      "moved": list(round_state.moved), "why": round_state.why},
            # Architecture phase 3b, additive: the trace's state and amber —
            # display tokens beside the statuses above, never one of them.
            "trace": {"state": traced.state, "key": traced.key,
                      "round": traced.trace.round if traced.trace is not None else None,
                      "skipped": dict(traced.trace.skipped) if traced.trace is not None
                      else {},
                      "running": ({"pid": derivation.live_holder(root)}
                                  if derivation.live_holder(root) is not None else None)},
            "amber": {cid: {"state": a.state, "via": [list(v) for v in a.via],
                            "why": a.why} for cid, a in amber.items()},
            "scores": {gid: snap.to_dict() for gid, snap in sorted(gate_scores.items())},
        })
        return 0

    sys.stdout.write(report.render_terminal(view, registry, stale_gates=stale_gates,
                                            params=params, stale_reasons=stale_reasons,
                                            unseen_gates=unseen, gate_scores=gate_scores))
    if view.milestones:
        # Each milestone's line, as last evaluated (D17; review of P2.5b,
        # finding 5: SPINE_CONTRACT and the skill said `status` listed them, and
        # it printed none).
        _say(report.HUMAN["milestone"]["report_head"])
        for milestone_ in view.milestones:
            _say("  " + report.milestone_line(view, composed, milestone_))
    for line in _stale_lines(resolution, registry, model_error=model_error,
                             spend=bool(getattr(view, "milestones", None))):
        _say(line)
    # "last check run" (GLOSSARY §6: one invocation of `check` is a check run):
    # `last check:` read as a noun for an evaluator one line under the claims.
    if last_when:
        age = (f" ({human_duration(last_age)} ago)" if last_age is not None and last_age >= 0
               else " (in the future)" if last_age is not None else "")
        _say(f"last check run: {last_when}{age}")
    else:
        _say("last check run: never")
    _say(report.HUMAN["round"]["state_head"].format(line=_round_state_line(round_state)))
    if model is not None:
        for line in _trace_lines(root, traced):
            _say(line)
        line = _amber_line(traced, amber)
        if line:
            _say(line)
    for line in _note_lines(resolution):
        _say(line)
    if model_error:
        entry = view.meta.model_entry or "(none recorded)"
        _say(f"model: {entry} DOES NOT LOAD — {model_error.splitlines()[0]}")

    # Every pack it counts, up to `_PACKS_NAMED`, then how many more. What
    # slipped through: the line said "7 available" and named six, cut at a
    # slice nobody announced.
    if installed:
        _say(f"packs: {', '.join(installed)} "
             f"({len(available)} available: {_names(available) or 'none'})")
    elif available:
        _say(f"packs: none installed; {len(available)} available "
             f"({_names(available)}) — `nopekit packs add <name>`")

    # Mentioned only when the project has one: a line telling every project
    # without a site that it does not have a site is noise in the one command
    # that has to stay readable at a glance.
    if site_info["present"]:
        _say(_site_line(site_info))

    if unread:
        names = ", ".join(a.id for a in unread[:5])
        more = f", +{len(unread) - 5}" if len(unread) > 5 else ""
        _say(f"unread evidence: {names}{more} — `nopekit extract <id> --what ...`")
    if undefended:
        names = ", ".join(undefended[:5])
        more = f", +{len(undefended) - 5}" if len(undefended) > 5 else ""
        _say(f"undefended params: {names}{more} — no rationale recorded")
    for problem in problems:
        _say(f"{_tag('FAIL')} {problem}")
    return 0


# --------------------------------------------------------------------------- #
# --junit: unlinked first, written last
# --------------------------------------------------------------------------- #
class _JUnitDefault(str):
    """`--junit` given with no PATH: `report.JUNIT_DEFAULT`, under the project root.

    A `str` subclass so argparse can store it as the flag's `const` and the
    command can still tell it from a PATH the user typed, which resolves against
    the directory the command started in (`-C`, else the cwd) like any path
    typed at a shell — git's `-C` rule. *Rejected:* comparing the value to
    `JUNIT_DEFAULT` — a user who typed that exact string from a subdirectory
    meant the subdirectory; a second `--junit-path` flag (spec §3.14) — two flags
    for one file, and the bare one would still swallow a gate id.
    """


_JUNIT_DEFAULT = _JUnitDefault(report.JUNIT_DEFAULT)

#: The suffix every `--junit PATH` must carry, and the message when it does not.
#: What slipped through while designing the flag (cli:H7): `--junit` takes an
#: OPTIONAL value and `gate selftest` takes gate ids positionally, so
#: `gate selftest --junit bracket.deflection` parsed the gate id as the report's
#: path, ran every control instead of the one named, and wrote XML to a file
#: called `bracket.deflection`. No gate id ends in `.xml`; every JUnit consumer
#: expects it to. *Rejected:* `--junit=PATH` only (argparse cannot require the
#: `=`); a separate flag for the path (above).
_JUNIT_SUFFIX = ".xml"
_JUNIT_RULE = "--junit takes a path ending in .xml; put gate ids before it"


def _junit_arg(args: argparse.Namespace) -> str | None:
    """The `--junit` value, refused unless it ends in `.xml`. Called FIRST.

    First, before anything reads the project: a refused value must stop the
    command before it has run a gate or removed a file.
    """
    value = getattr(args, "junit", None)
    if value is None:
        return None
    if not str(value).endswith(_JUNIT_SUFFIX):
        raise NopekitError(_JUNIT_RULE)
    return value


def _start(args: argparse.Namespace) -> str:
    """The directory this command started in: `-C`, else the cwd."""
    return os.path.abspath(getattr(args, "dir", None) or os.getcwd())


def _junit_unlink(args: argparse.Namespace, value: str | None, *,
                  root: str | None) -> str | None:
    """Resolve the `--junit` target and remove whatever is there. Returns its path.

    Called at the TOP of the command, before `_registry` and `_projection`, both
    of which exit 2 on a broken pack or model. What slipped through while
    designing this (cli:H7): "unlinked when the sweep starts" put the unlink after
    them, so a crash left the previous run's all-green `junit.xml` on disk beside
    a job that exited 2 — and a CI system renders the file, not the exit code. A
    run that ends early now leaves no report at all, which every JUnit consumer
    reads as missing, never as green.

    The default resolves against `root` (the project, when there is one), an
    explicit PATH against `_start`. Something at the path that cannot be removed
    — a directory, a read-only parent — is refused before anything runs, rather
    than discovered after the sweep, beside results nobody can then read.
    """
    if value is None:
        return None
    base = (root or _start(args)) if isinstance(value, _JUnitDefault) else _start(args)
    path = os.path.abspath(os.path.join(base, value))
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise NopekitError(
            f"--junit {value}: cannot remove what is at {path} "
            f"({exc.strerror or exc}); a report that cannot be replaced would be "
            f"read as this run's") from exc
    return path


def _junit_write(path: str | None, render: Callable[[], str]) -> str | None:
    """Write the report at the command's single exit; returns the path written.

    `render` is called here, after the exit code exists, so the XML can only be
    made from the code the command returns (spec §3.14: one exit code, one write).
    Atomic (`atomic_write_text`): a reader never sees half a file.
    """
    if path is None:
        return None
    atomic_write_text(path, render())
    return path


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #
#: Where a cached row's `cached` mark starts: `f"{line:<77} cached"` puts it at
#: column 79, the transcript's column (spec §7). Readable in 80 columns, and the
#: shape test pins `\s+cached$`, never the padding, so a row longer than the
#: column still reads as cached. *Rejected:* a tab (renders per terminal); a
#: changed tag such as `[fail]` for a cached FAIL (breaks every grep for `[FAIL]`).
_CACHED_COLUMN = 77


def _check_row_line(row: verdicts.SweepRow) -> str | None:
    """How one sweep row streams, or None when it does not.

    An executed row and a cached row that did not pass each print — an
    unqualified evaluator's row does not: its qualification line follows the
    summary (P2.3-D17); a cached pass does not — the inner loop is for what moved
    or what is wrong, and five unchanged `[ok  ]` lines between you and the FAIL
    you came for is the wall `_skip_digest` exists to collapse. Skips are that
    digest's, after the summary — keyed on `Verdict.outcome`, never the flag:
    what slipped through (P2.0 F-10), a verdict that said skipped AND errored
    went to the digest under the quiet `[skip]` tag, with its skip reason, below
    the plain skip; it is a crash, and streams as one.
    """
    verdict = row.verdict
    if verdict.outcome == "skipped":
        return None
    if getattr(verdict, "unqualified", ""):
        # Its qualification line follows the summary (`_qualification_lines`):
        # an unqualified evaluator crashed nothing, and `[ERR ]` is a crash's
        # tag (P2.3-D17). What slipped through P2.1's review: the count was
        # fixed and this row was not — `[ERR ] <gate> : not admitted: …`.
        return None
    if row.cached:
        if verdict.ok:
            return None
        return f"{verdict.render():<{_CACHED_COLUMN}} cached"
    return verdict.render()


def _row_outcome(verdict: Verdict) -> str:
    """A sweep row's outcome for `check`'s tallies: `Verdict.outcome`, with an
    evaluator refused at its version counted as `unqualified` — never errored.
    GLOSSARY §2: a qualification is not an outcome; the refusal's verdict says
    `error` only so that it is never ok (R-2). A pass outside its evaluator's
    operating context is `outside-context` (P2.4-D22): not the evaluator's
    refusal — qualified is "at its version", and outside its context it still
    is — so never counted `unqualified` either."""
    token = getattr(verdict, "unqualified", "") or ""
    if token:
        return "outside-context" if claims.outside_context(verdict) else "unqualified"
    return verdict.outcome


def _qualification_lines(rows: list[verdicts.SweepRow]) -> list[str]:
    """`check`'s qualification lines (P2.3-D16): one for every unqualified
    evaluator, on every check run, and one for every evaluator walked by the
    mutation pass — not from a bundled pack — whose qualification ran in this
    one. A bundled evaluator that qualified is counted in the `controls:` line
    and printed nowhere here: up to 54 lines after an upgrade, none a person
    acts on. *Rejected:* a line per qualification run; no lines (W7: the
    walkthrough's moment in prose)."""
    out = []
    for row in rows:
        admission = row.admission
        facts = getattr(admission, "qualification", None) if admission is not None else None
        outside = claims.outside_context(row.verdict)
        if outside and facts is not None and admission.executed \
                and facts.mutation is not None:
            # A walked evaluator qualified in this run, whose pass lies outside
            # its operating context: its qualification line, then the fact
            # that keeps this pass from counting (P2.4).
            out.append(report.qualification_line(row.verdict.gate, facts))
        if getattr(row.verdict, "unqualified", ""):
            out.append(report.verdict_line(row.verdict, facts))
        elif facts is not None and admission.executed and facts.mutation is not None:
            out.append(report.qualification_line(row.verdict.gate, facts))
    return out


def _requirement_rows(view: Ledger, composed: Mapping[str, Any],
                      registry: Any) -> list[dict[str, Any]]:
    """`requirements` in `status --json` and `report --json` (SPEC decision 12):
    `report.requirement_json` over `claims.requirement_statuses`, the one
    producer — never a status folded here — with the claims whose status and
    evidence disagree named (`report.requirement_statuses`, D18)."""
    found = report.requirement_statuses(view, composed,
                                        claims.effective_gates(view, registry))
    return [report.requirement_json(r, found[r.id]) for r in view.requirements]


def _mechanism_lines(view: Ledger, registry: Any) -> list[str]:
    """`check`'s mechanism warnings (SPEC decision 13): one per evaluator a
    claim's mechanism names that is not registered here, or does not cover the
    claim. On stdout beside the limit warnings, never a status and never the
    exit code: the list is a cross-check, never coverage (S-37)."""
    said = report.HUMAN["mechanism"]
    return [said["warning"].format(line=report.mechanism_problem_words(found))
            for found in claims.mechanism_problems(view, registry)]


def _limit_lines(view: Ledger, stale_gates: Iterable[str] = ()) -> list[str]:
    """`check`'s warning lines (P2.4-D13, S-35): one per compared pair whose
    evaluator judged against a limit of its own that is not its claim's — one
    number in two places. On stdout, after the qualification lines: a warning
    on stderr is one nobody reads in a captured run. Never a status. Current
    verdicts only (`stale_gates` left out): a stale one's limit is its old
    inputs', and the next check run settles it."""
    said = report.HUMAN["acceptance"]
    out = []
    for found in claims.limit_disagreements(view, stale_gates=stale_gates):
        unit = f" {found.units}" if found.units else ""
        out.append(said["warning"].format(line=said["limits"].format(
            gate=found.gate, limit=f"{report._num(found.limit)}{unit}", claim=found.claim,
            condition=found.acceptance)))
    return out


def _limits_left_out(view: Ledger, resolution: Any, registry: Any) -> str:
    """`doctor`'s limits clause for what its row did not compare, or ``""``:
    each covering evaluator whose value a claim with a limit compares
    (`claims.compared_gates`), whose verdict states a limit of its own, and
    which `claims.limit_disagreements` leaves out because it is in the
    resolver's ``stale_gates`` — said as reading inputs nopekit cannot see
    (`claims.unseen_gates`) or as stale, then the check run that compares
    them (`report._tier_flag`); and apart from those, each one not registered
    here (an orphan entry), which no check run compares. In claim order, each
    evaluator once, each list cut at `_DOCTOR_SHOWN` as every doctor row is.

    What slipped through (holdout, general packs, round 2, D06, disputed): an
    evaluator that reads inputs nopekit cannot see is in ``stale_gates`` after
    every check run, so the row never compared it, and read "ok — every
    compared evaluator judges against its claim's own limit" while `check`
    warned that its limit parted from its claim's. It read true on one design
    only because that evaluator came to report its claim's limit. *Rejected:*
    comparing such an evaluator's last limit here (its seen inputs may have
    moved too, as a limit edit moves a stale one's, and the row would blame it
    for an old number: review of P2.4); a warning for each (the opaque-inputs
    row already warns of the channel, and the row moves no status).

    And in review of J5: an orphan is in ``stale_gates`` too, with its claims
    as recorded, so the row said "(its result is stale) — nopekit check
    compares it" of a gate `check` never runs, beside the orphan-entries row's
    "nothing here can re-run them"; and the list had no cap, so a model edit in
    a project of dozens of evaluators named each one. *Rejected:* leaving the
    orphan out (the row then says nothing of a gate it did not compare, the
    fault D06 named)."""
    stale = frozenset(getattr(resolution, "stale_gates", None) or ())
    if not stale:
        return ""
    unseen = claims.unseen_gates(resolution)
    said = report.HUMAN["acceptance"]
    named: dict[str, str] = {}
    orphans: dict[str, str] = {}
    for claim in view.claims:
        compared = set(claims.compared_gates(claim, view.verdicts))
        for verdict in claims.covering_verdicts(claim, view.verdicts):
            gid = verdict.gate
            limit = verdict.limit
            if gid in named or gid in orphans or gid not in stale or gid not in compared:
                continue
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) \
                    or not math.isfinite(limit):
                continue            # no limit of its own: nothing for the row to compare
            if registry is None or registry.get(gid) is None:
                orphans[gid] = gid  # nothing here runs it: no check run compares it
                continue
            key = "left_out_unseen" if gid in unseen else "left_out_stale"
            named[gid] = said[key].format(gate=gid)
    out: list[str] = []
    if named:
        out.append(said["doctor_left_out"].format(
            list=_listed(list(named.values()), ", "),
            tier_flag=report._tier_flag(registry, named),
            them="it" if len(named) == 1 else "them"))
    if orphans:
        out.append(said["doctor_left_out_orphan"].format(
            list=_listed(list(orphans.values()), ", "),
            them="it" if len(orphans) == 1 else "them"))
    return "; ".join(out)


def _controls_line(controls: Mapping[str, int]) -> str:
    """`controls: N run, N preserved, N re-qualified` (GLOSSARY §9): run —
    fixtures and gate ran; preserved — the records settled it; re-qualified —
    the fixtures alone ran and every value held. The JSON keeps
    `executed`/`cached`/`reverified` (P2.1-D12)."""
    return report.HUMAN["qualification"]["controls"].format(
        run=controls["executed"], preserved=controls["cached"],
        requalified=controls["reverified"])


def _check_summary(rows: list[verdicts.SweepRow], counts: Mapping[str, int], tier: int) -> str:
    """`6 gates: 1 executed, 5 cached — 5 ok, 1 FAIL — tier 0` (spec §3.13).

    What left the line, and why: the elapsed time (a mostly-cached sweep takes
    no time worth reading, and `--json` keeps `duration_s`), and the model hash
    (one hash of the projection said THAT something moved; which check it
    touched is `status`'s `stale:` line now). FAIL, skipped, errored and
    unqualified appear only when non-zero. What slipped through (review of
    P2.1): an evaluator refused at its version was counted `errored` here and
    in `--json` while `status` said `1 unqualified` — invariant 2's loud count
    inflated by something that crashed nothing."""
    outcomes = [_row_outcome(row.verdict) for row in rows]
    line = (f"{len(rows)} gates: {counts.get('executed', 0)} executed, "
            f"{counts.get('cached', 0)} cached — {outcomes.count('pass')} ok")
    for outcome, word in (("fail", "FAIL"), ("skipped", "skipped"), ("error", "errored"),
                          ("unqualified", report.HUMAN["lead"][claims.ClaimCause.UNQUALIFIED]),
                          ("outside-context", report.HUMAN["context"]["tally"])):
        if outcomes.count(outcome):
            line += f", {outcomes.count(outcome)} {word}"
    return f"{line} — tier {tier}"


class _Checked(NamedTuple):
    """What `_check_run` did: the sweep's ``result``, the ``view`` and
    ``resolution`` judged from it (this sweep's rows laid over the resolver's),
    the ``registry``, ``model`` and ``projection`` it ran on, and ``elapsed``."""

    result: Any
    view: Any
    resolution: Any
    registry: Any
    model: Any
    projection: Any
    elapsed: float


def _check_run(root: str, ledger: Ledger, *, tier: int, only: list[str] | None,
               force: bool, record: bool, now: str,
               on_row: Callable[[verdicts.SweepRow], None] | None, quiet: bool,
               registry: gates.Registry | None = None) -> _Checked:
    """`check`'s locked body after the migration, and `round`'s check
    (architecture phase 3a): the strict registry, the model, the sweep, the view
    judged from it, and — recorded — `last_check.json` and the index. Under the
    caller's lock. Raises what `check` raises (a pack that does not import, a
    model that does not load); writes exactly what `check` writes, and never
    the round record (invariant 8: only `round` writes that, after this
    returns). ``registry`` is the caller's strict one, when it loaded it first."""
    if registry is None:
        registry, _ = _registry(root, ledger, strict=True)
    model, projection = _projection(root, ledger)
    ctx = _context(root, ledger, model, projection, tier, quiet=quiet)

    if projection is None and registry.specs():
        _warn(f"warning: {_no_entry(root)} — until then, gates that read "
              f"ctx.params will error")

    started = time.perf_counter()
    result = verdicts.sweep(root, registry, ctx, projection=projection, ledger=ledger,
                            max_tier=tier, only=only, force=force, record=record,
                            now=now, on_row=on_row)
    elapsed = time.perf_counter() - started

    view, resolution = _resolved(root, ledger, registry, projection, "", now=now,
                                 model=model, sweep=result)
    if record:
        # `params` is the parameter view (1.3): the model's value and where it
        # lives, and what lost in both homes — beside the statuses, so the
        # agent's second read has the numbers `why` would print. It was `{}`
        # from 1.2 until the view existed. From phase 3a each row also names
        # the evaluators whose served entry read it and what sources it
        # (`graph.observe`).
        views = graph.observe(
            modelio.param_view(ledger, model,
                               read_sets=_registered_reads(resolution.read_sets, registry)),
            ledger=ledger, resolution=resolution, registry=registry,
            choices=_choices(model), derived=graph.derived_names(projection))
        verdicts.write_last_check(root, result, resolution, now=now,
                                  params={view_.name: view_.to_dict() for view_ in views})
        # The index, still under the lock, so the sweep that just migrated a
        # legacy project leaves it indexed before any reader can look.
        # `main` touches it again after the command; unchanged, that writes
        # nothing.
        _touch_index(root)
    return _Checked(result, view, resolution, registry, model, projection, elapsed)


def _choices(model: Any) -> tuple[str, ...]:
    """The model's choices — its `Config` fields — for a read of the whole
    `config` (`graph.value_names`); none without a model."""
    config = getattr(model, "config", None)
    if config is None or not dataclasses.is_dataclass(config):
        return ()
    return tuple(f.name for f in dataclasses.fields(config))


def cmd_check(args: argparse.Namespace) -> int:
    """Run what moved, serve what did not, and exit non-zero while anything critical blocks.

    **Affected-only** (D-05). `verdicts.sweep` is the loop: per selected gate,
    in plan order (each gate after its prerequisites, `gates.plan`; `--only`
    runs the named gates' prerequisites too), first the prerequisite rule — a
    gate whose prerequisite is not established is not run and reads the
    prerequisite skip, or its own crash, refusal or missing tool — then
    availability, then admission (the gate's negative
    control, run on a control-entry miss — S-05: a logger with a declared
    control produced PROVEN rows because nothing here ever ran a control), then
    the verdict cache (a Fresh entry is served, unless a crash at its inputs
    superseded it; two outcomes at its inputs are served as `status`'s error and
    never re-run — a run agrees with one of the two and settles nothing), then
    the run. The sweep's notes (the writer's warnings) print as `note:` lines,
    and are `notes` in `--json`. Every selected gate gets a row — executed,
    cached, or refused — so `check --json` still lists `bracket.deflection` on a
    fresh clone whose first check is all cache hits (cli:H1).

    Exit 1 on a blocking critical claim is the point of the command. It is not
    "exit 1 if a gate failed" — an UNCLAIMED, PENDING or BLOCKED critical claim
    blocks too, because none of them is evidence and all of them are routinely
    read as "no news is good news". That is what makes this usable as a pre-spend
    gate and in CI. The claims are judged from `_resolved`'s view with this
    sweep's rows laid over the gates it selected (`_swept`).

    Flags, and what each writes:

    * `--force` re-runs every selected gate AND its control, cache or no cache
      (R-9): the inner loop may trust the committed cache, a money boundary
      re-proves it, and CI runs the bracket this way. A forced run's row is what
      the records resolve to with its entry filed: at tier 0 it re-proves the
      cheap path, and never lays that PASS over a costlier tier's FAIL at the
      same inputs (`verdicts._outranked`).
    * `--no-record` is a dry sweep: nothing under `.nopekit/` but gate scratch in
      `out/` — no cache or control entry, no obs, no remembered outcome, no
      `last_check.json`, no index, and a legacy ledger migrates in memory only
      (S-32: it used to write the ledger anyway and read its own fresh passes as
      STALE, because the one global clock had not moved; there is no global
      clock now).
    * `--only` and `--tier` select as they always did; a filtered sweep writes
      its entries but no `last_check.json` — a partial sweep's summary would
      stand for the whole project's.
    * Otherwise, after the sweep: `verdicts.write_last_check`, and the index is
      rebuilt from the records. No run history (S-89: every recorded check
      rewrote the tracked ledger and appended a tracked run file).

    **`check` writes no record** (checkpoint 1.3). It used to re-sync every
    parameter from the model, copy grounding back-references into parameters
    and coverage into claims, and save the whole ledger — so a sweep rewrote
    what humans edit (S-36, S-37; see `_migrate`'s section). The one record
    write it may make is the one-time migration of a legacy `ledger.json`, under
    the held lock and before anything reads the project (`_migrate`): the
    records, the ignore blocks, `project.json` last, the legacy file renamed,
    one stderr notice. A second check finds a migrated project and writes only
    verdict entries and ignored scratch.

    The clock is stamped ONCE (`now`): obs, remembered outcomes,
    `last_check.json`, the migration's notice and the JUnit report carry the
    same instant.

    `--junit [PATH]` writes the same judgement as JUnit XML (`report.render_junit`).
    The target is removed before anything can fail and written at the one exit,
    from the one exit code. What slipped through while designing it (cli:H7):
    this function returned from four places, and a report written at one of them
    carries a judgement the others never made — so the code is computed once,
    below, and every path out prints from it.
    """
    junit_arg = _junit_arg(args)
    junit = _junit_unlink(args, junit_arg,
                          root=store.find_root(getattr(args, "dir", None)))
    root = _root(args)
    tier = int(args.tier)
    only = list(args.only) if args.only else None
    record = not args.no_record
    force = bool(getattr(args, "force", False))
    now = utcnow_iso()

    with _lock(root):
        # First, under the lock and before anything reads the project: a legacy
        # ledger migrates here, once (in memory under `--no-record`).
        ledger = _migrate(root, apply=record, now=now)

        def _landed(row: verdicts.SweepRow) -> None:
            # `sweep` calls this the instant a gate's row exists, before the next
            # gate starts: a tier-2 sweep streams, it does not go quiet for minutes.
            line = None if args.json else _check_row_line(row)
            if line is not None:
                _say(line)

        ran = _check_run(root, ledger, tier=tier, only=only, force=force, record=record,
                         now=now, on_row=_landed, quiet=args.json)
        result, view, resolution, registry = ran.result, ran.view, ran.resolution, ran.registry
        projection, elapsed = ran.projection, ran.elapsed

        stale_gates = resolution.stale_gates
        unseen = claims.unseen_gates(resolution)
        gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
        blockers = claims.blocking(view, registry, stale_gates=stale_gates,
                                   gate_scores=gate_scores)
        summary = claims.summarise(view, registry, stale_gates=stale_gates,
                                   gate_scores=gate_scores)
        composed = claims.compositions(view, registry=registry, stale_gates=stale_gates,
                                       unseen_gates=unseen, gate_scores=gate_scores)

    rows = list(result.rows)
    selected = {row.verdict.gate for row in rows}
    # Registered gates this sweep did not select (above the ceiling, outside
    # `--only`) that still have an effective verdict. An unregistered gate's row
    # is not "carried over" by anything: it is an orphan, stale by definition,
    # and `doctor` names it.
    registered = set(registry.ids())
    carried = [v for v in view.verdicts if v.gate not in selected and v.gate in registered]
    stale_reasons = _stale_reasons(resolution)
    counts = {
        "ran": sum(1 for row in rows if row.verdict.ok),
        "failed": sum(1 for row in rows if row.verdict.outcome == "fail"),
        "skipped": sum(1 for row in rows if row.verdict.outcome == "skipped"),
        "errored": sum(1 for row in rows if _row_outcome(row.verdict) == "error"),
        "unqualified": sum(1 for row in rows if _row_outcome(row.verdict) == "unqualified"),
        "outside_context": sum(1 for row in rows
                               if _row_outcome(row.verdict) == "outside-context"),
        "executed": int(result.counts.get("executed", 0)),
        "cached": int(result.counts.get("cached", 0)),
        "controls": {key: int(result.controls.get(key, 0))
                     for key in ("executed", "cached", "reverified")},
    }

    # A project with no claims has proven nothing, and this command's exit code is
    # the only part of it CI reads. It used to print "an empty ledger is not a
    # clean bill of health" and then return 0 — a message and a return code
    # disagreeing, with the machine believing the one that laundered. Zero
    # blocking claims out of zero claims is not readiness, so it is not a zero.
    ready = bool(view.claims) and not blockers
    # THE exit code. Every line below prints from it and the JUnit report is
    # rendered from it; nothing after this point decides anything.
    code = 0 if ready else 1
    # SPEC 14, 15: each rejected alternative whose return condition holds now —
    # from the same view and compositions, after the code is fixed; nothing
    # reads it back into `code` (invariant 12: it never moves the exit code).
    returning = claims.may_return(claims.rejection_rows(view, composed))

    # The sweep's own notes — the writer's warnings, entries it ignored. They
    # were collected and printed nowhere: a forced run that wrote a FAIL beside
    # its PASS at one rho said nothing, and `doctor` was the first to know (the
    # review). Each once, in the order they arose.
    notes = [str(note) for note in dict.fromkeys(result.notes)]

    # Invariant 12: every reader but `export` says *ready* as last evaluated.
    # A ready that rests on evaluators nopekit cannot see into holds in this run
    # only — `status`, the report and the site read those claims Stale the
    # moment it ends — so every channel of this run says so: the line under
    # `ready:`, the JSON and the JUnit file (issue #15, D1; the JUnit file and
    # the JSON in its review: a CI reader saw `ready=true` and nothing that
    # joined it to the NOT ready every other reader said a second later).
    rests = _unseen_in_run(rows, view, composed) if (view.claims and not blockers) else []
    ready_note = (report.unseen_words("ready", resolution, rests, registry=registry)
                  if rests and claims.unresolved(view, composed).ready else "")

    spine = verdicts.spine_digest()
    written = _junit_write(junit, lambda: report.render_junit(
        view, [row.verdict for row in rows], registry, tier=tier, ready=ready,
        exit_code=code, when=now, not_run=result.not_run,
        cached={row.verdict.gate for row in rows if row.cached}, spine=spine,
        stale_gates=stale_gates, stale_reasons=stale_reasons, unseen_gates=unseen,
        ready_note=ready_note, gate_scores=gate_scores))

    if args.json:
        _dump({
            "tier": tier,
            "only": only,
            "verdicts": [_verdict_row(row.verdict, cached=row.cached, fresh=row.fresh,
                                      stale_reason=row.stale_reason, executed=row.executed)
                         for row in rows],
            "counts": counts,
            "carried_over": [_resolved_row(v, resolution) for v in carried],
            "summary": summary,
            # Record order, as before (machine, diff-stable); each row gains the
            # words beside its kept enum `status` (P2.1-D12).
            "blocking": [{"claim": claim.id, "status": str(status),
                          "statement": claim.statement,
                          **report.status_view(composed[claim.id], view, claim,
                                               stale_reasons=stale_reasons)}
                         for claim, status in blockers],
            # `ready` keeps its meaning — nothing stops this check run — and
            # `all_required_checked` is *ready* in GLOSSARY §4's sense, beside
            # it (critique of the P2.1 design: a reader of `ready` alone read a
            # project waiting for an article as ready).
            "ready": ready,
            "all_required_checked": bool(summary["all_required_checked"]),
            # Additive (review of issue #15's D1): the note `check` prints under
            # `ready:` when that ready holds for this run only; "" otherwise.
            "ready_note": ready_note.removeprefix("note: "),
            "claims_recorded": len(view.claims),
            # Stale BEFORE the sweep (cli:H19): after a recorded full sweep
            # everything it touched is current by construction, so "stale" read
            # afterwards could only ever say False.
            "stale": bool(result.stale_before),
            "stale_reason": "; ".join(f"{gid}: {why}"
                                      for gid, why in result.stale_before.items()),
            # No run history to point at (S-89); kept as null so a reader that
            # looked for the key finds it, and finds nothing there (SF PD-13).
            "run": None,
            "model_hash": modelio.model_hash(projection) if projection else "",
            "duration_s": round(elapsed, 4),
            "spine": spine,
            "junit": written,
            "notes": notes,
            # Additive (P2.4-D13): the compared pairs whose two limits part.
            "limit_disagreements": [found._asdict()
                                    for found in claims.limit_disagreements(
                                        view, stale_gates=stale_gates)],
            # Additive (SPEC decision 13): the evaluators claims' mechanisms
            # name that are not registered or do not cover them — warnings only.
            "mechanism_problems": [dict(found._asdict(), filed=list(found.filed))
                                   for found in claims.mechanism_problems(view, registry)],
            # Additive (holdout, general packs): each claim tag a claim carries
            # that gates of two or more installed packs bind — a note only.
            "tag_collisions": [{"tag": c.tag, "claims": list(c.carried),
                                "gates": {pack: list(ids) for pack, ids in c.gates}}
                               for c in packs.tag_collisions(registry, view.claims)
                               if c.carried],
            # Additive (P2.1-D12): each evaluator's qualification as this check
            # judged it — the line in words, the judge's token, and the state.
            # The token is the QUALIFICATION's alone: a pass outside its
            # operating context carries `context:outside` on the verdict, a fact
            # about this pass's inputs, and its evaluator is qualified (review of
            # P2.4: the row read `state: admitted`, its line `→ qualified`, and a
            # non-empty token a reader took for a refusal). The context fact is
            # the verdict row's `unqualified` and `counts.outside_context`.
            "qualifications": [
                {"gate": row.verdict.gate,
                 "line": report.qualification_line(row.verdict.gate,
                                                   row.admission.qualification),
                 "token": ("" if claims.outside_context(row.verdict)
                           else row.verdict.unqualified or ""),
                 "state": row.admission.state}
                for row in rows
                if row.admission is not None and row.admission.qualification is not None],
            # P2.5a-D16: the rebuild prediction, additive.
            "rebuild": summary["rebuild"],
            # Additive (SPEC 14): the rejected alternatives that may return; the
            # full list is `summary.rejections`.
            "may_return": [row.to_dict() for row in returning],
        })
        return code

    _say(_check_summary(rows, result.counts, tier))
    if counts["controls"]["executed"] or counts["controls"]["reverified"]:
        _say(_controls_line(counts["controls"]))
    for line in _qualification_lines(rows):
        _say(line)
    for line in _limit_lines(view, stale_gates):
        _say(line)
    for line in _mechanism_lines(view, registry):
        _say(line)
    for line in _tag_lines(view, registry):
        _say(line)
    for row in returning:
        _say(report.may_return_line(row, view))
    for note in notes:
        _say(f"note: {note}")

    # The skips, one line per distinct reason instead of one per gate. They come
    # after the summary and before the blockers on purpose: the summary already
    # carries the count, and the thing you must act on has to stay at the bottom
    # of the screen where the eye lands.
    for line in _skip_digest([row.verdict for row in rows
                              if row.verdict.outcome == "skipped"]):
        _say(line)

    if carried:
        shown = ", ".join(v.gate for v in carried[:4])
        more = f", +{len(carried) - 4}" if len(carried) > 4 else ""
        # Issue #15, D1: one not current only for a channel nopekit cannot see
        # is counted in its own words, never as "invalidated".
        unseen_n = sum(1 for v in carried if v.gate in stale_gates and v.gate in unseen)
        stale_n = sum(1 for v in carried if v.gate in stale_gates) - unseen_n
        tail = [f"{stale_n} of them invalidated"] if stale_n else []
        tail += [f"{unseen_n} of them with {report.HUMAN['lead'][claims.ClaimCause.UNSEEN]}"
                 ] if unseen_n else []
        _say(f"note: {len(carried)} gate(s) outside this sweep keep their last verdict "
             f"({shown}{more})" + (f" — {', '.join(tail)}" if tail else ""))

    if not view.claims:
        # "ready" on a project that has never stated what must be true is the
        # laundering this whole tool exists to refuse: zero blocking claims
        # out of zero claims is not evidence of anything. Non-zero, so that the
        # exit code says the same thing this line says.
        _say("no claims recorded, so nothing was evaluated — a project with no claims "
             "is not ready. Write the first as claims/C1.json: a statement and an "
             "acceptance")
    elif not blockers:
        # `ready:` only when every required claim reads Checked (GLOSSARY §4);
        # otherwise what stands between the project and it. What slipped through:
        # `ready: no critical claim is blocking` printed while a claim waited
        # for an article and an assumption had no owner.
        _say(report.not_ready_line(view, composed))
        # The note on the next line (`ready_note`, above). What slipped
        # through before it (issue #15, D1): `check` said ready and every
        # other reader, a second later, NOT ready, with nothing to join them.
        if ready_note:
            _say(ready_note)
    else:
        # In severity order (P2.1-D16): what slipped through (P2.0 F-2), record
        # order put a missing tool's `[skip ]` above a crash's row.
        _say(f"BLOCKING — {len(blockers)} critical claim(s) must not be spent against:")
        for claim in report.in_severity(view, composed, [c for c, _ in blockers]):
            found = composed[claim.id]
            _say(_blocking_line(claim, found.status,
                                _blocking_reason(view, claim, found.status,
                                                 stale=stale_reasons, unseen=unseen),
                                errored=found.errored))
    # The rebuild prediction (P2.5a-D16), after the claim rows: one line per
    # article whose design moved — a prediction, never a refusal.
    for found in claims.rebuild(view):
        _say(report.rebuild_line(found))
    return code


# --------------------------------------------------------------------------- #
# round: the end of a round (SPEC 18, 24 — without the hook and the commit)
# --------------------------------------------------------------------------- #
def _round_inputs(root: str, ledger: Ledger, registry: gates.Registry, model: Any,
                  projection: Any, view: Ledger, resolution: verdicts.Resolution, *,
                  model_error: str = "",
                  shown: list | None = None, built: Any = None,
                  traced: derivation.TraceRead | None = None) -> tuple[dict, dict]:
    """``(body, computed_now)``: the round record's content for ``view`` under
    ``resolution`` — `graph.build` over the design an article reads
    (`verdicts.design_of`) and the current design's trace, `graph.tokens` from
    the compositions `status` shows, and amber beside them — and the digests it
    is computed from (the trace's among them, architecture phase 3b). Pure but
    for reading the records, the cache and the trace to digest them; writes
    nothing. ``shown`` is the caller's `_shown_params`, ``traced`` its
    `_trace_for`, when it has them."""
    anchors = resolution.anchors or verdicts.Anchors(root=os.path.abspath(root))
    design = verdicts.design_of(root, projection, model, anchors=anchors,
                                resolution=resolution)
    if traced is None:
        traced = _trace_for(root, model, projection, resolution)
    if shown is None:
        shown = _shown_params(root, ledger, model, model_error, resolution, registry,
                              projection=projection)
    if built is None:
        built = graph.build(view, resolution, registry, projection=projection, design=design,
                            views=shown, bases=_input_bases(root, ledger), trace=traced.trace)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    found = graph.tokens(view, resolution, registry, gate_scores=gate_scores)
    amber = _amber_for(root, view, registry, built, found.claims, traced)
    computed_now = rounds.computed_from(root, design,
                                        trace_digest=derivation.trace_digest(root, traced.key))
    return rounds.body(computed_now, found, built, amber=_amber_record(amber)), computed_now


def _round_state(root: str, ledger: Ledger, model: Any, projection: Any,
                 resolution: verdicts.Resolution, registry: Any, view: Ledger, *,
                 model_error: str = "", shown: list | None = None,
                 traced: derivation.TraceRead | None = None) -> rounds.RoundState:
    """Whether `.nopekit/round.json` is current with the project as it is — for
    `status` and `doctor`, which say so and read nothing else of it: its three
    digests against the project's, and what it records against what `round`
    would write now (`_round_inputs`), so a move the digests do not cover — an
    evaluator's code, its controls, a pack — reads behind, naming the
    resolution (`rounds.RESOLUTION`)."""
    content, computed_now = _round_inputs(root, ledger, registry, model, projection, view,
                                          resolution, model_error=model_error, shown=shown,
                                          traced=traced)
    return rounds.state(root, computed_now, content)


def _round_state_line(found: rounds.RoundState) -> str:
    """The round record's state in words, without `status`'s prefix — `doctor`'s
    row and `status`'s line say the same sentence."""
    said = report.HUMAN["round"]
    number = f"round {found.round}, " if found.round is not None else ""
    if found.state == "absent":
        return said["state_absent"]
    if found.state == "current":
        return said["state_current"].format(round=number)
    if found.state == "behind":
        return said["state_behind"].format(round=number, what=report.round_moved(found.moved))
    if found.state == "edited":
        return said["state_edited"].format(round=number)
    if found.state == "newer":
        return said["state_newer"].format(schema=found.schema)
    return said["state_unreadable"].format(why=found.why or "not JSON")


def _first_line(exc: BaseException) -> str:
    return (str(exc).strip().splitlines() or [""])[0]


#: Seconds the Stop hook waits for the build lock before it says "round not run"
#: (architecture phase 6). `site serve --watch` rebuilds the moment a round
#: writes, and an agent's last `check` may still hold the lock when its turn
#: ends; a round that gave up at once would miss the turn it exists for. Why 60:
#: a site build or a tier-0 check takes seconds, and the hook's whole budget is
#: 300 s (`hooks/hooks.json`), the commit's own `vcs.VCS_WRITE_TIMEOUT_S` 120 of
#: them. *Rejected:* waiting in plain `round` too (a person who types it wants the
#: held lock named now — `RoundNeverBlocks` holds that); no wait (the hook would
#: say "not run" whenever the watcher was mid-build).
ROUND_LOCK_WAIT_S = 60.0
_ROUND_LOCK_POLL_S = 0.5


@contextlib.contextmanager
def _round_locked(root: str, wait_s: float):
    """`_lock(root)`, retried every `_ROUND_LOCK_POLL_S` until ``wait_s`` runs
    out; with ``wait_s`` 0 the first refusal is raised, as `_lock` raises it."""
    lock = _lock(root)
    deadline = time.monotonic() + max(0.0, float(wait_s))
    while True:
        try:
            lock.acquire()
            break
        except NopekitError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_ROUND_LOCK_POLL_S)
    try:
        yield lock
    finally:
        lock.release()


class CommitOutcome(NamedTuple):
    """What `round --commit` did with git (architecture phase 6, SPEC 24 with
    §0.3). ``why``: ``committed``, ``nothing-changed``, ``ignored``,
    ``no-repository``, ``no-identity``, ``no-people``, ``not-listed``,
    ``committer-not-listed`` (``who`` is then the committer), ``in-progress``,
    ``detached``, ``newer-record``, ``unlisted``, ``add-failed``, ``refused``
    or ``timeout``; ``detail`` the operation, git's line or the timeout;
    ``staged`` what the commit holds (or would have); ``not_files``,
    ``too_large`` and ``secret`` what it named instead (`rounds.StagePlan`'s);
    ``earlier`` ``(a, b)`` when rounds a to b were never committed and this
    commit holds them."""

    made: bool
    oid: str | None
    who: str | None
    why: str
    detail: str
    staged: tuple
    not_files: tuple
    too_large: tuple
    secret: tuple
    earlier: tuple | None
    subject: str


def _no_commit(why: str, *, who: str | None = None, detail: str = "", staged: tuple = (),
               plan: rounds.StagePlan | None = None) -> CommitOutcome:
    named = plan or rounds.StagePlan((), (), (), ())
    return CommitOutcome(False, None, who, why, detail, tuple(staged), named.not_files,
                         named.too_large, named.secret, None, "")


class RoundOutcome(NamedTuple):
    """What `_round_run` did: ``not_run`` (why, or ``""``), the round record's
    `rounds.Written`, the record's ``content``, the tier-0 ``check``, the
    ``site``, the resolved ``view`` and its ``composed`` statuses, each board's
    text's stamp (``prose``, `page.stamp_states`' rows), the ``commit`` (a
    `CommitOutcome`, or None without ``--commit``), the ``trace`` sentence, the
    ``summary`` paragraph, and ``trace_state``, `--json`'s ``trace`` object
    (phase 3b): ``{"state", "key", "log"}``, the start's state, else the trace's
    as `_trace_for` read it."""

    not_run: str
    done: Any = None
    content: Any = None
    check: Any = None
    site: Any = None
    view: Any = None
    composed: Any = None
    prose: tuple = ()
    commit: Any = None
    trace: str = ""
    summary: str = ""
    trace_state: Any = None


def _round_start_trace(root: str, done: rounds.Written, *, traced: derivation.TraceRead,
                       view: Ledger, resolution: verdicts.Resolution, registry: Any,
                       built: Any, composed: Mapping[str, Any], model_error: str) -> dict:
    """Start `nopekit model trace` in the background when the round wants it
    (architecture phase 3b, SPEC 39, in phase 6's seam): `derivation.needed` —
    ``trace`` when the current design has no trace (its instructions, its
    choices' values or the data `build()` read moved since the last one: the
    trace's key, wider than `changes.instructions`), ``amber`` when it has one
    and a Checked claim's amber is not current — and only when the model loaded.
    `derivation.start_background` keeps its rules: nothing under
    ``NOPEKIT_TRACE_BACKGROUND=0``, nothing while a live process holds
    `.nopekit/trace.lock`, never again by itself for a key whose last background
    run stopped short (a person runs that one in the foreground), its output
    appended to `.nopekit/out/trace.log`.

    Called after the commit and outside the lock, so the trace can take the lock
    for its snapshot, and a trace still writing `.nopekit/trace/` lands in the
    next round's commit, whole. ``{"state", "key", "log", "why"}``: ``state`` is
    ``""`` when nothing was wanted, else the start's (``amber`` for a started
    amber re-run); `report.round_trace_sentence` words it. Never raises: a
    refusal reads ``failed``, because a round never blocks."""
    info: dict = {"state": "", "key": traced.key[:12] if traced.key else None, "log": None,
                  "why": ""}
    if model_error or traced.state not in ("none", "current"):
        return info
    try:
        found = graph.tokens(view, resolution, registry, composed=composed)
        wanted = derivation.needed(traced, _amber_for(root, view, registry, built,
                                                      found.claims, traced))
    except NopekitError as exc:
        info.update(state="failed", why=_first_line(exc))
        return info
    if wanted:
        state, detail = derivation.start_background(root, round_=done.round, key=traced.key)
        info.update(state=("amber" if wanted == "amber" and state == "started" else state),
                    log=derivation.LOG_REL if state in ("started", "running") else None,
                    why=detail if state == "failed" else "")
    return info


def _round_ignored(root: str) -> bool:
    """Whether the repository ignores the project itself: its project file
    untracked and ignored. What slipped through (review of phase 6): a project
    under a directory its enclosing repository ignores (a dotfiles repository
    in ``$HOME`` with ``*``, a repo's ignored ``scratch/``) never had a change
    listed, and every round said "Nothing to commit: no file in the project's
    paths changed" over files that had. Asked only when nothing is staged.
    *Rejected:* asking about every record directory too (a person's own rule
    over a big scan in ``inputs/`` would then turn every quiet round into a
    message)."""
    return bool(vcs.ignored(root, [f"{store.NOPEKIT_DIR}/{store.PROJECT_NAME}"]))


def _round_commit(root: str, ledger: Ledger, done: rounds.Written,
                  paragraph: str) -> CommitOutcome:
    """Commit the round (SPEC 24 with §0.3): every changed file inside the
    project's directory that git does not ignore, less what `rounds.stage_plan`
    names instead (a directory, a file over the cap, a name that looks like a
    secret), only when `people` lists both its author and its committer, never
    pushed. Every refusal before the staging leaves the index as it was; a
    commit git refuses leaves the round's files staged and says so. A round
    whose claims fail commits all the same: the commit is history, not a
    quality gate."""
    if done.refused == "newer":
        return _no_commit("newer-record")
    if not vcs.is_repo(root):
        return _no_commit("no-repository")
    doing = vcs.operation(root)
    if doing is None:
        return _no_commit("no-repository")
    if doing == "detached":
        return _no_commit("detached")
    if doing:
        return _no_commit("in-progress", detail=doing)
    who = vcs.ident(root)
    committer = vcs.committer_ident(root)
    if who is None or committer is None:
        return _no_commit("no-identity")
    people = list(getattr(ledger.meta, "people", None) or [])
    if not people:
        return _no_commit("no-people", who=who)
    if rounds.listed(people, who) is None:
        return _no_commit("not-listed", who=who)
    # The committer too (review of phase 6): `committer.*` config or
    # `GIT_COMMITTER_*` put an identity `people` never named on a round's
    # commit, and the paragraph named only the author.
    if rounds.listed(people, committer) is None:
        return _no_commit("committer-not-listed", who=committer)
    changed = vcs.changed_paths(root)
    if changed is None:
        return _no_commit("unlisted", who=who)
    plan = rounds.stage_plan(root, changed)
    if not plan.staged:
        if _round_ignored(root):
            return _no_commit("ignored", who=who, plan=plan)
        return _no_commit("nothing-changed", who=who, plan=plan)
    added = vcs.add(root, plan.staged)
    if not added.ok:
        return _no_commit("add-failed", who=who, detail=added.why, staged=plan.staged,
                          plan=plan)
    # A file whose mtime moved and whose bytes did not is staged as nothing and
    # drops out here, so "nothing changed" stays true of a round that moved
    # nothing.
    staged = tuple(sorted(set(vcs.staged_paths(root) or ()) & set(plan.staged)))
    if not staged:
        return _no_commit("nothing-changed", who=who, plan=plan)
    number = done.round
    earlier = None
    if number is not None:
        last = rounds.last_committed_round(vcs.show(root, rounds.ROUND_REL)) or 0
        if number - last >= 2:
            earlier = (last + 1, number - 1)
    subject, body = report.round_commit_message(
        number, _round_shape(done), done.changes, staged, plan.not_files, plan.too_large,
        plan.secret, earlier, paragraph, round_rel=rounds.ROUND_REL)
    made = vcs.commit(root, staged, subject, body)
    if not made.ok:
        why = "timeout" if made.why == "timeout" else "refused"
        detail = str(vcs.VCS_WRITE_TIMEOUT_S) if why == "timeout" else made.why
        return CommitOutcome(False, None, who, why, detail, staged, plan.not_files,
                             plan.too_large, plan.secret, earlier, subject)
    return CommitOutcome(True, made.oid, who, "committed", "", staged, plan.not_files,
                         plan.too_large, plan.secret, earlier, subject)


def _round_run(root: str, *, commit: bool, wait_s: float, now: str) -> RoundOutcome:
    """The round's work (SPEC decisions 18 and 24): a tier-0 check exactly as
    `check --tier 0` runs it (verdicts recorded, the one-time migration
    included), the site rebuilt when `site/` exists, and `.nopekit/round.json`
    written when anything it records moved — then, with ``commit``, the commit
    of the project's files (`_round_commit`), still under the build lock so
    no writer lands between the staging and the commit; then the trace's seam
    (`_round_start_trace`, phase 3b), outside the lock.

    **It never blocks.** Every `NopekitError` becomes ``not_run`` or a reason in
    the paragraph — a held lock, a record that does not read, a model that does
    not load (the check is refused, no site is built — `site build` refuses
    that model too — and the record is still written: a round that cannot build
    the model says so). A pack that does not import writes no record: one
    built over an import error would list every claim it covers as a gap, the
    artefact `site build` refuses to publish.

    The record is computed from `_resolved` with no sweep overlay — what
    `status` shows — after the check and the site, and the site and the record
    share that one resolution."""
    check = {"ran": False, "why": "", "executed": 0, "cached": 0}
    site_info = {"present": site.scaffolded(root),
                 "built": False, "warnings": 0, "why": ""}
    try:
        with _round_locked(root, wait_s):
            ledger = _migrate(root, apply=True, now=now)
            try:
                registry, _ = _registry(root, ledger, strict=True)
            except NopekitError as exc:
                return RoundOutcome(_first_line(exc))
            try:
                ran = _check_run(root, ledger, tier=0, only=None, force=False, record=True,
                                 now=now, on_row=None, quiet=True, registry=registry)
            except NopekitError as exc:
                check["why"] = _first_line(exc)
            else:
                check.update(ran=True,
                             executed=int(ran.result.counts.get("executed", 0)),
                             cached=int(ran.result.counts.get("cached", 0)))
            ledger = _load(root)
            model, projection, model_error = _projection_safe(root, ledger)
            view, resolution = _resolved(root, ledger, registry, projection, model_error,
                                         now=now, model=model)
            # A model that does not load builds no site: `site build` refuses it
            # (`_projection` raises), and a page built here would publish what
            # it refuses. What slipped through (review of phase 3a): `round`
            # built it anyway, "Site built with 1 warning", from the broken
            # model's resolution, its parameter views silent on the failure.
            if site_info["present"] and model_error:
                site_info["why"] = (model_error.strip().splitlines() or [""])[0]
            # One graph for the map and the round record (architecture phase 5),
            # over the one resolution they share.
            shown = _shown_params(root, ledger, model, model_error, resolution, registry,
                                  projection=projection)
            traced = _trace_for(root, model, projection, resolution)
            built = graph.build(view, resolution, registry, projection=projection,
                                design=verdicts.design_of(
                                    root, projection, model,
                                    anchors=resolution.anchors or verdicts.Anchors(
                                        root=os.path.abspath(root)),
                                    resolution=resolution),
                                views=shown, bases=_input_bases(root, ledger),
                                trace=traced.trace)
            if site_info["present"] and not model_error:
                try:
                    summary = _site_build(root, ledger, registry, model, projection, view,
                                          resolution, now=now, built=built, traced=traced)
                except NopekitError as exc:
                    site_info["why"] = _first_line(exc)
                else:
                    site_info.update(built=True, warnings=len(summary.get("warnings") or ()))
            content, _computed = _round_inputs(root, ledger, registry, model, projection,
                                               view, resolution, model_error=model_error,
                                               shown=shown, built=built, traced=traced)
            done = rounds.write(root, content)
            gate_scores = scores.for_registry(registry, root=root, ledger=view,
                                              resolution=resolution)
            composed = claims.compositions(view, registry=registry,
                                           stale_gates=resolution.stale_gates,
                                           unseen_gates=claims.unseen_gates(resolution),
                                           gate_scores=gate_scores)
            text = report.round_paragraph(
                _round_shape(done), done.round, done.changes, view=view, composed=composed,
                check=check, site=site_info, wrote=done.written,
                schema=done.previous.schema, path=rounds.ROUND_REL)
            prose_rows: tuple = ()
            committed = None
            if commit:
                # Board text the results have moved past (architecture phase 5's
                # stamp), named so the person sees which boards to rewrite.
                if os.path.isdir(page.content_dir(root)):
                    prose_rows = tuple(page.stamp_states(
                        root, view, graph.tokens(view, resolution, registry)))
                behind = report.round_prose_sentence(prose_rows)
                committed = _round_commit(root, ledger, done, text + behind)
                text += report.round_commit_sentence(committed) + behind
    except NopekitError as exc:
        return RoundOutcome(_first_line(exc))
    # Architecture phase 3b, in phase 6's seam: after the lock and the commit,
    # so the background trace can take the lock for its snapshot.
    started = _round_start_trace(root, done, traced=traced, view=view, resolution=resolution,
                                 registry=registry, built=built, composed=composed,
                                 model_error=model_error)
    trace = report.round_trace_sentence(started).strip()
    if trace:
        text += " " + trace
    return RoundOutcome("", done, content, check, site_info, view, composed, prose_rows,
                        committed, trace, text,
                        {"state": started["state"] or traced.state, "key": started["key"],
                         "log": started["log"]})


def cmd_round(args: argparse.Namespace) -> int:
    """End a round (SPEC decisions 18 and 24): `_round_run`, then ONE short
    paragraph — what changed since the last round record, the count line,
    readiness as last evaluated, what the check and the site did, with
    `--commit` what the commit did, and (phase 3b) the background trace when one
    was started or is running. `--hook` is Claude Code's Stop hook
    (`_round_hook`).

    **It never blocks.** It is the Stop hook's body, and Claude Code reads a
    hook's exit 2 as "block the turn": every `NopekitError` is said in one line,
    exit 0 — failing claims and outside a project included. Only a traceback (a
    crash) exits 1, and under `--hook` not even that. What `round` writes: what
    `check` writes, what `site build` writes when `site/` exists, the round
    record at most once and only when its bytes change, the index (`main`'s
    `_after`), and with `--commit` one local commit of every file in the
    project's directory that git does not ignore, less what it names instead —
    never a record, never a push. The trace it starts writes only what
    `nopekit model trace` writes, in its own process."""
    if getattr(args, "hook", False):
        return _round_hook(args)
    said = report.HUMAN["round"]
    root = store.find_root(getattr(args, "dir", None))
    if root is None:
        text = said["no_project"]
        if args.json:
            _dump({"round": None, "written": False, "path": None, "summary": text})
        else:
            _say(text)
        return 0
    outcome = _round_run(root, commit=bool(getattr(args, "commit", False)), wait_s=0.0,
                         now=utcnow_iso())
    if outcome.not_run:
        return _round_not_run(args, outcome.not_run)
    done, content = outcome.done, outcome.content
    if args.json:
        changes = done.changes
        found = {
            "round": done.round, "written": done.written,
            "path": rounds.ROUND_REL if done.round is not None else None,
            "previous": {"state": done.previous.state, "round": done.previous.round},
            "changes": {
                "compared": changes.compared, "replaced": changes.replaced,
                "claims": [{"id": f.id, "from": f.before, "to": f.after}
                           for f in changes.claims],
                "requirements": [{"id": f.id, "from": f.before, "to": f.after}
                                 for f in changes.requirements],
                "verdicts": list(changes.verdicts), "instructions": list(changes.instructions),
                "instructions_unrecorded": bool(changes.unrecorded),
                "readiness": ({"from": changes.readiness[0], "to": changes.readiness[1]}
                              if changes.readiness else None),
                "moved": list(changes.moved)},
            "counts": content["counts"], "readiness": content["readiness"],
            "check": outcome.check, "site": outcome.site, "summary": outcome.summary,
            "trace": outcome.trace_state,
        }
        if outcome.commit is not None:
            found["commit"] = _commit_json(outcome.commit)
        _dump(found)
    else:
        _say(outcome.summary)
    return 0


def _commit_json(commit: CommitOutcome) -> dict:
    return {"made": commit.made, "oid": commit.oid, "subject": commit.subject,
            "who": commit.who, "why": commit.why, "detail": commit.detail,
            "staged": list(commit.staged), "not_files": list(commit.not_files),
            "too_large": [{"path": p, "bytes": n} for p, n in commit.too_large],
            "secret": list(commit.secret),
            "earlier": list(commit.earlier) if commit.earlier else None}


#: The most the Stop hook reads of its stdin: the payload is a few hundred
#: bytes (cwd, session id, transcript path); a megabyte is a payload gone wrong.
_HOOK_STDIN_MAX = 1 << 20


def _hook_payload() -> dict:
    """The Stop hook's JSON from stdin, or ``{}`` — empty, not JSON, not an
    object, or a terminal (no hook typed into a terminal)."""
    stream = sys.stdin
    try:
        if stream is None or stream.isatty():
            return {}
    except (AttributeError, ValueError, OSError):
        return {}
    try:
        buffer = getattr(stream, "buffer", None)
        raw = buffer.read(_HOOK_STDIN_MAX) if buffer is not None \
            else stream.read(_HOOK_STDIN_MAX)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw) if raw and raw.strip() else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _hook_root(args: argparse.Namespace, payload: Mapping[str, Any]) -> str | None:
    """The project the hook ends a round in: the first of `-C`, the payload's
    ``cwd`` (Claude Code's, Codex's, and Antigravity's), its ``workspacePaths``
    (Antigravity's), its ``workspace_roots`` (Cursor's), ``$CLAUDE_PROJECT_DIR``,
    ``$CURSOR_PROJECT_DIR`` and the process's cwd that is inside one (walking up,
    as every command does)."""
    agy_roots = payload.get("workspacePaths")
    roots = payload.get("workspace_roots")
    candidates = [getattr(args, "dir", None), payload.get("cwd"),
                  *(agy_roots if isinstance(agy_roots, list) else []),
                  *(roots if isinstance(roots, list) else []),
                  os.environ.get("CLAUDE_PROJECT_DIR"), os.environ.get("CURSOR_PROJECT_DIR")]
    try:
        candidates.append(os.getcwd())
    except OSError:
        pass
    for start in candidates:
        if not isinstance(start, str) or not start.strip() or not os.path.isdir(start):
            continue
        try:
            found = store.find_root(start)
        except (NopekitError, OSError, ValueError):
            continue
        if found is not None:
            return found
    return None


@contextlib.contextmanager
def _quiet_fd(fd: int):
    """Point file descriptor ``fd`` at the null device for the block, then put
    it back: a gate's solver or a commit hook writes to the inherited stdout
    directly, below any `redirect_stdout`, and one stray line there breaks the
    Stop hook's JSON."""
    saved = None
    try:
        saved = os.dup(fd)
        null = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null, fd)
        finally:
            os.close(null)
    except OSError:
        saved = None
    try:
        yield
    finally:
        if saved is not None:
            try:
                os.dup2(saved, fd)
            finally:
                os.close(saved)


def _hook_quiet(outcome: RoundOutcome) -> bool:
    """A round the person need not hear about: the record stood, nothing was
    committed because nothing changed, no board's text is behind, and no trace
    started. A standing misconfiguration (not listed, no people, no identity,
    no repository) is never quiet: it is the one thing the person must know."""
    commit = outcome.commit
    return (not outcome.not_run and outcome.done is not None and not outcome.done.written
            and not outcome.done.refused
            and commit is not None and commit.why == "nothing-changed"
            and not report.round_prose_sentence(outcome.prose) and not outcome.trace)


def _round_hook(args: argparse.Namespace) -> int:
    """The plugin's Stop hook (architecture phase 6, SPEC 24) — Claude Code's
    and Codex's, which share its format, and Cursor's through ``hooks/stop.py
    --cursor``: read the hook's JSON on stdin, find the project (`_hook_root`),
    run `round --commit` with nothing reaching stdout, rebuild the index, and
    print ONE JSON object — ``{"systemMessage": "<the paragraph>"}``, or ``{}``
    outside a project or when nothing happened. Plain stdout from a Stop hook is
    shown to nobody, and a stray line would break the parse — and Codex refuses
    any key outside Claude Code's own set, so the object never grows a host's
    private key.

    Always exit 0, and never ``"decision": "block"``: Claude Code and Codex read
    exit 2 or a block as "continue the turn", and a round that kept the agent
    working would loop. ``stop_hook_active`` changes nothing for the same reason: this
    hook never blocks, so it can never be the reason a turn continues. A crash
    becomes one line of ``systemMessage``."""
    args._index_done = True
    try:
        payload = _hook_payload()
        root = _hook_root(args, payload)
        if root is None:
            message: dict = {}
        else:
            args.dir = root
            with _quiet_fd(1), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                outcome = _round_run(root, commit=True, wait_s=ROUND_LOCK_WAIT_S,
                                     now=utcnow_iso())
                _touch_index(root, quiet=True)
            message = {} if _hook_quiet(outcome) else \
                {"systemMessage": report.round_hook_message(outcome)}
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # noqa: BLE001 — the hook never fails the turn
        message = {"systemMessage": report.round_hook_crash(exc)}
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _round_shape(done: rounds.Written) -> str:
    """Which sentence opens `round`'s paragraph."""
    if done.refused == "newer":
        return "newer"
    if not done.written:
        return "unchanged"
    if done.previous.state == "absent":
        return "first"
    if done.previous.state in ("edited", "unreadable"):
        return "replaced"
    return "written"


def _round_not_run(args: argparse.Namespace, why: str) -> int:
    """`round not run: <why>.`, exit 0 — a round never blocks."""
    text = report.HUMAN["round"]["not_run"].format(why=why.rstrip(".") or "it did not run")
    if args.json:
        _dump({"round": None, "written": False, "path": None, "summary": text})
    else:
        _say(text)
    return 0


def _blocking_line(claim: Claim, status: ClaimStatus, reason: str, *,
                   errored: bool = False) -> str:
    """`[FAIL ] C1 <statement> — <reason>`: one blocking claim, as `check` prints it.

    The tag is `report.status_tag`, the one spelling `status`, `claim list` and the
    readiness report already use. What slipped through (S-69): this line built its
    tag from the first four letters of the status, so the same claim read
    `[fail]` here and `[FAIL ]` in `status`, and a claim with no gate read `[uncl]`
    here and `[gap  ]` there — two vocabularies one screen apart, and a reader who
    had to learn that they meant the same thing. *Rejected:* keeping `_tag`'s
    four-wide field so `check`'s lines align with its verdict lines above them:
    those are GATE outcomes (four states, `Verdict.render`), these are CLAIM
    statuses (ten), and squeezing ten into four is how `uncl` got invented.
    `errored` is the claim's crash mark: its tag is `[SKIP ]`, Failing's tone
    (invariant 2, P2.1).
    """
    return (f"{report.status_tag(status, errored=errored)} {claim.id} "
            f"{report._one(claim.statement)} — {reason}")


def _unseen_in_run(rows: Iterable[verdicts.SweepRow], view: Ledger,
                   composed: Mapping[str, Any]) -> list[str]:
    """The gates of this sweep, in its row order, that settled a required claim
    on a current verdict whose reads went through a channel nopekit cannot see
    — the ones every reader after this run will read Stale (issue #15, D1;
    `claims.unseen_gates` is the same fact read back from the cache). From the
    row's own reads: the run's `Reads` or the served entry's block."""
    cited = {g for cid in claims.required_ids(view) if cid in composed
             for g in composed[cid].cites}
    out = []
    for row in rows:
        reads = row.reads
        channels = (reads.get("opaque") if isinstance(reads, Mapping)
                    else getattr(reads, "opaque", None))
        if row.fresh and channels and row.verdict.gate in cited:
            out.append(row.verdict.gate)
    return out


def _blocking_reason(ledger: Ledger, claim: Claim, status: ClaimStatus, *,
                     stale: Mapping[str, str] | None = None,
                     unseen: Iterable[str] = ()) -> str:
    """The shortest true sentence about why one claim blocks: `report.reason`,
    in full, for the claim composed over `ledger` — the one producer every
    channel's reason comes from (P2.1-D15; `ReasonsAgree` holds this and
    `report._terminal_reason` equal).

    A failing gate's own detail beats any phrasing invented here: it carries the
    measured value and the limit, which is what the reader is about to go and
    change. THE REASON MUST MATCH THE STATUS: several gates can cover one claim,
    and the first non-passing one is not necessarily the one that set it — a
    claim covered by a gate that FAILED and a pack gate that SKIPPED for a
    missing parameter cites the measured fail (`claims.explaining_verdict`'s
    ranking, which `compose` shares). That ranking used to live here, privately,
    and the fix never reached `status` (S-68); and the fallback words were the
    STATUS's, so a crash moved to Skipped alone would have read "its gates could
    not run here (missing tooling)" (P2.0 F-8). `status` must be what `compose`
    says for the claim; the words are `reason`'s.

    `stale` is `{gate: why}` for the gates whose verdict is not current (the
    resolution's). A FAIL whose inputs moved stays FAIL (D-08) and says so —
    `gate : body (invalidated: why)` — and a Stale claim names its moved gate
    with what moved. `unseen` is `claims.unseen_gates` of that resolution.
    """
    stale = dict(stale or {})
    found = claims.compose(claim, ledger.verdicts, stale_gates=set(stale),
                           unseen_gates=set(unseen or ()))
    return report.reason(found, ledger, claim, cut=False, stale_reasons=stale)


def _status_views(view: Ledger, composed: Mapping[str, Any],
                  stale_reasons: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """`{claim id: {key, word, cause, reason, errored}}` — the words beside the
    kept enum map (P2.1-D12), one `report.status_view` per claim."""
    by_id = {claim.id: claim for claim in view.claims}
    return {cid: report.status_view(found, view, by_id[cid], stale_reasons=stale_reasons)
            for cid, found in composed.items()}


def _stale_reasons(resolution: verdicts.Resolution) -> dict[str, str]:
    """`{gate: why}` for every gate the resolution calls not current — the words
    `report.reason` puts after `invalidated:` (`config.bed_xy 220.0 -> 250.0`)."""
    return {gid: (resolution.rows[gid].stale_reason if gid in resolution.rows else "")
            for gid in resolution.stale_gates}


# --------------------------------------------------------------------------- #
# export: the boundary that spends (P2.5b)
# --------------------------------------------------------------------------- #
def _load_generator(root: str, ref: str) -> Callable[..., Any]:
    """The function a milestone's ``generator`` names, loaded as a project gate
    module is (``modelio.load_source_module``, the project root on ``sys.path``
    for the load): the bytes on disk are the bytes that run, and its code
    closure is recorded — the article's code half (P2.5b-D12)."""
    path, name = store.generator_parts(ref)
    full = os.path.join(root, *path.split("/"))
    if not os.path.isfile(full):
        raise NopekitError(f"{path} does not exist")
    salt = short_hash(os.path.abspath(full))
    stem = re.sub(r"\W", "_", os.path.splitext(os.path.basename(full))[0]) or "generator"
    sys.path.insert(0, root)
    try:
        module = modelio.load_source_module(full, name=f"nopekit_generator_{stem}_{salt}",
                                            roots=[root])
    except Exception as exc:                              # noqa: BLE001 - project code
        first = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
        raise NopekitError(f"{path}: {first}") from None
    finally:
        try:
            sys.path.remove(root)
        except ValueError:
            pass
    fn = getattr(module, name, None)
    if not callable(fn):
        raise NopekitError(f"{path} has no function {name}")
    return fn


def _export_list(root: str, ledger: Ledger, *, as_json: bool) -> int:
    """`nopekit export`: every milestone's line, as last evaluated — the cache's
    view, nothing re-run (critique 17 of the P2.5b design: the head says so, and
    `export <m> --dry-run` is the boundary's)."""
    registry, _problems = _registry(root, ledger, strict=False)
    model, projection, model_error = _projection_safe(root, ledger)
    view, resolution = _resolved(root, ledger, registry, projection, model_error,
                                 now=utcnow_iso(), model=model)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    said = report.HUMAN["milestone"]
    declared = list(view.milestones)
    if as_json:
        summary = claims.summarise(view, registry, stale_gates=resolution.stale_gates,
                                   gate_scores=gate_scores)
        _dump({"milestones": summary["milestones"]})
        return 0
    if not declared:
        _say(said["none"])
        return 0
    _say(said["list_head"].format(n=len(declared),
                                  milestones=_plural_word(len(declared), "milestone")))
    for milestone in declared:
        line = report.milestone_line(view, composed, milestone)
        mine = [e for e in view.exports if e.milestone == milestone.id]
        if mine:
            last = mine[-1]
            line += said["last_export"].format(
                article=report.article12(last.article), who=report._one(last.who),
                when=str(last.when)[:10])
        _say(f"  {line}")
    return 0


def _plural_word(n: int, one: str) -> str:
    return one if n == 1 else one + "s"


def _proceed_refusal(name: str, marker: str, isatty: bool) -> str:
    said = report.HUMAN["export"]
    why = (said["proceed_agent"].format(marker=marker) if marker
           else said["proceed_pipe"] if not isatty else "")
    return said["proceed_shell"].format(m=name, why=why)


def cmd_export(args: argparse.Namespace) -> int:
    """`nopekit export [<milestone>] [--dry-run] [--proceed --why TEXT]` — the
    boundary that spends (P2.5b; METHOD rule 4; R-9). One code path for both
    modes (D-15: `--dry-run` is `/ready`), in order:

    0. Refused before anything runs: `--proceed` with `--dry-run`; `--proceed`
       from an agent session or a pipe, or with no `--why` (exit 2). Written:
       no git identity, a legacy project (exit 2); under `--dry-run` each is a
       refusal it says it would make (critique 21 of the design).
    1. Load; the milestone (exit 2 naming the declared ones when absent).
    2. Under the build lock, the re-run: `check --force --only <closure>`'s
       sweep at the top tier (`verdicts.sweep(force=True, max_tier=3)`), every
       evaluator a required claim rests on with its prerequisites and both
       controls; filed as `check --force` files it, except under `--dry-run`.
    3. Judged on the RE-EXECUTED view (`_resolved(sweep=…)`, the view `check`
       builds): *ready* (`claims.unresolved`) and the disagreements (D7).
    4. Only with no refusal — or only unresolved ones and `--proceed`: the
       generator, traced (`verdicts.export_article`), the package built aside,
       and the inputs held: an input the judgment stood on that moved while the
       package was built refuses it (critique 4).
    5. `--dry-run`: print, remove the scratch, exit. Written: the person's
       decision typed (`--proceed`), the package swapped in, the export record
       appended (`store.append_sealed`), sealed and chained.

    Exit 0 written or would write (or the list); 1 refused or would refuse; 2
    a usage or record error. What slipped through without it: one implicit
    spend, so the page said ready whenever nothing stopped `check` (S-60), and
    a forged cache entry was served Checked at the one place it costs money."""
    root = _root(args)
    said = report.HUMAN["export"]
    name = getattr(args, "milestone", None)
    if not name:
        return _export_list(root, _load(root), as_json=args.json)
    dry = bool(args.dry_run)
    proceed = bool(args.proceed)
    environ = dict(os.environ)
    isatty = bool(sys.stdin and sys.stdin.isatty())
    marker = _agent_marker(environ)
    if proceed and dry:
        raise NopekitError(said["proceed_dry"])
    if proceed and (marker or not isatty):
        raise NopekitError(_proceed_refusal(name, marker, isatty))
    if proceed and not str(args.why or "").strip():
        raise NopekitError(said["proceed_why"])
    now = utcnow_iso()
    preconditions: list[milestones.Refusal] = []
    legacy = store.is_legacy(root)
    who = vcs.ident(root)
    if legacy:
        if not dry:
            raise NopekitError(said["legacy"])
        preconditions.append(milestones.Refusal("precondition", "legacy", said["legacy"]))
    if not who:
        if not dry:
            raise NopekitError(said["identity"])
        preconditions.append(milestones.Refusal("precondition", "identity", said["identity"]))
    ledger = _load(root)
    milestone = ledger.milestone(name)
    if milestone is None:
        declared = [m.id for m in ledger.milestones]
        raise NopekitError(said["no_milestone"].format(
            name=name, declared=said["declared"].format(names=", ".join(declared))
            if declared else said["none_declared"]))
    if not dry:
        # The marked ignore lines first (D17): `out/` is ignored before a byte
        # of a package lands in it, on a project migrated before P2.5b too.
        store.ensure_ignore_blocks(root)

    # The scratch is created, and removed, only under the lock: a run refused
    # by the lock never touches it. What slipped through (review of P2.5b,
    # finding 8): the `finally` that removed it wrapped the lock, so a dry run
    # the lock refused deleted the running one's package half way, and that one
    # refused with a false "generator errored".
    with _lock(root):
        scratch = milestones.scratch_dir(root, name, dry)
        try:
            return _export_locked(args, root, ledger, milestone, now=now, dry=dry,
                                  proceed=proceed, who=who, isatty=isatty, marker=marker,
                                  environ=environ, scratch=scratch,
                                  preconditions=preconditions)
        finally:
            if os.path.exists(scratch):
                shutil.rmtree(scratch, ignore_errors=True)


def _export_locked(args: argparse.Namespace, root: str, ledger: Ledger, milestone: Any, *,
                   now: str, dry: bool, proceed: bool, who: str, isatty: bool, marker: str,
                   environ: Mapping[str, str], scratch: str,
                   preconditions: list) -> int:
    said = report.HUMAN["export"]
    name = milestone.id
    records_before = store.records_digest(root)
    registry, _problems = _registry(root, ledger, strict=True)
    model, projection, model_error = _projection_safe(root, ledger)
    before = verdicts.resolve(root, registry, projection, ledger, model_error=model_error,
                              now=now, model=model)
    closure = milestones.closure(ledger, registry, milestone)
    result = None
    if closure and projection is not None:
        ctx = _context(root, ledger, model, projection, int(Tier.EXTERNAL), quiet=True)
        result = verdicts.sweep(root, registry, ctx, projection=projection, ledger=ledger,
                                max_tier=int(Tier.EXTERNAL), only=closure, force=True,
                                record=not dry, now=now)
    view, resolution = _resolved(root, ledger, registry, projection, model_error, now=now,
                                 model=model, sweep=result)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    found = milestones.disagreements(before, result, set(closure)) if result is not None \
        else []
    extra = list(preconditions)
    if closure and projection is None:
        # Nothing could re-run: say why, as a refusal no decision covers
        # (review of P2.5b, finding 11: the boundary said "no evaluator settles
        # a claim" and refused on the cache's statuses, which `--proceed`
        # covers — a spend over evaluators that never ran).
        extra.append(milestones.Refusal("model", "model", said["model_broken"].format(
            n=len(closure), m=name,
            why=report._trunc(report._one(model_error or "no model entry"), 160))))
    judged = milestones.judge(view, composed, milestone, disagreements=found, extra=extra,
                              decided=proceed)
    unresolved_ = [r for r in judged.refusals if r.kind == "unresolved"]

    # 4. the generator and the package — only where the export may write.
    article: dict = {}
    package = None
    carried: dict = {}
    if judged.writes:
        built = _export_build(root, ledger, milestone, view, registry, composed, projection,
                              model, model_error, resolution, scratch, now=now)
        if isinstance(built, milestones.Refusal):
            extra.append(built)
        else:
            article, package, carried = built
            moved = _inputs_moved(root, records_before, registry, projection, ledger, model,
                                  result, article)
            if moved:
                extra.append(milestones.Refusal("package", "inputs", said["package_moved"].format(
                    what=moved, m=name)))
        if not isinstance(built, milestones.Refusal):
            for kind, rel_path in milestones.package_problems(root, name, ledger.exports):
                key = "package_foreign" if kind == "foreign" else "package_edited"
                newest = [e for e in ledger.exports if e.milestone == name]
                extra.append(milestones.Refusal("package", rel_path, said[key].format(
                    m=name, file=rel_path,
                    package=report.article12((newest[-1].package or {}).get("hash", ""))
                    if newest else "")))
        judged = milestones.judge(view, composed, milestone, disagreements=found,
                                  extra=extra, decided=proceed)
        if not judged.writes:
            article, package = {}, None

    lines = _export_lines(view, composed, milestone, result, found, judged,
                          unrunnable=len(closure) if closure and projection is None else 0)
    decision = None
    decided_line = ""
    if judged.writes and proceed:
        if unresolved_:
            groups = report._groups(view, composed, [view.claim(r.subject)
                                                     for r in unresolved_])
            if dry:
                pass
            else:
                answer = _ask(said["proceed_prompt"].format(groups=groups, m=name), lines)
                if answer is None or answer.strip() != name:
                    typed = "nothing" if not (answer or "").strip() else repr(answer.strip())
                    raise NopekitError(said["typed"].format(typed=typed, m=name))
                decision = {"claims": [{"id": r.subject,
                                        "status": str(composed[r.subject].status),
                                        "cause": str(composed[r.subject].cause.value)}
                                       for r in unresolved_],
                            "why": str(args.why)}
                decided_line = said["decided"].format(who=report._one(who), groups=groups,
                                                      why=report._one(args.why))
        else:
            decided_line = said["proceed_nothing"]
    written = False
    if judged.writes and package is not None and not dry:
        channel = (_channel(isatty, environ, name if decision is not None else None, name)
                   if (marker or not isatty or decision is not None) else "interactive")
        entry = _export_entry(view, composed, milestone, result, registry, resolution,
                              article, package, decision, now=now, who=who, channel=channel)
        # The record is appended inside the swap, which takes the new package
        # back out if the append raises (review of P2.5b, finding 9).
        milestones.swap_package(root, name, scratch, record=lambda: store.append_sealed(
            root, "exports", name, "exports", entry))
        written = True

    reasons = "; ".join(r.reason for r in judged.refusals
                        if r.kind not in milestones.COVERED or not (proceed and judged.writes))
    if judged.writes and package is not None:
        args_out = dict(path=f"{store.PACKAGES_NAME}/{name}", article=report.article12(article),
                        package=report.article12(package.hash), n=len(package.files),
                        files=_plural_word(len(package.files), "file"), m=name)
        outcome = said["written" if written else "would_write"].format(**args_out)
    else:
        outcome = said["would_refuse" if dry else "refused"].format(reasons=reasons)
    card = (milestones.test_card(view, composed, milestone, article.get("hash", ""),
                                 view.exports) if article else [])
    if args.json:
        _dump(_export_json(view, composed, milestone, judged, result, found, article, package,
                           decision, dry=dry, written=written, card=card,
                           exports=view.exports))
    else:
        for line in lines:
            _say(line)
        if decided_line:
            _say(decided_line)
        _say(outcome)
        for line in card:
            _say(line)
    return 0 if judged.writes and package is not None else 1


def _ask(prompt: str, rows: Iterable[str]) -> str | None:
    """The go-ahead's prompt, on stderr — after the lines the person reads —
    and the line they typed, or ``None`` at end of input."""
    for row in rows:
        print(row, file=sys.stderr)
    sys.stderr.write(prompt)
    sys.stderr.flush()
    try:
        line = sys.stdin.readline()
    except OSError:
        return None
    return line.rstrip("\r\n") if line else None


def _export_build(root: str, ledger: Ledger, milestone: Any, view: Ledger, registry: Any,
                  composed: Mapping[str, Any], projection: Any, model: Any, model_error: str,
                  resolution: Any, scratch: str, *, now: str) -> Any:
    """Run the generator traced into ``scratch`` and build the package there:
    ``(article, package, carried)``, or the ``generator`` refusal."""
    said = report.HUMAN["export"]
    name = milestone.id
    if os.path.exists(scratch):
        shutil.rmtree(scratch)
    os.makedirs(scratch)
    if projection is None:
        return milestones.Refusal("generator", milestone.generator or name,
                                  said["generator_model"].format(
                                      why=report._trunc(model_error or "no model entry", 120)))
    anchors = verdicts.anchors_for(root, registry, out_dir=store.out_dir(root))
    digests = FileDigests()
    if milestone.generator:
        try:
            fn = _load_generator(root, milestone.generator)
        except NopekitError as exc:
            return milestones.Refusal("generator", milestone.generator,
                                      said["generator_load"].format(why=str(exc)))
    else:
        fn = (lambda ctx: None)
    built = verdicts.export_article(root, projection, fn, out_dir=scratch, anchors=anchors,
                                    digests=digests, model=model, milestone=name, when=now,
                                    resolution=resolution)
    if built.outside:
        return milestones.Refusal("generator", built.outside[0], said["generator_outside"]
                                  .format(path=", ".join(built.outside)))
    if built.error:
        return milestones.Refusal("generator", milestone.generator, said["generator_errored"]
                                  .format(first=report._trunc(built.error, 160)))
    if milestone.generator and not built.written:
        return milestones.Refusal("generator", milestone.generator, said["generator_none"])
    if built.linked:
        # Review of P2.5b (finding 2): a link into the project is no package —
        # a symlink hands the builder whatever the project holds when it is
        # followed, a hard link the bytes the project's next in-place edit makes.
        return milestones.Refusal("generator", built.linked[0], said["generator_linked"]
                                  .format(path=", ".join(built.linked)))
    clashing = [rel_path for rel_path in built.written if rel_path in milestones.SPINE_FILES]
    if clashing:
        return milestones.Refusal("generator", clashing[0], said["generator_outside"].format(
            path=clashing[0]))
    # Rendered as `report --milestone` renders it (V-7): the same parameter
    # view and model error, over the boundary's re-executed view — and as the
    # boundary's: its sentence plain, each result recorded on this article, the
    # test card under the head (review of P2.5b, findings 3 and 16).
    params = _shown_params(root, ledger, model, model_error, resolution, registry,
                           projection=projection)
    card = milestones.test_card(view, composed, milestone, built.article["hash"],
                                view.exports)
    report_md = report.render_markdown(view, registry, stale_gates=resolution.stale_gates,
                                       model_error=model_error, root=root, params=params,
                                       milestone=milestone,
                                       stale_reasons=_stale_reasons(resolution),
                                       boundary=True, article=built.article["hash"],
                                       test_card=card,
                                       unseen_gates=claims.unseen_gates(resolution))
    required = claims.required_ids(view, milestone)
    manifest = {"milestone": name, "revision": built.article.get("revision", ""),
                "records_digest": store.records_digest(root, exclude=("exports",)),
                "spine": verdicts.spine_digest(), "article": built.article["hash"],
                "traced": built.article["traced"],
                "claims": {cid: str(composed[cid].status) for cid in required
                           if cid in composed}}
    package = milestones.build_package(scratch, report_md=report_md, carried=built.params,
                                       manifest=manifest)
    return built.article, package, built.params


def _inputs_moved(root: str, records_before: str, registry: Any, projection: Any,
                  ledger: Ledger, model: Any, result: Any, article: Mapping[str, Any]) -> str:
    """What moved between the judgment and the swap, in words, or ``""``
    (critique 4 of the P2.5b design): the records, the article's read set, or a
    file a re-run evaluator read. Nothing is run: the design is re-read and each
    read set digested now. What it catches: an editor saving a file a required
    evaluator read while a tier-3 re-run took minutes — the package would ship
    bytes no evaluator saw, under a record that said ready."""
    if store.records_digest(root) != records_before:
        return "the records"
    try:
        model_now, projection_now, _error = _projection_safe(root, ledger)
    except NopekitError as exc:
        return str(exc)
    anchors = verdicts.anchors_for(root, registry, out_dir=store.out_dir(root))
    here = verdicts._Now(root, projection_now, ledger, anchors=anchors, digests=FileDigests(),
                         model=model_now)
    state, moved = verdicts._article_moves(article, here)
    if state != "current":
        return verdicts._stale_text(moved) if moved else "the article's design"
    pairs = {spec.id: (spec, fn) for spec, fn in registry.pairs()} \
        if registry is not None else {}
    for row in getattr(result, "rows", None) or ():
        if not row.executed or not row.rho or row.reads is None:
            continue
        gid = row.verdict.gate
        reads = row.reads.to_dict() if hasattr(row.reads, "to_dict") else dict(row.reads)
        now_reads, _why = verdicts._reads_now(reads, here)
        if now_reads is None or gid not in pairs:
            continue
        spec, fn = pairs[gid]
        rho_now = verdicts.rho(gid, here.spine, verdicts.code_digest(spec, fn, anchors=anchors),
                               now_reads)
        if rho_now != row.rho:
            return f"what {gid} read"
    return ""


def _export_lines(view: Ledger, composed: Mapping[str, Any], milestone: Any, result: Any,
                  found: list, judged: Any, *, unrunnable: int = 0) -> list[str]:
    """`export <m>`'s lines up to its outcome (P2.5b §2.2), every word
    `report.HUMAN`'s. ``unrunnable``: the evaluators the milestone requires that
    could not run because the model does not load — said apart from "none
    settles a claim" (review of P2.5b, finding 11)."""
    said = report.HUMAN["export"]
    name = milestone.id
    lines = [said["head"].format(name=name, description=report._one(milestone.description))
             if milestone.description else name]
    lines.append(report.milestone_line(view, composed, milestone))
    for claim in report.in_severity(view, composed, judged.found.unresolved):
        status = composed[claim.id]
        lines.append(f"{report.status_tag(status.status, errored=status.errored)} {claim.id} "
                     f"{report._one(claim.statement)} — "
                     f"{report.reason(status, view, claim, stale_reasons=None)}")
    requires = set(claims.required_ids(view, milestone))
    others = [c for c in view.claims if c.id not in requires and c.id in composed
              and composed[c.id].status not in (ClaimStatus.PASS, ClaimStatus.VERIFIED)]
    if others:
        lines.append(said["not_required"].format(m=name,
                                                 groups=report._groups(view, composed, others)))
    rows = list(getattr(result, "rows", None) or ())
    if rows:
        how = (said["differ"].format(k=len(found), differs="differs" if len(found) == 1
                                     else "differ")
               if found else said["as_recorded"])
        lines.append(said["rerun"].format(n=len(rows),
                                          evaluators=_plural_word(len(rows), "evaluator"),
                                          tier=int(Tier.EXTERNAL), how=how))
    elif unrunnable:
        lines.append(said["rerun_model"].format(
            n=unrunnable, evaluators=_plural_word(unrunnable, "evaluator"), m=name))
    else:
        lines.append(said["rerun_none"].format(m=name))
    lines += [found_.line for found_ in found]
    lines.append(report._verdict_sentence(view, composed, None, stale=False, markdown=False,
                                          milestone=milestone, boundary=True))
    lines.append(report.limits_line(view))
    return lines


def _rerun_rows(result: Any, found: list) -> list[dict]:
    differing = {d.gate for d in found}
    out = []
    for row in getattr(result, "rows", None) or ():
        verdict = row.verdict
        admission = row.admission
        out.append({"gate": verdict.gate, "rho": row.rho, "outcome": verdict.outcome,
                    "out8": verdicts.out8(verdict) if verdict.outcome in ("pass", "fail")
                    else "",
                    "qualified": bool(admission is not None
                                      and admission.state in ("admitted", "pending")),
                    "agrees": verdict.gate not in differing, "executed": bool(row.executed),
                    "cached": bool(row.cached),
                    "control_executed": bool(admission is not None and admission.executed),
                    "tier": int(getattr(result, "max_tier", 0))})
    return out


def _export_entry(view: Ledger, composed: Mapping[str, Any], milestone: Any, result: Any,
                  registry: Any, resolution: Any, article: dict, package: Any,
                  decision: Any, *, now: str, who: str, channel: str) -> dict:
    """The export record's entry (P2.5b-D9, D26): what was required, what each
    claim read and whether it was re-run, what was re-run, what counted on the
    article's inputs, the article, the package and the decision."""
    reran = {row.verdict.gate for row in getattr(result, "rows", None) or () if row.executed}
    rows = []
    pairs = dict((spec.id, (spec, fn)) for spec, fn in registry.pairs()) \
        if registry is not None else {}
    for row in getattr(result, "rows", None) or ():
        verdict = row.verdict
        spec_fn = pairs.get(verdict.gate)
        code = (verdicts.code_digest(spec_fn[0], spec_fn[1], anchors=resolution.anchors).digest
                if spec_fn is not None else "")
        rows.append({"gate": verdict.gate, "rho": row.rho,
                     "out8": verdicts.out8(verdict) if verdict.outcome in ("pass", "fail")
                     else "", "code": code, "outcome": verdict.outcome,
                     "qualified": bool(row.admission is not None
                                       and row.admission.state in ("admitted", "pending"))})
    claim_rows = {}
    for claim in view.claims:
        found = composed.get(claim.id)
        if found is None:
            continue
        gates_ = list(claim.gates or ())
        claim_rows[claim.id] = {"status": str(found.status), "cause": str(found.cause.value),
                                "reran": bool(gates_) and all(g in reran for g in gates_)}
    return {"milestone": milestone.id, "when": now, "who": who, "channel": channel,
            "revision": article.get("revision", ""), "dirty": bool(article.get("dirty")),
            "requires": list(milestone.requires), "claims": claim_rows, "reran": rows,
            "counted": milestones.counted_on(view, composed, milestone, registry, resolution),
            "article": article,
            "package": {"hash": package.hash, "files": dict(package.files),
                        "manifest": package.manifest},
            "proceed": decision}


def _export_json(view: Ledger, composed: Mapping[str, Any], milestone: Any, judged: Any,
                 result: Any, found: list, article: dict, package: Any, decision: Any, *,
                 dry: bool, written: bool, card: list, exports: Iterable[Any]) -> dict:
    """`export <m> --json` (P2.5b §2.6): additive, keys not a channel."""
    requires = claims.required_ids(view, milestone)
    unresolved_ = judged.found.unresolved
    requires_set = set(requires)
    test = []
    for claim in view.claims:
        if any(line.startswith(f"  {claim.id} ") for line in card):
            test.append({"id": claim.id, "test": claim.note or claim.acceptance.render(),
                         "latency": report.latency_words(claim, exports)})
    return {
        "milestone": milestone.id, "description": milestone.description, "dry_run": dry,
        "ready": judged.ready, "required": requires,
        "checked": [c.id for c in judged.found.required if c not in unresolved_],
        "unresolved": [{"id": c.id, "status": str(composed[c.id].status),
                        "cause": str(composed[c.id].cause.value),
                        "reason": report.reason(composed[c.id], view, c, full=True)}
                       for c in unresolved_],
        "missing": list(judged.found.missing),
        "not_required": [{"id": c.id, "status": str(composed[c.id].status),
                          "cause": str(composed[c.id].cause.value)}
                         for c in view.claims if c.id not in requires_set and c.id in composed
                         and composed[c.id].status not in (ClaimStatus.PASS,
                                                           ClaimStatus.VERIFIED)],
        "reran": _rerun_rows(result, found),
        "refusals": [r.to_dict() for r in judged.refusals],
        "proceed": decision,
        "article": {"hash": article["hash"], "traced": article["traced"]} if article else None,
        "package": ({"hash": package.hash, "files": len(package.files)}
                    if package is not None else None),
        "written": written,
        "test_card": test,
    }






# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #
def _common() -> argparse.ArgumentParser:
    """Flags every subcommand carries: `--json` and a repeat of `-C/--dir`.

    `-C` is repeated on the subparsers so both `nopekit -C proj check` and
    `nopekit check -C proj` work — people type both. `default=SUPPRESS` is what
    makes that safe: without it the subparser would write its own `None` over the
    value the top-level parser already stored, and `nopekit -C proj check` would
    silently run against the current directory instead.
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-C", "--dir", metavar="DIR", default=argparse.SUPPRESS,
                        help="run against this project directory instead of the cwd")
    common.add_argument("--json", action="store_true",
                        help="machine-readable output; nothing else goes to stdout")
    return common


def _junit_flag(parser: argparse.ArgumentParser, what: str) -> None:
    """`--junit [PATH]`, the same on `check` and `gate selftest`.

    `nargs="?"` with the default as `const`, so a bare `--junit` writes
    `report.JUNIT_DEFAULT` under the project. A PATH must end in `.xml`
    (`_junit_arg`), which is what stops the optional value swallowing a gate id.
    """
    parser.add_argument("--junit", nargs="?", const=_JUNIT_DEFAULT, default=None,
                        metavar="PATH",
                        help=f"also write {what} as JUnit XML (default "
                             f"{report.JUNIT_DEFAULT}; a PATH must end in .xml)")


# --------------------------------------------------------------------------- #
# Submodule re-exports (split out of cli.py for readability; kept on cli.*)
# --------------------------------------------------------------------------- #
from ._cli_records import (  # noqa: E402, F401
    AGENT_MARKERS,
    REFUSED_FLAGS,
    _ERROR_KINDS,
    _NOT_RUN,
    _PROPOSE_MOVED,
    _PROPOSE_TAIL,
    _PROPOSE_UNWATCHED_DIRS,
    _PROPOSE_UNWATCHED_FILES,
    _RETURNS_IF,
    _RejectedFlag,
    _RejectionPart,
    _SESSION_ID_MAX,
    _SESSION_ID_VARS,
    _act,
    _agent_marker,
    _attribution_entry,
    _bare,
    _channel,
    _confirm,
    _design_values,
    _evidence,
    _exported_article,
    _gate_row,
    _held_why,
    _input_bytes,
    _isolation_notes,
    _last_selftest,
    _load_failure_banner,
    _measured_outcome,
    _not_text,
    _not_yet_token,
    _pack_line,
    _pack_row,
    _pack_targets,
    _packs_under,
    _project_files,
    _qualification_rows,
    _qualification_view,
    _read_back,
    _refuse_dangling_rejections,
    _rejection_items,
    _result_entry,
    _say_empty,
    _selftest_code,
    _selftest_line,
    _selftest_one,
    _selftest_packs,
    _selftest_summary,
    _unmatched_grounds,
    _with_banner,
    cmd_ask,
    cmd_claim_list,
    cmd_claim_physical,
    cmd_claim_show,
    cmd_decide,
    cmd_extract,
    cmd_gap,
    cmd_gate_list,
    cmd_gate_selftest,
    cmd_gate_show,
    cmd_ingest,
    cmd_inputs,
    cmd_prefer,
    cmd_propose,
    cmd_report,
    cmd_why,
)
from ._cli_packs import (  # noqa: E402, F401
    _round_label,
    cmd_model,
    cmd_model_trace,
    cmd_packs_add,
    cmd_packs_list,
    cmd_packs_show,
    cmd_packs_skills,
    cmd_packs_validate,
)
from ._cli_site import (  # noqa: E402, F401
    SERVE_DETACH_UNSUPPORTED,
    SERVE_LOCK_REL,
    SERVE_LOCK_WAIT_S,
    SERVE_LOG_REL,
    SERVE_STATE_REL,
    Served,
    _clear_serve_state,
    _fetch_vendor_file,
    _hold_serve_lock,
    _load_viewgens,
    _lock_taken,
    _lock_words,
    _project_name,
    _serve_detach,
    _serve_json,
    _serve_lease,
    _serve_lease_loop,
    _serve_line,
    _serve_lock_held,
    _serve_log_tail,
    _serve_path,
    _serve_record,
    _serve_said,
    _serve_settled,
    _serve_state,
    _serve_stop,
    _serve_stopped,
    _serve_words,
    _session_leader,
    _site_brief,
    _site_build,
    _site_judgement,
    _site_line,
    _site_state,
    _vendor_words,
    _view_registry,
    _watch_loop,
    _watch_rebuild,
    _write_serve_state,
    cmd_site_badge,
    cmd_site_build,
    cmd_site_init,
    cmd_site_serve,
    cmd_site_stamp,
    cmd_site_status,
    cmd_site_vendor,
)
from ._cli_doctor import (  # noqa: E402, F401
    DOCTOR_SEAL_TIER,
    _BLOCKS,
    _DOCTOR_SHOWN,
    _ENV_NAMES,
    _LEFTOVER_RUNS,
    _MEMO_CONTAINERS,
    _MEMO_WRITES,
    _NOTE_ROWS,
    _SEAL_LEFT_OUT,
    _TWO_CONTROLS,
    _TWO_OUTCOMES,
    _amber_line,
    _bound_at_module,
    _cache_notes,
    _check,
    _doctor_basis_rows,
    _doctor_cache_rows,
    _doctor_decision_rows,
    _doctor_finish,
    _doctor_graph_rows,
    _doctor_groups_row,
    _doctor_hook_row,
    _doctor_milestone_rows,
    _doctor_people_row,
    _doctor_qualification_rows,
    _doctor_readme_row,
    _doctor_records_rows,
    _doctor_requirement_rows,
    _doctor_results_rows,
    _doctor_round_row,
    _doctor_seal_row,
    _doctor_tags_row,
    _doctor_tier,
    _doctor_trace_row,
    _doctor_visual_row,
    _dynamic_imports,
    _env_hits,
    _env_reads,
    _first_sentence,
    _gate_imports,
    _hits_by_file,
    _is_container,
    _ledger_problems,
    _listed,
    _memo_hits,
    _memo_reads,
    _module_level,
    _outside_functions,
    _parse,
    _reached_imports,
    _record_problems,
    _recorded_seal,
    _seen_reads_moved,
    _selftest_sources,
    _source_files,
    _tag_carriers,
    _tag_lines,
    _tagged_row,
    _top_names,
    _trace_lines,
    _two_control_notes,
    _two_outcome_notes,
    _undeclared_imports,
    _written_into,
    cmd_doctor,
)
from ._cli_eddy import (  # noqa: E402, F401
    HOOK_MARK,
    HOOK_NAME,
    HookState,
    MARKS_REL,
    MARKS_VALUES,
    _HOOK_SAID,
    _candidate_message,
    _hook_install,
    _hook_script,
    _hook_state,
    _hook_text,
    _linter,
    _parse_interview_item,
    _validate_label,
    cmd_candidate,
    cmd_coverage_check,
    cmd_coverage_list,
    cmd_coverage_record,
    cmd_hook,
    cmd_interview_confirm,
    cmd_interview_draft,
    cmd_mark,
    cmd_validate,
)

def build_parser() -> argparse.ArgumentParser:
    """The whole command surface.

    Every help string is written for someone who has not read the docs, because
    `--help` is where most people meet this tool. Where a command's *point* is
    non-obvious — `ask`, `gap`, `gate selftest` — the help says what it is for
    rather than what it does.
    """
    common = _common()
    parser = argparse.ArgumentParser(
        prog="nopekit",
        description="Claims, gates, packs and an honest readiness report.",
        epilog="`nopekit doctor` is the first thing to run when something is confusing.",
    )
    parser.add_argument("--version", action="version", version=f"nopekit {__version__}")
    parser.add_argument("-C", "--dir", metavar="DIR", default=None,
                        help="run against this project directory instead of the cwd")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # -- init ------------------------------------------------------------- #
    p = sub.add_parser("init", parents=[common], help="create the project layout")
    p.add_argument("--name", default="", help="project name (default: directory name)")
    p.add_argument("--summary", default="", help="one line: what is being built")
    p.add_argument("--revision", default="v0.1")
    p.add_argument("--model", default="", help="model entry, e.g. model/bracket.py")
    p.add_argument("--pack", action="append", default=[], help="pack to install (repeatable)")
    p.add_argument("--no-git", action="store_true",
                   help="start no git repository here (rounds make no commit outside one)")
    p.add_argument("--score-bar", type=int, default=scores.DEFAULT_SCORE_BAR,
                   help="minimum falsifier score (0..100) for a passing check to settle a claim "
                        f"(default {scores.DEFAULT_SCORE_BAR}; 0 disables weighing)")
    p.set_defaults(func=cmd_init)

    # -- status ----------------------------------------------------------- #
    p = sub.add_parser("status", parents=[common],
                       help="where this project is, in one screen")
    p.set_defaults(func=cmd_status)

    # -- check ------------------------------------------------------------ #
    p = sub.add_parser("check", parents=[common],
                       help="run the gates; exits 1 while anything critical is unproven")
    p.add_argument("--tier", type=int, default=0,
                   help="cost ceiling: 0 instant (default), 1 build, 2 solve, 3 external")
    p.add_argument("--only", action="append", metavar="GATE",
                   help="gate id, pack name or glob (repeatable); runs it above its tier "
                        "too, with its prerequisites")
    p.add_argument("--force", action="store_true",
                   help="re-run every selected gate and its control, ignoring the "
                        "verdict cache (what CI runs: a cache is re-proven, not trusted)")
    p.add_argument("--no-record", action="store_true",
                   help="a dry sweep: write nothing under .nopekit/ except gate scratch "
                        "in out/ — no cache or control entry, obs, last_check.json or "
                        "index; a legacy ledger migrates in memory only")
    _junit_flag(p, "this run")
    p.set_defaults(func=cmd_check)

    # -- round (architecture phase 3a; the commit and the hook, phase 6) ---- #
    said = report.HUMAN["round"]
    round_help = said["help"].format(path=rounds.ROUND_REL)
    p = sub.add_parser("round", parents=[common], help=round_help, description=round_help)
    p.add_argument("--commit", action="store_true", help=said["commit_help"])
    p.add_argument("--hook", action="store_true", help=said["hook_help"])
    p.set_defaults(func=cmd_round)

    # -- ask -------------------------------------------------------------- #
    p = sub.add_parser("ask", parents=[common],
                       help="what evidence to request from the human, in priority order")
    p.add_argument("--kind", choices=[k.value for k in ArtifactKind],
                   help="all prompts for one artifact kind instead of the priority list")
    p.add_argument("--about", default="",
                   help="what the project is, to bias the ordering (default: meta.summary)")
    p.add_argument("--limit", type=int, default=6,
                   help="how many to ask for at once (default 6: what a person answers)")
    p.set_defaults(func=cmd_ask)

    # -- ingest / inputs / extract ---------------------------------------- #
    p = sub.add_parser("ingest", parents=[common],
                       help="take files (or URLs) into the project as evidence")
    p.add_argument("paths", nargs="+")
    p.add_argument("--kind", choices=[k.value for k in ArtifactKind],
                   help="override the guess made from extension and directory")
    p.add_argument("--desc", default="", help="what it shows — worth the sentence")
    p.add_argument("--licence", default="", help="provenance: ingested media gets redistributed")
    p.add_argument("--note", default="")
    p.add_argument("--no-copy", action="store_true",
                   help="register in place instead of copying into inputs/")
    p.add_argument("--proposer", default=None, metavar="ID",
                   help=report.HUMAN["propose"]["proposer_help"])
    p.set_defaults(func=cmd_ingest)

    said_propose = report.HUMAN["propose"]
    p = sub.add_parser("propose", parents=[common], help=said_propose["help"],
                       description=said_propose["help"])
    p.add_argument("--kind", choices=[k.value for k in ArtifactKind],
                   help=said_propose["kind_help"])
    p.add_argument("--desc", default="", help=said_propose["desc_help"])
    p.add_argument("--timeout", type=float, default=600.0, metavar="S",
                   help=said_propose["timeout_help"])
    p.add_argument("id", nargs="?", default=None)
    # `*`, never `REMAINDER`: nopekit's own flags after the id stay nopekit's
    # (review of phase 2), and a flag of the script's goes after `--`.
    p.add_argument("args", nargs="*", metavar="ARG", help=said_propose["args_help"])
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("inputs", parents=[common], help="list ingested evidence")
    p.add_argument("--unextracted", action="store_true",
                   help="only the artifacts nobody has read anything out of")
    p.add_argument("--kind", choices=[k.value for k in ArtifactKind])
    p.set_defaults(func=cmd_inputs)

    p = sub.add_parser("extract", parents=[common],
                       help="record what was read out of an artifact, and what it grounds")
    p.add_argument("artifact", help="artifact id from `nopekit inputs`")
    p.add_argument("--what", required=True, help='e.g. "hull beam at midship reads 148 mm"')
    p.add_argument("--grounds", action="append", default=[],
                   help="param names / claim ids this supports (comma-separated or repeated)")
    p.add_argument("--confidence", default="stated",
                   choices=["measured", "scaled", "stated", "inferred"])
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_extract)

    # -- claim ------------------------------------------------------------ #
    # No `claim add` and no `claim edit` (PLAN A-8): a claim is the file
    # `claims/<id>.json`, written and edited as one.
    claim = sub.add_parser("claim", help="list and show claims, and record a physical result "
                                         "(a claim itself is the file claims/<id>.json)")
    claim_sub = claim.add_subparsers(dest="claim_command", metavar="<sub>")
    claim.set_defaults(func=lambda args: _needs_subcommand(claim))

    p = claim_sub.add_parser("list", parents=[common], help="one line per claim")
    p.add_argument("--status", metavar="STATUS",
                   help="a status by its word, token or value: checked, failing, stale, "
                        "assumed, \"pending build\", gap, skipped, open")
    p.add_argument("--kind", choices=[k.value for k in ClaimKind])
    p.add_argument("--tag", default="")
    p.set_defaults(func=cmd_claim_list)

    p = claim_sub.add_parser("show", parents=[common], help="one claim's whole history")
    p.add_argument("id")
    p.set_defaults(func=cmd_claim_show)

    said = report.HUMAN["signing"]
    p = claim_sub.add_parser("physical", parents=[common], help=said["help"],
                             description=said["help"])
    p.add_argument("id")
    p.add_argument("result", nargs="?", choices=["pass", "fail", "assume"],
                   help=said["act_help"])
    outcome = p.add_mutually_exclusive_group()
    outcome.add_argument("--pass", dest="passed", action="store_const", const=True,
                         help=said["pass_help"])
    outcome.add_argument("--fail", dest="passed", action="store_const", const=False,
                         help=said["fail_help"])
    p.set_defaults(passed=None)
    # Refused flags (REFUSED_FLAGS): parsed so a pasted older command meets its
    # reason, never argparse's bare "unrecognized arguments"; never in --help.
    p.add_argument("--when", default=None, help=argparse.SUPPRESS)
    p.add_argument("--who", default=None, help=argparse.SUPPRESS)
    p.add_argument("--detail", default="", help=said["detail_help"])
    p.add_argument("--evidence", action="append", default=[], help=said["evidence_help"])
    p.add_argument("--measured", type=float, default=None, metavar="VALUE",
                   help=said["measured_help"])
    p.add_argument("--authority", default=None, metavar="NAME", help=said["authority_help"])
    p.add_argument("--article", default=None, metavar="HEX", help=said["article_help"])
    p.set_defaults(func=cmd_claim_physical)

    # -- gap -------------------------------------------------------------- #
    p = sub.add_parser("gap", parents=[common],
                       help="every claim whose mechanism has yet to run — gap, pending "
                            "build, assumed — and, with --propose, packs that might run it")
    p.add_argument("--propose", action="store_true",
                   help="also list installed packs whose vocabulary matches each claim's "
                        "quantity and how")
    p.set_defaults(func=cmd_gap)

    # -- gate ------------------------------------------------------------- #
    gate = sub.add_parser("gate", help="list, inspect and falsify the gates")
    gate_sub = gate.add_subparsers(dest="gate_command", metavar="<sub>")
    gate.set_defaults(func=lambda args: _needs_subcommand(gate))

    p = gate_sub.add_parser("list", parents=[common], help="every registered gate")
    p.add_argument("--tier", type=int, default=None, help="only gates at or below this tier")
    p.add_argument("--full", action="store_true",
                   help="--json: include every gate's description (~4x the output)")
    p.set_defaults(func=cmd_gate_list)

    p = gate_sub.add_parser("show", parents=[common], help="one gate in full")
    p.add_argument("id")
    p.set_defaults(func=cmd_gate_show)

    # Its help in qualification's words, from the one table (P2.3, GLOSSARY §6
    # *fail*): "fails any gate that cannot fail" used the outcome word for two
    # things in one sentence, and "negative control" is a §2 Never-say.
    p = gate_sub.add_parser("selftest", parents=[common],
                            help=report.HUMAN["qualification"]["help"])
    # The positional form exists because `gates.py` prints `nopekit gate
    # selftest <id>` when it refuses a control-less gate, and a command the tool
    # tells you to run has to work as printed.
    p.add_argument("gates", nargs="*", metavar="GATE",
                   help="gate ids, pack names or globs; default is every evaluator")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="pack mode: print every evaluator's line, not only the "
                        "unqualified ones")
    p.add_argument("--only", action="append", metavar="GATE",
                   help="same as the positional form (repeatable)")
    p.add_argument("--tier", type=int, default=None,
                   help="cap the cost; the default runs every tier's control")
    p.add_argument("--no-record", action="store_true",
                   help="run every control but file nothing: no control entry, obs or "
                        "cache under .nopekit/")
    p.add_argument("--pack", action="append", metavar="NAME|DIR",
                   help="pack mode: demonstrate this pack, or every pack in this "
                        "directory (repeatable). Without a project, pack mode runs "
                        "every bundled pack")
    p.add_argument("--user-packs", action="store_true",
                   help="pack mode: also search $NOPEKIT_PACK_PATH and "
                        "~/.nopekit/packs (off, so the machine cannot choose the pack)")
    p.add_argument("--allow-empty", action="store_true",
                   help="exit 0 when no control ran (otherwise that is a failure)")
    _junit_flag(p, "the controls (and, in pack mode, the baselines)")
    p.set_defaults(func=cmd_gate_selftest)

    # -- report / why / decide -------------------------------------------- #
    p = sub.add_parser("report", parents=[common], help="the readiness report")
    p.add_argument("--write", action="store_true",
                   help="write REPORT.md at the project root (an output git ignores)")
    p.add_argument("--milestone", default=None, metavar="NAME",
                   help="the report for one milestone (milestones/<name>.json): what it "
                        "requires, as last evaluated")
    p.set_defaults(func=cmd_report)

    # -- export (P2.5b; D-24: a top-level command the brief names) ---------- #
    said_export = report.HUMAN["export"]
    p = sub.add_parser("export", parents=[common], help=said_export["help"],
                       description=said_export["help"])
    p.add_argument("milestone", nargs="?", default=None, help=said_export["milestone_help"])
    p.add_argument("--dry-run", action="store_true", help=said_export["dry_run_help"])
    p.add_argument("--proceed", action="store_true", help=said_export["proceed_help"])
    p.add_argument("--why", default=None, metavar="TEXT", help=said_export["why_help"])
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("why", parents=[common],
                       help="one param's, claim's, requirement's or decision's full "
                            "history, instead of the whole log")
    p.add_argument("name")
    p.set_defaults(func=cmd_why)

    said_decide = report.HUMAN["decide"]
    p = sub.add_parser("decide", parents=[common],
                       help="record a decision, including what LOST and why")
    p.add_argument("--title", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--rejected", action=_RejectedFlag, dest="rejection_parts",
                   metavar="VALUE|WHY",
                   help='what lost and the concrete reason: "4.0 mm|it deflected 3.75 mm, '
                        '7.5x the limit"; the flags below apply to the --rejected before them')
    p.add_argument("--type", action=_RejectionPart, dest="rejection_parts",
                   metavar="TYPE", help=said_decide["type_help"])
    p.add_argument("--by", action=_RejectionPart, dest="rejection_parts", metavar="NAME",
                   help=said_decide["by_help"])
    p.add_argument("--returns-if", action=_RejectionPart, dest="rejection_parts",
                   metavar="CONDITION", help=said_decide["returns_if_help"])
    p.add_argument("--returns-text", action=_RejectionPart, dest="rejection_parts",
                   metavar="TEXT", help=said_decide["returns_text_help"])
    p.add_argument("--input", action=_RejectionPart, dest="rejection_parts", metavar="ID",
                   help=said_decide["input_help"])
    p.set_defaults(rejection_parts=None)
    p.add_argument("--param", action="append", default=[], help="param names this moved")
    p.add_argument("--claim", action="append", default=[], help="claim ids this moved")
    p.add_argument("--evidence", action="append", default=[])
    p.add_argument("--body", default="", help="long-form markdown")
    p.set_defaults(func=cmd_decide)

    said_prefer = report.HUMAN["prefer"]
    p = sub.add_parser("prefer", parents=[common], help=said_prefer["help"],
                       description=said_prefer["help"])
    p.add_argument("id", metavar="decision")
    p.add_argument("--value", default=None, metavar="VALUE", help=said_prefer["value_help"])
    # Refused flags (REFUSED_FLAGS), as for `claim physical`: parsed so a
    # pasted command meets its reason; never in --help.
    p.add_argument("--when", default=None, help=argparse.SUPPRESS)
    p.add_argument("--who", default=None, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_prefer)

    # -- packs ------------------------------------------------------------ #
    # `pack` is an alias because the extension protocol and `packs.py`'s own
    # messages say `nopekit pack validate`; a documented command must run.
    pack = sub.add_parser("packs", aliases=["pack"],
                          help="discover, read, validate and install packs")
    pack_sub = pack.add_subparsers(dest="packs_command", metavar="<sub>")
    pack.set_defaults(func=cmd_packs_list, json=False, verbose=False)

    p = pack_sub.add_parser("list", parents=[common], help="every discoverable pack")
    p.add_argument("-v", "--verbose", action="store_true", help="also show directory and settles")
    p.set_defaults(func=cmd_packs_list)

    p = pack_sub.add_parser("show", parents=[common], help="a pack's PACK.md (tier 2)")
    p.add_argument("name")
    p.add_argument("--ref", default="", help="a tier-3 reference instead of PACK.md")
    p.set_defaults(func=cmd_packs_show)

    p = pack_sub.add_parser("skills", parents=[common],
                            help="print the live packs' PACK.md and skill files "
                                 "(skills/<name>/SKILL.md) — read them before working in a "
                                 "pack's domain")
    p.add_argument("--pack", action="append", default=[], metavar="NAME",
                   help="this discoverable pack instead of the live ones (repeatable)")
    p.add_argument("--index", action="store_true",
                   help="print a compact index of paths and line counts (including references/) "
                        "instead of full text")
    p.set_defaults(func=cmd_packs_skills)

    p = pack_sub.add_parser("validate", parents=[common],
                            help="the checks CI runs; exit 1 on any problem")
    p.add_argument("name", help="pack name or directory")
    p.set_defaults(func=cmd_packs_validate)

    # No `packs remove` (PLAN A-8): opting out is deleting the name from `packs`
    # in `.nopekit/project.json`.
    p = pack_sub.add_parser("add", parents=[common], help="opt this project into a pack")
    p.add_argument("names", nargs="+")
    p.set_defaults(func=cmd_packs_add)

    # -- model / doctor --------------------------------------------------- #
    # No `--set-entry` (PLAN A-8): the entry is `"model_entry"` in
    # `.nopekit/project.json`, edited as the file it is.
    p = sub.add_parser("model", parents=[common], help="the model, projected")
    p.add_argument("--write", action="store_true", help="write .nopekit/model.json")
    p.add_argument("--entry", default=None, help="project this file instead of the recorded one")
    p.set_defaults(func=cmd_model)
    # Architecture phase 3b: an optional subcommand, so `nopekit model`,
    # `--write` and `--entry` are unchanged.
    model_sub = p.add_subparsers(dest="model_command", metavar="<sub>")
    said = report.HUMAN["trace"]
    # argparse reads a help string as a %-format: the sentence's "-10% and
    # +10%" is escaped here, at the parser, and stays a sentence in HUMAN. (What slipped
    # through phase 3b: `nopekit model --help` crashed, "TypeError: not enough
    # arguments for format string"; tests/test_docs_commands.EveryHelpPrints.)
    t = model_sub.add_parser("trace", parents=[common],
                             help=said["help"].replace("%", "%%"))
    t.add_argument("--choices", action="append", default=None, metavar="A,B",
                   help=said["choices_help"])
    t.add_argument("--workers", type=int, default=None,
                   help=said["workers_help"].format(n=derivation.default_workers()))
    t.add_argument("--timeout", type=float, default=None,
                   help=said["timeout_help"].format(floor=derivation.BUILD_TIMEOUT_FLOOR,
                                                    factor=derivation.TIMEOUT_FACTOR))
    t.add_argument("--from-round", dest="from_round", type=int, default=None,
                   help=argparse.SUPPRESS)
    t.set_defaults(func=cmd_model_trace)
    _unknown_options_first(p)

    # -- site ------------------------------------------------------------- #
    # The site has two jobs and the second one is why it is worth building: it
    # explains the project to someone who did not build it, AND it is a
    # debugging tool — spin the thing, pull it apart, and see the latest gate
    # results anchored to the geometry they are about.
    site_p = sub.add_parser("site", help="build, serve and inspect the project site")
    site_sub = site_p.add_subparsers(dest="site_command", metavar="<sub>")
    site_p.set_defaults(func=lambda args: _needs_subcommand(site_p))

    p = site_sub.add_parser("init", parents=[common],
                            help="scaffold site/ (refuses to clobber index.html)")
    p.add_argument("--force", action="store_true",
                   help="replace the shells too (index.html, engineering/, marketing/, "
                        "technical.html) — your edits to them are not recoverable")
    p.set_defaults(func=cmd_site_init)

    p = site_sub.add_parser("build", parents=[common],
                            help="run the viewgens and write data/ and assets/; runs no gates")
    p.add_argument("--live", action="store_true",
                   help="mark data/build.json live, so a page served by `site serve --watch` "
                        "polls it")
    p.set_defaults(func=cmd_site_build)

    p = site_sub.add_parser("serve", parents=[common],
                            help="serve site/ from the standard library, on loopback")
    p.add_argument("-p", "--port", type=int, default=SERVE_PORT,
                   help=f"port to listen on (default {SERVE_PORT}; 0 picks a free one)")
    p.add_argument("--host", default=SERVE_HOST,
                   help=f"bind address (default {SERVE_HOST} — loopback on purpose)")
    p.add_argument("--no-browser", action="store_true",
                   help="do not open a browser window")
    p.add_argument("--watch", action="store_true",
                   help="rebuild the site when the records, the model, the verdict cache, the "
                        "trace, the groups or site/content change; the page reloads its data")
    p.add_argument("--interval", type=float, default=1.0,
                   help="seconds between polls with --watch (default 1.0, at least 0.2)")
    # The acceptance run after phase 3b: a live site that outlives the shell
    # (and the agent's turn) that started it.
    life = p.add_mutually_exclusive_group()
    life.add_argument("--detach", action="store_true",
                      help="start the server as a process of its own (POSIX), print its URL "
                           "and exit at once; it outlives the shell that started it, opens no "
                           "browser, and logs to .nopekit/out/serve.log. When one runs "
                           "already, print its URL and start nothing")
    life.add_argument("--stop", action="store_true",
                      help="stop the server --detach started for this project")
    life.add_argument("--detached-server", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_site_serve)

    p = site_sub.add_parser("stamp", parents=[common],
                            help="write the as_of stamp into site/content prose: the results "
                                 "its board's claims had when you wrote it")
    which = p.add_mutually_exclusive_group()
    which.add_argument("subject", nargs="?", default=None,
                       help="a board's id, intro, next or story (site/content/<subject>.md)")
    which.add_argument("--all", action="store_true",
                       help="stamp every file in site/content/ that names a board, intro, next "
                            "or story")
    p.set_defaults(func=cmd_site_stamp)

    p = site_sub.add_parser("badge", parents=[common],
                            help="add the Made-with-nopekit block at the bottom of README.md "
                                 "(creating README.md when absent)")
    p.set_defaults(func=cmd_site_badge)

    p = site_sub.add_parser("vendor", parents=[common],
                            help="pull three.js into site/vendor/ so the site works offline")
    p.set_defaults(func=cmd_site_vendor)

    p = site_sub.add_parser("status", parents=[common],
                            help="what is built, how stale it is, what locators dangle")
    p.set_defaults(func=cmd_site_status)

    p = sub.add_parser("doctor", parents=[common],
                       help="environment, model, packs, gates and ledger integrity")
    p.add_argument("--tier", type=int, default=None,
                   help=f"the costliest pack controls the sealed-fixtures row runs against "
                        f"this project's params: {DOCTOR_SEAL_TIER} instant (default), 1 "
                        f"build, 2 solve, 3 external; above it, a control on record at its "
                        f"version is read, not run")
    p.set_defaults(func=cmd_doctor)

    # -- validate (Eddy milestone 0) ---------------------------------------- #
    p = sub.add_parser("validate", parents=[common],
                       help="validate a push the way Eddy's pre-receive hook does: refs, "
                            "trailers, trees, the state file, the object scan; executes "
                            "nothing, writes nothing")
    p.add_argument("repo", help="a bare or non-bare repository (never -C's project walk: a "
                                "bare repository has no .nopekit/project.json and no .git to "
                                "stop at)")
    p.add_argument("ref", nargs="?", help="the full ref, refs/heads/cand/<name>")
    p.add_argument("old", nargs="?", help="the ref's tip before the push, or 0 for a new ref")
    p.add_argument("new", nargs="?", help="the commit pushed, or HEAD")
    p.add_argument("--stdin", action="store_true",
                   help="read pre-receive's \"<old> <new> <ref>\" lines from stdin (the hook's "
                        "form; the accepted: line is withheld)")
    p.add_argument("--objects", metavar="DIR",
                   help="GIT_OBJECT_DIRECTORY as the hook received it: the quarantine")
    p.add_argument("--alternates", default="", metavar="DIRS",
                   help="GIT_ALTERNATE_OBJECT_DIRECTORIES as the hook received it")
    p.add_argument("--by", default="", metavar="LOGIN",
                   help="the signed-in pusher (NOPE_PUSHER); recorded, judged by no rule yet")
    p.set_defaults(func=cmd_validate)

    # -- candidate, hook (standalone lint) ---------------------------------- #
    p = sub.add_parser("candidate", parents=[common],
                       help="make a candidate's commit and move its line only when the "
                            "validator accepts it: the round, the commit with its trailer "
                            "block, `validate`, then the refs")
    p.add_argument("name", nargs="?", help="the candidate's name (Nope-Name), used once on "
                                           "its line; none with --evidence")
    p.add_argument("--line", required=True, metavar="LINE",
                   help="the line it grows: refs/heads/cand/LINE")
    p.add_argument("-m", "--message", required=True, metavar="SUBJECT",
                   help="one line: what changed from the parent candidate and why (text "
                        "after a line break is the body)")
    p.add_argument("--model", required=True, metavar="ID",
                   help="the id of the model that made it (Nope-Model)")
    p.add_argument("--agent", default=receive.AGENTS[0], choices=list(receive.AGENTS),
                   help=f"Nope-Agent (default {receive.AGENTS[0]})")
    p.add_argument("--evidence", action="store_true",
                   help="an evidence commit on the line's latest candidate, in place of a "
                        "new candidate")
    p.add_argument("--schema", type=int, choices=[1, 2], default=None,
                   help="Nope-Schema version (default: 2 on scored/coverage projects, 1 on legacy)")
    p.set_defaults(func=cmd_candidate)

    cov = sub.add_parser("coverage", parents=[common],
                         help="record and check 4-step falsifier escalation ladder coverage")
    cov_sub = cov.add_subparsers(dest="coverage_command", required=True, metavar="<sub>")
    p = cov_sub.add_parser("record", parents=[common],
                           help="write coverage/<claim>.json for one claim")
    p.add_argument("claim", help="claim id (e.g. C1)")
    p.add_argument("--tier", required=True, choices=list(coverage.TIERS),
                   help="ladder tier selected for this claim")
    p.add_argument("--gate", action="append", default=[],
                   help="gate id covering this claim (repeatable)")
    p.add_argument("--bundled", action="append", default=[],
                   help="bundled pack checked: PACK[:yes|no[:reason]] (repeatable)")
    p.add_argument("--github-query", default="",
                   help="step 2: GitHub nopekit-pack search query run")
    p.add_argument("--github-hit", action="append", default=[],
                   help="step 2: candidate repo hit (repeatable)")
    p.add_argument("--github-chosen", default="", help="step 2: chosen GitHub pack repo")
    p.add_argument("--github-reason", default="", help="step 2: why chosen or skipped")
    p.add_argument("--offline", action="store_true",
                   help="step 2: record that no network was available for GitHub search")
    p.add_argument("--oss-query", default="", help="step 3: open-source project search query")
    p.add_argument("--oss-candidate", action="append", default=[],
                   help="step 3: OSS project evaluated (repeatable)")
    p.add_argument("--oss-chosen", default="", help="step 3: chosen OSS project")
    p.add_argument("--oss-reason", default="", help="step 3: why chosen or rejected")
    p.add_argument("--solver-domain", default="", help="step 4: domain solver family checked")
    p.add_argument("--solver-name", action="append", default=[],
                   help="step 4: solver evaluated (repeatable)")
    p.add_argument("--solver-chosen", default="", help="step 4: chosen solver")
    p.add_argument("--solver-reason", default="", help="step 4: why chosen or unavailable")
    p.add_argument("--justification", default="",
                   help="required when --tier from-scratch: why steps 1-4 had no match")
    p.set_defaults(func=cmd_coverage_record)

    p = cov_sub.add_parser("list", parents=[common], help="list coverage records")
    p.set_defaults(func=cmd_coverage_list)

    p = cov_sub.add_parser("check", parents=[common],
                           help="verify every local falsifier has a valid coverage record")
    p.set_defaults(func=cmd_coverage_check)

    iv = sub.add_parser("interview", parents=[common],
                        help="post-manufacture physical interview and falsifier score updates")
    iv_sub = iv.add_subparsers(dest="interview_command", required=True, metavar="<sub>")
    p = iv_sub.add_parser("draft", parents=[common],
                          help="write a post-manufacture interview draft for human confirmation")
    p.add_argument("--article", default="", help="built article hash or revision tag")
    p.add_argument("--summary", default="", help="one-line summary of the physical build")
    p.add_argument("--slug", default="latest", help="draft filename slug (default: latest)")
    p.add_argument("--out", default="", help="explicit output path for the draft JSON")
    p.add_argument("--item", action="append", default=[],
                   help="pre-fill one claim: CLAIM:pass|fail|skipped[:cause[:detail]] (repeatable)")
    p.set_defaults(func=cmd_interview_draft)

    p = iv_sub.add_parser("confirm", parents=[common],
                          help="seal a post-manufacture interview (human terminal only)")
    p.add_argument("file", help="path to the interview draft JSON")
    p.set_defaults(func=cmd_interview_confirm)

    p = sub.add_parser("mark", parents=[common],
                       help="mark a candidate as selected, proposal, not-selected, or clear "
                            "(stored in candidates/marks.json)")
    p.add_argument("name", nargs="?", default="", help="candidate name (omit to list marks)")
    p.add_argument("status", nargs="?", choices=list(MARKS_VALUES), default="",
                   help="mark to record")
    p.set_defaults(func=cmd_mark)

    hook = sub.add_parser("hook", parents=[common],
                          help="the local lint hook: every move of a cand/* ref judged "
                               "before it lands; with no word, where it stands")
    hook_sub = hook.add_subparsers(dest="hook_command", metavar="<sub>")
    hook.set_defaults(func=cmd_hook)
    p = hook_sub.add_parser("install", parents=[common],
                            help="write .git/hooks/reference-transaction (never over a "
                                 "hook that is not nopekit's)")
    p.set_defaults(func=cmd_hook)

    _tag_subparsers(parser)
    return parser


def _unknown_options_first(parser: argparse.ArgumentParser) -> None:
    """Refuse an option ``parser`` does not know by its own name, before its
    optional subcommand reads the option's value as a subcommand. What slipped
    through (architecture phase 3b, when `model` gained `trace`): `nopekit model
    --set-entry model/bracket.py`, the flag A-8 removed, said "invalid choice:
    'model/bracket.py'" and never named the flag."""
    known = parser._option_string_actions
    choices = {name for action in parser._actions
               if isinstance(action, argparse._SubParsersAction) for name in action.choices}
    real = parser.parse_known_args

    def parse_known_args(args=None, namespace=None):
        for arg in list(args or ()):
            if arg in choices:
                break
            if arg.startswith("-") and arg.split("=", 1)[0] not in known:
                parser.error(f"unrecognized arguments: {arg}")
        return real(args, namespace)

    parser.parse_known_args = parse_known_args       # type: ignore[method-assign]


def _tag_subparsers(parser: argparse.ArgumentParser) -> None:
    """Give every subparser a `_parser` default pointing at itself.

    So that `main` can hand a bad flag back to the parser the user was actually
    using. A typo'd flag on `check` (`--tierr 1`) printed the two-line TOP-LEVEL
    usage — `usage: nopekit [-h] [--version] [-C DIR] <command> ...` — which
    lists the subcommands and not one of `check`'s own flags, so the reader
    learns nothing about the flag they got wrong and has to go and type `--help`
    separately.

    argparse fills defaults from the innermost parser last (each subparser parses
    into a fresh namespace that is then copied outward), so `args._parser` ends
    up as the deepest one that matched: `claim show`, not `claim`.

    `_actions` is private, but the alternative is repeating `set_defaults` on
    thirty subparsers, where the thirty-first would be added without it and
    nobody would notice until someone typoed a flag on exactly that command.
    Detection is by duck type — a `choices` that is a dict is a subparsers action
    — so it does not name a private argparse CLASS as well as a private field.
    """
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if not isinstance(choices, dict):
            continue
        for child in choices.values():
            child.set_defaults(_parser=child)
            _tag_subparsers(child)


def _needs_subcommand(parser: argparse.ArgumentParser) -> int:
    """`nopekit claim` with no subcommand: print its help, exit 2.

    Exit 2 rather than 0 because an incomplete command line is a user error, and
    a script that typoed its way here must not read the help text as success.
    """
    parser.print_help(sys.stderr)
    return 2


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    """Parse, dispatch, and turn exceptions into exit codes.

    `NopekitError` is the user's problem and prints as one sentence with no
    traceback; everything else is the spine's problem and keeps its traceback,
    because a bug that prints like a user error gets reported as a user error and
    never gets fixed.

    `BrokenPipeError` is handled rather than raised: `nopekit gate list | head`
    is a normal thing to type, and Python's default behaviour there is a
    confusing "Exception ignored" block at interpreter shutdown. stdout is
    redirected to devnull so the flush at exit has somewhere harmless to go.

    After the command — succeeded or refused, never interrupted — the index is
    rebuilt from the records on a migrated project (`_touch_index`), so the one
    generated file an agent reads first says what the record files say, a hand
    edit made since the last command included. Its exit code is never the
    index's: the rebuild is best-effort.
    """
    parser = build_parser()
    try:
        # `parse_known_args`, then complain via the subparser the user reached.
        # `parse_args` reports an unrecognized flag from the TOP-LEVEL parser, so
        # `nopekit check --tierr 1` printed the list of subcommands instead of
        # the list of `check`'s flags — the one thing the reader needed.
        raw = list(sys.argv[1:] if argv is None else argv)
        args, unknown = parser.parse_known_args(raw)
        if getattr(args, "func", None) is cmd_propose and "--" in raw:
            # `propose <id> [ARG ...] -- [script args]`: what follows the first
            # `--` is the script's whole, and what precedes it is parsed as any
            # command's — argparse alone hands a positional after a flag
            # (`<id> --json -- --json`) to nobody (review of phase 2).
            cut = raw.index("--")
            args, unknown = parser.parse_known_args(raw[:cut])
            args.args = list(getattr(args, "args", None) or []) + raw[cut + 1:]
        if unknown:
            chosen = getattr(args, "_parser", None) or parser
            chosen.error(f"unrecognized arguments: {' '.join(unknown)}")
    except SystemExit as exc:                # --help, --version, or a bad flag
        return int(exc.code or 0)

    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "func", None)
    if handler is None:
        parser.print_help(sys.stderr)
        return 2

    try:
        code = int(handler(args) or 0)
    except NopekitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        _after(args, quiet=True)
        return 2
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 141
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    _after(args)
    return code


if __name__ == "__main__":              # pragma: no cover - `python -m nopekit.cli`
    raise SystemExit(main())
