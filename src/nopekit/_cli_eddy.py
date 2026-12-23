# SPDX-License-Identifier: Apache-2.0
"""CLI commands: validate, interview, coverage, mark, hook, candidate."""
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



def _validate_label(ref: str) -> str:
    """``cand/<name>``, ``draft/<name>``, ``main`` — the ref as the summary line
    names it; a ref outside the layout keeps its full name."""
    kind, name = receive.classify_ref(ref)
    return f"{kind}/{name}" if kind in ("cand", "draft") else name


def cmd_validate(args: argparse.Namespace) -> int:
    """`nopekit validate REPO (REF OLD NEW | --stdin)`: what Eddy's pre-receive
    hook will say of a push (Eddy milestone 0, `docs/EDDY_CONTRACT.md`).

    Shaped like `cmd_packs_validate`: `receive.validate_push` returns the
    report and this handler prints it — one line per refusal and per note
    (`receive.format_line`), then a summary per ref. `-C` is inherited from
    `common` and ignored: `store.find_root` walks up to `.nopekit/project.json`
    and stops at `.git`, and a bare repository has neither, so the repository
    is the positional; this handler never calls `_root`, `require_root` or
    `_load`, and `validate` is in `_INDEX_UNTOUCHED`. It reads no `GIT_*`
    variable: `--objects`/`--alternates` build the `vcs.ObjectDirs` the hook
    script read from its environment and handed over as flags. `new` may be
    `HEAD` and `old` may be `0`, so the agent types `nopekit validate .
    refs/heads/cand/x 0 HEAD` before pushing. Under `--stdin` (the hook's form)
    the `accepted:` line is withheld, so no line a hostile tree could forge — a
    path holding `accepted:` — imitates it; every other line passes through
    `util.printable`.

    Exit codes keep the module docstring's: 0 accepted (notes or not), 1
    refused, 2 could not validate (E07, a malformed argument, no such
    repository). The hook declines on 1 and 2.
    """
    repo = os.path.abspath(args.repo)
    if not os.path.isdir(repo):
        raise NopekitError(f"{args.repo}: no such directory")
    updates: list[tuple[str, str, str]] = []
    if args.stdin:
        if args.ref or args.old or args.new:
            raise NopekitError("--stdin reads the push's lines from stdin; give no REF OLD NEW")
        for line in _cli.sys.stdin.read().splitlines():
            words = line.split()
            if not words:
                continue
            if len(words) != 3:
                raise NopekitError(f"not a pre-receive line: {printable(line)!r} (expected "
                                   f"<old> <new> <ref>)")
            updates.append((words[0], words[1], words[2]))
    else:
        if not (args.ref and args.old and args.new):
            raise NopekitError("validate takes REPO REF OLD NEW, or REPO --stdin")
        new = args.new
        if new == "HEAD":
            head = _cli.vcs.git_head(repo)
            if head is None:
                raise NopekitError(f"{args.repo}: HEAD names no commit")
            new = head
        old = "0" * len(new) if args.old == "0" else args.old
        updates.append((old, new, args.ref))
    objects = _cli.vcs.ObjectDirs(args.objects, args.alternates or "") if args.objects else None
    report = receive.validate_push(repo, updates, objects=objects, pusher=args.by or "")

    if args.json:
        _cli._dump({"refs": [{"ref": found.ref, "old": found.old, "new": found.new,
                         "refusals": [item._asdict() for item in found.refusals],
                         "notes": [item._asdict() for item in found.notes],
                         "commits": [{"sha": c.sha, "kind": c.kind, "name": c.name}
                                     for c in found.commits],
                         "spec_tree": found.spec_tree, "accepted_spec": found.accepted_spec}
                        for found in report.refs],
               "unanswered": report.unanswered, "pusher": report.pusher,
               "linter": _linter(), "ok": report.accepted})
        return 2 if report.unanswered else (0 if report.accepted else 1)
    for found in report.refs:
        for item in found.refusals:
            _cli._say(receive.format_line(item))
        for item in found.notes:
            _cli._say(receive.format_line(item))
        label = printable(_validate_label(found.ref))
        if found.refusals:
            _cli._say(f"refused: {len(found.refusals)} problem(s) on {label}; nothing landed — a "
                 f"pre-receive hook refuses the whole push")
        elif not args.stdin:
            if receive.is_zero(found.new):
                _cli._say(f"accepted: {label} deleted")
            else:
                waiting = ""
                if found.accepted_spec is False and found.spec_tree:
                    waiting = (f", awaiting acceptance of its gates "
                               f"(spec {found.spec_tree[:12]})")
                _cli._say(f"accepted: {label} at {found.new[:12]}{waiting}")
    if report.unanswered:
        _cli._say(report.unanswered)
        return 2
    return 0 if report.accepted else 1


