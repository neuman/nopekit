# SPDX-License-Identifier: Apache-2.0
"""CLI commands: packs and model (including model trace)."""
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
# packs
# --------------------------------------------------------------------------- #
def cmd_packs_list(args: argparse.Namespace) -> int:
    """Every discoverable pack, with where it came from and whether it is installed.

    Installed is a PROJECT fact (`meta.packs`), available is a filesystem fact.
    Keeping the two visibly apart answers the two questions people actually have:
    "why is this gate not running" (available, not installed) and "where did this
    gate come from" (installed, and shadowed by a copy earlier on the path).
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    installed = packs.installed(root, ledger=ledger)
    found = packs.discover_dirs(root)

    if args.json:
        _cli._dump({
            "installed": installed,
            "available": [{"name": manifest.name, "dir": directory,
                           "installed": manifest.name in installed,
                           **manifest.to_dict()}
                          for directory, manifest in found],
            "search_paths": packs.search_paths(root, existing_only=False),
        })
        return 0

    if not found:
        _cli._say("no packs found. Searched:")
        for path in packs.search_paths(root, existing_only=False):
            _cli._say(f"  {path}")
        return 0
    for directory, manifest in found:
        mark = "*" if manifest.name in installed else " "
        # WHERE a pack came from, always. A pack that is not the one you are editing
        # looks exactly like a pack that is: a tester pulled a fix, watched the gate
        # fail to appear, and lost ten minutes before finding that the live copy was
        # the one inside the installed wheel. Both this command and `doctor` showed
        # the stale pack without a hint that a second copy existed.
        origin = packs.origin_of(directory, root)
        _cli._say(f"{mark} {manifest.name:<18} {manifest.version:<8} "
             f"t{int(manifest.max_tier)}  [{origin}]  {manifest.description}")
        if args.verbose:
            _cli._say(f"    {directory}")
            _cli._say(f"    settles: {', '.join(manifest.settles) or '(nothing declared)'}")
    missing = [name for name in installed if not packs.find(name, root)]
    _cli._say(f"* = installed in this project ({len(installed)} of {len(found)} discoverable)")
    origins = sorted({packs.origin_of(d, root) for d, _m in found})
    if origins:
        _cli._say(f"  loaded from: {', '.join(origins)}"
             + ("   (`--verbose` for the exact path of each)" if not args.verbose else ""))
    if "bundled" in origins:
        _cli._say(f"  bundled packs live in {packs.BUNDLED_PACKS} — editing a checkout "
             f"elsewhere will not change them until you reinstall")
    for name in missing:
        _cli._say(f"{_cli._tag('FAIL')} {name} is in meta.packs but was not found on any search path")
    return 0


def cmd_packs_show(args: argparse.Namespace) -> int:
    """Tier 2 (`PACK.md`) for one pack, or tier 3 with `--ref <name>`.

    Separate commands for separate tiers on purpose: reading every installed
    pack's prose would cost more context than the entire rest of the project
    state, which is what the three-tier split exists to prevent.
    """
    root = _cli._root(args)
    if args.ref:
        text = packs.reference_doc(args.name, args.ref, root)
    else:
        text = packs.pack_doc(args.name, root)
    manifest = packs.read_manifest(packs.find(args.name, root) or "")

    if args.json:
        _cli._dump({"manifest": manifest.to_dict(),
               "references": packs.references(args.name, root),
               "doc": text})
        return 0
    if not args.ref:
        _cli._say(f"# {manifest.name} {manifest.version} — {manifest.description}")
        refs = packs.references(args.name, root)
        if refs:
            _cli._say(f"references (tier 3): {', '.join(refs)}  "
                 f"— `nopekit packs show {args.name} --ref <name>`")
        _cli._say("")
    _cli.sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def cmd_packs_skills(args: argparse.Namespace) -> int:
    """The live packs' PACK.md, lenses and skill files (architecture phase 6,
    SPEC 37): each ``skills/<name>/SKILL.md`` a pack holds, printed whole after
    its PACK.md and its ``lenses.md`` (the review dimensions SPEC §0.1's agent
    reads to find the claims it missed — no other command printed them, review
    of phase 6), for the agent to read before it works in that domain. Read, never
    installed: a skill installed into Claude Code would be there in every
    project, live pack or not. The packs are ``--pack`` names, else the
    project's live packs (`packs.installed`) that are found here, in project
    order. A live pack that is not found is a FAIL line and exit 1, as `packs
    list` says it."""
    root = _cli._root(args)
    named = [str(n).strip() for n in (getattr(args, "pack", None) or []) if str(n).strip()]
    names = named or packs.installed(root, ledger=_cli._load(root))
    found: list[tuple[str, str]] = []
    missing: list[str] = []
    for name in names:
        directory = packs.find(name, root)
        if directory:
            found.append((name, directory))
        else:
            missing.append(name)
    rows = []
    for name, directory in found:
        doc_path = os.path.join(directory, packs.DOC_NAME)
        doc = packs.pack_doc(name, root) if os.path.isfile(doc_path) else ""
        lenses_path = os.path.join(directory, packs.LENSES_NAME)
        lenses = (packs._read_text(lenses_path, f"{name} {packs.LENSES_NAME}")
                  if os.path.isfile(lenses_path) else "")
        rows.append({"name": name, "dir": directory,
                     "pack_md": {"path": doc_path, "text": doc},
                     "lenses": {"path": lenses_path, "text": lenses} if lenses else None,
                     "skills": [{"name": skill, "path": path,
                                 "text": packs._read_text(path, f"{name} skill {skill}")}
                                for skill, path in packs.skill_files(directory)]})
    index_only = bool(getattr(args, "index", False))
    if args.json:
        if index_only:
            def _ref_paths(d: str) -> list[str]:
                rdir = os.path.join(d, "references")
                if not os.path.isdir(rdir):
                    return []
                return [os.path.join(rdir, fn) for fn in sorted(os.listdir(rdir))
                        if fn.endswith(".md") and os.path.isfile(os.path.join(rdir, fn))]
            index_rows = [
                {
                    "name": r["name"],
                    "dir": r["dir"],
                    "pack_md": {"path": r["pack_md"]["path"],
                                "lines": len(r["pack_md"]["text"].splitlines())},
                    "lenses": ({"path": r["lenses"]["path"],
                                "lines": len(r["lenses"]["text"].splitlines())}
                               if r["lenses"] else None),
                    "skills": [{"name": s["name"], "path": s["path"],
                                "lines": len(s["text"].splitlines())}
                               for s in r["skills"]],
                    "references": _ref_paths(r["dir"]),
                }
                for r in rows
            ]
            _cli._dump({"packs": index_rows, "missing": missing})
        else:
            _cli._dump({"packs": rows, "missing": missing})
        return 1 if missing else 0
    if not rows and not missing:
        _cli._say("no live packs in this project — `nopekit packs list` shows what exists, "
             "`nopekit packs add <name>` makes one live")
        return 0
    if index_only:
        for row in rows:
            _cli._say(f"== {row['name']}  ({row['dir']})")
            if row["pack_md"]["text"]:
                n = len(row["pack_md"]["text"].splitlines())
                _cli._say(f"  PACK.md      ({n} lines)  {row['pack_md']['path']}")
            if row["lenses"]:
                n = len(row["lenses"]["text"].splitlines())
                _cli._say(f"  lenses.md    ({n} lines)  {row['lenses']['path']}")
            for skill in row["skills"]:
                n = len(skill["text"].splitlines())
                _cli._say(f"  skill/{skill['name']}  ({n} lines)  {skill['path']}")
            rdir = os.path.join(row["dir"], "references")
            if os.path.isdir(rdir):
                refs = [fn for fn in sorted(os.listdir(rdir))
                        if fn.endswith(".md") and os.path.isfile(os.path.join(rdir, fn))]
                if refs:
                    _cli._say(f"  references/  ({len(refs)} files): {', '.join(refs)}")
        _cli._say("read one pack with `nopekit packs skills --pack <name>`, or open any path above")
    else:
        for row in rows:
            if row["pack_md"]["text"]:
                _cli._say(f"== {row['name']}/{packs.DOC_NAME}  ({row['pack_md']['path']})")
                text = row["pack_md"]["text"]
                _cli.sys.stdout.write(text if text.endswith("\n") else text + "\n")
            if row["lenses"]:
                _cli._say(f"== {row['name']}/{packs.LENSES_NAME}  ({row['lenses']['path']})")
                text = row["lenses"]["text"]
                _cli.sys.stdout.write(text if text.endswith("\n") else text + "\n")
            for skill in row["skills"]:
                _cli._say(f"== {row['name']}/{packs.SKILLS_DIR}/{skill['name']}/{packs.SKILL_NAME}  "
                     f"({skill['path']})")
                text = skill["text"]
                _cli.sys.stdout.write(text if text.endswith("\n") else text + "\n")
    for name in missing:
        _cli._say(f"{_cli._tag('FAIL')} {name} is not on any search path" if named else
             f"{_cli._tag('FAIL')} {name} is in meta.packs but was not found on any search path")
    return 1 if missing else 0


def cmd_packs_validate(args: argparse.Namespace) -> int:
    """Run the same checks CI runs on a pack. Exit 1 if anything is wrong.

    Accepts a pack name or a directory, so a pack being written in place can be
    validated before it is anywhere a search path will find it.
    """
    root = store.find_root(getattr(args, "dir", None))
    target = args.name
    pack_dir = target if os.path.isdir(target) else (packs.find(target, root) or "")
    if not pack_dir:
        raise NopekitError(f"no pack {target!r} on any search path, and no such directory")
    # What `demonstrate` could not show here, printed rather than dropped: a gate
    # whose tools are absent was not demonstrated, and one above the tier was not
    # run. Neither is a problem (CI has no solvers), and neither may pass for a
    # demonstration either — silence would let it (S-12, tests:H8).
    notes: list[str] = []
    problems = packs.validate(pack_dir, notes=notes)

    if args.json:
        _cli._dump({"pack": pack_dir, "problems": problems, "notes": notes,
               "ok": not problems})
        return 1 if problems else 0
    for problem in problems:
        _cli._say(f"{_cli._tag('FAIL')} {problem}")
    for note in notes:
        _cli._say(f"note: {note}")
    if not problems:
        _cli._say(f"{_cli._tag('ok')} {pack_dir}: publishable")
        return 0
    _cli._say(f"{len(problems)} problem(s) in {pack_dir}")
    return 1


def cmd_packs_add(args: argparse.Namespace) -> int:
    """Opt this project into a pack: append it to `project.json`'s `packs`.

    Installed is a project decision, not a filesystem accident — a pack sitting
    in `~/.nopekit/packs` is available to every project on the machine and must
    not start contributing gates to this one until the project says so. The pack
    is loaded immediately, into a fresh registry, so a broken one fails here,
    where the user is looking, rather than in the middle of the next `check` —
    and before anything is written.

    A shim (spec §3.15): under the lock it migrates a legacy ledger first, then
    writes exactly one file, `.nopekit/project.json`. There is no `packs remove`
    (PLAN A-8): opting out is deleting the name from `packs` in that file, which
    is what the command did, and its verdict entries stay in the cache either way
    — orphans that never count and that `doctor` names.
    """
    root = _cli._root(args)
    now = _cli.utcnow_iso()
    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        added: list[str] = []
        names = list(ledger.meta.packs or [])
        for name in args.names:
            if not packs.find(name, root):
                looked = "\n  ".join(packs.search_paths(root, existing_only=False))
                raise NopekitError(f"no pack {name!r} found. Searched:\n  {looked}")
            if name in names:
                continue
            names.append(name)
            added.append(name)
        registry = gates.Registry()
        specs = packs.load_all_gates(names, registry, root)
        store.write_project(root, dataclasses.replace(ledger.meta, packs=names))

    if args.json:
        _cli._dump({"added": added, "packs": names,
               "gates": [spec.id for spec in specs]})
        return 0
    _cli._say(f"packs: {', '.join(names) or '(none)'}")
    _cli._say(f"{len(specs)} gate(s) now available: {', '.join(s.id for s in specs[:8])}")
    return 0


# --------------------------------------------------------------------------- #
# model
# --------------------------------------------------------------------------- #
def cmd_model(args: argparse.Namespace) -> int:
    """Load the model, project it, and say what that projection looks like.

    `--write` produces `.nopekit/model.json`, the diffable view: sorted keys,
    one value per line, so a parameter change reads as `deflection 0.70 -> 0.47`
    in `git diff` instead of as one enormous line. `--entry` projects another
    file without recording it. Which file IS the model is recorded in
    `.nopekit/project.json` (`"model_entry"`) and nowhere else — the loader
    deliberately never guesses, because "the only .py in model/" works right up
    until there are two.

    What slipped through, three times over. Plain `model` took the build lock
    and saved the whole ledger, three lines below a comment promising it did
    not — so printing the projection while a sweep was in flight contended for
    the lock, and a `model` in a loop rewrote the ledger forever. `--write`
    primed the parameter records from the model (`sync_params`): every value,
    unit and rationale copied into a second home, stale the moment the model
    moved (S-39). And `--set-entry` was a command whose only job was to write
    one key of one record (PLAN A-8 removed it: the entry is edited in the file
    like every other record). Now `model` is a read, `--write` writes the one
    output it names, and no record is touched.

    Orphans — param records whose field the model no longer defines — are read
    off the records (`modelio.orphan_params`): a parameter the model owns
    entirely has no record, and is no orphan.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)

    model, projection = _cli._projection(root, ledger, entry=args.entry)
    if projection is None:
        raise NopekitError(
            f"{_cli._no_entry(root)} (the model is a dataclass CONFIG plus build(config) -> "
            f"dict); `nopekit model --entry <file>` projects one without recording it")

    digest = modelio.model_hash(projection)
    # The nag list every reader prints: over the view, so a record's rationale
    # for a field the model leaves silent counts (modelio.undefended_params).
    undocumented = modelio.undefended_params(_cli._param_views(root, ledger, model, ""))

    written = ""
    if args.write:
        with _cli._lock(root):
            written = modelio.write_projection(root, projection)
    orphans = modelio.orphan_params(ledger, model)

    if args.json:
        _cli._dump({"entry": model.entry, "hash": digest, "projection": projection,
               "params": [param.to_dict() for param in model.params],
               "orphans": orphans,
               "undocumented": undocumented,
               "written": rel(written, root) if written else ""})
        return 0

    config = projection.get("config") or {}
    derived = projection.get("derived") or {}
    _cli._say(f"model: {model.entry}  hash {digest}")
    if orphans:
        _cli._say(f"  {len(orphans)} param record(s) the model no longer defines: "
             f"{', '.join(orphans[:6])}"
             + ("..." if len(orphans) > 6 else "")
             + "  — renamed, or dropped without a decision entry?")
    _cli._say(f"  {len(config)} config value(s), {len(derived)} derived value(s), "
         f"{len(model.params)} param(s)")
    if undocumented:
        _cli._say(f"  no rationale: {', '.join(undocumented)} — a number with no rationale "
             f"gets re-litigated by every fresh reader")
    if written:
        _cli._say(f"  wrote {rel(written, root)}")
    return 0


