# SPDX-License-Identifier: Apache-2.0
"""CLI commands: ask, ingest, inputs, extract, propose, claim, gap, gate, report, why, decide, prefer."""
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
               milestones, modelio, packs, page, prose, receive, report, scores, site,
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
from . import cli as _cli


# --------------------------------------------------------------------------- #
# ask / ingest / inputs / extract
# --------------------------------------------------------------------------- #
def cmd_ask(args: argparse.Namespace) -> int:
    """Print what evidence to request from the human, as questions to paste.

    This is the command an agent runs before it starts guessing numbers. The
    ordering and the cap come from `artifacts.requests_by_kind` — kinds with
    nothing at all first, breadth before depth, six by default because that is
    what a person answers in one sitting.

    The output is deliberately plain prose with a number in front: these lines
    get said to a human, and a taxonomy prefix ("sketch: ...") makes them read
    like a form. The bucket each answer lands in is printed after the question,
    for the agent, not for the person being asked.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    if args.kind:
        pairs = [(args.kind, prompt) for prompt in artifacts.prompts_for(args.kind)]
    else:
        pairs = artifacts.requests_by_kind(
            ledger, project_kind=args.about or ledger.meta.summary, limit=args.limit)

    if args.json:
        _cli._dump({
            "requests": [{"kind": kind, "prompt": prompt,
                          "bucket": artifacts.bucket_for(kind)} for kind, prompt in pairs],
            "have": sorted({str(a.kind) for a in ledger.inputs}),
        })
        return 0

    if not pairs:
        _cli._say("nothing to ask for: every artifact kind has enough evidence. "
             "`nopekit inputs --unextracted` for what arrived and was never read.")
        return 0

    _cli._say("ask for these, in this order:")
    for index, (kind, prompt) in enumerate(pairs, start=1):
        bucket = artifacts.bucket_for(kind)
        where = f"  -> inputs/{bucket}/" if bucket else ""
        _cli._say(f" {index}. {prompt}{where}")
    _cli._say("")
    _cli._say("then: nopekit ingest <file> --kind <kind> --desc '<what it shows>'")
    _cli._say("and:  nopekit extract <artifact-id> --what '<what it says>' --grounds <param>")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    """Take one or more real files (or URLs) into the project as evidence.

    Every path is filed, hashed and registered; a `http(s)://` argument is
    registered as a link instead, with no fetch — the spine never touches the
    network.

    The reminder at the end is not filler. Ingesting is the half people do; the
    half they drop is `extract`, and an artifact with no extraction grounds
    nothing, proves nothing, and makes the project *look* evidenced in the file
    listing while not one parameter traces back to it.

    A shim, and a permanent one (spec §3.15): under the lock, with the clock read
    here, it migrates a legacy ledger first, then per path copies the bytes into
    `inputs/<bucket>/` (the payload, not a record) and writes exactly one record,
    `inputs/<id>.json`, pinning the sha256. Bytes already ingested come back as
    their existing record and rewrite nothing.

    `--proposer <id>` records which proposer produced the file, for one the
    agent ran by hand (SPEC 22): refused before the lock when no discoverable
    pack declares it, and set only on a NEW record. It is the agent's word —
    the basis it shows is display only (SPINE_CONTRACT's limits).
    """
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    landed: list[Any] = []
    proposer = getattr(args, "proposer", None) or ""
    found = packs.find_proposer(root, proposer) if proposer else None
    known: list[str] = []

    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        for source in args.paths:
            before = {a.id: a.proposer for a in ledger.inputs}
            if source.startswith(("http://", "https://")):
                artifact = artifacts.ingest_link(
                    root, ledger, source, description=args.desc,
                    kind=args.kind or ArtifactKind.LINK, when=now, proposer=proposer)
            else:
                artifact = artifacts.ingest(
                    root, ledger, source, kind=args.kind, description=args.desc,
                    when=now, copy=not args.no_copy, licence=args.licence,
                    note=args.note, proposer=proposer)
            store.write_record(root, "inputs", artifact)
            landed.append(artifact)
            if proposer and artifact.id in before and before[artifact.id] != proposer:
                said = report.HUMAN["propose"]
                was = (said["ingest_was_none"] if not before[artifact.id] else
                       report.HUMAN["basis"]["proposed_by"].format(
                           id=before[artifact.id],
                           basis=packs.proposer_basis(packs.proposers(root),
                                                      before[artifact.id])))
                known.append(said["ingest_known"].format(
                    where=artifact.path or artifact.url, aid=artifact.id, was=was))

    if args.json:
        _cli._dump({"ingested": [a.to_dict() for a in landed],
               "inputs_hash": artifacts.inputs_hash(ledger)})
        return 0

    for artifact in landed:
        where = artifact.path or artifact.url
        size = f"  {human_bytes(artifact.bytes)}" if artifact.bytes else ""
        by = ""
        if found is not None and artifact.proposer == found.id:
            by = " — " + report.HUMAN["basis"]["proposed_by"].format(id=found.id,
                                                                   basis=found.basis)
        _cli._say(f"{artifact.id:<20} {str(artifact.kind):<12} {where}{size}{by}")
    for line in known:
        _cli._say(line)
    _cli._say(f"{len(landed)} artifact(s) registered. An artifact with no extraction is decoration:")
    for artifact in landed[:3]:
        _cli._say(f"  nopekit extract {artifact.id} --what '<what it tells you>' "
             f"--grounds <param-or-claim>")
    return 0


#: The tail of a proposer's output a refusal quotes: enough to name the
#: exception, never a screen of traceback.
_PROPOSE_TAIL = 3

#: How many moved paths the out-of-directory refusal names before "and N more":
#: enough to see what the proposer touched; `git status` has the rest.
_PROPOSE_MOVED = 8

#: What `_project_files` leaves out, relative to the project: the ignored
#: outputs and scratch of `store`'s two ignore blocks (`.nopekit/out/` holds
#: every proposal directory) and git's own directory. Everything else a
#: proposer could write — records, `model/`, `gates/`, `selftest/`, input
#: payloads, the tracked verdict cache, `site/` — is watched.
_PROPOSE_UNWATCHED_DIRS = frozenset({".git", f"{store.NOPEKIT_DIR}/{store.OUT_NAME}",
                                     f"{store.NOPEKIT_DIR}/{store.CACHE_NAME}",
                                     f"{store.NOPEKIT_DIR}/{store.OBS_NAME}",
                                     f"{store.NOPEKIT_DIR}/export", f"{store.NOPEKIT_DIR}/runs",
                                     store.PACKAGES_NAME})
_PROPOSE_UNWATCHED_FILES = frozenset({f"{store.NOPEKIT_DIR}/{store.LEDGER_NAME}",
                                      f"{store.NOPEKIT_DIR}/{store.LEGACY_LEDGER_NAME}",
                                      store.REPORT_NAME})


def _project_files(root: str) -> dict[str, tuple[int, int]]:
    """Every file under the project but its ignored outputs and scratch, as
    ``{relative path: (size, mtime_ns)}`` — what ``propose`` compares around a
    run. A stat, not a digest: a proposal can run against a project with large
    evidence, and any write moves the mtime. Bytecode is left out (a proposer
    that imports the model writes it beside each module)."""
    found: dict[str, tuple[int, int]] = {}
    for here, dirs, names in os.walk(root):
        rel = os.path.relpath(here, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        dirs[:] = sorted(d for d in dirs if d != "__pycache__"
                         and f"{rel}{d}" not in _PROPOSE_UNWATCHED_DIRS)
        for name in names:
            key = f"{rel}{name}"
            if key in _PROPOSE_UNWATCHED_FILES or name.endswith((".pyc", ".pyo")) \
                    or (key.startswith(f"{store.NOPEKIT_DIR}/")
                        and name.endswith((".tmp", ".lock"))):
                continue
            try:
                st = os.lstat(os.path.join(here, name))
            except OSError:
                continue
            found[key] = (st.st_size, st.st_mtime_ns)
    return found


def cmd_propose(args: argparse.Namespace) -> int:
    """Run a tool a pack ships to propose options or evidence, and record each
    file it wrote as an input (SPEC 22, 25) — a proposal settles nothing.

    With no id, it lists every proposer a discoverable pack declares. With one,
    it runs `python <run> [args]` as a subprocess, outside the lock, with the
    project as its working directory and `$NOPEKIT_PROPOSAL_DIR` a fresh
    directory under `.nopekit/out/propose/` (ignored scratch); then, under the
    lock, ingests every regular file it wrote there, in sorted order, recording
    `proposer` on each NEW input record — `ingest`'s one record per file, and
    nothing else. Refused, recording nothing: a non-zero exit, a run past
    `--timeout`, and a run that wrote anywhere in the project outside its
    directory (`_project_files`, every path named): a proposal settles nothing,
    so a design edit made by one must not land unannounced. What slipped
    through (review of phase 2): the guard was `records_digest`, so a proposer
    that appended to `model/*.py`, `gates/` or the verdict cache was ingested
    and nothing said so. Detected, never undone, as `export` treats a generator;
    a write that puts back a file's size and mtime is past it (SPINE_CONTRACT's
    limits).

    nopekit's own flags are nopekit's wherever they are typed; the script gets
    the plain arguments after the id, and every argument after the first `--`
    (split off in `main`), a flag of its own included — one typed before `--` is
    an unrecognised argument, said aloud. What slipped through (review of phase
    2): the script's arguments were `argparse.REMAINDER`, so `propose <id>
    --json` handed `--json` to the script and printed sentences, and `--timeout
    30` kept 600 s — silently.
    *Rejected:* importing the script in process (a proposer is a stranger's
    code with its own dependencies, and the spine's loader traces what it
    imports — for evaluators); a proposal record (SPEC 22: the options are kept
    or dropped in a decision); refusing nopekit's flag names after the id under
    `REMAINDER` (argparse drops the `--` before handing it over, so `<id> --
    --json` and `<id> --json` arrive alike).
    """
    root = _cli._root(args)
    said = report.HUMAN["propose"]
    if args.id is None:
        found = packs.proposers(root)
        if args.json:
            _cli._dump({"proposers": [dict(p._asdict()) for p in found.values()]})
            return 0
        if not found:
            _cli._say(said["empty"])
            return 0
        for proposer in found.values():
            _cli._say(said["row"].format(id=proposer.id, basis=proposer.basis,
                                    description=proposer.description, pack=proposer.pack))
        _cli._say(said["footer"])
        return 0
    proposer = packs.find_proposer(root, args.id)
    extra = list(args.args or [])
    before = _project_files(root)
    stamp = _cli.utcnow_iso().replace(":", "")
    base = os.path.join(store.out_dir(root), "propose", proposer.id)
    out = os.path.join(base, stamp)
    n = 1
    while os.path.exists(out):
        n += 1
        out = os.path.join(base, f"{stamp}-{n}")
    os.makedirs(out)
    env = {**os.environ, "NOPEKIT_PROPOSAL_DIR": out,
           "NOPEKIT_PROJECT": os.path.abspath(root)}
    try:
        proc = subprocess.run([_cli.sys.executable, proposer.run, *extra], cwd=root,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=args.timeout, env=env)
    except subprocess.TimeoutExpired:
        raise NopekitError(said["timeout"].format(id=proposer.id, t=args.timeout)) from None
    if proc.returncode != 0:
        lines = [line for line in (proc.stderr or proc.stdout or "").splitlines()
                 if line.strip()]
        tail = " / ".join(report._one(line) for line in lines[-_PROPOSE_TAIL:]) or "(nothing)"
        raise NopekitError(said["errored"].format(id=proposer.id, code=proc.returncode,
                                                  tail=tail))
    after = _project_files(root)
    moved = sorted(rel for rel in set(before) | set(after) if before.get(rel) != after.get(rel))
    if moved:
        shown = ", ".join(moved[:_PROPOSE_MOVED])
        if len(moved) > _PROPOSE_MOVED:
            shown += said["outside_more"].format(n=len(moved) - _PROPOSE_MOVED)
        raise NopekitError(said["outside"].format(id=proposer.id, paths=shown))
    files: list[str] = []
    for here, dirs, names in os.walk(out):
        dirs.sort()
        files += [os.path.join(here, name) for name in sorted(names)
                  if os.path.isfile(os.path.join(here, name))
                  and not os.path.islink(os.path.join(here, name))]
    if not files:
        if args.json:
            # The same document a run that wrote files prints: a script that
            # parses `propose --json` must not meet a sentence on a run that
            # succeeded (review of phase 2).
            _cli._dump({"proposer": dict(proposer._asdict()), "ingested": [], "known": []})
            return 0
        _cli._say(said["none"].format(id=proposer.id))
        return 0

    now = _cli.utcnow_iso()
    note = f"nopekit propose {proposer.id} {shlex.join(extra)}".strip()
    landed: list[Any] = []
    known: list[str] = []
    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        for path in files:
            held = {a.id for a in ledger.inputs}
            artifact = artifacts.ingest(
                root, ledger, path, kind=args.kind,
                description=args.desc or said["desc"].format(id=proposer.id),
                when=now, note=note, proposer=proposer.id)
            if artifact.id in held:
                known.append(said["known"].format(where=artifact.path or artifact.url,
                                                  aid=artifact.id))
                continue
            store.write_record(root, "inputs", artifact)
            landed.append(artifact)
    by = report.HUMAN["basis"]["proposed_by"].format(id=proposer.id, basis=proposer.basis)
    if args.json:
        _cli._dump({"proposer": dict(proposer._asdict()),
               "ingested": [a.to_dict() for a in landed], "known": known})
        return 0
    for artifact in landed:
        where = artifact.path or artifact.url
        _cli._say(f"{artifact.id:<20} {str(artifact.kind):<12} {where} — {by}")
    for line in known:
        _cli._say(line)
    _cli._say(said["done"].format(n=len(landed), id=proposer.id, basis=proposer.basis))
    return 0


def _input_bytes(root: str, artifact: Any, digests: FileDigests) -> dict[str, Any]:
    """What an artifact's record says about its bytes, beside what the bytes say
    now: `record` (its file), `sha256` (the digest of the bytes NOW, `None` when
    they are missing), `pinned` (the digest the record pinned at ingest),
    `drift` and `exists` (`None` for a link, which has no bytes) — the keys, and
    the rule, of the index's input rows (`store.build_index`), so `inputs` and
    `.nopekit/ledger.json` never disagree about a file. What slipped through
    before (S-45): evidence was hashed at ingest and never again, and nothing a
    human ran said that tampered bytes had moved."""
    pinned = artifact.sha256 or ""
    facts: dict[str, Any] = {"record": f"{store.INPUTS_NAME}/{artifact.id}.json",
                             "sha256": None, "pinned": pinned, "drift": False,
                             "exists": None}
    if artifact.path:
        path = artifact.path.replace("\\", "/")
        full = path if os.path.isabs(path) else os.path.join(root, *path.split("/"))
        computed = digests.digest(full)
        facts.update(sha256=computed, exists=computed is not None,
                     drift=bool(pinned) and computed is not None and computed != pinned)
    return facts


def cmd_inputs(args: argparse.Namespace) -> int:
    """List ingested evidence; `--unextracted` lists only the decorations.

    The `[!]` marker on an unread artifact is the whole reason this listing
    exists as its own command rather than a line in `status`: a project with
    twelve files and two extractions looks grounded from the outside and is not.

    Each row carries its record (`inputs/<id>.json`), the digest of its bytes
    now against the one pinned at ingest — `DRIFT` when they differ, `MISSING`
    when the bytes are gone (`_input_bytes`) — and what it grounds, from the
    same derived map `why` reads (`artifacts.value_grounding`, S-36). A READ: no lock, no
    record, and the digest cache is consulted, never saved.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    model, _projection_unused, model_error = _cli._projection_safe(root, ledger)
    grounds = artifacts.value_grounding(ledger, _cli._param_views(root, ledger, model, model_error))
    # The listing is about inputs (architecture phase 3a): a value's grounded_by
    # may name an assumption claim's id, which is no input — left out here,
    # shown by `why` and drawn by the graph.
    input_ids = {a.id for a in ledger.inputs}
    claim_ids = {c.id for c in ledger.claims}
    grounds = {target: [aid for aid in ids if aid in input_ids or aid not in claim_ids]
               for target, ids in grounds.items()}
    grounds = {target: ids for target, ids in grounds.items() if ids}
    grounded: dict[str, list[str]] = {}
    for target, ids in grounds.items():
        for aid in ids:
            grounded.setdefault(aid, []).append(target)
    digests = FileDigests(os.path.join(store.nopekit_dir(root), store.CACHE_NAME,
                                       store._DIGESTS_NAME))
    rows = artifacts.unextracted(ledger) if args.unextracted else list(ledger.inputs)
    if args.kind:
        rows = [a for a in rows if str(a.kind) == args.kind]
    facts = {a.id: _input_bytes(root, a, digests) for a in rows}

    # SPEC 38: an input's basis is its proposer's, looked up — never stated.
    bases = _cli._input_bases(root, ledger)
    if args.json:
        _cli._dump({"inputs": [dict(a.to_dict(), **facts[a.id], grounds=grounded.get(a.id, []),
                               basis=bases.get(a.id, ""))
                          for a in rows],
               "total": len(ledger.inputs),
               "unextracted": len(artifacts.unextracted(ledger)),
               "grounding": grounds})
        return 0

    if not rows:
        _cli._say("no ingested artifacts match" if ledger.inputs
             else "no evidence ingested yet — `nopekit ask` for what to request")
        return 0

    for artifact in rows:
        mark = "   " if artifact.extractions else "[!]"
        where = artifact.path or artifact.url
        note = (f"{len(artifact.extractions)} extraction(s)" if artifact.extractions
                else "NEVER READ")
        targets = grounded.get(artifact.id, [])
        if targets:
            note += f" — grounds {', '.join(targets)}"
        row = facts[artifact.id]
        if row["exists"] is False:
            note += f" — MISSING: {row['record']} names bytes that are not there"
        elif row["drift"]:
            note += (f" — DRIFT: changed since it was ingested (pinned "
                     f"{row['pinned'][:12]}, now {row['sha256'][:12]})")
        if artifact.proposer:
            note += " — " + report.HUMAN["basis"]["proposed_by"].format(
                id=artifact.proposer, basis=bases.get(artifact.id) or "undeclared")
        _cli._say(f"{mark} {artifact.id:<20} {str(artifact.kind):<12} {where:<40} {note}")
    unread = [a for a in rows if not a.extractions]
    if unread:
        _cli._say(f"{len(unread)} artifact(s) nobody read anything out of. Evidence nobody "
             f"extracted from is decoration.")
    return 0


def _unmatched_grounds(root: str, ledger: Ledger, names: Iterable[str]) -> tuple[list[str], str]:
    """`(names, model_error)`: the grounds that name no claim, no parameter record
    and no parameter the model defines. Only for a warning — grounding is derived
    from the extraction on read (`artifacts.grounding`), so a name that matches
    nothing today links the moment the model or a claim gains it."""
    known = {claim.id for claim in ledger.claims} | {param.name for param in ledger.params}
    model, _, model_error = _cli._projection_safe(root, ledger)
    if model is not None:
        known |= {param.name for param in model.params}
    return [name for name in names if name not in known], model_error


def cmd_extract(args: argparse.Namespace) -> int:
    """Record what was actually read out of an artifact, and what that grounds.

    This is the step that converts a photograph into provenance: after it,
    `nopekit why <param>` can answer "what is this number standing on?" with a
    file, a sentence and a confidence, instead of silence.

    A shim (spec §3.15): under the lock it migrates a legacy ledger first, then
    rewrites exactly one record, the artifact's `inputs/<id>.json`. It no longer
    copies the edge into the parameter or claim it grounds. What slipped through
    (S-36): that copy (`_link_grounding`) was a second home for one fact, so
    deleting the extraction left `why arm_length` saying "GROUNDED BY arm" while
    `inputs` said `arm` was "NEVER READ" — forever. The extraction is the one
    home; grounding is derived from it where it is read.
    """
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        extraction = Extraction(
            what=args.what,
            grounds=_cli._collect(args.grounds),
            confidence=args.confidence,
            note=args.note or "",
        )
        artifact = artifacts.add_extraction(ledger, args.artifact, extraction)
        store.write_record(root, "inputs", artifact)
    unmatched, model_error = _unmatched_grounds(root, ledger, extraction.grounds)

    if args.json:
        _cli._dump(dict(artifact.to_dict(), unmatched_grounds=unmatched))
        return 0
    _cli._say(f"{artifact.id}: {extraction.what}  [{extraction.confidence}]")
    if extraction.grounds:
        _cli._say(f"  grounds: {', '.join(extraction.grounds)}")
        if unmatched:
            unsure = (" (the model did not load, so its parameters were not checked)"
                      if model_error else "")
            _cli._warn(f"warning: no claim or parameter is named {', '.join(unmatched)}"
                  f"{unsure} — if the model or a claim gains that name, this evidence "
                  f"grounds it from then on; if it is a typo, nothing ever will")
    else:
        _cli._say("  grounds nothing yet — `--grounds <param-or-claim>` is what makes this "
             "traceable from the other end")
    return 0


# --------------------------------------------------------------------------- #
# claims
# --------------------------------------------------------------------------- #
# A claim is a file, `claims/<id>.json`, and it is written by editing it: there
# is no `claim add` and no `claim edit` (PLAN A-8, removed at checkpoint 1.3). What
# slipped through while they existed (S-37): `claim edit --gates X` stored a
# coverage the registry owns, and the next `check` silently put the registry's
# answer back — a flag that looked like it bound a gate and bound nothing. Two
# commands that re-typed a record's fields as flags were a second, lossy spelling
# of a file the strict reader already checks, with a `difflib` suggestion for every
# typo. `claim physical` stays: it is the signing channel for a real-world result
# (D-12), and it writes one file.
def cmd_claim_list(args: argparse.Namespace) -> int:
    """One line per claim: status, id, statement, acceptance.

    Sorted by ledger order, not by status: an agent reading this twenty minutes
    apart needs the same line in the same place, and a list that reorders itself
    as things pass is unreadable as a diff.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    resolved = {cid: c.status for cid, c in composed.items()}
    cover = claims.coverage(view, registry)
    stale_reasons = _cli._stale_reasons(resolution)

    rows = list(view.claims)
    if args.status:
        # The enum value, its token or its word, in any case: `--status gap`,
        # `--status unclaimed` and `--status "pending build"` are one filter.
        # A spelling none of those holds is refused, naming them: what slipped
        # through (review of P2.1, which traded argparse's `choices` for this
        # free filter), `--status failed` for *failing* printed "no claims
        # match", exit 0 — an agent told that nothing is failing.
        wanted = args.status.strip().lower().replace("_", " ")

        def spelled(found: Any) -> set[str]:
            row = report.words(found.status, errored=found.errored)
            return {str(found.status.value), row.key.replace("_", " "), row.word}

        accepted = {spelling for status in ClaimStatus
                    for spelling in spelled(claims.Composed(status, claims.ClaimCause.CHECKED))}
        if wanted not in accepted:
            words = sorted({report.word(status) for status in ClaimStatus})
            raise NopekitError(
                f"--status {args.status!r} is no status — say one of: "
                + ", ".join(f'"{w}"' if " " in w else w for w in words)
                + " (or the enum value `claim list --json` prints)")
        rows = [c for c in rows if wanted in spelled(composed[c.id])]
    if args.kind:
        rows = [c for c in rows if str(c.kind) == args.kind]
    if args.tag:
        rows = [c for c in rows if args.tag in (c.tags or ())]

    if args.json:
        _cli._dump({"claims": [dict(report.claim_json(c, composed=composed[c.id],
                                                 exports=view.exports),
                               status=str(resolved.get(c.id)),
                               covered_by=cover.get(c.id, []),
                               **report.status_view(composed[c.id], view, c,
                                                    stale_reasons=stale_reasons))
                          for c in rows],
               "stale": bool(resolution.stale_gates),
               "stale_gates": _cli._stale_gate_list(resolution)})
        return 0

    if not rows:
        _cli._say("no claims recorded" if not view.claims else "no claims match that filter")
        return 0
    for claim in rows:
        found = composed[claim.id]
        # The terminal's display word, never the kind's code word (P2.5a-D20;
        # GLOSSARY §8 names `[{claim.kind}]` a raw enum leak): `[automated]`,
        # `[measurement]`, `[assumption]`, `[expert judgment: Dana]` — the last
        # what makes an authority visible (W8).
        accepts = claim.acceptance.render() or "no acceptance condition"
        flag = "" if claim.critical else " (not required)"
        _cli._say(f"{report.status_tag(found.status, errored=found.errored)} {claim.id:<6} "
             f"{report._one(claim.statement)}{flag}  [{report.terminal_word(claim)}] "
             f"{report._one(accepts)}")
    return 0


def cmd_claim_show(args: argparse.Namespace) -> int:
    """One claim's whole provenance — the same view `nopekit why` gives.

    Routed through `_why_text` — `decisions.why` with the same coverage,
    verdicts and derived grounding `why` passes — rather than re-rendered here,
    because two renderings of one claim's history is two places to forget the
    rejected alternatives.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    if ledger.claim(args.id) is None:
        raise NopekitError(f"no claim {args.id!r} — `nopekit claim list` shows what exists")
    registry, _ = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    # The view's claim: its `gates` are the registry's coverage over the records'
    # cached opinion (cli:H5). This command used to resolve the bare record with
    # no registry at all — `claim list` said PENDING while `claim show` said
    # UNCLAIMED for the same claim, one command apart.
    claim = view.claim(args.id)
    found = claims.compose(claim, view.verdicts, stale_gates=resolution.stale_gates,
                           unseen_gates=claims.unseen_gates(resolution))
    status = found.status

    why = _cli._why_text(root, ledger, registry, model, model_error, view, resolution, claim.id,
                    projection=projection)
    if args.json:
        _cli._dump(dict(report.claim_json(claim, composed=found, exports=view.exports),
                   status=str(status),
                   covered_by=claims.coverage(view, registry).get(claim.id, []),
                   verdicts=[_cli._resolved_row(v, resolution)
                             for v in claims.covering_verdicts(claim, view.verdicts)],
                   why=why,
                   **report.status_view(found, view, claim,
                                        stale_reasons=_cli._stale_reasons(resolution))))
        return 0
    _cli._say(f"{report.status_tag(status, errored=found.errored)} {claim.id}")
    if found.cause is not claims.ClaimCause.CHECKED:
        # Why it reads what it reads, under the header — the composition's
        # reason, as `status` prints it. What slipped through (review of P2.4):
        # C3 tightened to 0.1 MPa printed `[FAIL ] C3` over one evaluator line,
        # `[ok  ] bracket.bearing : 0.19 MPa …`, and nothing on the screen said
        # the acceptance condition was not met.
        said = report.reason(found, view, claim, full=True,
                             stale_reasons=_cli._stale_reasons(resolution))
        _cli._say(f"  {said}")
    _cli.sys.stdout.write(why)
    return 0


#: The environment variables an agent's shell carries, by exact name: the ones a
#: Claude Code session sets for the commands it runs, never one a person sets.
#: Provenance: observed in this harness's Bash tool on 2026-10-04 (P2.5a §1, and
#: again in its review) — ``CLAUDECODE``, ``AI_AGENT``, ``CLAUDE_CODE_SESSION_ID``,
#: ``CLAUDE_CODE_CHILD_SESSION``, ``CLAUDE_CODE_ENTRYPOINT``,
#: ``CLAUDE_CODE_EXECPATH``, ``CLAUDE_CODE_SESSION_ATTENDED``,
#: ``CLAUDE_CODE_MESSAGING_SOCKET``, ``CLAUDE_CODE_MESSAGING_TOKEN`` and
#: ``CLAUDE_PID``; ``tests/_env.py`` strips every ``CLAUDE*``, so every test child
#: reads ``non-interactive`` unless it sets one. *Rejected:*
#: ``CLAUDE_CODE_CHILD_SESSION`` alone (the parent session sets ``CLAUDECODE``
#: without it); the whole ``CLAUDE`` prefix (a person's own ``CLAUDE_API_KEY``
#: would read every entry they make as an agent's); the whole ``CLAUDE_CODE_``
#: prefix, P2.5a's — what slipped through its review: Claude Code's own
#: user-set configuration lives there (``CLAUDE_CODE_USE_BEDROCK``,
#: ``CLAUDE_CODE_MAX_OUTPUT_TOKENS``, …), so a person who exports one in their
#: shell profile had every pass they typed counted for nothing, every ``assume``
#: refused with the advice to ask themselves, and every fail written with no
#: typed id — and nothing said which variable did it (``_agent_marker`` now
#: names it); a flag or an ``NOPEKIT_CHANNEL`` variable (the generator fills
#: it). The cost, said: a future session marker under a new name reads a
#: person's shell until it is added here — the seal is drift's catch, and P3's
#: permission rule the lock (D-13).
#:
#: Codex and Cursor (the plugin's other hosts, 2026-10-21): ``CODEX_CI`` and
#: ``CODEX_TOOL_CALL_ID``, which Codex's exec tool sets for every command the
#: agent runs and its TUI's ``!`` shell does not (``openai/codex``,
#: ``core/src/unified_exec/process_manager.rs``, ``core/src/tasks/user_shell.rs``);
#: ``CURSOR_AGENT``, Cursor's documented mark of its agent's terminal. What
#: would have slipped through without them: from a Codex or Cursor session no
#: marker was set, so a pass the agent typed through a pty read as a person's.
#: *Rejected:* ``CODEX_THREAD_ID``, ``CODEX_SESSION_ID`` and ``CODEX_VERSION``
#: (Codex sets them in a person's ``!`` shell too); ``CURSOR_TRACE_ID`` and
#: ``CURSOR_CLI`` (set in every Cursor terminal, a person's own included);
#: ``CODEX_SANDBOX`` (macOS only, and only under the sandbox).
AGENT_MARKERS: tuple[str, ...] = (
    "CLAUDECODE", "AI_AGENT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_PID",
    "CODEX_CI", "CODEX_TOOL_CALL_ID", "CURSOR_AGENT")

#: Where an agent session's id is read, first set wins, once a marker says the
#: shell is an agent's: Claude Code's, then Codex's thread. Cursor sets none in
#: its agent's terminal; its sessions read ``agent-session unknown``.
_SESSION_ID_VARS: tuple[str, ...] = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")

#: Flags `claim physical` still parses only to refuse — any value, before the
#: project is read — each with what it names instead (P2.5a-D5; A-14 asks to
#: delete them). The ONE list: `test_contracts.REMOVED_NAMES` and
#: `test_docs_commands` read it, so a printed command that passes one is red.
#: What slipped through (S-48): `--who` took a name the agent typed and
#: defaulted to nobody, and `--when` dated a result whenever its typist said.
#: *Rejected:* removing them now (a pasted older command would meet argparse's
#: bare "unrecognized arguments"); accepting and ignoring (a person who typed
#: `--who Alex` would believe Alex is on the record).
REFUSED_FLAGS: dict[str, str] = {"--who": "who", "--when": "when"}

#: The longest agent session id a channel value keeps (`agent-session <id>`):
#: an id is a key to find the session, not prose; a longer one is cut. Why 64:
#: the id observed here (``CLAUDE_CODE_SESSION_ID``, 2026-10-04) is a
#: 36-character UUID, and 64 keeps whole any id up to a hex SHA-256 — the
#: longest an opaque session key plausibly grows — while the channel value,
#: sealed into every entry, never carries a paragraph an agent's environment
#: filled. *Rejected:* no cap (the variable is the agent's to fill); the UUID's
#: own 36 (a longer id format would be cut, and two sessions could share the
#: cut prefix).
_SESSION_ID_MAX = 64


def _agent_marker(environ: Mapping[str, str]) -> str:
    """The first ``AGENT_MARKERS`` name ``environ`` sets, or ``""`` — named in the
    refusal and the recorded line, so a person whose shell reads as an agent's
    learns which variable says so."""
    return next((name for name in AGENT_MARKERS if name in environ), "")


def _channel(stdin_isatty: bool, environ: Mapping[str, str], answer: str | None,
             claim_id: str) -> str:
    """How a result or an attribution is being entered (P2.5a-D4) — pure, so a
    test drives it with an injected TTY, environment and typed line:

    * ``agent-session <its id (`_SESSION_ID_VARS`) or unknown>`` when an agent
      marker is set (``AGENT_MARKERS``, by exact name) — the marker wins over
      a TTY: an agent can open a pty;
    * ``non-interactive`` with no TTY on stdin (a pipe, CI, a script);
    * ``interactive`` from a TTY with no marker, once the person typed the
      claim's id at the prompt — anything else (another id, an empty line, end
      of input) is refused, and nothing is written.

    Only ``interactive`` makes a pass count or an attribution exist. What it is:
    tamper-evidence against drift and a helpful agent's shortcut — not a lock
    against a hostile same-user process, which can open a pty with the markers
    unset (D-13; SPINE_CONTRACT's limits). P3's permission rule (W9) and the
    ``/tested`` slash channel close what it cannot. *Rejected:* a y/n
    confirmation (typing the id makes the person read which claim they settle);
    requiring stdout a TTY too (``… | tee log`` in a person's own shell would be
    refused for no safety gain)."""
    if _cli._agent_marker(environ):
        found = next((environ[name] for name in _SESSION_ID_VARS if environ.get(name)), "")
        session = "-".join(str(found or "unknown").split())
        return f"agent-session {session[:_SESSION_ID_MAX] or 'unknown'}"
    if not stdin_isatty:
        return "non-interactive"
    if answer is not None and answer.strip() == claim_id:
        return "interactive"
    typed = "nothing" if not (answer or "").strip() else repr(answer.strip())
    raise NopekitError(report.HUMAN["signing"]["typed"].format(typed=typed, id=claim_id))


def _confirm(claim_id: str, rows: Iterable[str]) -> str | None:
    """The prompt, on stderr — so ``--json`` keeps stdout to one document — and
    the line the person typed, or ``None`` at end of input."""
    for row in rows:
        print(row, file=_cli.sys.stderr)
    _cli.sys.stderr.write(report.HUMAN["signing"]["type"].format(id=claim_id))
    _cli.sys.stderr.flush()
    try:
        line = _cli.sys.stdin.readline()
    except OSError:
        # A terminal closed under the prompt reads EIO on Linux, not end of
        # input: either way nothing was typed.
        return None
    return line.rstrip("\r\n") if line else None


def _measured_outcome(acceptance: Any, measured: float | None, typed: bool | None) -> bool:
    """The outcome a result records (P2.5a-D15, D-13 *consistent*): ``--measured``
    decides it where the claim has a finite limit, and a typed pass or fail that
    disagrees is refused; with no limit, the typed outcome, which must be there.
    What slipped through without it: E4 had no number — "how far off was the
    evaluator" — and a pass could be recorded at a value its own claim refutes."""
    said = report.HUMAN["signing"]
    if measured is None:
        if typed is None:
            raise NopekitError(said["no_act"].format(id="<id>"))
        return typed
    limit = getattr(acceptance, "limit", None)
    if isinstance(limit, (int, float)) and not isinstance(limit, bool):
        holds = acceptance.holds(float(measured))
        if typed is not None and typed is not holds:
            raise NopekitError(said["measured_disagrees"].format(
                value=report._num(measured), verdict=said["meets" if holds else "fails"],
                condition=acceptance.render(), act="pass" if typed else "fail"))
        return holds
    if typed is None:
        raise NopekitError(said["measured_no_limit"].format(id="this claim",
                                                             value=report._num(measured)))
    return typed


def _evidence(root: str, paths: Iterable[str], *, required: bool, claim_id: str
              ) -> tuple[list[str], dict[str, str]]:
    """``(paths, {path: sha256})`` for ``--evidence``: each a regular file under
    the project, not under ``.nopekit/`` (scratch nobody tracks), spelled
    root-relative. A pass needs at least one, and each must exist (D-13
    *evidenced*); a fail records what it is given and hashes what is there — a
    missing photo never silences a no."""
    said = report.HUMAN["signing"]
    base = os.path.abspath(root)
    state = os.path.join(base, store.NOPEKIT_DIR)
    listed: list[str] = []
    digests: dict[str, str] = {}
    for raw in paths:
        full = os.path.normpath(raw if os.path.isabs(raw) else os.path.join(base, raw))
        rel = os.path.relpath(full, base).replace(os.sep, "/") \
            if full.startswith(base + os.sep) else raw
        problem = ""
        if not full.startswith(base + os.sep):
            problem = "it is outside the project"
        elif full == state or full.startswith(state + os.sep):
            problem = f"it is under {store.NOPEKIT_DIR}/, which is scratch nobody tracks"
        elif not os.path.isfile(full):
            problem = "there is no such file"
        if problem:
            if required:
                raise NopekitError(said["bad_evidence"].format(path=report._one(raw),
                                                                why=problem))
            listed.append(rel)
            continue
        listed.append(rel)
        digests[rel] = sha256_file(full)
    if required and not digests:
        raise NopekitError(said["no_evidence"].format(id=claim_id))
    return listed, digests


def _design_values(projection: Any, limit: int = 3) -> str:
    """`config.arm_length 60.0, config.width 30.0, config.thickness 7.0, +9 more` —
    the first inputs of the design an article is bound to, for the prompt."""
    config = dict((projection or {}).get("config") or {}) if isinstance(projection, Mapping) \
        else {}
    shown = [f"config.{key} {value!r}" for key, value in list(config.items())[:limit]]
    more = len(config) - len(shown)
    return ", ".join(shown) + (f", +{more} more" if more > 0 else "")


def _act(result: str | None, passed: bool | None, measured: float | None,
         claim_id: str = "the claim") -> tuple[str | None, bool | None]:
    """``(act, typed)`` from the positional act and the outcome flags — refused
    where they disagree, and an outcome's flag or a value with ``assume``,
    nothing written (review of P2.5a: ``fail --pass`` recorded and counted a
    PASS, its ``--json`` saying ``act: fail``; ``pass --fail`` wrote a fail that
    P2.5a cannot supersede; ``assume --fail`` recorded an attribution; each
    flag and the act were read in turn and the flag won, silently).
    *Rejected:* letting either win (whichever it is, one word the person typed
    is ignored on a record that cannot be taken back)."""
    said = report.HUMAN["signing"]
    if result == "assume":
        flag = ("--pass" if passed else "--fail") if passed is not None else (
            "--measured" if measured is not None else "")
        if flag:
            raise NopekitError(said["assume_flags"].format(id=claim_id, flag=flag))
        return "assume", None
    if result in ("pass", "fail") and passed is not None and passed is not (result == "pass"):
        raise NopekitError(said["act_disagrees"].format(
            act=result, flag="--pass" if passed else "--fail"))
    typed = passed if passed is not None else (
        (result == "pass") if result in ("pass", "fail") else None)
    act = result if result is not None else (
        ("pass" if typed else "fail") if typed is not None else None)
    return act, typed


def _not_text(value: Any) -> bool:
    """Whether ``value`` holds a lone surrogate — an argument whose bytes were not
    UTF-8 — which no record can store as text."""
    try:
        str(value).encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def cmd_claim_physical(args: argparse.Namespace) -> int:
    """The one channel a physical result, an owner or an authority enters
    through (D-12; P2.5a): `claim physical <id> pass|fail|assume`.

    What slipped through before P2.5a: `--who` took a name the agent typed and
    defaulted to nobody (S-48); a pass typed by the agent counted as one a person
    made; C5 read "verified" in the same second it was claimed, with nothing
    written down that a result could fail; a pass survived any change to the
    design it was tested on (S-50); and an owner was whatever a claim file said.

    In order, refused with nothing written (P2.5a-D9): a refused flag (before
    the project is read); the claim; git's identity (`who`); the act fitting
    the claim — a pass settles a measurement or the authority's judgment,
    beside an automated evaluator it settles nothing, an assumption takes none;
    `assume` records an owner or an authority, typed by them in their own shell;
    for a pass on a physical claim a written test, evidence and a model that
    loads; `--measured` consistent with the acceptance condition. Then the
    prompt and the typed id when it is a person's own shell, and one sealed
    entry appended (`store.append_signed`). From an agent session or a pipe a
    pass is recorded and counts for nothing, a fail counts (R-3).

    A shim (spec §3.15) under the lock: it migrates a legacy ledger first and
    writes `results/<claim-id>.json` and nothing else. Then, outside the lock,
    the status the claim reads NOW as every reader composes it — never one built
    from the result alone (`860ffa6`'s `[ok-hw]`: R-5).
    """
    said = report.HUMAN["signing"]
    for flag, key in _cli.REFUSED_FLAGS.items():
        if getattr(args, key, None) is not None:
            raise NopekitError(said[key])
    act, typed = _act(args.result, args.passed, args.measured, args.id)
    # A value that is not text is refused here, naming its flag, before the
    # project is read (review of P2.5a: `--detail $'bad\xffbyte'` reached the
    # writer and printed a traceback, exit 1 — the code for a gate-level stop).
    for flag, values in (("--detail", [args.detail]), ("--evidence", list(args.evidence)),
                         ("--authority", [args.authority])):
        if any(value is not None and _not_text(value) for value in values):
            raise NopekitError(said["not_text"].format(flag=flag))
    measured = args.measured
    if measured is not None and not math.isfinite(measured):
        raise NopekitError(said["measured_bad"].format(value=measured))
    if act is None and measured is None:
        raise NopekitError(said["no_act"].format(id=args.id))
    given = getattr(args, "article", None)
    if given is not None and not re.fullmatch(r"[0-9a-f]{12,64}", str(given).strip()):
        raise NopekitError(said["article_short"])
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    environ = dict(os.environ)
    isatty = bool(_cli.sys.stdin and _cli.sys.stdin.isatty())
    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        claim = ledger.claim(args.id)
        if claim is None:
            raise NopekitError(f"no claim {args.id!r} — `nopekit claim list` shows what exists")
        who = _cli.vcs.ident(root)
        if not who:
            raise NopekitError(said["no_identity"])
        terminal = claims.terminal_of(claim)
        exported = _exported_article(ledger, given) if given is not None else None
        registry, _problems = _cli._registry(root, ledger, strict=False)
        model, projection, model_error = _cli._projection_safe(root, ledger)
        view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                     now=now, model=model)
        current = view.claim(claim.id)
        reads = claims.compose(current, view.verdicts, stale_gates=resolution.stale_gates,
                               unseen_gates=claims.unseen_gates(resolution))
        required = said["required"] if claim.critical else said["not_required"]
        head = [f"{claim.id} {report._one(claim.statement)}",
                "  " + said["prompt_status"].format(terminal=report.terminal_word(claim),
                                                    required=required,
                                                    status=report.word(reads.status,
                                                                       errored=reads.errored))]
        marker = _cli._agent_marker(environ)
        person = not marker and isatty
        if act == "assume":
            if not person:
                authority = claims.name_of(claim.authority)
                name = authority if terminal == "human" else claims.name_of(claim.owner)
                flag = f' --authority "{report._one(authority)}"' if terminal == "human" else ""
                why = (said["marker"].format(marker=marker) if marker
                       else said["assume_pipe"])
                raise NopekitError(said["assume_channel"].format(
                    id=claim.id, name=report._one(name) or "its owner", flag=flag, why=why))
            list_name = "attributions"
            entry, rows = _attribution_entry(args, claim, terminal, who, now)
        else:
            list_name = "results"
            entry, rows = _result_entry(args, root, claim, current, terminal, typed, measured,
                                        who, now, view, resolution, registry, model,
                                        projection, model_error, person=person,
                                        exported=exported)
        rows = head + rows + ["  " + said["recorded_by"].format(who=report._one(who))]
        answer = _confirm(claim.id, rows) if person else None
        entry["channel"] = _cli._channel(isatty, environ, answer, claim.id)
        store.append_signed(root, claim.id, list_name, entry)
        path = os.path.join(root, "results", f"{claim.id}.json")
        n = len(store.read_record(path, "results").raw[list_name])

    # The status the claim reads NOW, composed as every reader composes it —
    # never computed here from the result alone. What slipped through (review
    # of the P2.1 design; P2.0's hand-off): this printed VERIFIED for any pass
    # and REFUTED for any fail, a second status producer (R-5), so beside a
    # covering evaluator that fails, crashes or never ran it printed `[ok   ]`
    # where `status` printed Failing, Skipped or Open — and an agent quotes the
    # command's own line. Read after the write, outside the lock: a reader.
    ledger = _cli._load(root)
    registry, _problems = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=now, model=model)
    claim = view.claim(args.id)
    found = claims.compose(claim, view.verdicts, stale_gates=resolution.stale_gates,
                           unseen_gates=claims.unseen_gates(resolution))
    shown = report.status_view(found, view, claim, stale_reasons=_cli._stale_reasons(resolution))
    contradicts = [item for item in entry.get("contradicts") or ()
                   if item.get("inside") is True]
    if args.json:
        # The act as WRITTEN, never as typed (review of P2.5a: `fail --pass`
        # printed act "fail" over a pass in the file).
        written = "assume" if list_name == "attributions" else (
            "pass" if entry.get("passed") is True else "fail")
        _cli._dump(dict(report.claim_json(claim, composed=found, exports=view.exports),
                   status=str(found.status),
                   recorded={"act": written,
                             "channel": entry["channel"], "who": who,
                             "article": (entry.get("article") or {}).get("hash", ""),
                             "contradicts": [item["gate"] for item in contradicts]},
                   **shown))
        return 0
    if list_name == "attributions":
        line = said["recorded_assume"].format(id=claim.id, role=entry["role"],
                                              name=report._one(entry["name"]), n=n)
    else:
        passed = entry["passed"] is True
        line = said["recorded"].format(id=claim.id, act="pass" if passed else "fail", n=n)
        channel = entry["channel"]
        if passed and terminal not in ("measurement", "human"):
            # Beside an automated evaluator a pass settles nothing whoever typed
            # it — the fact to give, as the judge gives it (`_fact_terminal`).
            line += said["beside"]
        elif channel.startswith("agent-session"):
            line += said["agent_pass" if passed else "agent_fail"].format(
                marker=said["marker"].format(marker=marker) if marker else "")
        elif channel == "non-interactive":
            line += said["pipe_pass" if passed else "pipe_fail"]
    _cli._say(line)
    _cli._say(f"{report.status_tag(found.status, errored=found.errored)} {claim.id} "
         f"{report._one(claim.statement)} — {shown['reason']}")
    for item in contradicts:
        _cli._say(report.HUMAN["physical"]["contradicts"].format(
            gate=item["gate"], code=report.article12(item.get("code"))))
    return 0


def _attribution_entry(args: argparse.Namespace, claim: Claim, terminal: str, who: str,
                       now: str) -> tuple[dict, list[str]]:
    """The attribution `assume` records, and its prompt rows (P2.5a-D9): an
    owner — of an assumption, or of a fallback — or, on a claim that ends in
    expert judgment, its authority; typed by that person, whose git identity
    must be theirs (critique 10 of the P2.5a design: the authority role is held
    to the owner's rule — a name typed by anyone settled nothing it named)."""
    said = report.HUMAN["signing"]
    if terminal == "human":
        role, name = "authority", str(claim.authority or "").strip()
        if not name:
            raise NopekitError(said["no_authority"].format(id=claim.id))
        given = args.authority
        if given is None:
            raise NopekitError(said["authority_flag"].format(id=claim.id, authority=name))
        if claims.name_of(given) != name:
            raise NopekitError(said["authority_other"].format(given=given, id=claim.id,
                                                               authority=name))
        reason = str(claim.rationale or "")
    else:
        if args.authority is not None:
            raise NopekitError(said["authority_not_here"].format(id=claim.id))
        role, name = "owner", str(claim.owner or "").strip()
        kind = claim.kind if isinstance(claim.kind, ClaimKind) else ClaimKind(claim.kind)
        reason = claims.assumption_reason(claim)
        if not name and not reason.strip():
            raise NopekitError(said["assume_nothing"].format(id=claim.id))
        if not name:
            raise NopekitError(said["no_owner"].format(id=claim.id))
        if not reason.strip():
            field = "rationale" if kind is ClaimKind.ASSUMPTION else "fallback"
            raise NopekitError(said["no_reason"].format(id=claim.id, field=f'"{field}"'))
    if not claims.identity_matches(who, name):
        raise NopekitError(said["not_owner"].format(id=claim.id, role=role, name=name,
                                                     who=who))
    entry = {"role": role, "name": name, "reason": reason,
             "claim_digest": claims.claim_digest(claim), "who": who, "when": now}
    rows = ["  " + said["assume_row"].format(name=report._one(name), id=claim.id, role=role,
                                             reason=report._trunc(reason, 80) or "—")]
    return entry, rows


def _exported_article(ledger: Ledger, given: str) -> list:
    """EVERY export record whose article ``given`` (12 hex or more) names — one
    article, unique among `exports/`' articles — or an NopekitError naming why
    not (P2.5b-D13): no default to the newest export (a guess about which object
    the person holds), no ``--milestone`` (a milestone has many exports). All of
    them, never the first (review of P2.5b, findings 7 and 15: two milestones
    sharing a generator record one article, and the first in name order was
    kept — its `counted` did not hold the claim, so the fail sealed no
    contradiction): `milestones.bound_export` picks the one the prompt shows and
    `milestones.sealed_on` charges what any of them sealed."""
    said = report.HUMAN["signing"]
    prefix = str(given).strip()
    found: dict[str, list] = {}
    for entry in ledger.exports:
        digest = str((entry.article or {}).get("hash") or "")
        if digest.startswith(prefix):
            found.setdefault(digest, []).append(entry)
    if not found:
        raise NopekitError(said["article_unknown"].format(article=prefix[:12]))
    if len(found) > 1:
        names = ", ".join(f"{digest[:14]}…" for digest in sorted(found))
        raise NopekitError(said["article_ambiguous"].format(article=prefix, articles=names))
    return next(iter(found.values()))


def _result_entry(args: argparse.Namespace, root: str, claim: Claim, current: Claim,
                  terminal: str, typed: bool | None, measured: float | None, who: str,
                  now: str, view: Ledger, resolution: verdicts.Resolution,
                  registry: Any, model: Any, projection: Any, model_error: str, *,
                  person: bool = True, exported: Any = None) -> tuple[dict, list[str]]:
    """The physical result `pass`/`fail` records, and its prompt rows
    (P2.5a-D9, D10, D14, D15). ``person``: the shell is a person's own (a TTY,
    no agent marker) — only there can a pass count. ``exported`` (P2.5b-D13,
    `--article`): every export record of the article the result binds to — the
    article copied whole from the one `milestones.bound_export` picks, and a
    fail's contradictions the ones any of them sealed on the article's own
    inputs (`milestones.sealed_on`), never re-read from the evaluators' verdicts
    after they moved."""
    said = report.HUMAN["signing"]
    if measured is not None and typed is None and not isinstance(
            getattr(claim.acceptance, "limit", None), (int, float)):
        raise NopekitError(said["measured_no_limit"].format(
            id=claim.id, value=report._num(measured)))
    passed = _measured_outcome(claim.acceptance, measured, typed)
    kind = claim.kind if isinstance(claim.kind, ClaimKind) else ClaimKind(claim.kind)
    authority = claims.name_of(claim.authority)
    if terminal == "human":
        if args.authority is not None and claims.name_of(args.authority) != authority:
            raise NopekitError(said["authority_other"].format(
                given=args.authority, id=claim.id, authority=authority))
        if passed:
            if not authority:
                raise NopekitError(said["no_authority"].format(id=claim.id))
            if args.authority is None:
                raise NopekitError(said["authority_flag"].format(id=claim.id,
                                                                  authority=authority))
            if not claims.identity_matches(who, authority):
                raise NopekitError(said["not_owner"].format(
                    id=claim.id, role="authority", name=authority, who=who))
    elif args.authority is not None:
        raise NopekitError(said["authority_not_here"].format(id=claim.id))
    if passed and terminal == "none":
        raise NopekitError(said["none_pass"].format(id=claim.id))
    physical = kind is ClaimKind.PHYSICAL
    if passed and physical:
        # A written test and evidence for ANY pass on a physical claim, its
        # terminal a measurement or a judgment (critique 5 of the P2.5a design:
        # a hand-written `terminal: human` would otherwise drop both).
        if not (str(claim.note or "").strip() or claim.acceptance.render()):
            raise NopekitError(said["no_test"].format(id=claim.id))
    listed, sha = _evidence(root, _cli._collect(args.evidence), required=passed and physical,
                            claim_id=claim.id)
    records = list(exported or ())
    bound = milestones.bound_export(records, claim.id) if records else None
    if bound is not None:
        article = dict(bound.article or {})
    else:
        article = verdicts.article_of(root, projection, model, anchors=resolution.anchors,
                                      resolution=resolution)
    if passed and terminal in ("measurement", "human") and not article:
        raise NopekitError(said["no_model"].format(
            error=report._trunc(model_error or "its code was not recorded", 160)))
    if passed and person and terminal in ("measurement", "human") and bound is None:
        # An article names the files the registered evaluators read on the
        # design (`verdicts.article_of`), so a pass waits until each has run
        # here at least once. What slipped through (review of P2.5a): a pass
        # recorded before a file-reading evaluator's first check run got an
        # article without that file — one design, two article ids — and an
        # edit of the file left that pass Checked. Only `never`: a stale entry
        # names the files its evaluator read, and an evaluator a prerequisite
        # keeps from running (`not run:`) cannot run before the print is
        # tested; that one's files join the article from its first run on (a
        # limit, SPINE_CONTRACT's). A fail is never refused: it counts on any
        # article (R-3); nor a pass from an agent session or a pipe, which
        # counts for nothing on any article.
        unread = [gid for gid, row in sorted(resolution.rows.items())
                  if row.state == "never" and not any(
                      str(note).startswith(verdicts._PRUNED_NOTE) for note in row.notes)]
        if unread:
            shown = ", ".join(unread[:3]) + (f", +{len(unread) - 3} more"
                                              if len(unread) > 3 else "")
            raise NopekitError(said["unread"].format(gates=shown, id=claim.id))
    contradicts: list[dict] = []
    check = ""
    if not passed and terminal != "human" and bound is not None:
        contradicts = milestones.sealed_on(records, claim.id)
        if not any(claim.id in (e.counted or {}) for e in records):
            names = ", ".join(sorted({str(e.milestone) for e in records}))
            check = (f"its evaluators were not re-run when article "
                     f"{report.article12(article)} was exported for {names}, "
                     f"so no verdict on its inputs is sealed to charge")
    elif not passed and terminal != "human":
        if not article:
            check = f"the model does not load: {report._trunc(model_error, 160)}" \
                if model_error else "the model's code was not recorded"
        else:
            needs = {spec.id: list(getattr(spec, "needs", None) or ())
                     for spec in (registry.specs() if registry is not None else ())}
            codes = {gid: str(((row.entry.code or {}) if row.entry is not None else {})
                              .get("digest") or "")
                     for gid, row in resolution.rows.items()}
            contradicts = claims.contradicted_by(current, view.verdicts,
                                                 stale_gates=resolution.stale_gates,
                                                 needs=needs, codes=codes)
    digest = claims.claim_digest(claim)
    units = str(claim.acceptance.units or "") if measured is not None else ""
    entry = {"passed": bool(passed), "when": now, "who": who,
             "detail": str(args.detail or ""), "evidence": listed,
             "authority": authority if terminal == "human" and args.authority else "",
             "measured": float(measured) if measured is not None else None, "units": units,
             "article": article, "claim_digest": digest,
             "rho": seal({"article": article.get("hash", ""), "claim_digest": digest})
             if article else "",
             "evidence_sha256": sha, "contradicts": contradicts, "contradiction_check": check}
    act = "pass" if passed else "fail"
    if measured is not None:
        unit = f" {units}" if units else ""
        what = said["you_record_measured"].format(
            act=act, measured=f"{report._num(measured)}{unit}",
            condition=claim.acceptance.render() or "no acceptance condition")
    else:
        what = said["you_record"].format(act=act, detail=report._one(args.detail)
                                         or said["no_detail"])
    if listed:
        what += " [" + ", ".join(report._one(path) for path in listed) + "]"
    rows = ["  " + what]
    if bound is not None:
        rows.append("  " + said["article_exported"].format(
            article=report.article12(article), milestone=bound.milestone,
            who=report._one(bound.who), when=str(bound.when)[:10],
            revision=str(article.get("revision") or "")[:12] or "none"))
    elif article:
        rows.append("  " + said["article"].format(article=report.article12(article),
                                                  values=_design_values(projection)))
        if article.get("revision"):
            rows.append("  " + said["revision"].format(revision=article["revision"][:12])
                        + (said["dirty"] if article.get("dirty") else ""))
    else:
        rows.append("  " + said["no_article"].format(
            error=report._trunc(model_error or "its code was not recorded", 80)))
    for item in contradicts:
        if item.get("inside") is not True:
            continue
        unit = f" {item.get('units')}" if item.get("units") else ""
        rows.append("  " + said["contradicts"].format(
            gate=item["gate"], id=claim.id, value=f"{report._num(item.get('value'))}{unit}",
            code=report.article12(item.get("code"))))
    return entry, rows


# --------------------------------------------------------------------------- #
# gaps
# --------------------------------------------------------------------------- #
def cmd_gap(args: argparse.Namespace) -> int:
    """Every claim whose mechanism has yet to run — and, with `--propose`, packs
    that might run it.

    SPEC decision 13: every claim is settleable, some expensively, so `gap` lists
    every claim that reads Gap, Pending build or Assumed (`claims.yet_to_run`,
    read off the composition `status` prints), physical and assumption claims
    included, each with its mechanism — what would settle it, in words — any
    warning about the evaluators that mechanism names, and the gap record that
    names it. Resolved exactly as `status` resolves (the registry, the
    projection, the verdict cache). What slipped through before: it listed only
    `find_gaps`' Need records, the automated claims no evaluator covers, so a
    physical test nobody had run and an assumption nobody owned read "no gaps".

    A gap record is still a growth signal, not a failure: the system is
    admitting there is a physical quantity it cannot currently check.
    `find_gaps` matches the Need records (`needs/<id>.json`) by claim id and
    keeps everything written on them, so the classification and the tool option
    costs an agent records against a gap — by editing that file — show here in
    the next session.

    A READ: no lock, no write. What slipped through (S-43): it persisted every gap
    it derived, so a command that reads like a query rewrote the whole ledger on
    every run, and a gap it could re-derive at will became a record nobody wrote.
    A Need is a record only when someone enriched it (`needs/` is sparse), so
    there is nothing here to write. Deciding a closed gap is `SATISFIED` is still
    a judgement this command is not entitled to make.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    stale_reasons = _cli._stale_reasons(resolution)
    waiting = report.in_severity(view, composed, claims.yet_to_run(view, composed))
    gaps = claims.find_gaps(view, registry)
    named = claims.mechanism_problems(view, registry)
    said = report.HUMAN["mechanism"]

    manifests = packs.discover(root) if args.propose else []
    # One search per gap record — its quantity, and the how of the claims it
    # names (`claims.need_how`) — and each listed claim's: its record's search,
    # or a transient Need (never written) with its own how. SPEC decision 13:
    # `--propose` searches the how; one need, one pack list (review of phase 1).
    proposals: dict[str, list[Any]] = {
        need.id: packs.match(need, manifests, how=claims.need_how(view, need))
        for need in gaps} if args.propose else {}
    searched: dict[str, list[Any]] = {}
    if args.propose:
        for claim in waiting:
            query, how = claims.proposal_query(claim, gaps, view)
            searched[claim.id] = (proposals[query.id] if query.id in proposals
                                  else packs.match(query, manifests, how=how))

    def need_of(claim: Claim) -> Any:
        return next((n for n in gaps if claim.id in (n.claim_ids or ())), None)

    if args.json:
        rows = []
        for claim in waiting:
            found = composed[claim.id]
            need = need_of(claim)
            row: dict[str, Any] = {
                "id": claim.id, "statement": claim.statement,
                "status": str(found.status), "key": claims.STATUS_KEY[found.status],
                "word": report.word(found.status, errored=found.errored),
                "cause": str(found.cause.value),
                "reason": report.reason(found, view, claim, full=True,
                                        stale_reasons=stale_reasons),
                "errored": found.errored,
                "mechanism": report.claim_json(claim)["mechanism"],
                "by_word": report.terminal_word(claim),
                "need": need.id if need is not None else None,
                "problems": [{"evaluator": p.evaluator, "kind": p.kind,
                              "filed": list(p.filed)}
                             for p in named if p.claim == claim.id]}
            if args.propose:
                row["candidates_from_packs"] = [m.to_dict() for m in searched[claim.id]]
                q_terms = [*(claim.tags or ()),
                           getattr(claim.acceptance, "quantity", "") or ""]
                row["github_search"] = coverage.search_command_for(q_terms)
            rows.append(row)
        _cli._dump({
            "gaps": [dict(need.to_dict(),
                          candidates_from_packs=[m.to_dict() for m in proposals.get(need.id, [])])
                     for need in gaps],
            "n_gaps": len(gaps),
            # SPEC decision 13, additive: every claim whose mechanism has yet to run.
            "yet_to_run": rows,
            "n_yet_to_run": len(rows),
        })
        return 0

    def need_lines(need: Any, indent: str) -> None:
        if need.claim_class:
            _cli._say(f"{indent}class: {need.claim_class}")
        for option in need.candidates:
            _cli._say(f"{indent}{option.kind or 'option':<9} {option.name} "
                 f"— {option.cost or 'cost unstated'}")

    def pack_lines(matched: list[Any], indent: str, *, settled_by: str = "",
                   claim_terms: Iterable[str] = ()) -> None:
        """A claim's packs; with none, the extension protocol's trigger only
        for an automated claim — a physical, judged or assumed one (its
        `settled_by` word) is settled by its mechanism, never by a solver
        (docs/EXTENSION_PROTOCOL.md "When this fires")."""
        if matched:
            for manifest in matched[:3]:
                _cli._say(f"{indent}pack      {manifest.name} — {manifest.description}")
        elif settled_by:
            _cli._say(f"{indent}{said['no_match_settled'].format(by=settled_by)}")
        else:
            _cli._say(f"{indent}{said['no_match']}")
            if claim_terms:
                _cli._say(f"{indent}search    {coverage.search_command_for(claim_terms)}")

    indent = " " * 8
    for claim in waiting:
        found = composed[claim.id]
        why = report.reason(found, view, claim, stale_reasons=stale_reasons)
        _cli._say(f"{report.status_tag(found.status, errored=found.errored)} {claim.id} "
             f"{report._trunc(claim.statement, 52)} — {why}")
        _cli._say(indent + report.mechanism_line(claim))
        for problem in named:
            if problem.claim == claim.id:
                _cli._say(indent + said["warning"].format(
                    line=report.mechanism_problem_words(problem)))
        need = need_of(claim)
        if need is not None:
            _cli._say(indent + said["need"].format(
                id=need.id, quantity=need.quantity or "(unnamed quantity)",
                word=report.need_word(need.status)))
            need_lines(need, indent + "  ")
        if args.propose:
            settled_by = ""
            if claims.terminal_of(claim):
                # Physical, judged or assumed: an automated pass never settles
                # it (compose's rungs), whatever a pack's evaluator checks.
                settled_by = report.terminal_word(claim)
                _cli._say(indent + said["modelled_part"].format(id=claim.id, by=settled_by))
            q_terms = [*(claim.tags or ()),
                       getattr(claim.acceptance, "quantity", "") or ""]
            pack_lines(searched[claim.id], indent, settled_by=settled_by, claim_terms=q_terms)

    # A gap record whose claims are not listed above (a claim that reads Open or
    # Stale while no registered evaluator covers it, say), in its own row.
    listed = {c.id for c in waiting}
    for need in gaps:
        if any(cid in listed for cid in need.claim_ids or ()):
            continue
        cids = ", ".join(need.claim_ids)
        _cli._say(f"{_cli._tag('gap')} {need.id:<10} {need.quantity or '(unnamed quantity)'} "
             f"— claims {cids} ({report.need_word(need.status)})")
        need_lines(need, " " * 12)
        if args.propose:
            pack_lines(proposals.get(need.id, []), " " * 12)

    if not waiting:
        _cli._say(said["empty"].format(gap=report.word(ClaimStatus.UNCLAIMED),
                                  pending_build=report.word(ClaimStatus.UNVERIFIED),
                                  assumed=report.word(ClaimStatus.ASSERTED)))
        return 0
    counts = " · ".join(bit["label"] for bit in report.count_bits(
        {c.id: composed[c.id] for c in waiting}))
    # "Propose a solver" only when an automated claim is listed: a physical
    # test, a judgment or an assumption is settled by its mechanism, and the
    # extension protocol never fires there (review of phase 1).
    footer = said["footer"] if any(not claims.terminal_of(c) for c in waiting) \
        else said["footer_settled"]
    _cli._say(footer.format(n=len(waiting), claims=report._plural(len(waiting), "claim"),
                       counts=counts))
    return 0


# --------------------------------------------------------------------------- #
# gates
# --------------------------------------------------------------------------- #
def _gate_row(spec: Any, registry: gates.Registry | None = None,
              score: Any = None) -> dict[str, Any]:
    """One gate as JSON, without its prose. The default shape of `gate list --json`.

    Everything here answers a question a caller can act on: what it is, what it
    costs, where it came from, what it settles, what it needs installed, and —
    non-negotiably — the fixture of its negative control, because a gate with no
    demonstrable failure is a logger and the listing must not hide that. What is
    left out is `description` and the control's `note`, which are paragraphs of
    English. `--full` brings both back; `nopekit gate show <id>` prints them for
    the one gate you are actually reading.
    """
    control = getattr(spec, "negative_control", None)
    row: dict[str, Any] = {
        "id": spec.id,
        "title": spec.title,
        "tier": int(spec.tier),
        "pack": spec.pack,
        "settles": spec.settles,
        "claims": list(spec.claims or []),
        "negative_control": {"fixture": control.fixture,
                             "expect": control.expect} if control else None,
    }
    # Empty requirement lists are the common case and say nothing; a present one
    # is the reason a gate skips, so it is never dropped when it has content.
    if spec.requires_tools:
        row["requires_tools"] = list(spec.requires_tools)
    if spec.requires_python:
        row["requires_python"] = list(spec.requires_python)
    # The prerequisite edge, both ways (P2.2): what this gate needs established
    # first, and which gates need it. Always present, as lists: P5's canvas
    # lays evaluators in lanes by them, and an absent key would read "unknown".
    row["needs"] = list(spec.needs or [])
    row["needed_by"] = registry.needed_by(spec.id) if registry is not None else []
    # The operating context (P2.4), always present — an empty object when none
    # is declared: a reader that finds no key must not guess "unbounded".
    row["operating_context"] = {key: list(pair) for key, pair in
                                (getattr(spec, "operating_context", None) or {}).items()}
    # SPEC 38: where its verdict's logic comes from, always present —
    # `undeclared` when neither the evaluator nor its pack says.
    row["basis"] = gates.basis_of(spec)
    if score is not None:
        row["score"] = score.to_dict() if hasattr(score, "to_dict") else dict(score)
    return row


def cmd_gate_list(args: argparse.Namespace) -> int:
    """Every registered gate, one dense line each, via `gates.describe`.

    The line includes the negative control, because the control is the fact that
    makes the gate's green tick mean anything and it belongs where the gate is
    listed rather than three commands away.

    `--json` emits a SUMMARY projection, not the whole spec. The full dump
    measured 61,721 characters — roughly 15k tokens — on a project with five
    packs installed, and almost all of it was `description`: every gate's
    multi-paragraph docstring, plus the prose note on its negative control. An
    agent runs this command to find out which gate settles which claim, and
    paying fifteen thousand tokens for the prose it did not ask for is the
    opposite of a cheap inner loop (rule 10). `--full` still emits everything,
    for the one caller in a hundred that wants it, and `nopekit gate show <id>`
    has always been the way to read one gate's prose.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, problems = _cli._registry(root, ledger, strict=False)
    specs = registry.by_tier(args.tier if args.tier is not None else _cli.ALL_TIERS)
    gate_scores = scores.for_registry(registry, root=root, ledger=ledger)

    if args.json:
        _cli._dump({"gates": [dict(spec.to_dict(), needed_by=registry.needed_by(spec.id),
                              score=(gate_scores[spec.id].to_dict()
                                     if spec.id in gate_scores else None))
                         if args.full else _gate_row(spec, registry,
                                                     score=gate_scores.get(spec.id))
                         for spec in specs],
               "full": bool(args.full),
               "summary": gates.registry_summary(registry),
               "problems": problems})
        return 0

    if not specs:
        _cli._say("no gates registered. Install a pack (`nopekit packs`) or write "
             "gates/<name>.py in this project.")
        for problem in problems:
            _cli._say(f"{_cli._tag('FAIL')} {problem}")
        return 0
    for spec in specs:
        snap = gate_scores.get(spec.id)
        suffix = f"  [{snap.score}/100 {snap.source}]" if snap is not None else ""
        _cli._say(gates.describe(spec) + suffix)
    summary = gates.registry_summary(registry)
    _cli._say(f"{summary['gates']} gates, {summary['tier0']} at tier 0, "
         f"{summary['available']} runnable here")
    for problem in problems:
        _cli._say(f"{_cli._tag('FAIL')} {problem}")
    return 0


#: Token kinds a crash or a broken record leaves: `last_selftest.outcome` keeps
#: calling those `error`, its meaning before P2.3 (P2.1-D12).
_ERROR_KINDS = frozenset({"known-bad:errored", "known-bad:skipped", "known-good:errored",
                          "known-good:skipped", "mutation:errored", "mutation:could-not-run",
                          "control:two-outcomes", "control:differs"})


def _last_selftest(admission: verdicts.Admission) -> dict[str, Any] | None:
    """`gate show --json`'s `last_selftest`, from how the gate's qualification
    stands at its current version (`verdicts.admission_state`), or None when
    nothing was ever recorded for it.

    `outcome` keeps the meaning it had for the known-bad half: `"pass"` — its
    control fired and it is qualified, or due to re-qualify; `"fail"` — it
    PASSED its own known-bad input; `"error"` — a control crashed, skipped
    itself or was unusable, the walk crashed or could not run, or two recorded
    outcomes disagree; and, new with P2.3, `"unqualified"` — every other reason
    it is not qualified (its known-good control failed or does not exist, the
    channels differ, a conclusive mutation passed, it is not yet qualified).
    What slipped through the design (critique of P2.3): an always-False gate, a
    known-bad-shown one and a gate whose mutation passed all read `"error"`, a
    crash's word for evaluators that crashed nothing. `qualification` (beside
    it) is the field to read. `control` is the control entry's rho (the text
    prints its first 12), `at_this_version` whether that entry is at the gate's
    current static part, `admission` the state, `detail` the reason or the
    entry's words.

    What slipped through (S-08): this read a ledger key `<gate>#selftest` that
    `gate selftest` deliberately never wrote, so every gate read "(never run)"
    forever, including the six the selftest had just demonstrated.
    """
    state, entry = admission.state, admission.entry
    kind = verdicts.parse_token(admission.reason)[0] if state == "not-admitted" else ""
    # Not yet qualified with no entry behind it is "nothing was ever recorded"
    # (P2.3): the reading that was `undemonstrated` with no entry before
    # critique 10 made a never-qualified evaluator read Gap. What slipped
    # through: a gate nothing had run showed a last selftest, `unqualified`.
    if entry is None and (state == "undemonstrated" or kind == verdicts.NOT_YET):
        return None
    if state in ("admitted", "pending"):
        outcome = "pass"
    elif state == "not-admitted" and kind == "known-bad:pass":
        outcome = "fail"
    elif state == "not-admitted":
        outcome = "error" if kind in _ERROR_KINDS else "unqualified"
    else:                                     # an entry at another version
        outcome = "pass" if entry.bad == "fail" else "fail"
    return {
        "outcome": outcome,
        "control": entry.rho if entry is not None else None,
        "at_this_version": state != "undemonstrated",
        "admission": state,
        "detail": (report.qualification_reason(admission.reason) if kind
                   else admission.reason or (entry.detail if entry is not None else "")),
    }


def _qualification_view(gate_id: str, admission: verdicts.Admission) -> dict[str, Any]:
    """`gate show --json`'s `qualification`: the state, the judge's token, the
    line and the reason in words, and the facts (P2.3, additive)."""
    facts = admission.qualification
    return {"state": admission.state,
            "token": admission.reason if admission.state == "not-admitted" else "",
            "line": report.qualification_line(gate_id, facts) if facts is not None else None,
            "reason": report.qualification_reason(admission.reason)
            if admission.state == "not-admitted" else "",
            "moved": list(admission.moved),
            "facts": facts.to_dict() if facts is not None else None}


def _held_why(admission: verdicts.Admission | None) -> list[str]:
    """The `why` row under a qualification that was remembered, never filed —
    a half that crashed, skipped itself, was unusable or read the candidate;
    a walk that could not run — whose line names each control's outcome and
    not what happened: the reason in the table's words, the crash's first line
    included. What slipped through (review of P2.3): with no entry there were
    no detail rows, so `gate show` and `gate selftest` printed `known-good
    errored · known-bad errored → unqualified` and nothing of `context()
    raised RuntimeError …`, which only the claim row carried (P2.3-D14
    rejected the reason on the line because "the claim row and `gate show`
    carry it")."""
    if (admission is None or admission.state != "not-admitted" or admission.entry is not None
            or admission.qualification is None or not admission.reason):
        return []
    d = report.HUMAN["qualification"]["detail"]
    return [f"    {d['why']:<12} {report.qualification_reason(admission.reason)}"]


def _qualification_rows(gate_id: str, spec: Any, admission: verdicts.Admission, *,
                        pruned_by: str = "") -> list[str]:
    """`gate show`'s `qualification:` row and the rows under it (P2.3-D18: it
    replaced `last selftest:`), read off the entry — it runs nothing.
    ``pruned_by``: the prerequisite root that prunes this evaluator, so a
    qualification not yet run says it runs once that root is established —
    never "the next check run", which prunes it again (review of P2.3)."""
    q = report.HUMAN["qualification"]
    state, entry, facts = admission.state, admission.entry, admission.qualification
    control = f" (control {entry.rho[:12]})" if entry is not None else ""
    prefix = f"{gate_id}{q['id_sep']}"

    def line() -> str:
        return report.qualification_line(gate_id, facts).removeprefix(prefix)

    if state == "pending" and facts is not None:
        moved = ", ".join(admission.moved) or "fixture code"
        rows = [f"  qualification: {q['pending'].format(moved=moved)}",
                f"                 {q['last'].format(line=line())}"]
    elif facts is not None:
        rows = [f"  qualification: {line()}{control}", *_held_why(admission)]
    elif state == "not-admitted":
        rows = [f"  qualification: "
                f"{report.qualification_reason(admission.reason, pruned_by=pruned_by)}"]
    elif report.unseen_qualification(admission):
        rows = [f"  qualification: {report.HUMAN['unseen']['qualification']}"]
    else:
        # With the tier that reaches it: a plain `check` is tier 0 (review of
        # issue #15's D1).
        rows = [f"  qualification: "
                f"{report.qualification_reason(_not_yet_token(spec), pruned_by=pruned_by)}"]
    return rows + report.qualification_detail(entry, spec, facts=facts)


def _not_yet_token(spec: Any) -> str:
    """`verdicts.NOT_YET` with ``spec``'s tier, as `verdicts._not_yet` writes it,
    so the words name the check run that reaches the evaluator."""
    return f"{verdicts.NOT_YET}|{int(getattr(spec, 'tier', 0) or 0)}"


def cmd_gate_show(args: argparse.Namespace) -> int:
    """Everything about one gate: what it settles, what it needs, how it last ran,
    and whether its control is demonstrated at this version.

    `last verdict` is the resolver's (`_resolved`), with why it is not current
    when it is not — an unqualified evaluator's in its qualification's words,
    never a crash's; `qualification` (and the known-good, known-bad, mutation
    and not-mutated rows under it) is read off the control entries by
    `verdicts.admission_state`, which never runs a fixture — `check` and `gate
    selftest` are the commands that spend that time.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    entry = registry.get(args.id)
    if entry is None:
        known = ", ".join(registry.ids()[:12]) or "(none registered)"
        raise NopekitError(f"no gate {args.id!r}. Registered: {known}")
    spec, fn = entry
    ok, reason = gates.availability(spec)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    verdict = view.verdict(spec.id)
    row = resolution.rows.get(spec.id)
    admission = verdicts.admission_state(root, spec, fn, projection=projection,
                                         ledger=ledger, anchors=resolution.anchors)

    needed_by = registry.needed_by(spec.id)
    # The evaluator's track record (P2.5a-D14): the contradictions the physical
    # results recorded against it, at this version and at earlier ones — keyed
    # by its code digest, so an edit to the evaluator starts its count again
    # while the earlier ones stay said.
    track = list((resolution.track or {}).get(spec.id) or ())
    code_now = verdicts.code_digest(spec, fn, anchors=resolution.anchors).digest
    snap = scores.for_gate(spec, root=root, current_code=code_now,
                           ledger_track=resolution.track)
    if args.json:
        _cli._dump({"gate": spec.to_dict(), "basis": gates.basis_of(spec),
               "score": snap.to_dict(),
               "needed_by": needed_by, "available": ok,
               "availability": reason,
               "last_verdict": _cli._resolved_row(verdict, resolution) if verdict else None,
               "last_selftest": _last_selftest(admission),
               "qualification": _qualification_view(spec.id, admission),
               "track_record": [dict(c._asdict(), this_version=c.code == code_now)
                                for c in track]})
        return 0

    _cli._say(gates.describe(spec))
    if spec.description:
        _cli._say(textwrap.indent(spec.description, "  "))
    _cli._say(f"  tier {int(spec.tier)}  pack {spec.pack or '(project)'}  "
         f"basis {gates.basis_of(spec)}  entry {spec.entry}")
    _cli._say(f"  {scores.score_line(snap)}")
    _cli._say(f"  claims: {', '.join(spec.claims) or '(none — this gate settles nothing)'}")
    _cli._say(f"  runnable here: {'yes' if ok else 'NO — ' + reason}")
    if spec.needs:
        missing = [need for need in spec.needs if need not in registry]
        _cli._say(f"  prerequisites: {', '.join(spec.needs)}"
             + (f" ({', '.join(missing)} not registered)" if missing else ""))
    if needed_by:
        _cli._say(f"  prerequisite of: {', '.join(needed_by)}")
    if getattr(spec, "operating_context", None):
        _cli._say(f"  {report.context_declared(spec.operating_context)}")
    if spec.negative_control:
        _cli._say(f"  control: {spec.negative_control.fixture} "
             f"(must {spec.negative_control.expect})")
        if spec.negative_control.note:
            _cli._say(f"           {spec.negative_control.note}")
    else:
        _cli._say("  control: NONE — this gate cannot be shown to fail, so it is a logger")
    stale = f" (stale: {row.stale_reason})" if row is not None and row.stale_reason else ""
    shown = (report.verdict_line(verdict, admission.qualification) if verdict
             and verdict.unqualified else verdict.render() if verdict else "(never run)")
    _cli._say(f"  last verdict: {shown + stale if verdict else shown}")
    pruned_by = (list(verdict.blocked_by or ()) or [""])[0] if verdict else ""
    for line in _qualification_rows(spec.id, spec, admission, pruned_by=pruned_by):
        _cli._say(line)
    _cli._say(f"  {report.track_words(spec.id, track, code_now)}")
    return 0


def _selftest_code(*, broken: int, baselines_failed: int, exercised: int,
                   allow_empty: bool) -> int:
    """`gate selftest`'s one exit code, in both modes.

    1 on a control that did not fire (or crashed, or is gone), on a pack gate
    that failed its own baseline, and on a run that exercised no control at all.
    That last one is `--allow-empty`'s to waive and nobody else's. What slipped
    through (cli:H8): with nothing registered the text path printed "no controls
    to run" and returned 0, and the JSON path said `"ok": true` — a selftest that
    passes by running nothing is a logger, the thing this command exists to
    catch (PLAN G3). A tooling skip is not exercise: it tested nothing.
    """
    if broken or baselines_failed:
        return 1
    if exercised == 0 and not allow_empty:
        return 1
    return 0


def _selftest_summary(evaluators: int, elapsed: float, qualified: int, unqualified: int,
                      skipped: int) -> str:
    """`<n> evaluators in <t>: <q> qualified, <u> unqualified, <s> skipped` — one
    spelling for both modes, and the last line of a clean run (the fresh-clone
    transcript matches it there). In qualification's words (P2.3-D18): it was
    `<n> control(s) in <t>: <f> fired, <b> BROKEN, <k> skipped (tooling)`, two
    Never-says for the known-bad half alone. *Rejected:* GLOSSARY §9's "6 fail
    as required, 0 pass (unqualified)" — written for the known-bad half alone,
    before qualification had a known-good half and a mutation pass (on the
    check-in list as a GLOSSARY edit). A skip is a missing tool's: availability
    is asked once, before either control."""
    return report.HUMAN["qualification"]["selftest_summary"].format(
        n=evaluators, t=human_duration(elapsed), q=qualified, u=unqualified, s=skipped)


def _say_empty(allow_empty: bool, why: str) -> None:
    """The line under a summary that counted zero controls exercised."""
    if allow_empty:
        _cli._say(f"note: no control ran ({why}) — allowed by --allow-empty")
    else:
        _cli._say(f"no control ran ({why}), so no gate was shown able to fail — a "
             f"selftest that exercises nothing is not a pass (--allow-empty if "
             f"nothing is expected here)")


def _selftest_one(root: str, spec: Any, fn: Any, ctx: gates.GateContext, *,
                  projection: dict | None, record: bool, now: str,
                  anchors: verdicts.Anchors, digests: FileDigests
                  ) -> tuple[Verdict, verdicts.Admission | None]:
    """One evaluator qualified as `check` qualifies it, and the row `gate
    selftest` reports: ``(row, admission)``.

    Where the gate's tools are missing nothing runs and nothing is filed: the
    row is `gates.selftest`'s own skip, and there is no admission. Otherwise
    `verdicts.admission` with `force=True` runs both controls and, for an
    evaluator not from a bundled pack, the mutation pass, and files them
    (`record`); the row passes exactly when the evaluator is qualified, its
    detail the qualification line (JUnit's message). Its time is the wall time
    of that one call.
    """
    ok, _why = gates.availability(spec)
    if not ok:
        return gates.selftest(spec, fn, ctx), None
    clock = time.perf_counter()
    judged = verdicts.admission(root, spec, fn, ctx, force=True, record=record,
                                projection=projection, digests=digests, anchors=anchors,
                                when=now)
    elapsed = round(time.perf_counter() - clock, 6)
    base: dict[str, Any] = {"gate": f"{spec.id}#selftest", "tier": Tier(int(spec.tier)),
                            "pack": spec.pack or "", "claims": [], "duration_s": elapsed}
    entry = judged.entry
    numbers: dict[str, Any] = ({"measured": entry.measured, "limit": entry.limit,
                                "units": entry.units} if entry is not None else {})
    if judged.state == "undemonstrated":
        return Verdict(passed=False, skipped=True,
                       skip_reason=judged.reason or "its tooling is not available",
                       **base), judged
    line = _selftest_line(spec.id, judged)
    return Verdict(passed=judged.state == "admitted", detail=line, **numbers, **base), judged


def _selftest_line(gate_id: str, judged: verdicts.Admission) -> str:
    """The evaluator's qualification line, or — with no facts recorded — its
    reason in the table's words."""
    if judged.qualification is not None:
        return report.qualification_line(gate_id, judged.qualification)
    q = report.HUMAN["qualification"]
    return (f"{gate_id}{q['id_sep']}{report.qualification_reason(judged.reason)} "
            f"{q['unqualified']}")


def _isolation_notes(root: str, registry: gates.Registry, spec: Any, fn: Any,
                     ctx: gates.GateContext) -> list[str]:
    """P2.2-D13's hand-off, for a project's edges (P2.3-D20): every prerequisite
    of ``spec`` must PASS ``spec``'s known-bad control, built on the host its
    control gets (the known-good design); one that does not pre-empts the
    control wherever both run. A diagnostic printed under the line — never part
    of the qualification, never cached; the words are `pack validate`'s.
    *Rejected:* inside the line or a condition of *qualified* (the line and the
    word stay GLOSSARY §2's); in `check` (a third run per dependent per miss)."""
    closure = [s for s in gates.plan(registry, [spec]) if s.id != spec.id]
    if not closure:
        return []
    out_dir = tempfile.mkdtemp(prefix="nopekit-isolation-")
    try:
        host = verdicts.known_good_context(root, ctx) or ctx
        try:
            bad = gates.run_fixture(spec, fn, host, trace=None, out_dir=out_dir,
                                    fixture_root=root)
        except NopekitError:
            return []
        notes = []
        for need in closure:
            entry = registry.get(need.id)
            if entry is None or not gates.availability(need)[0]:
                continue
            verdict = gates.run_gate(entry[0], entry[1], bad)
            if verdict.outcome != "pass":
                word = report.HUMAN["outcome"].get(verdict.outcome, verdict.outcome)
                body = ((verdict.error if verdict.outcome == "error" else
                         verdict.skip_reason if verdict.outcome == "skipped" else
                         verdict.detail) or "no reason given").splitlines()[0]
                notes.append(f"note: {spec.id}: " + report.HUMAN["qualification"][
                    "isolation"].format(need=need.id, gate=spec.id, word=word, body=body))
        return notes
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def cmd_gate_selftest(args: argparse.Namespace) -> int:
    """Run every gate against its own known-bad input, and fail if one does not fail.

    This is rule 5 with a return code. `passed` on one of these lines means *the
    gate correctly rejected input that is known to be bad* — it measures the
    instrument, not the design.

    Exit 1 covers three outcomes, not one: a gate that PASSED its known-bad
    fixture (it is not measuring what it claims), a gate that CRASHED on it
    (refusing by exploding is not detecting), and a fixture that is missing or
    broken (the control is gone, so the gate is unproven). A gate whose tooling
    is absent SKIPS and does not fail the command — nothing was tested, and that
    is already visible as BLOCKED in the readiness report. A run in which no
    control ran at all exits 1 too, unless `--allow-empty` says that is expected
    (`_selftest_code`).

    Every tier runs by default. Capping the default at tier 0 would leave the
    expensive gates — the ones nobody re-reads — permanently unproven, which is
    the exact shape of the failure this command exists to catch.

    **Two modes.** Inside a project this runs the project's controls against the
    project's model. With no project — the repository root, where `CLAUDE.md`
    tells a pack author to run it — or with `--pack`, it runs **pack mode**
    (`_selftest_packs`). What slipped through (S-09): the command needed a
    project and exited 2 at the root, so the merge check `CLAUDE.md` and
    `CONTRIBUTING.md` prescribe could not run where they prescribe it, and CI ran
    it only inside the bracket, which loads no pack at all. The branch comes
    before `_root`, `_lock`, `_load` and `_projection` (cli:H8): each of them
    assumes a project, and a broken model must not stop a pack's controls.

    **Project mode files what it demonstrates** (D-07, S-08). Every selected
    control runs — fixture and gate, never served from the cache — through
    `verdicts.admission(..., force=True)`, the same code `check` runs a control
    with, so the entry it files is byte for byte the one `check` would: a
    project fixture is handed the known-good design (`selftest/known_good.py`,
    D-27), a pack's the live host; each gets its own emptied scratch under
    `.nopekit/out/controls/<gate>/`. A measurement becomes a control entry
    (`.nopekit/verdicts/<gate>/control-<rho16>-<out8>.json`, O_EXCL: an
    unchanged control re-creates the same name and writes nothing) and a control
    obs row; a crash or an unusable fixture is remembered and never cached.
    `--no-record` writes none of it. What slipped through before: the verdicts
    went to the run history only, so `check` never learned a control had been
    shown to fire and `gate show` read "(never run)" forever (S-08). The rows
    carry no claims: proof that the instrument works must never resolve one.
    """
    junit_arg = _cli._junit_arg(args)
    root = store.find_root(getattr(args, "dir", None))
    junit = _cli._junit_unlink(args, junit_arg, root=root)
    if root is None or args.pack:
        return _selftest_packs(args, root, junit)

    max_tier = _cli.ALL_TIERS if args.tier is None else int(args.tier)
    selection = list(args.gates or []) + list(args.only or [])
    record = not args.no_record
    now = _cli.utcnow_iso()

    with _cli._lock(root):
        ledger = _cli._load(root)
        registry, _ = _cli._registry(root, ledger, strict=True)
        model, projection = _cli._projection(root, ledger)
        # The context's tier is a real one: `ALL_TIERS` is a selection, not a
        # tier a gate can read. What slipped through (critique of P2.3): a
        # project gate that read `ctx.tier` was handed 99, and its control entry
        # was refused by its own reader (`reads.tier must be one of [0, 1, 2,
        # 3]`), so `gate selftest` at its default crashed on it.
        ctx = _cli._context(root, ledger, model, projection, min(max_tier, int(Tier.EXTERNAL)),
                       quiet=args.json)
        # Private, on purpose: `--only` must mean exactly what it means for
        # `check`, and a second copy of the id/pack/glob matching rule would
        # eventually disagree with the first — always in the permissive
        # direction, which here would silently test fewer controls than asked.
        specs = gates._selected(registry, max_tier, selection or None)
        # The sweep's anchors, not each control's defaults: an entry spells its
        # paths against them, and a different spelling is a different
        # rho_control — `gate selftest` would file a second entry beside the one
        # `check` filed for the same demonstration.
        anchors = verdicts.anchors_for(root, registry, out_dir=ctx.out_dir)
        digests = FileDigests()

        started = time.perf_counter()
        results: list[Verdict] = []
        judged: dict[str, verdicts.Admission] = {}
        for spec in specs:
            pair = registry.get(spec.id)
            if pair is None:                        # pragma: no cover - defensive
                continue
            verdict, admission = _selftest_one(root, spec, pair[1], ctx,
                                               projection=projection, record=record, now=now,
                                               anchors=anchors, digests=digests)
            results.append(verdict)
            if admission is not None:
                judged[spec.id] = admission
            if not args.json:
                if verdict.skipped:
                    _cli._say(f"{spec.id}{report.HUMAN['qualification']['id_sep']}"
                         f"{report.HUMAN['outcome']['skipped']}: {verdict.skip_reason}")
                else:
                    _cli._say(verdict.detail)
                    for row in _held_why(admission):
                        _cli._say(row)
                    for note in _isolation_notes(root, registry, spec, pair[1], ctx):
                        _cli._say(note)
        elapsed = time.perf_counter() - started
        installed = packs.installed(root, ledger=ledger)

    skipped = [v for v in results if v.skipped]
    qualified = [v for v in results if v.ok]
    unqualified = [v for v in results if not v.ok and not v.skipped]
    code = _selftest_code(broken=len(unqualified), baselines_failed=0,
                          exercised=len(qualified) + len(unqualified),
                          allow_empty=args.allow_empty)
    written = _cli._junit_write(junit, lambda: report.render_selftest_junit(
        results, exit_code=code, when=now))

    if args.json:
        _cli._dump({"mode": "project",
               "packs": [_pack_row(name, root) for name in installed],
               "selftests": [_cli._verdict_row(v) for v in results],
               "baselines": None,
               # `broken`, `skipped` and their counts keep 860ffa6's meaning and
               # spelling (P2.1-D12): every control row that does not pass —
               # what fails the run — and every skipped one, by its
               # `<gate>#selftest` id; `fired` is the rest. What slipped through
               # (review of P2.3): P2.3 narrowed `broken` to the known-bad half
               # and bared its ids, so a consumer matching
               # `bracket.x#selftest` matched nothing, and a gate whose
               # known-good control failed failed the run while absent from
               # `broken`. The paired view is the new keys alone.
               "broken": [v.gate for v in unqualified],
               "skipped": [v.gate for v in skipped],
               "unqualified": [_bare(v.gate) for v in unqualified],
               "qualifications": [_qualification_view(gid, a) for gid, a in judged.items()],
               "counts": {"controls": len(results), "fired": len(qualified),
                          "broken": len(unqualified), "skipped": len(skipped),
                          "qualified": len(qualified), "unqualified": len(unqualified)},
               "allow_empty": bool(args.allow_empty),
               "junit": written,
               "ok": code == 0})
        return code

    _cli._say(_selftest_summary(len(results), elapsed, len(qualified), len(unqualified),
                           len(skipped)))
    if len(qualified) + len(unqualified) == 0:
        _say_empty(args.allow_empty,
                   "no gates registered" if not results else "every control skipped")
    return code


# --------------------------------------------------------------------------- #
# gate selftest, pack mode:  the gate on the gates, where the packs are
# --------------------------------------------------------------------------- #
def _pack_row(name: str, root: str) -> dict[str, str]:
    """One installed pack as `gate selftest --json` lists it in project mode:
    its name, where it resolved from, and which search root that was."""
    pack_dir = packs.find(name, root) or ""
    return {"name": name, "dir": pack_dir,
            "origin": packs.origin_of(pack_dir, root) if pack_dir else "missing"}


def _packs_under(base: str) -> list[str]:
    """Pack directories directly inside `base`, sorted — by `packs.discover_dirs`'
    rules: a `pack.json` makes a directory a pack, and names starting `.` or `_`
    are never one (`packs/__init__.py` sits beside the bundled packs)."""
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return []
    return [os.path.join(base, entry) for entry in entries
            if not entry.startswith((".", "_"))
            and os.path.isfile(os.path.join(base, entry, packs.MANIFEST_NAME))]


#: The `skip_reason` prefix of a control `_read_back` could not count: its pack's
#: demonstration stopped before it, or did not add up. Not a tooling skip, so it
#: is left out of the `skipped (tooling)` count; the pack's own problem row is
#: what fails the run.
_NOT_RUN = "not run: "


def _bare(gate_id: str) -> str:
    """A control's gate id without `gates.selftest`'s `#selftest` suffix."""
    return gate_id[: -len("#selftest")] if gate_id.endswith("#selftest") else gate_id


def _pack_targets(args: argparse.Namespace, root: str | None) -> tuple[list[tuple[str, str]], list[str]]:
    """`([(name, pack dir)], notes)`: what pack mode demonstrates, in order.

    * `--pack DIR` — that pack, or, for a directory that is not one, every pack
      directly inside it (`--pack packs/`, `--pack ~/.nopekit/packs`). A
      directory holding none is a note and zero targets, which the exit code then
      refuses unless `--allow-empty`.
    * `--pack NAME` — resolved like a project resolves it, but with
      `$NOPEKIT_PACK_PATH` and `~/.nopekit/packs` searched only under
      `--user-packs`; inside a project its `.nopekit/packs/` is searched too.
    * neither — every bundled pack, plus the env and user packs under
      `--user-packs`, first-found-wins by directory name as discovery resolves it.

    What slipped through without the switch (S-87): the env and user entries
    outrank the bundled packs, so on a pack author's machine a same-named copy in
    `~/.nopekit/packs` would have been the one demonstrated while every line
    named the bundled one. The machine does not get to choose what the merge
    check tests. *Rejected:* refusing to run while a user pack shadows a bundled
    one — the author's copy is often the point, and `--user-packs` names it.
    """
    include = bool(getattr(args, "user_packs", False))
    project = root or ""          # "" keeps search_paths from finding one itself
    out: list[tuple[str, str]] = []
    notes: list[str] = []
    seen: set[str] = set()

    def add(pack_dir: str) -> None:
        pack_dir = os.path.abspath(pack_dir)
        key = os.path.normcase(pack_dir)
        if key not in seen:
            seen.add(key)
            out.append((os.path.basename(pack_dir.rstrip(os.sep)), pack_dir))

    if args.pack:
        for value in args.pack:
            if os.path.isdir(value):
                if os.path.isfile(os.path.join(value, packs.MANIFEST_NAME)):
                    add(value)
                    continue
                inside = _packs_under(value)
                if not inside:
                    notes.append(f"{os.path.abspath(value)} holds no pack: no "
                                 f"{packs.MANIFEST_NAME} in it or directly below it")
                for pack_dir in inside:
                    add(pack_dir)
                continue
            if os.sep in value or (os.altsep and os.altsep in value):
                raise NopekitError(f"--pack {value}: no such directory")
            found = packs.find(value, project, include_env=include, include_user=include)
            if found is None:
                looked = packs.search_paths(project, existing_only=False,
                                            include_env=include, include_user=include)
                where = "\n  ".join(looked) or "(no search paths)"
                extra = "" if include else (
                    f"\n($NOPEKIT_PACK_PATH and ~/.nopekit/packs are searched only "
                    f"with --user-packs)")
                raise NopekitError(f"no pack named {value!r} — searched:\n  {where}{extra}")
            add(found)
        return out, notes

    claimed: set[str] = set()
    for base in packs.search_paths(project, include_env=include, include_user=include):
        for pack_dir in _packs_under(base):
            name = os.path.normcase(os.path.basename(pack_dir))
            if name in claimed:
                continue                  # shadowed, exactly as a project would see it
            claimed.add(name)
            add(pack_dir)
    return out, notes


def _selftest_packs(args: argparse.Namespace, root: str | None, junit: str | None) -> int:
    """`gate selftest` in pack mode: each target through `packs.demonstrate`.

    Per gate, the same three runs `pack validate` makes: the pack's own baseline
    must pass, the control must fire, and it must still fire against an empty
    host (the seal probe). `demonstrate` is the one implementation of those rules;
    this function only picks the packs, reads the result back per gate, and
    renders it. Every run gets a temp `out_dir` that is removed afterwards, and
    nothing is recorded — no project, no ledger, no run history (Q1.8).

    The tier ceiling defaults to EXTERNAL: every control, as in a project. A gate
    named explicitly (positionally or `--only`) runs above an explicit `--tier`,
    because naming it is the opt-in to its cost — `gates._selected`'s rule, used
    here per pack so the matching can never disagree with a project's.

    Reading `Demonstration` back per gate needs each pack's gate list, which it
    does not carry: counts and problem lines only. So each pack is loaded first
    through `packs._load_dir` — the loader `demonstrate` itself uses, from the
    same directory — into a registry of its own. A module is executed once per
    process and reused after that, so the second load costs a lookup and cannot
    see different code. The counts must then add up: if `demonstrate` ran a
    different number of controls from the gates it was given, none of that
    pack's controls is counted as fired. *Rejected:* re-running the baseline and
    control here per gate — a second copy of the rules, which drifts from
    `demonstrate` in whichever direction nobody tests (D-25).
    """
    ceiling = int(Tier.EXTERNAL) if args.tier is None else int(args.tier)
    selection = [p for p in list(args.gates or []) + list(args.only or []) if str(p).strip()]
    targets, notes = _pack_targets(args, root)
    started = time.perf_counter()

    # Pass 1: what each pack registers, and which of its gates the selection picks.
    plans: list[dict[str, Any]] = []
    hit: set[str] = set()
    every_pack_loaded = True
    for name, pack_dir in targets:
        plan: dict[str, Any] = {
            "name": name, "dir": pack_dir, "origin": packs.origin_of(pack_dir, root or ""),
            "specs": [], "chosen": [], "problems": [],
        }
        plans.append(plan)
        registry = gates.Registry()
        try:
            packs._load_dir(name, pack_dir, registry)
        except NopekitError as exc:
            plan["problems"].append(f"{packs.GATES_DIR}/: {exc}")
            every_pack_loaded = False
            continue
        plan["specs"] = registry.specs()
        if not selection:
            plan["chosen"] = [s.id for s in registry.by_tier(ceiling)]
            continue
        chosen: set[str] = set()
        for pattern in selection:
            try:
                picked = gates._selected(registry, ceiling, [pattern])
            except NopekitError:
                continue              # no hit in THIS pack; another may have it
            if picked:
                hit.add(pattern)
                chosen.update(s.id for s in picked)
        plan["chosen"] = [s.id for s in plan["specs"] if s.id in chosen]

    unmatched = [p for p in selection if p not in hit]
    if unmatched and every_pack_loaded:
        # A pack that did not load might have held the gate, so only a complete
        # picture may refuse the name; otherwise the load failure is reported.
        raise NopekitError(
            f"no gate in {', '.join(n for n, _ in targets) or 'no pack'} matches "
            f"{', '.join(repr(u) for u in unmatched)} — running zero controls and "
            f"calling it a clean selftest is the failure this command exists to prevent")

    # Pass 2: demonstrate, then read the result back per chosen gate.
    controls: list[Verdict] = []
    baselines: list[Verdict] = []
    failed_rows: list[tuple[str, str]] = []      # (label, why): each pack-level problem
    with tempfile.TemporaryDirectory(prefix="nopekit-selftest-",
                                     ignore_cleanup_errors=True) as scratch:
        for index, plan in enumerate(plans):
            if plan["chosen"]:
                # Up to the dearest gate named: naming it opted into its cost.
                tier = max([ceiling] + [int(s.tier) for s in plan["specs"]
                                        if s.id in plan["chosen"]])
                shown = packs.demonstrate(
                    plan["dir"], tier=tier,
                    out_dir=os.path.join(scratch, f"{index:03d}-{plan['name']}"))
                _read_back(plan, shown, tier)
                # An isolation check its prerequisite's tools left unrun: said,
                # never dropped (review of P2.2; `Demonstration.unchecked`).
                notes.extend(entry for entry in shown.unchecked
                             if entry.partition(": ")[0] in plan["chosen"])
            for problem in plan["problems"]:
                failed_rows.append((plan["name"], problem))
            controls.extend(plan.get("controls", []))
            baselines.extend(plan.get("baselines", []))
    elapsed = time.perf_counter() - started
    now = _cli.utcnow_iso()

    qualified = [v for v in controls if v.outcome == "pass"]
    unqualified = [v for v in controls if v.outcome in ("fail", "error")]
    skipped = [v for v in controls if v.outcome == "skipped"
               and not v.skip_reason.startswith(_NOT_RUN)]
    code = _selftest_code(broken=len(unqualified), baselines_failed=len(failed_rows),
                          exercised=len(qualified) + len(unqualified),
                          allow_empty=args.allow_empty)
    written = _cli._junit_write(junit, lambda: report.render_selftest_junit(
        controls, exit_code=code, when=now, baselines=baselines))

    if args.json:
        _cli._dump({"mode": "pack",
               "tier": ceiling,
               "packs": [{"name": p["name"], "dir": p["dir"], "origin": p["origin"],
                          "gates": list(p["chosen"]),
                          "fired": sum(1 for v in p.get("fired", [])),
                          "qualified": sum(1 for v in p.get("controls", []) if v.ok),
                          "broken": [_bare(v.gate) for v in p.get("controls", [])
                                     if v.outcome in ("fail", "error")],
                          "skipped": [_bare(v.gate) for v in p.get("controls", [])
                                      if v.outcome == "skipped"
                                      and not v.skip_reason.startswith(_NOT_RUN)],
                          "baselines_failed": [v.gate for v in p.get("baselines", [])
                                               if v.outcome in ("fail", "error")],
                          "problems": list(p["problems"])} for p in plans],
               "notes": notes,
               "selftests": [_cli._verdict_row(v) for v in controls],
               "baselines": [_cli._verdict_row(v) for v in baselines],
               "broken": [_bare(v.gate) for v in unqualified],
               "skipped": [_bare(v.gate) for v in skipped],
               "baselines_failed": [v.gate for v in baselines if v.outcome in ("fail", "error")],
               # Every evaluator's line (critique of the P2.3 design: in pack mode
               # a qualified evaluator's line was printed nowhere, so "54 read
               # the line" could not be observed): here, and under `-v` in text.
               "qualifications": [q for p in plans for q in p.get("qualifications", [])],
               "counts": {"controls": len(qualified) + len(unqualified) + len(skipped),
                          "fired": sum(len(p.get("fired", [])) for p in plans),
                          "broken": len(unqualified), "skipped": len(skipped),
                          "qualified": len(qualified), "unqualified": len(unqualified),
                          "baselines_failed": sum(1 for v in baselines
                                                  if v.outcome in ("fail", "error"))},
               "allow_empty": bool(args.allow_empty),
               "junit": written,
               "ok": code == 0})
        return code

    for note in notes:
        _cli._say(f"note: {note}")
    verbose = bool(getattr(args, "verbose", False))
    for plan in plans:
        line = _pack_line(plan, filtered=bool(selection), ceiling=ceiling)
        if line:
            _cli._say(line)
        for q in plan.get("qualifications", []):
            if verbose or q["token"]:
                _cli._say(q["line"])
        # A qualification's own problem restates its line, which is printed.
        lead = report.unqualified_text("")
        for problem in plan["problems"]:
            if not problem.startswith(tuple(f"{q['gate']}: {lead}"
                                            for q in plan.get("qualifications", []))):
                _cli._say(f"problem: {problem}")
    _cli._say(_selftest_summary(len(qualified) + len(unqualified) + len(skipped), elapsed,
                           len(qualified), len(unqualified), len(skipped)))
    if not qualified and not unqualified:
        _say_empty(args.allow_empty, "no pack to demonstrate" if not targets
                   else "every control skipped" if skipped else "no gate selected")
    return code


def _read_back(plan: dict[str, Any], shown: Any, tier: int) -> None:
    """Turn one `packs.demonstrate` result into per-gate qualification rows.

    `demonstrate` judges each gate in scope (`Demonstration.qualifications`:
    its facts, which `verdicts._qualification` decides), lists every defect as
    `"<gate id>: <why>"` — a qualification that does not hold, an unsealed or
    unisolated control, a pack-level defect naming no gate — `"<gate id>
    (<reason>)"` per tooling skip, and a count of controls run. An evaluator is
    qualified here when the judge says so AND no problem names it (an unsealed
    control is a pack defect whatever it qualified on). Sets
    `plan["controls"]` (one row per gate, passing iff qualified, its detail the
    line), `plan["baselines"]` (the known-good half, for JUnit's suite),
    `plan["qualifications"]` and `plan["fired"]`, and appends to
    `plan["problems"]`.
    """
    name = plan["name"]
    in_scope = [s for s in plan["specs"] if int(s.tier) <= tier]
    ids = {s.id for s in in_scope}
    named: dict[str, list[str]] = {}
    for line in shown.problems:
        gate_id, sep, why = line.partition(": ")
        if sep and gate_id in ids:
            named.setdefault(gate_id, []).append(line)
        plan["problems"].append(line)
    tooling: dict[str, str] = {}
    for entry in shown.skipped:
        gate_id, sep, reason = entry.partition(" (")
        if sep and gate_id in ids:
            tooling[gate_id] = reason[:-1] if reason.endswith(")") else reason
        else:
            plan["problems"].append(f"skipped an unknown gate: {entry}")

    # The counts must add up before a single evaluator is called qualified.
    # Every gate in scope either skipped for tooling or ran its controls; a
    # demonstration that stopped early (no baseline file) or dropped a gate ran
    # fewer.
    expected = len(ids) - len(tooling)
    complete = shown.ran == expected
    if not complete and not plan["problems"]:
        plan["problems"].append(
            f"the demonstration ran {shown.ran} control(s) of the {expected} this "
            f"pack's gates call for — none of its evaluators is counted as qualified")

    controls: list[Verdict] = []
    baselines: list[Verdict] = []
    qualifications: list[dict] = []
    fired: list[str] = []
    for spec in in_scope:
        if spec.id not in plan["chosen"]:
            continue
        common = {"pack": spec.pack or name, "tier": Tier(int(spec.tier))}
        facts = shown.qualifications.get(spec.id)
        if spec.id in tooling:
            controls.append(Verdict(gate=f"{spec.id}#selftest", skipped=True,
                                    skip_reason=tooling[spec.id], **common))
            baselines.append(Verdict(gate=spec.id, skipped=True, skip_reason=tooling[spec.id],
                                     **common))
            continue
        if facts is None or not complete:
            reason = f"{_NOT_RUN}{name} could not be demonstrated"
            controls.append(Verdict(gate=f"{spec.id}#selftest", skipped=True,
                                    skip_reason=reason, **common))
            baselines.append(Verdict(gate=spec.id, skipped=True, skip_reason=reason, **common))
            continue
        token = verdicts._qualification(facts)
        line = report.qualification_line(spec.id, facts)
        ok = not token and not named.get(spec.id)
        if ok:
            qualifications.append({"gate": spec.id, "pack": name, "line": line, "token": ""})
        else:
            q = report.HUMAN["qualification"]
            shown_line = line if token else (line.rsplit(" ", 2)[0] + " " + q["unqualified"]
                                             if line.endswith(q["qualified"]) else line)
            qualifications.append({"gate": spec.id, "pack": name, "line": shown_line,
                                   "token": token or "problem"})
        if facts.known_bad == "fail":
            fired.append(spec.id)
        controls.append(Verdict(gate=f"{spec.id}#selftest", passed=ok, detail=line,
                                **common))
        # The known-good half in the table's words — never the raw outcome
        # token (`not-run`, `live`; review of P2.3).
        q = report.HUMAN["qualification"]
        baselines.append(Verdict(gate=spec.id, passed=facts.known_good == "pass",
                                 detail=f"{q['known_good']} "
                                        f"{q['outcome'].get(facts.known_good, facts.known_good)}",
                                 **common))
    plan["controls"] = controls
    plan["baselines"] = baselines
    plan["qualifications"] = qualifications
    plan["fired"] = fired


def _pack_line(plan: dict[str, Any], *, filtered: bool, ceiling: int) -> str:
    """One pack's row: `beam-analytic (bundled) : 8 qualified` (P2.3-D18).

    `(origin)` because a pack that is not the one you are editing looks exactly
    like one that is (`packs.origin_of`). Nothing for a pack a gate filter left
    untouched: it was not part of this run. No outcome tag: a qualification is
    not an outcome (GLOSSARY §1), and `[FAIL]` named three things at once.
    """
    controls = plan.get("controls", [])
    problems = plan["problems"]
    q = report.HUMAN["qualification"]
    if not controls and not problems:
        if filtered:
            return ""
        what = "no gates" if not plan["specs"] else f"no gate at or below tier {ceiling}"
        return f"{plan['name']} ({plan['origin']}) : {what}"
    qualified = sum(1 for v in controls if v.outcome == "pass")
    unqualified = sum(1 for v in controls if v.outcome in ("fail", "error"))
    tooling = sum(1 for v in controls if v.outcome == "skipped"
                  and not v.skip_reason.startswith(_NOT_RUN))
    line = q["pack_row"].format(pack=plan["name"], origin=plan["origin"], q=qualified)
    if unqualified:
        line += q["pack_unqualified"].format(u=unqualified)
    if tooling:
        line += q["pack_skipped"].format(s=tooling)
    return line


# --------------------------------------------------------------------------- #
# report / why / decide
# --------------------------------------------------------------------------- #
def cmd_report(args: argparse.Namespace) -> int:
    """The readiness report: what is proven, what is not, and why.

    Prints the markdown by default because the markdown IS the deliverable — the
    thing you hand someone before they spend money. `--write` puts it at
    `REPORT.md` at the project root — an output git ignores (P2.5b-D17, PLAN
    D-14; it was the tracked `docs/readiness.md`, which drifted from its ledger,
    S-41) — writing the root ignore block's `/REPORT.md` first, so a project
    migrated before P2.5b never shows it untracked; and — whenever a decision
    exists — regenerates the decision log, `docs/decisions.md`, beside it: from
    checkpoint 1.3 `decide` writes one record and no generated document, so the
    log is an output of the command that writes outputs. `--milestone <m>`
    renders the report for one spend, as last evaluated (the package's REPORT.md
    is this, rendered from the boundary's re-run). `nopekit status` is the
    compressed terminal view of the same records.

    `strict=False` here is deliberate — a report must render on a machine where
    the packs are not installed — but the *failures it swallows* were being
    thrown away with the underscore, and so was the model-load error. The result
    was the worst artefact this tool can produce: a green-looking deliverable
    generated from a registry that is missing a pack, where every claim that
    pack covered reads UNCLAIMED because of an import error rather than because
    nobody wrote the gate. That is a lie about coverage, in the one document
    whose entire value is refusing to claim what it has not proven (rule 9), so
    both failures are now named in a banner directly under the headline.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, problems = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    stale_gates = resolution.stale_gates
    stale_reasons = _cli._stale_reasons(resolution)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    banner = _load_failure_banner(problems, model_error)
    params = _cli._shown_params(root, ledger, model, model_error, resolution, registry,
                           projection=projection)
    # Architecture phase 3b: amber beside the Checked section — never in it.
    amber_states: dict = {}
    if model is not None:
        traced = _cli._trace_for(root, model, projection, resolution)
        built = graph.of(root, view, resolution, registry, projection=projection, model=model,
                         views=params, bases=_cli._input_bases(root, ledger), trace=traced.trace)
        amber_states = _cli._amber_for(root, view, registry, built,
                                  graph.tokens(view, resolution, registry,
                                               gate_scores=gate_scores).claims, traced)
    amber_lines = [f"{cid}: {decisions.amber_text(found)}" for cid, found in
                   amber_states.items() if found.state in ("flips", "not-current")]
    milestone = None
    if getattr(args, "milestone", None):
        milestone = view.milestone(args.milestone)
        if milestone is None:
            said = report.HUMAN["export"]
            declared = [m.id for m in view.milestones]
            raise NopekitError(said["no_milestone"].format(
                name=args.milestone,
                declared=said["declared"].format(names=", ".join(declared))
                if declared else said["none_declared"]))
        if args.write:
            raise NopekitError(
                f"--write writes the project's report; the report for {milestone.id} is "
                f"written into its package by `nopekit export {milestone.id}`")

    if args.json:
        composed = claims.compositions(view, registry=registry, stale_gates=stale_gates,
                                       unseen_gates=claims.unseen_gates(resolution),
                                       gate_scores=gate_scores)
        extra: dict[str, Any] = {}
        if milestone is not None:
            # The milestone's own predicate (review of P2.5b, finding 10: the
            # JSON was the project's document — `ready` false beside a page
            # saying ready for the milestone), as last evaluated.
            found = claims.unresolved(view, composed, milestone)
            extra["milestone"] = {
                "name": milestone.id, "ready": found.ready, "last_evaluated": True,
                "required": list(claims.required_ids(view, milestone)),
                "unresolved": [{"id": c.id, "status": str(composed[c.id].status),
                                "cause": str(composed[c.id].cause.value)}
                               for c in found.unresolved],
                "missing": list(found.missing)}
        _cli._dump({
            **extra,
            "summary": claims.summarise(view, registry, stale_gates=stale_gates,
                                        gate_scores=gate_scores),
            "claims": {cid: str(c.status) for cid, c in composed.items()},
            "statuses": _cli._status_views(view, composed, stale_reasons),
            "errored": [cid for cid, c in composed.items() if c.errored],
            "coverage": claims.coverage(view, registry),
            "gaps": [need.to_dict() for need in claims.find_gaps(view, registry)],
            "verdicts": [_cli._resolved_row(v, resolution) for v in view.verdicts],
            "stale": bool(stale_gates),
            "stale_reason": _cli._stale_summary(resolution),
            "stale_gates": _cli._stale_gate_list(resolution),
            "problems": problems,
            "model_error": model_error,
            "coverage_understated": bool(banner),
            # P2.5a-D16: the rebuild prediction, additive.
            "rebuild": [found.to_dict() for found in claims.rebuild(view)],
            # SPEC decision 12, additive: as `status --json` holds them.
            "requirements": _cli._requirement_rows(view, composed, registry),
            # Architecture phase 3b, additive: amber, a display token beside
            # the statuses above.
            "amber": {cid: {"state": a.state, "why": a.why} for cid, a in
                      amber_states.items()},
        })
        return 0

    if args.write:
        with _cli._lock(root):
            # The ignore line before the file (D17): a project migrated before
            # P2.5b gains `/REPORT.md` and `/out/` inside its marked block.
            store.ensure_ignore_blocks(root)
            path = report.write_report(root, view, registry, stale_gates=stale_gates,
                                       model_error=model_error, params=params,
                                       stale_reasons=stale_reasons, amber=amber_lines,
                                       unseen_gates=claims.unseen_gates(resolution),
                                       gate_scores=gate_scores)
            if view.decisions:
                decisions.write_log(root, view)
        _cli._say(rel(path, root))
        # To stderr, because the one line on stdout is the path and scripts read
        # it. A caveat that breaks `report --write` as a shell substitution would
        # get silenced by whoever hit it, which is the opposite of the point.
        for line in banner:
            _cli._warn(line)
        return 0
    _cli.sys.stdout.write(_with_banner(
        report.render_markdown(view, registry, stale_gates=stale_gates,
                               model_error=model_error, root=root, params=params,
                               stale_reasons=stale_reasons, milestone=milestone,
                               amber=amber_lines,
                               unseen_gates=claims.unseen_gates(resolution),
                               gate_scores=gate_scores), banner))
    return 0


def _load_failure_banner(problems: list[str], model_error: str) -> list[str]:
    """The "this report understates coverage" banner, or `[]` when nothing failed.

    Counted rather than merely listed: "2 gate sources failed to load" is the
    sentence that makes a reader distrust the UNCLAIMED rows, and a reader who
    sees only a pack name at the bottom of a wall of markdown will not connect
    the two.
    """
    if not problems and not model_error:
        return []
    lines = ["> **This report is incomplete.** "
             f"{len(problems)} gate source(s) failed to load"
             + (" and the model did not load" if model_error else "")
             + ", so coverage below is UNDERSTATED: a claim may read "
             + report.words(ClaimStatus.UNCLAIMED).term
             + " because its gate never registered, not because no gate exists."]
    lines += [f"> - {problem}" for problem in problems]
    if model_error:
        lines.append(f"> - model: {model_error.splitlines()[0]}")
    return lines


def _with_banner(markdown: str, banner: list[str]) -> str:
    """Insert `banner` immediately after the report's `# ` headline.

    After rather than before, so the document still opens with its title and
    stays a valid readiness report; immediately after rather than at the end,
    because a caveat below the PROVEN table is a caveat nobody reads before
    quoting the PROVEN table.
    """
    if not banner:
        return markdown
    lines = markdown.splitlines()
    cut = next((i + 1 for i, line in enumerate(lines) if line.startswith("# ")), 0)
    merged = lines[:cut] + ["", *banner] + lines[cut:]
    return "\n".join(merged) + "\n"


def cmd_why(args: argparse.Namespace) -> int:
    """One parameter or claim's whole history, instead of the whole decision log.

    The context-window win: value, what it derives from, the rationale, every
    rejected alternative with the concrete reason it lost, the gates that protect
    it, the evidence that grounds it, and the decisions that moved it.

    Rendered from `_resolved`'s view (cli:H3): the gate lines are the effective
    verdicts, the claim's gates its registry coverage, a parameter's gates the
    ones that read it when they last ran. What slipped through before: this
    loaded the ledger alone — no registry, no cache — so it quoted whatever
    verdict the last `check` had written into the ledger, current or not.

    A parameter is read from the model (`modelio.param_view`: the value, and
    where it lives), and the gates that protect it from their last executed
    runs (`verdicts.last_read_sets`), never from a record. From checkpoint 1.3
    a parameter the model states entirely HAS no record — `check` stopped
    copying the model into the records, and the migration writes a param record
    only for what the model cannot hold — so a `why` that looked for one
    answered "no parameter named thickness" about the number the bracket's
    failing claim turns on; with the model mid-edit it still names it, and says
    the model does not load instead of a number (`_param_views`). What grounds
    it is derived from the extractions, the map `inputs` reads (`artifacts.value_grounding`,
    S-36). All of it through `_why_text`, which `claim show` shares.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _problems = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    text = _cli._why_text(root, ledger, registry, model, model_error, view, resolution,
                     args.name, projection=projection)
    if args.json:
        _cli._dump({"name": args.name, "why": text})
        return 0
    _cli.sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    """Record a decision — including, above all, what LOST and why.

    `--rejected "4.0 mm|it deflected 3.75 mm, 7.5x the limit"` is the highest-value
    thing this whole system stores. Without it every fresh context window
    re-proposes every settled number. A rejection with no reason is refused by
    `decisions.add`, which is why the flag takes a pair.

    A shim (spec §3.15): under the lock it migrates a legacy ledger first, then
    writes exactly one record, `decisions/<slug>.json`. It no longer regenerates
    `docs/decisions.md` — a second file per decision, and a generated one; the log
    is an output of `report --write` whenever a decision exists.

    `when` is the clock read here and nothing else. What slipped through (S-44):
    a `--when` flag backdated a decision, and since the log renders in storage
    order a backdated entry sat on top as the newest — the one command whose
    record says WHEN something was decided let the caller say it. Removed; the
    one caller-stated time left is `claim physical --when`, a result observed
    before it was typed in, until the signed result of P2.5 (D-12).
    """
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    rejected = _rejection_items(getattr(args, "rejection_parts", None) or ())

    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        _refuse_dangling_rejections(ledger, rejected)
        decision = decisions.add(
            ledger,
            title=args.title,
            summary=args.summary,
            when=now,
            rejected=rejected,
            params_changed=_cli._collect(args.param),
            claims_changed=_cli._collect(args.claim),
            body=args.body or "",
            evidence=_cli._collect(args.evidence),
        )
        path = store.write_record(root, "decisions", decision) or os.path.join(
            root, "decisions", f"{decision.id}.json")

    if args.json:
        _cli._dump(dict(decision.to_dict(), record=rel(path, root)))
        return 0
    _cli._say(f"{decision.id}  {decision.title}  ({decision.when})")
    for item in decision.rejected:
        _cli._say(f"  rejected {item.value}: {item.why}{report.rejection_suffix(item)}")
    # A preference is a person's (SPEC 14, invariant 13): `by` names a nominee,
    # and only that person's own `prefer` records it.
    preferred = [item for item in decision.rejected
                 if getattr(item, "type", "") == "preferred_against"]
    for item in preferred:
        line = report.HUMAN["rejection"]["records_it"].format(
            name=report._one(item.by), id=decision.id)
        if len(preferred) > 1:
            line += f" --value {shlex.quote(item.value)}"
        _cli._say(f"  {line}")
    _cli._say(f"  record: {rel(path, root)}")
    return 0


#: `decide --returns-if`'s grammar: `<claim> margin|value|limit <op> <number>`.
_RETURNS_IF = re.compile(r"^\s*(\S+)\s+(margin|value|limit)\s*(<=|>=|<|>)\s*(\S+)\s*$")


class _RejectedFlag(argparse.Action):
    """`--rejected VALUE|WHY[|EVIDENCE]`: opens one rejection in the ordered list
    the part-flags after it apply to (`_RejectionPart`)."""

    def __call__(self, parser: Any, namespace: Any, values: Any, option_string: Any = None
                 ) -> None:
        parts = list(getattr(namespace, self.dest, None) or [])
        parts.append(("rejected", option_string, values))
        setattr(namespace, self.dest, parts)


class _RejectionPart(argparse.Action):
    """`--type`, `--by`, `--returns-if`, `--returns-text`, `--input`: each applies
    to the `--rejected` before it, in the one ordered list `cmd_decide` reads —
    so a flag can never attach to the wrong loser by argparse's own grouping.
    *Rejected:* parallel `append` lists (the fifth `--type` would pair with
    whichever `--rejected` came fifth, whatever the order typed)."""

    def __call__(self, parser: Any, namespace: Any, values: Any, option_string: Any = None
                 ) -> None:
        parts = list(getattr(namespace, self.dest, None) or [])
        parts.append(("part", option_string, values))
        setattr(namespace, self.dest, parts)


def _rejection_items(parts: Iterable[tuple]) -> list[Any]:
    """`decide`'s rejections from its ordered flags (SPEC 14), each refused
    before anything is read with the reason and "Nothing was written."."""
    said = report.HUMAN["decide"]
    entries: list[dict[str, Any]] = []
    for kind, flag, value in parts:
        if kind == "rejected":
            entries.append({"raw": value, "flags": {}})
            continue
        if not entries:
            raise NopekitError(said["part_first"].format(flag=flag))
        entry = entries[-1]
        shown = report._one(str(entry["raw"]).split("|", 1)[0].strip())
        if flag in entry["flags"]:
            raise NopekitError(said["part_twice"].format(flag=flag, value=shown))
        entry["flags"][flag] = value
    items: list[Any] = []
    for entry in entries:
        raw = entry["raw"]
        pieces = [piece.strip() for piece in str(raw).split("|")]
        flags = entry["flags"]
        if len(pieces) < 2:
            # A single-piece value is passed through as a string so
            # `decisions.add` raises its own sentence about reasonless
            # rejections, which says more than anything this parser could.
            items.append(raw)
            continue
        value = pieces[0]
        item: dict[str, Any] = {"value": value, "why": pieces[1]}
        if len(pieces) > 2:
            item["evidence"] = "|".join(pieces[2:])
        kind = flags.get("--type")
        if kind is not None:
            if kind not in REJECTION_TYPES:
                close = difflib.get_close_matches(str(kind), REJECTION_TYPES, n=1, cutoff=0.6)
                raise NopekitError(said["bad_type"].format(
                    v=kind, guess=f' (did you mean "{close[0]}"?)' if close else ""))
            item["type"] = kind
        if "--returns-if" in flags and "--returns-text" in flags:
            raise NopekitError(said["both"].format(value=value))
        if "--returns-if" in flags:
            found = _RETURNS_IF.match(flags["--returns-if"])
            number = None
            if found:
                try:
                    number = float(found.group(4))
                except ValueError:
                    number = None
            if not found or number is None or not math.isfinite(number):
                raise NopekitError(said["grammar"].format(v=flags["--returns-if"]))
            item["returns_if"] = {"claim": found.group(1), "quantity": found.group(2),
                                  "comparator": found.group(3), "value": number}
        if "--returns-text" in flags:
            item["returns_if"] = {"text": flags["--returns-text"]}
        if "--by" in flags:
            if kind != "preferred_against":
                raise NopekitError(said["by_needs_type"].format(value=value))
            item["by"] = flags["--by"]
        elif kind == "preferred_against":
            raise NopekitError(said["preferred_needs_by"])
        if "--input" in flags:
            item["input"] = flags["--input"]
        items.append(item)
    return items


def cmd_prefer(args: argparse.Namespace) -> int:
    """The person's channel for a preference (SPEC 14, invariant 13): `nopekit
    prefer <decision> [--value VALUE]`, the shape of `claim physical`'s owner
    path. What it closes before it could slip through: `decide --rejected
    VALUE|WHY` records no who, so a preference the agent typed into a decision
    would have read as the person's — invariant 11's owner laundering, through
    another file.

    In order, refused with nothing written: a refused flag (`--who`, `--when`,
    before the project is read); a value that is not text; the decision; a
    preferred_against rejection in it; git's identity (`who`); an agent session
    or a pipe — refused outright, never recorded as counting for nothing; the
    rejections whose `by` names this identity; `--value` among them, or exactly
    one not yet recorded. Then the prompt, the decision's id typed by the
    person, and one sealed entry appended (`store.append_sealed`). A repeat
    writes nothing and exits 0. Under the lock it migrates a legacy ledger first
    and writes `preferences/<decision>.json` and nothing else; outside the lock
    it re-reads and prints the rejection as `claims.preference_state` composes
    it — never computed from the entry it wrote.
    """
    said = report.HUMAN["prefer"]
    signing = report.HUMAN["signing"]
    for flag, key in _cli.REFUSED_FLAGS.items():
        if getattr(args, key, None) is not None:
            raise NopekitError(said[key])
    for flag, value in (("<decision>", args.id), ("--value", args.value)):
        if value is not None and _not_text(value):
            raise NopekitError(signing["not_text"].format(flag=flag))
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    environ = dict(os.environ)
    isatty = bool(_cli.sys.stdin and _cli.sys.stdin.isatty())
    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        decision = next((d for d in ledger.decisions if d.id == args.id), None)
        if decision is None:
            raise NopekitError(said["no_decision"].format(id=args.id))
        preferred = [(i, item) for i, item in enumerate(decision.rejected or ())
                     if getattr(item, "type", "") == "preferred_against"]
        if not preferred:
            raise NopekitError(said["none_preferred"].format(id=decision.id))
        who = _cli.vcs.ident(root)
        if not who:
            raise NopekitError(signing["no_identity"])
        names = ", ".join(dict.fromkeys(report._one(item.by) for _i, item in preferred))
        marker = _cli._agent_marker(environ)
        if marker or not isatty:
            why = (signing["marker"].format(marker=marker) if marker
                   else signing["assume_pipe"])
            raise NopekitError(said["channel"].format(why=why, names=names, id=decision.id))
        mine = [(i, item) for i, item in preferred if claims.identity_matches(who, item.by)]
        if not mine:
            raise NopekitError(said["not_by"].format(id=decision.id, names=names, who=who))
        if args.value is not None:
            chosen = [(i, item) for i, item in mine if item.value == args.value]
            if not chosen:
                raise NopekitError(said["no_value"].format(
                    id=decision.id, value=args.value,
                    values=", ".join(repr(item.value) for _i, item in mine)))
            index, item = chosen[0]
            state = claims.preference_state(decision, item)
            if state is not None and state.state == "recorded":
                _cli._say(said["already"].format(name=report._one(state.name), value=item.value,
                                            when=state.when))
                return 0
        else:
            open_ = [(i, item) for i, item in mine
                     if getattr(claims.preference_state(decision, item), "state",
                                "") != "recorded"]
            if not open_:
                index, item = mine[0]
                state = claims.preference_state(decision, item)
                _cli._say(said["already"].format(name=report._one(item.by), value=item.value,
                                            when=getattr(state, "when", "")))
                return 0
            if len(open_) > 1:
                raise NopekitError(said["which"].format(
                    id=decision.id, n=len(open_),
                    values=", ".join(repr(it.value) for _i, it in open_)))
            index, item = open_[0]
        rows = [f"{decision.id} {report._one(decision.title)}",
                "  " + said["row"].format(value=item.value, why=report._one(item.why))]
        if item.returns_if is not None:
            rows.append("  " + said["returns_row"].format(
                condition=report.condition_text(item.returns_if)))
        rows.append("  " + signing["recorded_by"].format(who=report._one(who)))
        answer = _confirm(decision.id, rows)
        channel = _cli._channel(isatty, environ, answer, decision.id)
        entry = {"decision": decision.id, "value": item.value,
                 "name": claims.name_of(item.by),
                 "rejection_digest": claims.rejection_digest(decision, item),
                 "who": who, "when": now, "channel": channel}
        store.append_sealed(root, "preferences", decision.id, "preferences", entry)
        path = os.path.join(root, "preferences", f"{decision.id}.json")
        n = len(store.read_record(path, "preferences").raw)

    # Read back, outside the lock: the rejection as every reader composes it,
    # on the view `status` judges.
    ledger = _cli._load(root)
    registry, _problems = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=now, model=model)
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=resolution.stale_gates,
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    row = next(r for r in claims.rejection_rows(view, composed)
               if r.decision == args.id and r.index == index)
    ledger = view
    decision = next(d for d in view.decisions if d.id == args.id)
    if args.json:
        _cli._dump({"decision": decision.id,
               "recorded": {"who": who, "when": now, "channel": channel, "value": item.value},
               "entry": n, "record": f"preferences/{decision.id}.json",
               "rejection": row.to_dict()})
        return 0
    _cli._say(said["recorded"].format(name=report._one(item.by), value=item.value,
                                 id=decision.id, n=n))
    _cli._say(f"  {report._one(row.value)} — {report.rejection_facts(row, ledger)}")
    return 0


def _refuse_dangling_rejections(ledger: Ledger, items: Iterable[Any]) -> None:
    """`decide` refuses a return condition on no claim and an input that is no
    record, at write time (the reader reads both, R-10; `doctor` warns)."""
    said = report.HUMAN["decide"]
    claim_ids = {c.id for c in ledger.claims}
    input_ids = [a.id for a in ledger.inputs]
    for item in items:
        if not isinstance(item, dict):
            continue
        cid = (item.get("returns_if") or {}).get("claim")
        if cid is not None and cid not in claim_ids:
            raise NopekitError(said["no_claim"].format(cid=cid))
        aid = item.get("input")
        if aid is not None and aid not in input_ids:
            close = difflib.get_close_matches(str(aid), input_ids, n=3, cutoff=0.6)
            raise NopekitError(said["no_input"].format(
                aid=aid, close=f" — close: {', '.join(close)}" if close else ""))