# --------------------------------------------------------------------------- #
# the linted candidate and the local hook (standalone lint)
# --------------------------------------------------------------------------- #
#: The git hook that fires before any ref moves, in any repository, whatever
#: moved it (git 2.28 and later). Rejected: ``pre-commit`` and ``commit-msg``
#: (``update-ref``, ``branch -f`` and ``rebase`` move a line without them, and
#: ``--no-verify`` skips both) and ``pre-push`` (it runs when the candidate
#: leaves, and nopekit's promise is about the repository it wrote).
HOOK_NAME = "reference-transaction"
#: The words that say a hook file is nopekit's own: `hook install` rewrites a
#: file that holds them and never one that does not.
HOOK_MARK = "nopekit-lint-hook"

_HOOK_SAID = {
    "installed": "lint hook: installed at {path}; every move of a cand/* ref is judged "
                 "before it lands",
    "current": "lint hook: installed at {path}",
    "absent": "lint hook: not installed, so a hand-made commit can move a cand/* ref "
              "unjudged; `nopekit hook install` installs it",
    "stale": "lint hook: {path} runs another nopekit checkout's script; "
             "`nopekit hook install` points it at this one",
    "foreign": "lint hook: {path} exists and is not nopekit's, so nothing was written; "
               "to judge cand/* moves, have it run {detail} with its arguments and stdin",
    "hooks-path": "lint hook: core.hooksPath is set, so the hooks directory ({path}) is "
                  "someone's own and nopekit writes no hook there",
    "no-repository": "lint hook: no git repository here",
    "no-script": "lint hook: this nopekit has no {detail}, so there is nothing to install",
    "failed": "lint hook: could not write {path}: {detail}",
}


class HookState(NamedTuple):
    """Where the local lint hook stands: ``state`` is a key of `_HOOK_SAID`."""

    state: str
    path: str
    detail: str

    @property
    def line(self) -> str:
        return _HOOK_SAID[self.state].format(path=self.path, detail=self.detail)