def _round_label(root: str) -> int | None:
    """The round a foreground trace is labelled with (decision 39: "traced at a
    named round"): the round record's number when it reads ``ok``, else None.
    Its number only — never a status: nothing reads the record for truth."""
    found = _cli.rounds.read(root)
    return found.round if found.state == "ok" else None


def cmd_model_trace(args: argparse.Namespace) -> int:
    """Observe the derivation (architecture phase 3b, SPEC 39): rebuild the
    model in copies of the project with each numeric choice moved -10% and
    +10%, record which derived values moved (the trace, ``.nopekit/trace/``),
    and, for every automated claim, whether a move of an assumption-sourced
    choice flips its pass (amber). `derivation.run` does the work; this edge
    plans it from the model as loaded (never built here: PETGasus's build()
    writes its meshes, and the trace keeps every build in a copy), names the
    amber choices from the records, and says what happened.

    Writes only new tracked files under ``.nopekit/trace/`` (never rewritten,
    invariant 8) and its scratch under the ignored ``.nopekit/cache/trace/``.
    Exit 0 when written, current or partial (``--choices``); 1 when a build did
    not finish (nothing tracked was written for it); 2 for a refusal. With
    ``--from-round`` (the background run `round` starts) a trace already
    running is no error: it exits 0 and says nothing."""
    said = report.HUMAN["trace"]
    root = _cli._root(args)
    background = getattr(args, "from_round", None) is not None
    if store.is_legacy(root):
        raise NopekitError(f"model trace: {said['refuse']['legacy']}")
    ledger = _cli._load(root)
    entry = (ledger.meta.model_entry or "").strip()
    if not entry:
        raise NopekitError(f"model trace: {_cli._no_entry(root)}")
    try:
        model = modelio.load_model(root, entry)
    except NopekitError as exc:
        raise NopekitError("model trace: " + said["refuse"]["no_model"].format(
            why=_cli._first_line(exc))) from None
    plan = derivation.plan_of(model.config)
    names = [n.name for n in plan]
    wanted = None
    if args.choices:
        wanted = _cli._collect(args.choices)
        for name in wanted:
            if name not in names:
                close = difflib.get_close_matches(name, names, n=1)
                raise NopekitError("model trace: " + said["refuse"]["unknown_choice"].format(
                    name=name, entry=entry,
                    hint=said["refuse"]["hint"].format(hint=close[0]) if close else ""))
    if args.workers is not None and args.workers < 1:
        raise NopekitError("model trace: " + said["refuse"]["workers"])
    views = modelio.param_view(ledger, model)
    amber_choices: dict[str, list[str]] = {}
    for name, found in graph.value_sources(ledger, views).items():
        aids = [nid.partition(":")[2] for nid in found if nid.startswith("claim:")]
        if aids and name in names:
            amber_choices[name] = aids
    registry, _problems = _cli._registry(root, ledger, strict=False)
    round_ = (int(args.from_round) if int(args.from_round) > 0 else None) if background \
        else _round_label(root)
    started = time.perf_counter()
    lines: list[str] = []

    def line(text: str) -> None:
        lines.append(text)
        if not args.json:
            _cli._say(text)

    try:
        ran = derivation.run(
            root, plan=plan, entry=entry, amber_choices=amber_choices, choices=wanted,
            workers=args.workers, timeout=args.timeout, round_=round_, now=_cli.utcnow_iso(),
            quiet_if_running=background, background=background, on_line=line,
            project_lock=lambda: _cli._lock(root),
            pack_dirs=list((getattr(registry, "pack_dirs", None) or {}).values())
            if isinstance(getattr(registry, "pack_dirs", None), Mapping) else [])
    except NopekitError as exc:
        raise NopekitError(f"model trace: {exc}") from None
    seconds = time.perf_counter() - started
    if ran.state == "running":
        return 0
    if args.json:
        _cli._dump({"key": ran.key, "state": ran.state, "round": ran.round,
               "builds": dict(ran.builds), "skipped": dict(ran.skipped),
               "unmoved": list(ran.unmoved), "unsteady": list(ran.unsteady),
               "written": list(ran.written),
               "amber": {"choices": list((ran.amber or {}).get("choices") or ()),
                         "flips": list((ran.amber or {}).get("flips") or ())},
               "problems": list(ran.problems)})
        return 1 if ran.state == "incomplete" else 0
    if ran.state == "incomplete":
        for problem in ran.problems:
            _cli._say(f"{_cli._tag('FAIL')} {problem}")
        if ran.incomplete:
            items = "; ".join(str(r[2]) for r in ran.incomplete[:4])
            _cli._say(said["incomplete"].format(n=len(ran.incomplete), items=items,
                                           k=max(0, int(ran.builds.get("run", 0))
                                                 - len(ran.incomplete))))
            if any("timed out" in str(r[2]) for r in ran.incomplete):
                _cli._say(said["retry"].format(suggest=max(ran.timeout * 2.0,
                                                      derivation.BUILD_TIMEOUT_FLOOR)))
        return 1
    if ran.state == "current":
        return 0
    if ran.unsteady:
        _cli._say(said["unsteady"].format(names=", ".join(ran.unsteady[:6])))
    elif ran.state == "written" and ran.order:
        _cli._say(said["steady"])
    if ran.state == "partial":
        _cli._say(said["partial"].format(done=ran.observed, total=ran.total))
        return 0
    if ran.order:
        unmoved = list(ran.order.get("unmoved") or ())
        _cli._say(said["written"].format(n=ran.observed, moved=ran.order.get("moved", 0),
                                    unmoved=len(unmoved),
                                    names=", ".join(unmoved[:6]) or "none"))
        _cli._say(said["order"].format(d=ran.order.get("derives", 0), a=ran.order.get("after", 0),
                                  t=ran.order.get("ties", 0), s=ran.order.get("singles", 0)))
    if ran.amber and ran.amber.get("choices"):
        flips = list(ran.amber.get("flips") or ())
        _cli._say(said["amber"].format(
            n=ran.amber.get("claims", 0), k=len(ran.amber["choices"]),
            flips=", ".join(said["amber_flip_item"].format(id=c) for c in flips)
            if flips else said["amber_none"]))
    if ran.written:
        _cli._say(said["wrote"].format(paths=", ".join(ran.written), seconds=seconds))
    return 0