def _hook_script() -> str:
    """``hooks/lint_ref.py`` of the checkout this module runs from."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(os.path.dirname(here)), "hooks", "lint_ref.py")


def _hook_text() -> str:
    """The sh shim written as ``.git/hooks/reference-transaction``. It passes on
    only the ``prepared`` state (the one a non-zero exit aborts) and only moves
    of a ``cand/*`` ref, so every other ref moves at the cost of one ``grep``;
    and when the script it names is gone (the plugin was updated to another
    directory) it refuses the cand/* move and says the one command that fixes
    it, instead of failing with the shell's "not found"."""
    python = shlex.quote(_cli.sys.executable or "python3")
    script = shlex.quote(_hook_script())
    return (
        "#!/bin/sh\n"
        f"# {HOOK_MARK} 1: written by `nopekit hook install`, and rewritten by it: do not edit.\n"
        "# Before a ref moves, each move of a cand/* line is judged as Eddy judges a push.\n"
        '[ "$1" = prepared ] || exit 0\n'
        "moves=$(grep ' refs/heads/cand/') || exit 0\n"
        f"[ -f {script} ] || {{ echo 'nopekit lint hook: its script is gone (the plugin "
        "moved); run: nopekit hook install' >&2; exit 1; }\n"
        f"printf '%s\\n' \"$moves\" | {python} {script}\n")


def _hook_state(root: str) -> HookState:
    """Read-only: what `doctor` and `hook` say."""
    if not _cli.vcs.is_repo(root):
        return HookState("no-repository", "", "")
    where, configured = _cli.vcs.hooks_dir(root)
    if where is None:
        return HookState("no-repository", "", "")
    path = os.path.join(where, HOOK_NAME)
    if configured or configured is None:
        return HookState("hooks-path", where, "")
    script = _hook_script()
    if not os.path.isfile(script):
        return HookState("no-script", path, "hooks/lint_ref.py")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            found = fh.read()
    except FileNotFoundError:
        return HookState("absent", path, "")
    except OSError as exc:
        return HookState("failed", path, str(exc))
    if found == _hook_text() and os.access(path, os.X_OK):
        return HookState("current", path, "")
    if HOOK_MARK in found:
        return HookState("stale", path, "")
    return HookState("foreign", path, shlex.quote(script))


def _hook_install(root: str) -> HookState:
    """Write the shim when the hook is absent or an older one of nopekit's;
    never over a hook someone else wrote, and never into a configured
    ``core.hooksPath``. The one file this writes is inside the repository's git
    directory: not a record, not a project path, not tracked."""
    found = _hook_state(root)
    if found.state not in ("absent", "stale"):
        return found
    try:
        os.makedirs(os.path.dirname(found.path), exist_ok=True)
        staging = f"{found.path}.nopekit-{os.getpid()}"
        with open(staging, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_hook_text())
        os.chmod(staging, 0o755)
        os.replace(staging, found.path)
    except OSError as exc:
        return HookState("failed", found.path, str(exc))
    return HookState("installed", found.path, "")


def _parse_interview_item(spec: str) -> tuple[str, dict[str, Any]]:
    """Parse ``CLAIM:pass|fail|skipped[:cause[:detail]]`` for ``interview draft``."""
    parts = spec.split(":", 3)
    if len(parts) < 2 or not parts[0].strip():
        raise NopekitError(
            f"--item {spec!r}: expected CLAIM:pass|fail|skipped[:cause[:detail]]"
        )
    cid = parts[0].strip()
    obs = parts[1].strip().lower()
    if obs not in interview.OBSERVED_VALUES:
        raise NopekitError(
            f"--item {spec!r}: observed {obs!r} must be one of "
            f"{', '.join(interview.OBSERVED_VALUES)}"
        )
    cause = parts[2].strip().lower() if len(parts) >= 3 and parts[2].strip() else scores.CAUSE_FALSIFIER
    if cause not in scores.FAILURE_CAUSES:
        raise NopekitError(
            f"--item {spec!r}: cause {cause!r} must be one of "
            f"{', '.join(scores.FAILURE_CAUSES)}"
        )
    detail = parts[3].strip() if len(parts) >= 4 else ""
    return cid, {"observed": obs, "cause": cause, "detail": detail}


def cmd_interview_draft(args: argparse.Namespace) -> int:
    """Draft a structured post-manufacture interview file for human confirmation."""
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    model, projection, model_error = _cli._projection_safe(root, ledger)
    now = _cli.utcnow_iso()
    view, _resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                  now=now, model=model)
    overrides: dict[str, dict[str, Any]] = {}
    for raw in getattr(args, "item", None) or ():
        cid, ov = _parse_interview_item(raw)
        if view.claim(cid) is None:
            raise NopekitError(f"unknown claim {cid!r}")
        overrides[cid] = ov
    draft = interview.build_draft(
        view,
        registry,
        article=getattr(args, "article", "") or "",
        summary=getattr(args, "summary", "") or "",
        now=now,
        overrides=overrides,
    )
    out_path = (
        os.path.abspath(args.out)
        if getattr(args, "out", "")
        else interview.draft_path(root, getattr(args, "slug", "") or "latest")
    )
    interview.write_draft(out_path, draft)
    shown_path = rel(out_path, root)
    if args.json:
        _cli._dump({"path": shown_path, "draft": draft,
               "confirm_command": f"nopekit interview confirm {shown_path}"})
        return 0
    _cli._say(f"wrote {shown_path} ({len(draft['items'])} claims)")
    _cli._say(f"review it, then confirm in your own terminal: nopekit interview confirm {shown_path}")
    return 0


def cmd_interview_confirm(args: argparse.Namespace) -> int:
    """Human-channel confirmation of a post-manufacture interview: seals
    physical results and updates empirical falsifier scores."""
    signing = report.HUMAN["signing"]
    root = _cli._root(args)
    draft_file = args.file
    if not os.path.isabs(draft_file):
        candidate = os.path.join(root, draft_file)
        draft_file = candidate if os.path.isfile(candidate) else os.path.abspath(draft_file)
    if not os.path.isfile(draft_file):
        raise NopekitError(f"no interview draft at {args.file!r}")
    data = interview.read_draft(draft_file)

    now = _cli.utcnow_iso()
    environ = dict(os.environ)
    isatty = bool(_cli.sys.stdin and _cli.sys.stdin.isatty())
    who = _cli.vcs.ident(root)
    if not who:
        raise NopekitError(signing["no_identity"])
    marker = _cli._agent_marker(environ)
    if marker or not isatty:
        why = signing["marker"].format(marker=marker) if marker else signing["assume_pipe"]
        raise NopekitError(
            f"post-manufacture interview confirmation requires a person in their own terminal "
            f"({why}); run `nopekit interview confirm {rel(draft_file, root)}` directly"
        )

    with _cli._lock(root):
        ledger = _cli._migrate(root, apply=True, now=now)
        problems = interview.validate_draft(data, ledger)
        if problems:
            raise NopekitError("; ".join(problems))
        registry, _ = _cli._registry(root, ledger, strict=False)
        model, projection, model_error = _cli._projection_safe(root, ledger)
        view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                     now=now, model=model)
        rows = [f"post-manufacture interview ({rel(draft_file, root)})"]
        if data.get("summary"):
            rows.append(f"  summary: {report._one(data['summary'])}")
        for item in data.get("items") or ():
            obs = str(item.get("observed") or "").strip().lower()
            if obs not in ("pass", "fail"):
                continue
            cause = str(item.get("cause") or scores.CAUSE_FALSIFIER).strip().lower()
            detail = f" — {report._one(item.get('detail') or '')}" if item.get("detail") else ""
            rows.append(
                f"  {item['claim']}: predicted {item.get('predicted') or 'unrun'} -> "
                f"observed {obs} (cause: {cause}){detail}"
            )
        rows.append("  " + signing["recorded_by"].format(who=report._one(who)))
        answer = _cli._confirm("confirm", rows)
        channel = _cli._channel(isatty, environ, answer, "confirm")
        applied = interview.apply_interview(
            root, data, view, registry, resolution, who=who, when=now, channel=channel,
        )

    if args.json:
        _cli._dump(applied)
        return 0
    _cli._say(
        f"sealed {len(applied['recorded_claims'])} physical outcome(s) and updated "
        f"{len(applied['updated_scores'])} falsifier score(s)"
    )
    for gid, snap in sorted(applied["updated_scores"].items()):
        _cli._say(f"  {gid}: {scores.score_line(scores.ScoreSnapshot.from_dict(snap))}")
    for patch in applied["pack_patches"]:
        _cli._say(f"  pack receipt bundle: {rel(patch, root)}")
    return 0


def cmd_coverage_record(args: argparse.Namespace) -> int:
    """Write ``coverage/<claim>.json`` recording the 4-step falsifier ladder."""
    root = _cli._root(args)
    ledger = _cli._load(root)
    cid = (args.claim or "").strip()
    if ledger.claim(cid) is None:
        raise NopekitError(f"unknown claim {cid!r}")
    bundled_rows = []
    for raw in getattr(args, "bundled", None) or ():
        parts = raw.split(":", 2)
        pack_name = parts[0].strip()
        used = (parts[1].strip().lower() in ("yes", "true", "used", "1")) if len(parts) > 1 else False
        reason = parts[2].strip() if len(parts) > 2 else ("used" if used else "no matching evaluator")
        bundled_rows.append({"pack": pack_name, "used": used, "reason": reason})
    record: dict[str, Any] = {
        "schema": coverage.COVERAGE_SCHEMA,
        "claim": cid,
        "tier": args.tier,
        "gates": _cli._collect(getattr(args, "gate", None)),
        "bundled": bundled_rows,
        "github": {
            "query": (getattr(args, "github_query", "") or "").strip(),
            "hits": _cli._collect(getattr(args, "github_hit", None)),
            "offline": bool(getattr(args, "offline", False)),
            "chosen": (getattr(args, "github_chosen", "") or "").strip(),
            "reason": (getattr(args, "github_reason", "") or "").strip(),
        },
        "oss": {
            "query": (getattr(args, "oss_query", "") or "").strip(),
            "candidates": _cli._collect(getattr(args, "oss_candidate", None)),
            "chosen": (getattr(args, "oss_chosen", "") or "").strip(),
            "reason": (getattr(args, "oss_reason", "") or "").strip(),
        },
        "solver": {
            "domain": (getattr(args, "solver_domain", "") or "").strip(),
            "solvers": _cli._collect(getattr(args, "solver_name", None)),
            "chosen": (getattr(args, "solver_chosen", "") or "").strip(),
            "reason": (getattr(args, "solver_reason", "") or "").strip(),
        },
        "justification": (getattr(args, "justification", "") or "").strip(),
    }
    with _cli._lock(root):
        path = coverage.write_record(root, cid, record)
    shown = rel(path, root)
    if args.json:
        _cli._dump({"path": shown, "record": record})
        return 0
    _cli._say(f"wrote {shown} (tier: {record['tier']})")
    return 0


def cmd_coverage_list(args: argparse.Namespace) -> int:
    """List recorded 4-step coverage files and any missing measurable claims."""
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    records = coverage.load_all(root)
    problems = coverage.validate_project(root, ledger, registry)
    if args.json:
        _cli._dump({"records": records, "problems": problems, "ok": not problems})
        return 0
    if not records:
        _cli._say("no coverage records under coverage/")
    for cid, rec in sorted(records.items()):
        _cli._say(f"  {cid}: {rec.get('tier')} ({', '.join(rec.get('gates') or ()) or 'no gates'})")
    for prob in problems:
        _cli._say(f"{_cli._tag('FAIL')} {prob}")
    return 0


def cmd_coverage_check(args: argparse.Namespace) -> int:
    """Check that every measurable claim covered only by project-local gates
    carries a valid 4-step ``coverage/<claim>.json`` record. Exit 1 if not."""
    root = _cli._root(args)
    ledger = _cli._load(root)
    registry, _ = _cli._registry(root, ledger, strict=False)
    problems = coverage.validate_project(root, ledger, registry)
    if args.json:
        _cli._dump({"ok": not problems, "problems": problems})
        return 0 if not problems else 1
    if not problems:
        _cli._say("coverage: ok")
        return 0
    for prob in problems:
        _cli._say(f"{_cli._tag('FAIL')} {prob}")
    return 1


MARKS_REL = "candidates/marks.json"
MARKS_VALUES: tuple[str, ...] = ("selected", "proposal", "not-selected", "clear")


def cmd_mark(args: argparse.Namespace) -> int:
    """Record or inspect viewer-agnostic candidate marks in ``candidates/marks.json``."""
    root = _cli._root(args)
    path = os.path.join(root, *MARKS_REL.split("/"))
    data: dict[str, Any] = {"schema": 1, "marks": {}}
    if os.path.isfile(path):
        loaded = read_json(path)
        if not isinstance(loaded, dict) or not isinstance(loaded.get("marks"), dict):
            raise NopekitError(f"{MARKS_REL}: expected {{\"schema\": 1, \"marks\": {{...}}}}")
        data = {"schema": 1, "marks": dict(loaded["marks"])}

    name = (getattr(args, "name", "") or "").strip()
    status = (getattr(args, "status", "") or "").strip()
    if not name:
        if args.json:
            _cli._dump({"path": MARKS_REL, **data})
            return 0
        if not data["marks"]:
            _cli._say("no candidate marks recorded")
            return 0
        for cname, mark in sorted(data["marks"].items()):
            _cli._say(f"  {cname}: {mark}")
        return 0
    if not receive.LINE_NAME.match(name):
        raise NopekitError(f"invalid candidate name {name!r}")
    if not status:
        raise NopekitError(f"specify a mark ({', '.join(MARKS_VALUES)}) for {name!r}")
    with _cli._lock(root):
        if status == "clear":
            data["marks"].pop(name, None)
        else:
            data["marks"][name] = status
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write_json(path, data)
    if args.json:
        _cli._dump({"path": MARKS_REL, "name": name, "status": status, "marks": data["marks"]})
        return 0
    _cli._say(f"{MARKS_REL}: {name} -> {status}")
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    """`nopekit hook [install]`: the local lint hook (`hooks/lint_ref.py`).

    With no word it says where the hook stands and writes nothing; `install`
    writes it (`_hook_install`). It takes the directory it is run in, or
    ``-C``'s: any directory of a git repository, a project or not, because the
    hook is the repository's. Exit 0 when the hook is in place afterwards, 1
    when it is not."""
    root = os.path.abspath(getattr(args, "dir", None) or os.getcwd())
    found = _hook_install(root) if getattr(args, "hook_command", None) == "install" \
        else _hook_state(root)
    if args.json:
        _cli._dump({"hook": found.state, "path": found.path, "summary": found.line})
    else:
        _cli._say(found.line)
    return 0 if found.state in ("installed", "current") else 1


def _linter() -> dict[str, str]:
    return {"nopekit": __version__, "digest": receive.fingerprint()}


def _candidate_message(subject: str, body: str, kind: str, name: str, agent: str,
                       model: str, *, schema: int = 1) -> str:
    """The commit message `candidate` writes: the subject, the caller's body if
    any, one sentence naming the linter that judged it, and the trailer block as
    the last paragraph with nothing else in it (the contract's section 3)."""
    linter = _linter()
    lines = [f"Nope-Schema: {int(schema)}", f"Nope-Kind: {kind}"]
    if name:
        lines.append(f"Nope-Name: {name}")
    lines += [f"Nope-Agent: {agent}", f"Nope-Model: {model}"]
    parts = [subject]
    if body:
        parts.append(body)
    parts.append(f"Linted before the line moved: nopekit {linter['nopekit']}, "
                 f"linter {linter['digest'][:12] or 'unreadable'}.")
    parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"


def cmd_candidate(args: argparse.Namespace) -> int:
    """`nopekit candidate NAME --line LINE --model ID -m SUBJECT`: make the
    commit a line grows by, and move the line only when the validator accepts it.

    What it does, in order: the round (`_round_run`, exactly `nopekit round`);
    the staging `round --commit` does (every changed file in the project's
    directory that git does not ignore, less what `rounds.stage_plan` names
    instead, only as a person `people` lists); the commit, built as an object
    with no ref moved (`vcs.write_tree`, `vcs.commit_tree`), its message ending
    in the trailer block; `receive.validate_push` of the line's move, and of
    `main`'s when `main` is the branch checked out; and only then one
    transaction that moves the line and the checked-out branch
    (`vcs.update_refs`), under the local hook when it is installed.

    A refusal moves no ref: the lines are printed as `validate` prints them,
    the files stay staged, and the commit object is left for git to collect.
    What slipped through the design: a command that committed first and judged
    after left a refused candidate on the branch, and the validator judges every
    claiming commit a line holds, so each later candidate above it was refused
    for an ancestor nobody could remove without rewriting history.

    `--evidence` makes an evidence commit on a line that has a candidate (no
    NAME). Exit codes are `validate`'s: 0 the line moved, 1 refused, 2 it could
    not be judged or could not be made (no repository, no listed identity,
    something staged beside the project, git did not answer)."""
    root = _cli._root(args)
    evidence = bool(getattr(args, "evidence", False))
    name = (args.name or "").strip()
    line = (args.line or "").strip()
    model = (args.model or "").strip()
    text = (args.message or "").strip()
    subject, _sep, body = text.partition("\n")
    subject, body = subject.strip(), body.strip()
    if evidence and name:
        raise NopekitError("an evidence commit has no name: give --evidence and no NAME")
    if not evidence and not receive.LINE_NAME.match(name):
        raise NopekitError(f"{printable(name)!r} is not a candidate name: letters, digits, "
                           f"'.', '_' and '-', at most 64, starting with a letter or a digit")
    if not receive.LINE_NAME.match(line):
        raise NopekitError(f"{printable(line)!r} is not a line name (--line): letters, digits, "
                           f"'.', '_' and '-', at most 64, starting with a letter or a digit")
    if not 0 < len(model) <= receive.MAX_VALUE_CHARS or printable(model) != model:
        raise NopekitError("--model takes the id of the model that made this candidate, on "
                           f"one line, at most {receive.MAX_VALUE_CHARS} characters")
    if not subject:
        raise NopekitError("-m takes the subject: one line that says what changed from the "
                           "parent candidate and why")
    if not _cli.vcs.is_repo(root):
        raise NopekitError("a candidate is a commit and this project is in no git "
                           "repository: run `git init` here first")
    doing = _cli.vcs.operation(root)
    branch = _cli.vcs.head_branch(root)
    if doing == "detached" or (not doing and branch is None):
        raise NopekitError("HEAD names no branch (detached), and a candidate moves the "
                           "branch it is made on: check a branch out, then run candidate "
                           "again")
    if doing or doing is None:
        raise NopekitError(f"the repository is in the middle of a {doing or 'git failure'}; "
                           f"finish it, then run candidate again")
    ledger = _cli._load(root)
    who, committer = _cli.vcs.ident(root), _cli.vcs.committer_ident(root)
    people = list(getattr(ledger.meta, "people", None) or [])
    if who is None or committer is None:
        raise NopekitError("git has no identity here (user.name and user.email); a candidate "
                           "is committed as a person")
    for ident in (who, committer):
        if _cli.rounds.listed(people, ident) is None:
            raise NopekitError(f"{printable(ident)} is not in `people` in "
                               f"{store.NOPEKIT_DIR}/{store.PROJECT_NAME}; a candidate is "
                               f"committed only as a person listed there, as a round is")
    outcome = _cli._round_run(root, commit=False, wait_s=0.0, now=_cli.utcnow_iso())
    if outcome.not_run:
        raise NopekitError(f"the round did not run ({outcome.not_run.rstrip('.')}), so no "
                           f"candidate was made")
    with _cli._lock(root):
        changed = _cli.vcs.changed_paths(root)
        if changed is None:
            raise NopekitError("git did not list what changed; no candidate was made")
        plan = _cli.rounds.stage_plan(root, changed)
        if plan.staged:
            added = _cli.vcs.add(root, plan.staged)
            if not added.ok:
                raise NopekitError(f"git did not stage the project's files ({added.why}); no "
                                   f"candidate was made")
        staged, beside = _cli.vcs.staged_paths(root), _cli.vcs.staged_outside(root)
        if staged is None or beside is None:
            raise NopekitError("git did not list what is staged; no candidate was made")
        # The tree is the whole index (`vcs.write_tree`), so anything staged that
        # this command did not stage itself would enter the candidate unlisted:
        # a file beside the project, or one the plan named instead of staging (a
        # secret's name, a file over the cap) that someone staged by hand.
        unplanned = sorted(set(staged) - set(plan.staged)) + [f"/{p}" for p in beside]
        if unplanned:
            shown = ", ".join(printable(p) for p in unplanned[:6])
            more = f" and {len(unplanned) - 6} more" if len(unplanned) > 6 else ""
            raise NopekitError(f"staged, and not this candidate's to commit: {shown}{more}. "
                               f"Commit or unstage them (`git restore --staged <path>`), then "
                               f"run candidate again")
        tree = _cli.vcs.write_tree(root)
        if not tree.ok:
            raise NopekitError(f"git did not write the tree ({tree.why}); no candidate was made")
        req_schema = getattr(args, "schema", None)
        if req_schema is None:
            use_schema = (
                2
                if (int(getattr(ledger.meta, "score_bar", 0) or 0) > 0
                    or os.path.isdir(os.path.join(root, coverage.COVERAGE_DIR)))
                else 1
            )
        else:
            use_schema = int(req_schema)
        parent = _cli.vcs.git_head(root)
        made = _cli.vcs.commit_tree(root, tree.oid or "", parent,
                               _candidate_message(subject, body,
                                                  "evidence" if evidence else "candidate",
                                                  name, args.agent, model,
                                                  schema=use_schema))
        if not made.ok or not made.oid:
            raise NopekitError(f"git did not make the commit ({made.why}); no candidate was made")
        new = made.oid
        zero = "0" * len(new)
        tips = _cli.vcs.ref_tips(root, "refs/heads/")
        if tips is None:
            raise NopekitError("git did not list the branches; no ref was moved")
        ref = receive.CAND_PREFIX + line
        updates = [(tips.get(ref, zero), new, ref)]
        moves = [(ref, new, tips.get(ref, zero))]
        if branch != ref:
            moves.append((branch, new, tips.get(branch, zero)))
            if branch == receive.MAIN:
                updates.append((tips.get(branch, zero), new, branch))
        found = receive.validate_push(root, updates, pusher="")
        refusals = [item for one in found.refs for item in one.refusals]
        notes = [item for one in found.refs for item in one.notes]
        moved = None
        hook = _hook_state(root)
        if found.accepted and not found.unanswered:
            hook = _hook_install(root)
            moved = _cli.vcs.update_refs(root, moves)
    label = f"cand/{line}"
    what = "evidence" if evidence else f"candidate {name}"
    landed = bool(moved is not None and moved.ok)
    if landed:
        summary = (f"{what} on {label} at {new[:12]}: linted (linter "
                   f"{_linter()['digest'][:12] or 'unreadable'}), and the line moved")
    elif found.unanswered:
        summary = f"{found.unanswered}; no ref moved"
    elif refusals:
        summary = (f"refused: {len(refusals)} problem(s) on {label}; no ref moved and the "
                   f"files stay staged. Fix each line above and run candidate again")
    else:
        summary = (f"judged and accepted, but git did not move the refs "
                   f"({moved.why if moved is not None else 'not tried'}); no ref moved")
    code = 0 if landed else (2 if found.unanswered or not refusals else 1)
    if args.json:
        _cli._dump({"candidate": name or None, "kind": "evidence" if evidence else "candidate",
               "line": line, "ref": ref, "oid": new if landed else None, "ok": landed,
               "refusals": [item._asdict() for item in refusals],
               "notes": [item._asdict() for item in notes],
               "unanswered": found.unanswered, "linter": _linter(),
               "hook": hook.state, "summary": summary})
        return code
    # The round's paragraph is `round`'s to print: this command says what the
    # validator said of the commit, and no claim's status.
    for item in refusals + notes:
        _cli._say(receive.format_line(item))
    _cli._say(summary)
    if hook.state not in ("installed", "current"):
        _cli._say(hook.line)
    return code

