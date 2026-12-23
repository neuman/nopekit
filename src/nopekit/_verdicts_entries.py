# SPDX-License-Identifier: Apache-2.0
"""Verdicts digests & storage: spine_digest, code_digest, instruments, Reads, cache & control entries, remembered outcomes, obs, evidence manifest."""
from __future__ import annotations

import ast
import contextlib
import copy
import dataclasses
import enum
import functools
import hashlib
import importlib.metadata
import importlib.util
import json
import linecache
import math
import numbers
import operator
import os
import re
import shutil
import stat as stat_module
import sys
import tempfile
import threading
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Collection, Iterable, Mapping, NamedTuple
from . import modelio, store, vcs
from .models import EntryStanding, Ledger, Locator, Standing, Tier, Verdict
from .util import (NopekitError, FileDigests, atomic_write_json, atomic_write_text,
                   canonical_json, seal)
from . import verdicts as _v


# --------------------------------------------------------------------------- #
# the spine digest
# --------------------------------------------------------------------------- #
#: Fields that exist on some Pythons' trees and not others, or carry no meaning:
#: ``type_params`` (3.12+, always ``[]`` in 3.10-compatible code),
#: ``type_comment`` (comments), ``kind`` (``u''`` versus ``''``).
_SKIP_FIELDS = frozenset({"type_params", "type_comment", "kind"})


def _is_bare_string(node: Any) -> bool:
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str))


def _fstring_parts(values: list) -> list:
    """A JoinedStr's parts with adjacent constants merged and empty ones dropped.

    PEP 701 moved f-string parsing into the tokenizer in 3.12; where the
    constant runs of an f-string split, and whether an empty spec is ``None`` or
    an empty ``JoinedStr``, is the tokenizer's business, not the program's.
    """
    out: list = []
    for part in values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            if not part.value:
                continue
            if out and isinstance(out[-1], str):
                out[-1] += part.value
                continue
            out.append(part.value)
        else:
            out.append(part)
    return [ast.Constant(value=p) if isinstance(p, str) else p for p in out]


def _canon(node: Any, emit: Callable[[str], None]) -> None:
    """Emit the canonical tokens of ``node``: its type, then each non-empty field
    in sorted name order. Location attributes are not fields, so they never
    appear; neither does any bare string statement, at any depth."""
    if isinstance(node, ast.Constant):
        value = node.value
        shown = json.dumps(value, ensure_ascii=True) if isinstance(value, str) else repr(value)
        emit(f"(Constant:{type(value).__name__}:{shown})")
        return
    if isinstance(node, ast.AST):
        emit("(" + type(node).__name__)
        for name in sorted(node._fields):
            if name in _SKIP_FIELDS:
                continue
            value = getattr(node, name, None)
            if isinstance(node, ast.JoinedStr) and name == "values":
                value = _fstring_parts(value or [])
            elif isinstance(node, ast.FormattedValue) and name == "format_spec" \
                    and isinstance(value, ast.JoinedStr) and not _fstring_parts(value.values):
                value = None
            if isinstance(value, list):
                value = [item for item in value if not _is_bare_string(item)]
            if value is None or (isinstance(value, list) and not value):
                continue
            emit("." + name)
            _canon(value, emit)
        emit(")")
        return
    if isinstance(node, list):
        emit("[")
        for item in node:
            if item is None:
                emit("~")
            else:
                _canon(item, emit)
        emit("]")
        return
    if isinstance(node, str):
        emit("=str:" + json.dumps(node, ensure_ascii=True))
        return
    emit(f"={type(node).__name__}:{node!r}")


def _tree_digest(tree: ast.AST) -> str:
    tokens: list[str] = []
    _canon(tree, tokens.append)
    text = "\x1e".join(tokens)
    return hashlib.sha256(_v._AST_SALT + text.encode("utf-8", "surrogatepass")).hexdigest()


@functools.lru_cache(maxsize=64)
def _source_digest(source: Any) -> str:
    return _tree_digest(ast.parse(source))


def canonical_ast_digest(source: Any) -> str:
    """sha256 of a version-independent canonical walk of ``source``'s AST.

    ``source`` is text, bytes (a coding cookie is honoured) or an already parsed
    ``ast.AST``. Node type, then fields in sorted name order; ``type_params``,
    ``type_comment`` and ``kind`` skipped; empty lists and ``None`` skipped;
    constants tagged with their type; every bare string statement dropped at
    every depth — module, class and function docstrings, and the attribute
    docstrings ``models.py`` writes after its fields. So a comment, a docstring
    or a re-wrapped line leaves it unchanged, and ``<`` becoming ``<=`` does not.
    *Rejected:* ``ast.dump`` (3.12 adds ``type_params=[]``, 3.13 omits empty
    fields: every committed entry would be stale on two of CI's three Pythons);
    ``tokenize`` (layout-sensitive). Returns ``""`` — never a digest of nothing —
    when the source does not parse.
    """
    try:
        if isinstance(source, ast.AST):
            return _tree_digest(source)
        return _source_digest(source)
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return ""


_SPINE_MEMO: list = []


def spine_digest() -> str:
    """The digest of what the verdict-path modules say (``SPINE_MODULES``).

    Read from the files beside this one, through ``canonical_ast_digest``, and
    memoised for the process. ``""`` when any of them cannot be read or parsed
    (a wheel installed without ``.py`` sources): every entry is then Unknown,
    none Fresh — a spine that cannot say what it is proves nothing (S-29).
    """
    if _v._SPINE_MEMO:
        return _v._SPINE_MEMO[0]
    here = os.path.dirname(os.path.abspath(_v.__file__))
    parts: list[list[str]] | None = []
    for name in _v.SPINE_MODULES:
        try:
            with open(os.path.join(here, name), "rb") as fh:
                digest = _v.canonical_ast_digest(fh.read())
        except OSError:
            digest = ""
        if not digest:
            parts = None
            break
        parts.append([name, digest])
    result = ""
    if parts is not None:
        text = json.dumps(parts, separators=(",", ":"))
        result = hashlib.sha256(_v._SPINE_SALT + text.encode("ascii")).hexdigest()
    _v._SPINE_MEMO.append(result)
    return result


# =========================================================================== #
# part two: rho, entries, controls, remembered outcomes, obs
# =========================================================================== #
#: The shape of every entry, control entry, rho payload and code-digest payload
#: this module writes. It sits INSIDE each payload rather than beside it, so a
#: future shape can never collide with this one's digests: it produces new
#: addresses, and every entry keyed by the old ones reads stale, never fresh.
#: *Rejected:* no version at all (a changed canonical form would silently key
#: old bytes as new).
SCHEMA = 1

#: Hex characters of rho in an entry's file name, and of the outcome digest.
#: Why 16: 64 bits keep a collision among one gate's entries below 1e-9 up to
#: 10^5 entries (PLAN D-05's arithmetic), and the full rho is inside the file,
#: so a prefix collision is detected rather than served (``write_entry`` refuses
#: to call a different rho under the same name "exists"). Why 8 for the outcome:
#: it only has to separate the outcomes recorded for ONE rho. *Rejected:* full
#: 64-hex file names — 130-character names against Windows' 260-character path
#: limit, unreadable in a ``git status``.
RHO_CHARS = 16
OUT_CHARS = 8

#: Runs kept per gate, per kind (gate runs and control runs are separate files).
#: 20 covers a working session with enough samples for a median. *Rejected:* 5
#: (too few for a median to mean anything); unbounded (that is the run history
#: the brief removes, rebuilt in another directory).
OBS_KEEP = 20

#: The ``GateSpec`` fields that enter a gate's code digest: the ones that shape
#: a verdict or what it settles. *Rejected:* ``title`` and ``description``
#: (prose — a docstring edit would re-run the gate); ``negative_control``
#: (it belongs to ``rho_control``'s static part, where a fixture rename re-runs
#: the control, not the gate); ``entry`` (discovery only); hashing ``pack.json``
#: (no manifest field reaches a GateSpec at runtime — and it would miss the
#: decorator, which is where the spec is actually written); ``needs`` (P2.2-D1,
#: D-04: the prerequisite edge is for scheduling and resolution — a dependent's
#: measurement is a function of its own inputs, so a guard that recovered must
#: not re-run every dependent whose inputs never moved. Declaring an edge still
#: re-keys the declaring file's gates once, through the code digest, as any edit
#: to that file does).
SPEC_FIELDS_IN_RHO = ("id", "claims", "tier", "pack", "requires_tools",
                      "requires_python", "requires_one_of", "settles")

#: Where a control runs: ``<root>/.nopekit/out/controls/<gate id>/``, emptied
#: before each run by whoever runs it. Why its own directory: controls wrote the
#: SAME evidence file names as the gate's real run (``beam-analytic/
#: deflection.json``, ``omc/check.mos``), so running a control on a cache miss
#: overwrote the evidence a cached PASS cites with the known-bad working
#: (packs:H5) — and a stale file left there must never become something the next
#: run reads. *Rejected:* the host ``out_dir`` (today's clobbering).
CONTROL_OUT_DIR = ".nopekit/out/controls"

#: The one key of a control entry's ``fixture`` hint, with a ``null`` digest,
#: when no loader recorded the fixture's code: a ``module:function`` fixture the
#: stock import system loaded (an installed module, a package's ``__init__``, an
#: extension — ``gates._import_fixture_module``). A ``null`` digest never
#: matches (``_snapshot_moved``), so the hint never holds and every ``check``
#: re-runs the fixture alone and compares what it builds (§3.8 step 4): a cost,
#: one fixture run per check, never a wrong admission. Spelled as no path is —
#: ``_locate`` finds no ``<anchor>`` by that name — and read as it stands in
#: ``status``'s pending note. What slipped through (admission review, round 1,
#: C): such a fixture filed ``{"files": {}}``, an empty mapping never moves, so
#: the hint held for ever, and a fixture outside ``selftest/`` defused
#: 400 -> 40 mm was served ``cached``. *Rejected:* reading every empty hint as
#: moved — the forged form (``record_control(bad=...)``, no trace) files ``{}``
#: on purpose, and a hint with nothing in it cannot say which case it is.
UNRECORDED_FIXTURE = "<unrecorded fixture code>"

#: Two outcomes recorded for one rho under the same instruments: an ERROR — the
#: gate reads "two outcomes recorded for identical inputs", its claims FAIL and
#: `doctor` fails the row. While False it was a warning and the gate read stale.
#: Staged on purpose (R-4): the refusal landed only after the detector had been
#: measured on the bundled corpus. The measurement (2026-09-28,
#: ``test_determinism.EntriesAreDeterministic``): every bundled pack baseline,
#: wrapped, plus the bracket, each checked by two cold processes in each of two
#: temp directories at different depths, trimesh, numpy and omc present — 60
#: entries and 60 control entries per run, byte-identical across all four runs,
#: so zero hits on honest bundled code; without those tools 49 and 49, same
#: bytes, the other 11 gates availability-skipped. The planted hit is
#: ``test_determinism.TwoOutcomes``. *Rejected:* an error from the start — an
#: omc-style nondeterminism (S-34: wall-clock time in ``detail``) would have
#: flagged honest gates red mid-phase, before anyone had measured it; "worse
#: outcome wins", which picks silently; staying a warning — a stale gate is
#: re-run, the re-run matches one of the two files, and the claim then reads
#: whatever that run said while the contradiction sits on disk unanswered.
TWO_OUTCOMES_IS_ERROR = True

_STATE_DIR = ".nopekit"
_VERDICTS_DIR = "verdicts"
_OBS_DIR = "obs"
_CACHE_DIR = "cache"
_LAST_OUTCOMES = "last_outcomes.json"
_SELFTEST = "selftest"
_CONTROL_PREFIX = "control-"
_ENTRY_NAME = re.compile(rf"^[0-9a-f]{{{RHO_CHARS}}}-[0-9a-f]{{{OUT_CHARS}}}\.json$")
_CONTROL_NAME = re.compile(
    rf"^{_CONTROL_PREFIX}[0-9a-f]{{{RHO_CHARS}}}-[0-9a-f]{{{OUT_CHARS}}}\.json$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

#: Never a selftest input, never an entry in a directory listing: bytecode. Its
#: header embeds an mtime and the interpreter's name, so a digest over it moves
#: on every machine and every Python (``*.py[cod]``).
_BYTECODE = (".pyc", ".pyo", ".pyd")

#: What a remembered outcome can be (§3.9): a crash, a skip the gate chose while
#: its tools were present, and a skip availability chose.
_REMEMBER_KINDS = ("error", "self-skip", "availability")

#: The kinds that SUPERSEDE a cached entry at their inputs (``_crash_applies``,
#: a control's ``failed_here``): the gate ran and proved nothing. An
#: availability skip never ran it, so it supersedes nothing — and it never
#: replaces one of these at the same inputs (``remember``). What slipped through
#: (remembered outcomes, round 1): the sweep remembered the skip under the very
#: rho the crash was remembered under, one record per gate, so a crash, then a
#: check without the tool, then a check with it, served the PASS the crash had
#: superseded. *Rejected:* not remembering availability skips at all — the
#: record is what a reader shows for a gate that never ran here (S-68).
_SUPERSEDING_KINDS = ("error", "self-skip")

_ENTRY_FIELDS = ("schema", "gate", "rho", "code", "spine", "reads", "instruments",
                 "verdict", "digest")
_ENTRY_FIELDS_SCORED = ("schema", "gate", "rho", "code", "spine", "reads", "instruments",
                        "verdict", "score", "digest")
_CODE_FIELDS = ("digest", "files", "fallback")
_READ_FIELDS = ("params", "files", "dirs", "ledger", "model", "opaque")
_CONTROL_READ_FIELDS = ("params", "files", "dirs", "ledger", "host", "opaque")
#: The one optional key of a ``reads`` block, written just before ``opaque`` and
#: only by a run that read ``ctx.tier`` (``Reads.tier``). Optional rather than
#: always written as ``null``: every entry of a gate that never looks at the tier
#: keeps the block, and the rho, it had.
_TIER_READ = "tier"

#: The verdict block's WHITELIST, in the order it is written. What is left out,
#: and why: ``duration_s``, ``cpu_s`` (costs are observations; they live in obs,
#: and a tracked duration would make two identical runs two different files);
#: ``rho`` (the entry's own, one level up); ``skipped``, ``skip_reason``,
#: ``error`` (never cached — see ``record_verdict``); ``gate`` (one level up).
#: A field added to ``Verdict`` later is left out until someone decides it
#: belongs in a tracked file — never by default. P2.4 decided two (D7):
#: ``comparator`` (which side of its limit the gate passes — the margin's input)
#: and ``settles`` (the quantity, stamped from the spec — the claim comparison's
#: input), both beside the numbers they describe, so a cached verdict compares
#: and draws exactly as the run that wrote it. Neither is in ``out8`` (D-05
#: stands: a different comparator is different code, so a different rho).
_VERDICT_FIELDS = ("passed", "measured", "limit", "units", "comparator", "settles",
                   "detail", "evidence", "locators", "claims", "tier", "pack")
#: The block a P2.3 spine wrote: read too (its comparator and settles empty),
#: so an entry from before the upgrade reads Stale for the spine that moved —
#: never "ignored (hand-edited)", the note every project's cache would otherwise
#: print once per entry. Written never. *Rejected:* exact shape only (that
#: note, per entry, after every upgrade); ``SCHEMA = 2`` (P2.3-D26's argument).
_LEGACY_VERDICT_FIELDS = ("passed", "measured", "limit", "units", "detail", "evidence",
                          "locators", "claims", "tier", "pack")

#: A control entry's fields, in file order (P2.3-D1, D26): the known-bad half
#: (`bad`, and `bad_extra`, the `ctx.extra` keys its fixture handed the gate),
#: the known-good half (`good`), the mutation pass (`mutation`) and `admitted`,
#: which the strict reader re-derives from those facts alone. *Rejected:*
#: `SCHEMA = 2` — it would re-key every verdict entry, whose shape did not
#: change; a P2.2 spine refuses this shape ("keys are …"), ignores it, and reads
#: the evaluator undemonstrated — degrade-closed (R-2).
_CONTROL_FIELDS = ("schema", "kind", "gate", "rho", "static", "static_parts", "host",
                   "fixture", "reads", "bad", "bad_extra", "good", "mutation", "admitted",
                   "detail", "measured", "limit", "units", "digest")
#: The shape a P2.2 spine wrote: the known-bad half alone. Read as reject-only
#: at its own static part — never current, since the spine that wrote it is not
#: this one (D19) — so `doctor` does not name every historical file.
_LEGACY_CONTROL_FIELDS = ("schema", "kind", "gate", "rho", "static", "static_parts", "host",
                          "fixture", "reads", "bad", "good", "admitted", "detail",
                          "measured", "limit", "units", "digest")
#: The known-good half's fields: its outcome — `pass` or `fail`, `not-run`
#: when no known-good control exists for the evaluator (known-bad shown), or
#: `outside` when it passed outside its own operating context (P2.4-D19) — what
#: its run read (every mutated run's reads folded in at their known-good
#: digests), the `ctx.extra` keys it was handed, its numbers, and — P2.4 — the
#: goalpost runs (`gates.goalpost_runs`: each goalpost it read moved, and what
#: the gate said there; empty where the walk does not apply or none was read).
_GOOD_FIELDS = ("outcome", "reads", "extra", "measured", "limit", "units", "detail",
                "goalpost")
#: The good block a P2.3 spine wrote (no goalpost runs): read, never written —
#: such an entry is never current (its static part names another spine), and
#: refusing it would name every historical file in `doctor`.
_LEGACY_GOOD_FIELDS = ("outcome", "reads", "extra", "measured", "limit", "units", "detail")
_GOOD_OUTCOMES = ("pass", "fail", "not-run", "outside")
#: One goalpost's runs (`gates.GoalpostRuns`): its key, the value and units
#: where it was read with nothing moved, and each run — which limit moved
#: (`end`), to what, and what the gate said there.
_GOALPOST_FIELDS = ("key", "measured", "units", "runs")
_GOALPOST_RUN_FIELDS = ("end", "limit", "outcome", "measured", "units")
#: A goalpost row as P2.4's first cut wrote it (one flat row per run, x0.5 and x2
#: of the known-good run's goalposts): read, never written — such an entry is
#: never current (its static part names another spine) and moves nothing
#: (`moved_goalposts` reads no runs in it), and refusing it would name every
#: file that spine left in `doctor` (D7's precedent for the P2.3 block).
_LEGACY_GOALPOST_FIELDS = ("key", "limit", "outcome", "measured", "units")
#: The mutation pass's fields (`gates.mutation_walk`), and each record's.
_WALK_FIELDS = ("runs", "boundary", "results", "inconclusive", "not_mutated")
_RESULT_FIELDS = ("key", "before", "after", "outcome", "measured", "limit")
_INCONCLUSIVE_FIELDS = ("key", "after", "outcome", "why")
_NOT_MUTATED_FIELDS = ("key", "why")
_NOT_MUTATED_WHY = ("never-lands", "word", "zero", "none", "not-finite", "other", "budget")
_BOUNDARY = re.compile(r"^(?:|no-limit|at-limit|budget|tier:\d+)$")
_ADMITTED = ("paired", "reject-only", "no")
_STATIC_PARTS = ("spine", "code", "selftest", "nc")
_HOSTS = ("live", "known-good")

#: The `ctx.extra` keys the spine itself puts on a context — `gates._fixture_root`
#: reads them to find a pack's `selftest/` — and so never a channel a control
#: hands its gate (P2.3-D5). *Rejected:* the `load_file` memo (it is not in
#: `extra`: `GateContext.memo`).
SPINE_EXTRA = ("pack_dir", "pack_dirs")

#: The words ``gates.selftest`` uses for the two control outcomes that are not
#: plain "fired": the gate PASSING its known-bad input (a measurement — the gate
#: is a logger), and a self-skip with the tools present (not a measurement).
#: Read here because a selftest verdict carries no other field that tells a
#: logger from a crash (both are ``passed=False`` with no ``error``); pinned by
#: ``tests/test_cache.ControlEntries`` so a reworded message turns a test red
#: instead of filing a logger as a crash.
_PASSED_ITS_KNOWN_BAD = "PASSED its own known-bad fixture"
_SELF_SKIPPED = "skipped on its own known-bad input while its tools are present"


def _digest_of(form: Any) -> str:
    """sha256 of canonical JSON (``sort_keys``, compact, ``ensure_ascii=False``,
    ``allow_nan=False``) — the one rule for rho, rho_control, out8, the code
    digest and an entry's integrity ``digest``. No salt: ``SCHEMA`` is inside
    each payload, and a human can recompute any of them from the documented
    rule."""
    return hashlib.sha256(_v._canonical_json(form).encode("utf-8", "surrogatepass")).hexdigest()


def _clean(value: Any) -> Any:
    """``value`` with every string encodable as UTF-8 and every tuple a list.

    A gate's detail or an undecodable file name can carry a lone surrogate, which
    no UTF-8 file can hold: written raw, the entry could not be written at all.
    It becomes its visible ``\\udcxx`` spelling instead.
    """
    if isinstance(value, str):
        try:
            value.encode("utf-8")
            return str.__str__(value)
        except UnicodeEncodeError:
            return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _dump(form: dict) -> bytes:
    """The bytes of a tracked file: indent 2, ``ensure_ascii=False``,
    ``allow_nan=False``, one trailing newline. Key order is the caller's —
    fixed, and documented — never sorted: the file is read by people."""
    return (json.dumps(form, indent=2, ensure_ascii=False, allow_nan=False)
            + "\n").encode("utf-8")


def _strict_json(text: str) -> Any:
    """``json.loads`` that refuses a duplicate key and NaN / Infinity.

    Python's default keeps the LAST of two duplicate keys and parses ``NaN``: a
    hand edit that appended ``"passed": true`` after ``"passed": false`` would be
    read as a pass, and a digest recomputed over the parsed form would agree.
    """
    def pairs(items: list) -> dict:
        out: dict = {}
        for key, value in items:
            if key in out:
                raise ValueError(f"duplicate key {key!r}")
            out[key] = value
        return out

    def constant(name: str) -> Any:
        raise ValueError(f"{name} is not a number JSON allows")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def _check_gate_id(gate_id: Any) -> str:
    """``gate_id``, or ``NopekitError`` when it cannot name a directory.

    The same characters ``Registry.register`` refuses (``/``, ``\\``, ``..``,
    ``:``), re-checked here because a verdict or an obs file can be written for
    a gate nobody registered (a test plants one; ``doctor`` reads an orphan).
    """
    if not isinstance(gate_id, str) or not gate_id.strip() or "\x00" in gate_id \
            or any(bad in gate_id for bad in ("/", "\\", "..", ":")):
        raise NopekitError(
            f"gate id {gate_id!r} cannot name a directory in the verdict cache "
            f"(.nopekit/verdicts/<gate id>/): no '/', '\\\\', '..' or ':'")
    return gate_id


def _gate_dir(root: str, gate_id: str) -> str:
    return os.path.join(root, _STATE_DIR, _VERDICTS_DIR, _check_gate_id(gate_id))


def _shown(root: str, path: str) -> str:
    """``path`` relative to ``root`` for a message, posix."""
    try:
        return os.path.relpath(path, root).replace(os.sep, "/")
    except ValueError:                                         # another drive
        return path


def _file_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


# --------------------------------------------------------------------------- #
# anchors for a project
# --------------------------------------------------------------------------- #
def anchors_for(root: str, registry: Any, *, out_dir: str) -> Anchors:
    """The anchors a project's entries are spelled against.

    ``<root>`` the project, ``<pack:NAME>`` every pack ``registry`` loaded (its
    ``pack_dirs``: only the load knows where a pack lives — a checkout, a
    project's ``.nopekit/packs``, site-packages), ``<out>`` the sweep's
    ``out_dir``, ``<out:controls>`` the control ``out_dir`` (``CONTROL_OUT_DIR``),
    plus ``<tmp>`` and ``~``. ``registry`` may be ``None``: no packs.
    """
    base = os.path.abspath(root) if root else ""
    pack_dirs = getattr(registry, "pack_dirs", None) if registry is not None else None
    packs = {str(name): os.path.abspath(path)
             for name, path in dict(pack_dirs or {}).items() if path}
    return _v.Anchors(root=base, packs=packs,
                   out=os.path.abspath(out_dir) if out_dir else "",
                   controls_out=os.path.join(base, *CONTROL_OUT_DIR.split("/")) if base else "")


def _under(path: Any, base: Any) -> bool:
    """Is ``path`` ``base`` itself or below it, both resolved (``realpath``)?
    ``False`` for an empty or non-string either side."""
    if not isinstance(path, str) or not path or not isinstance(base, str) or not base:
        return False
    here = os.path.realpath(path)
    top = os.path.realpath(base)
    return here == top or here.startswith(top.rstrip(os.sep) + os.sep)


def _pack_dir_of(fn: Any) -> str:
    """``PACK_DIR`` of the module that defines ``fn`` (``packs.load_gates`` sets
    it before the module runs), else of a module that registered it
    (``modelio.registered_by``), or ``""`` for a project's own gate. What
    slipped through with the defining module alone (Phase 1 review, ``p4``): a
    pack gate a factory in the pack's helper made — the helper is imported,
    not loaded by the pack, and carries no ``PACK_DIR`` — was owned by the
    PROJECT, so its control's static part walked the project's ``selftest/``
    and an edit of the pack's fixture moved nothing.

    A module's ``PACK_DIR`` counts only when the module's own file lies under
    it: the attribute is a global the module may assign itself, and where the
    code lives is not. What slipped through (review of P2.3, ``br1``): a
    project gate module that said ``PACK_DIR = <a bundled pack's directory>``
    on one line was read as that pack's gate everywhere — its controls on the
    live host, its owner's ``selftest/`` the pack's, and the mutation pass
    skipped as for a bundled gate — so a gate keyed to its own control read
    Checked at a live deflection 40% past its limit. Ignored, the module is
    what its file says it is: a project's (``_mutation_applies`` asks the
    function's own code file as well)."""
    target = getattr(fn, "__func__", fn)
    home = sys.modules.get(getattr(target, "__module__", None) or "")
    for module in (home, *_v.modelio.registered_by(fn)):
        pack_dir = vars(module).get("PACK_DIR") if module is not None else None
        if isinstance(pack_dir, str) and pack_dir \
                and _under(vars(module).get("__file__"), pack_dir):
            return os.path.abspath(pack_dir)
    return ""


def _default_anchors(root: str, spec: Any, fn: Any) -> Anchors:
    """``anchors_for(root, None, ...)`` plus the pack ``fn`` came from, for a
    caller that did not pass the sweep's anchors."""
    base = anchors_for(root, None, out_dir=store.out_dir(root) if root else "")
    pack_dir = _v._pack_dir_of(fn)
    if not pack_dir:
        return base
    name = getattr(spec, "pack", "") or os.path.basename(pack_dir.rstrip(os.sep))
    return dataclasses.replace(base, packs={name: pack_dir})


def _spell(path: Any, anchors: Anchors) -> str | None:
    """How an entry names ``path``: ``model/x.stl`` under the root (bare, posix),
    ``<pack:NAME>/...``, ``<out>/...``, ``<tmp>/...``, ``~/...``; ``None`` for an
    absolute path under no anchor."""
    spelled = anchors.portable_path(path)
    if spelled is None:
        return None
    if spelled == "<root>":
        return "."
    if spelled.startswith("<root>/"):
        return spelled[len("<root>/"):]
    return spelled


def _spell_code(path: str, anchors: Anchors) -> str:
    """``_spell``, falling back to the absolute path: a code file is always
    named, even where no anchor reaches it (then only this machine's entries
    agree — and only an in-process gate, which the CLI never has, gets there)."""
    spelled = _spell(path, anchors)
    return spelled if spelled is not None else os.path.abspath(path).replace(os.sep, "/")


# --------------------------------------------------------------------------- #
# the code digest
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CodeRef:
    """The code a verdict came from.

    ``digest`` — sha256 of the closure's ``{portable path: sha}``, its
    ``spine_extras`` digests, the ``SPEC_FIELDS_IN_RHO`` values and
    ``fallback``; ``files`` — the portable paths; ``fallback`` — why the closure
    is coarser than exact (``"defining-file"``, or modelio's "computed source at
    ..."); ``opaque`` — why it cannot be keyed at all (``""`` when it can);
    ``third_party`` — the closure's static third-party imports (for
    ``instruments_for``, never for rho).
    """

    digest: str = ""
    files: tuple = ()
    fallback: str = ""
    opaque: str = ""
    third_party: tuple = ()

    @classmethod
    def unrecorded(cls, why: str = "code not recorded: no registered gate to read it "
                                   "from") -> "CodeRef":
        """The code of a verdict whose gate is unknown (``record_verdict`` with
        ``spec=None``): opaque — an entry keyed by it is never Fresh — and never
        a digest of nothing."""
        return cls(opaque=why)

    def to_dict(self) -> dict:
        """The entry's ``code`` block: ``{"digest", "files", "fallback"}``."""
        return {"digest": self.digest, "files": list(self.files), "fallback": self.fallback}


def _spec_value(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return _spec_value(value.value)
    if isinstance(value, (list, tuple)):
        return [_spec_value(item) for item in value]
    return value


def _defining_file(fn: Any) -> str | None:
    """The file ``fn``'s code was compiled from, or ``None`` when there is none
    (``<string>``, ``exec``, a builtin)."""
    target = getattr(fn, "__func__", fn)
    if isinstance(target, functools.partial):
        target = target.func
    code = getattr(target, "__code__", None)
    if code is None:
        code = getattr(getattr(type(target), "__call__", None), "__code__", None)
    filename = getattr(code, "co_filename", "") if code is not None else ""
    if not isinstance(filename, str) or not filename or (
            filename.startswith("<") and filename.endswith(">")):
        return None
    return os.path.abspath(filename)


def _spine_extra_digest(name: str) -> str:
    """``canonical_ast_digest`` of an ``nopekit.*`` module beside this file, or
    ``""`` when its source cannot be read (a wheel without ``.py`` files)."""
    parts = name.split(".")
    if not parts or parts[0] != "nopekit":
        return ""
    here = os.path.dirname(os.path.abspath(_v.__file__))
    rest = parts[1:]
    candidates = ([os.path.join(here, *rest) + ".py", os.path.join(here, *rest, "__init__.py")]
                  if rest else [os.path.join(here, "__init__.py")])
    for candidate in candidates:
        data = _file_bytes(candidate)
        if data is not None:
            return _v.canonical_ast_digest(data)
    return ""


def _code_payload(files: dict, extras: dict, spec_part: dict, fallback: str) -> str:
    return _digest_of({"schema": SCHEMA, "files": files, "spine_extras": extras,
                       "spec": spec_part, "fallback": fallback})


def code_digest(spec: Any, fn: Any, *, anchors: Anchors | None = None) -> CodeRef:
    """The code ``fn`` (registered as ``spec``) runs, as a ``CodeRef``.

    From the closure ``modelio`` recorded while the gate's module ran — the
    defining module's merged with every module that registered ``fn``
    (``modelio.code_closure``; a factory's function is the helper's, and the
    limit the caller handed it once keyed nowhere, repro ``p4``): every
    file under its roots, by the bytes that executed (a same-size, same-second
    edit ran the old bytecode before, S-26), spelled portably (``anchors``; a
    project's gate reads ``gates/structural.py``, a pack's
    ``<pack:NAME>/gates/mesh.py``); plus every file that code read while it
    ran (``CodeClosure.data``, spelled the same way — ``NO_BYTES`` for one it
    found missing); plus each ``nopekit.*`` module it imports
    that ``SPINE_MODULES`` does not cover, by canonical AST (cad and fdm import
    ``nopekit.site``: a page change re-runs their gates, nobody else's); plus
    the ``SPEC_FIELDS_IN_RHO`` values. What slipped through before the data
    (admission review, round 1, D, the verdict side): a gate module that read
    its limit from ``inputs/data/limit.json`` at import — loaded before any
    window, so on no trace — kept a Fresh PASS after the limit went 100 -> 50
    mm under a design at 80.

    A function with NO recorded closure — a test's lambda, a gate registered in
    process from Python — is digested as its defining file
    (``fallback="defining-file"``): an edit of that file moves it. What it cannot
    see is named: a value the function closes over (``doctor`` lists every
    defining-file gate; the CLI never produces one). With no file at all
    (``<string>``, ``exec``) it is ``CodeRef(digest="", opaque="code not loaded
    from a file")`` — opaque, never Fresh, never a digest of nothing. A closure
    that recorded two versions of one file, or an ``nopekit.*`` module whose
    source cannot be read, is opaque too.

    ``anchors`` defaults to the pack ``fn`` came from plus ``<tmp>`` and ``~``:
    pass the sweep's for an entry that is the same in every checkout.
    """
    if spec is None or fn is None:
        return CodeRef.unrecorded()
    if anchors is None:
        anchors = _default_anchors("", spec, fn)
    spec_part = {name: _spec_value(getattr(spec, name, None)) for name in _v.SPEC_FIELDS_IN_RHO}
    closure = _v.modelio.code_closure(fn)
    if closure is None:
        path = _defining_file(fn)
        data = _file_bytes(path) if path else None
        if data is None:
            return CodeRef(opaque="code not loaded from a file")
        spelled = _clean(_spell_code(path, anchors))
        files = {spelled: hashlib.sha256(data).hexdigest()}
        return CodeRef(digest=_code_payload(files, {}, spec_part, "defining-file"),
                       files=(spelled,), fallback="defining-file")

    files: dict[str, str | None] = {}
    torn: list[str] = []
    for path, sha in closure.files + closure.data:
        spelled = _clean(_spell_code(path, anchors))
        files[spelled] = sha or None
        if not sha:
            torn.append(spelled)
    extras = {name: _spine_extra_digest(name) for name in sorted(closure.spine_extras)}
    unreadable = [name for name, digest in extras.items() if not digest]
    fallback = _clean(_v.portable(closure.fallback, anchors))
    opaque = ""
    if torn:
        # modelio writes "" when two versions of one file ran inside one closure
        # (or the file could not be read): no digest names the code that ran.
        opaque = f"code closure inconsistent: {', '.join(sorted(torn))}"
    elif unreadable:
        opaque = f"spine module source unreadable: {', '.join(unreadable)}"
    files = dict(sorted(files.items()))
    return CodeRef(digest=_code_payload(files, extras, spec_part, fallback),
                   files=tuple(files), fallback=fallback, opaque=opaque,
                   third_party=tuple(sorted(closure.third_party)))


def model_digest(projection: Any, model: Any = None, *,
                 anchors: Anchors | None = None) -> str:
    """What a gate that touched ``ctx.model`` depended on: the whole projection
    and the model's recorded code closure, as one digest — or ``""`` when the
    model's code was not recorded (then a gate that used it is opaque).

    ``ModelProxy`` sets ``trace.model_used`` on any real use; the caller that
    built the projection passes this as ``Reads.from_trace(..., model=...)``.
    A gate that reaches the model directly could have read anything in it, so
    nothing narrower is honest. No bundled gate touches ``ctx.model``.
    """
    module = getattr(model, "module", model)
    closure = _v.modelio.code_closure(module) if module is not None else None
    if closure is None:
        return ""
    anchors = anchors or _v.Anchors()
    code = {_clean(_spell_code(path, anchors)): sha or None
            for path, sha in closure.files + closure.data}
    if any(sha is None for sha in code.values()):
        return ""
    return _digest_of({"schema": SCHEMA, "projection": _v.digest_value(projection, anchors),
                       "code": dict(sorted(code.items())),
                       "fallback": _clean(_v.portable(closure.fallback, anchors))})


# --------------------------------------------------------------------------- #
# instruments: provenance, never rho
# --------------------------------------------------------------------------- #
@functools.lru_cache(maxsize=1)
def _distributions() -> dict:
    """``{top-level module: [distribution names]}``, once per process."""
    try:
        return {k: list(v) for k, v in importlib.metadata.packages_distributions().items()}
    except Exception:                                          # noqa: BLE001 - metadata is best-effort
        return {}


def _version_of(name: str) -> str:
    """The installed version behind module ``name``: the distribution version,
    ``"unknown"`` when it is importable with no metadata, ``"absent"`` when it is
    not importable. Never imports it."""
    top = name.split(".")[0]
    try:
        found = importlib.util.find_spec(top) if top else None
    except (ImportError, ValueError, AttributeError):
        found = None
    if found is None:
        return "absent"
    versions = set()
    for dist in _distributions().get(top, ()):
        try:
            versions.add(importlib.metadata.version(dist))
        except Exception:                                      # noqa: BLE001
            continue
    return ",".join(sorted(versions)) if versions else "unknown"


def instruments_for(spec: Any, code: Any) -> dict[str, str]:
    """``{module: version}`` for the third-party code a verdict may depend on.

    The modules: ``spec.requires_python``, the ``python:`` entries of
    ``spec.requires_one_of``, and the STATIC third-party imports of the gate's
    closure files (``code.third_party``: every top-level import name, module or
    function level, resolving to an installed tree or to nothing, not stdlib,
    not nopekit). The version: ``importlib.metadata``'s, ``"unknown"`` when
    importable without metadata, ``"absent"`` when not importable.

    A module beside the project that is not installed — a monorepo's
    ``shared/beamlib.py`` on ``sys.path`` — is never here: it is the gate's
    code, in its closure and its rho (``modelio._code_root``). Filed here as
    ``beamlib: unknown`` it once kept a PASS Fresh after its allowable moved
    (review round 1, ``mono``).

    Never from ``import`` audit events: those fire once per process, on the
    first actual load, so only the first mesh gate of a sweep "saw" trimesh, and
    ``check --only fdm.bridge_span`` and a full sweep wrote different bytes for
    one rho (packs:H3). Instruments are provenance, never part of rho (Q1.3): an
    entry recorded under another numpy stays Fresh, with a note.
    """
    names: set[str] = set()
    for module in getattr(spec, "requires_python", None) or ():
        if isinstance(module, str) and module.strip():
            names.add(module.strip())
    for entry in getattr(spec, "requires_one_of", None) or ():
        kind, _, module = str(entry).partition(":")
        if kind.strip() == "python" and module.strip():
            names.add(module.strip())
    names.update(getattr(code, "third_party", None) or ())
    return {name: _version_of(name) for name in sorted(names)}


# --------------------------------------------------------------------------- #
# Reads: a trace, classified
# --------------------------------------------------------------------------- #
def _json_path(path: tuple) -> list:
    """A param path as JSON: a list, because flat keys such as ``fdm.bbox_mm``
    hold dots. A key that is neither a str nor an int is its ``$k:<repr>``."""
    out: list = []
    for part in path:
        if isinstance(part, str):
            out.append(str.__str__(part))
        elif isinstance(part, int) and not isinstance(part, bool):
            out.append(int(part))
        else:
            out.append(_v._key_form(part))
    return out


def _entry_form(entry: Any) -> Any:
    """What a listing says of one entry: ``"dir"``, a regular file's size in
    bytes, or ``"other"`` (a broken link, a FIFO, a vanished entry)."""
    try:
        if entry.is_dir():
            return "dir"
        if entry.is_file():
            return int(entry.stat().st_size)
    except OSError:
        pass
    return "other"


def _dir_digest(path: str) -> str | None:
    """A listing, digested as its sorted ``[name, kind or size]`` entries —
    bytecode left out, so the first run's ``__pycache__`` does not move it — or
    ``None`` when there is no directory to list.

    Sizes and kinds because a listing is all a gate that iterates
    ``os.scandir`` touched: ``DirEntry.is_file()`` comes from the listing and
    ``DirEntry.stat()`` is C that calls nothing a probe or the hook can see. What
    slipped through while it was names only: a gate deciding on the largest
    file in a directory kept a Fresh PASS after one grew (review round 1).
    *Rejected:* mtimes (they differ per checkout, so a committed entry would be
    stale in every clone — a gate that decides on one is named residual);
    a directory's own size (``st_size`` of a directory differs per filesystem);
    the bytes of every entry (the listing would become a read of the whole tree).
    """
    try:
        with os.scandir(path) as listing:
            rows = [[entry.name, _entry_form(entry)] for entry in listing
                    if entry.name != "__pycache__" and not entry.name.endswith(_BYTECODE)]
    except OSError:
        return None
    return _digest_of(_clean(sorted(rows, key=lambda row: row[0])))


def _path_digest(path: str, digests: FileDigests) -> str | None:
    """A file input as rho keys it: the sha256 of its bytes, ``DIRECTORY`` for a
    directory, ``None`` when it is missing or neither."""
    digest = digests.digest(path)
    if digest is None and os.path.isdir(path):
        return _v.DIRECTORY
    return digest


def _walkable(rel: str) -> bool:
    """Would the selftest walk keep ``rel`` (posix, owner-relative)? No
    ``__pycache__``, no dot-directory, no bytecode, no git directory marker."""
    if not rel or rel.endswith("/"):
        return False
    parts = rel.split("/")
    if any(part == "__pycache__" or part.startswith(".") for part in parts[:-1]):
        return False
    return not parts[-1].endswith(_BYTECODE)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


class _Places:
    """The anchors as the classification rules need them: each anchor's
    spellings (``abspath`` and ``realpath``), normalised."""

    def __init__(self, anchors: _v.Anchors) -> None:
        by_token: dict[str, list[str]] = {}
        for spelling, token in anchors.pairs():
            by_token.setdefault(token, []).append(os.path.normcase(spelling))
        self.anchors = anchors
        self.packs = [(token[len("<pack:"):-1], by_token[token])
                      for token in sorted(by_token) if token.startswith("<pack:")]
        self.root = by_token.get("<root>", [])
        self.out = by_token.get("<out>", [])
        self.controls = by_token.get("<out:controls>", [])

    @staticmethod
    def rel(path: str, spellings: list[str]) -> str | None:
        """``path`` relative to the first spelling that contains it, posix."""
        for base in spellings:
            if path == base:
                return ""
            if path.startswith(base + os.sep):
                return path[len(base) + 1:].replace(os.sep, "/")
        return None

    def shown(self, path: str) -> str:
        spelled = self.anchors.portable_path(path)
        return spelled if spelled is not None else path.replace(os.sep, "/")


def _classify(path: str, places: _Places, *, is_dir: bool, control: bool,
              selfmod: set, written: list, static: set | None,
              stat: bool = False) -> tuple[str, str]:
    """``("drop", "")``, ``("read", <portable>)`` or ``("opaque", <channel>)``
    for one path a trace read — spec §3.4's rules, first match wins.

    ``stat=True`` classifies a path the trace only ASKED about (existence,
    kind, size) and never opened or listed. Under the project or a pack that is
    a file input like any read, and ``selfmod`` holds the paths whose answer
    this window changed itself; everywhere else a question is not an input the
    way a read is, because honest gates ask them constantly: ``shutil.which``
    stats every ``PATH`` entry, ``realpath`` every ancestor of the root,
    ``os.makedirs`` every ancestor of the out dir. So outside the project it is
    dropped (named residual: a gate that decides on the existence of a file
    outside its project), and under the out dir or the spine's state only a
    FILE, or a missing path, that this window did not write is opaque — another
    gate's output, the S-27 shape — while a directory there is scaffolding.
    """
    p = _norm(path)
    # 1. the interpreter's and the libraries' own files; bytecode
    if _v._library_path(p):
        return "drop", ""
    # 2. read, and later written, in this window: its pre-write bytes are gone.
    #    (Written first and read after never reached the read list at all.)
    if not stat and not is_dir and p in selfmod:
        return "opaque", f"self-modified:{places.shown(p)}"

    def selftest_covered(rel: str) -> bool:
        if not control or not (rel == _SELFTEST or rel.startswith(_SELFTEST + "/")):
            return False
        if is_dir:
            return True
        return p in static if static is not None else _walkable(rel)

    def asked_mine() -> bool:
        # a question about scaffolding, or about what this window wrote
        return stat and (is_dir or any(w == p or w.startswith(p + os.sep) for w in written))

    # 3. under a pack
    for name, spellings in places.packs:
        rel = places.rel(p, spellings)
        if rel is not None:
            if selftest_covered(rel):
                return "drop", ""
            if stat and p in selfmod:
                return "opaque", f"self-modified:{places.shown(p)}"
            return "read", f"<pack:{name}>/{rel}" if rel else f"<pack:{name}>"
    # 4. under the sweep's or the control's out_dir, and not this window's output
    for prefix, spellings in (("controls/", places.controls), ("", places.out)):
        rel = places.rel(p, spellings)
        if rel is None:
            continue
        if (is_dir and not stat and any(w == p or w.startswith(p + os.sep) for w in written)
                or asked_mine()):
            return "drop", ""                   # a listing of what it wrote itself
        where = (prefix + rel) if rel else (prefix.rstrip("/") or ".")
        return "opaque", f"out:{where} (not written by this gate)"
    rel = places.rel(p, places.root)
    if rel is not None:
        # 5. the spine's own state is never an input
        if rel == _STATE_DIR or rel.startswith(_STATE_DIR + "/"):
            if asked_mine():
                return "drop", ""
            return "opaque", f"nopekit-state:{rel}"
        # 6. the project
        if selftest_covered(rel):
            return "drop", ""
        if stat and p in selfmod:
            return "opaque", f"self-modified:{places.shown(p)}"
        return "read", rel or "."
    # 7. anything else
    if stat:
        return "drop", ""
    return "opaque", f"file-outside-project:{places.shown(p)}"


@dataclass
class Reads:
    """What one run read, as an entry keys it.

    ``params`` — ``[[path, digest], ...]`` or ``[[path, digest, small], ...]``
    (``path`` a JSON list; ``small`` only when the value is small, for a stale
    line that says ``config.bed_xy 220.0 -> 250.0``); ``files`` —
    ``{portable path: sha | DIRECTORY | None}`` (``None``: missing, which is
    itself an input), every path opened or only asked about; ``dirs`` —
    ``{portable path: listing digest | None}``; ``ledger`` — ``{"claim:<id>" | "<list>": digest}``; ``model`` — the
    ``model_digest`` when the gate used ``ctx.model``; ``opaque`` — sorted
    channel names; ``host`` — a control's host-param reads, ``[[path,
    digest], ...]``; ``tier`` — the sweep tier the gate (or a control's fixture
    and gate) read through ``ctx.tier``, ``None`` when it never looked, and
    then absent from the block and from rho, so an entry of a gate that never
    reads it is keyed exactly as before. Only the display values are left out
    of rho.
    """

    params: list = field(default_factory=list)
    files: dict = field(default_factory=dict)
    dirs: dict = field(default_factory=dict)
    ledger: dict = field(default_factory=dict)
    model: str | None = None
    opaque: list = field(default_factory=list)
    host: list = field(default_factory=list)
    tier: int | None = None

    @classmethod
    def from_trace(cls, trace: _v.GateTrace, *, anchors: _v.Anchors | None = None,
                   digests: FileDigests | None = None, model: str | None = None,
                   static: Collection[str] | None = None) -> "Reads":
        """Classify ``trace`` (spec §3.4) and digest what it read, now.

        Files and listings are digested when this is called — after the gate
        returned — through ``digests`` (a ``util.FileDigests``; a fresh one when
        ``None``). Each path a trace read is, first match wins:

        1. under the interpreter's prefixes, site and user site, the nopekit
           package, ``/proc``, ``/sys``, ``/dev``, or bytecode — dropped;
        2. read and then written in this window — opaque
           ``self-modified:<path>`` (its pre-write bytes are gone);
        3. under a pack — a read ``<pack:NAME>/<rel>``;
        4. under the sweep's or the control's ``out_dir``, not this window's
           output — opaque ``out:<rel> (not written by this gate)``: another
           gate's output is a cross-gate channel shaped like S-27 (SF PD-11);
        5. under ``<root>/.nopekit/`` — opaque ``nopekit-state:<rel>``;
        6. under the root — a read ``<rel>``;
        7. anything else — opaque ``file-outside-project:<path>``.

        A module source the stock import system loaded (``trace.sources``) is a
        read by rules 3 and 6 and dropped by every other: code on ``sys.path``
        outside the project is not an input of it.

        A path the trace only asked about (``trace.stats``) and neither opened
        nor listed follows ``_classify(stat=True)``: a file input under the root
        or a pack (opaque ``self-modified:`` when the window changed the answer
        itself), dropped outside them, and opaque under the out dir or the
        spine's state only when it is another gate's file.

        In a CONTROL trace, reads under the owner's ``selftest/`` are dropped:
        the static walk covers them, and a fixture module's import-time read of
        ``baseline.json`` happens only on its first load in a process, so keying
        it would make rho_control depend on module-cache state. (An import-time
        read is never on a control's trace — the module loads before the window
        — and is keyed by the fixture's closure instead: ``CodeClosure.data``.)
        ``static`` — the absolute paths the walk actually covered — narrows that
        to exactly those files (a git-ignored file a fixture reads is still an
        input); without it, any walkable file under a ``selftest/`` is dropped.

        ``anchors`` defaults to ``trace.anchors``, else to ``<tmp>`` and ``~``
        only — then every project file is outside and opaque: an unanchored
        trace is never Fresh rather than wrongly portable. The trace's own
        opaque channels (``subprocess:omc``, ``network``, ``env:<NAME>``,
        ``sqlite-writable:<path>``, a non-JSON param) pass through; a gate that used the model is keyed by ``model`` (see
        ``model_digest``) or, with none given, opaque — and a control that used
        it is opaque, because its fixture context carries the live model.
        """
        anchors = anchors or getattr(trace, "anchors", None) or _v.Anchors()
        digests = digests if digests is not None else FileDigests()
        control = getattr(trace, "kind", "gate") == "control"
        places = _Places(anchors)
        static_set = None if static is None else {_norm(p) for p in static}
        written = sorted(_norm(p) for p in trace.files_written)
        selfmod = {_norm(p) for p in trace.self_modified()}

        params = []
        for path, digest in trace.params.items():
            row: list = [_json_path(path), digest]
            if path in trace.values:
                row.append(trace.values[path])
            params.append(_clean(row))
        params.sort(key=lambda row: _v._canonical_json(row[0]))
        host = sorted((_clean([_json_path(path), digest])
                       for path, digest in trace.host_reads.items()),
                      key=lambda row: _v._canonical_json(row[0]))

        opaque = {_clean(_v.portable(name, anchors)) for name in trace.opaque}
        files: dict[str, str | None] = {}
        for path in trace.files_read:
            action, what = _classify(path, places, is_dir=False, control=control,
                                     selfmod=selfmod, written=written, static=static_set)
            if action == "read":
                files[_clean(what)] = _path_digest(path, digests)
            elif action == "opaque":
                opaque.add(_clean(what))
        # A module the stock import system loaded while the window was open
        # (`_on_import_read`): an input under the project or a pack, like any
        # read there; anywhere else it is somebody's code on `sys.path`, not an
        # input of this project, and — unlike a read — not an opaque channel.
        for path in getattr(trace, "sources", ()):
            action, what = _classify(path, places, is_dir=False, control=control,
                                     selfmod=set(), written=written, static=static_set)
            if action == "read":
                files.setdefault(_clean(what), _path_digest(path, digests))
        dirs: dict[str, str | None] = {}
        for path in sorted(trace.dirs):
            action, what = _classify(path, places, is_dir=True, control=control,
                                     selfmod=selfmod, written=written, static=static_set)
            if action == "read":
                dirs[_clean(what)] = _dir_digest(path)
            elif action == "opaque":
                opaque.add(_clean(what))
        # What the window only ASKED about. A path it also opened or listed is
        # keyed there already (bytes and listings both move when the kind does).
        # One whose answer the window changed itself — asked while missing and
        # made (``os.makedirs``), asked while there and removed, or written after
        # — has lost the state the gate decided on: self-modified, like a read.
        # (An existence answer is compared both ways, followed and not, so a
        # broken symlink asked through os.stat is not a flip.)
        seen = ({_norm(path) for path in trace.files_read} | {_norm(p) for p in trace.dirs}
                | {_norm(p) for p in getattr(trace, "sources", ())})
        stat_selfmod = set()
        for path in trace.stats:
            before = trace.stat_existed(path)
            if (_norm(path) in written
                    or before is not None and before != os.path.exists(path)
                    and before != os.path.lexists(path)):
                stat_selfmod.add(_norm(path))
        for path in trace.stats:
            if _norm(path) in seen:
                continue
            action, what = _classify(path, places, is_dir=os.path.isdir(path),
                                     control=control, selfmod=stat_selfmod,
                                     written=written, static=static_set, stat=True)
            if action == "read":
                files[_clean(what)] = _path_digest(path, digests)
            elif action == "opaque":
                opaque.add(_clean(what))

        model_value = None
        if trace.model_used:
            if control:
                opaque.add("model: read on a control (its context carries the live model)")
            elif model:
                model_value = model
            else:
                opaque.add("model: used, and no digest of it was given")
        tier = getattr(trace, "tier", None)
        return cls(params=params, files=dict(sorted(files.items())),
                   dirs=dict(sorted(dirs.items())),
                   ledger=_clean(dict(sorted(trace.ledger.items()))),
                   model=model_value, opaque=sorted(opaque), host=host,
                   tier=None if tier is None else int(tier))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Reads":
        """An entry's ``reads`` block (gate or control shape) back into ``Reads``."""
        data = data or {}
        return cls(params=[list(row) for row in data.get("params") or []],
                   files=dict(data.get("files") or {}), dirs=dict(data.get("dirs") or {}),
                   ledger=dict(data.get("ledger") or {}), model=data.get("model"),
                   opaque=sorted(data.get("opaque") or []),
                   host=[list(row) for row in data.get("host") or []],
                   tier=data.get("tier"))

    def to_dict(self, *, control: bool = False) -> dict:
        """The entry's ``reads`` block, keys in their fixed order: ``params, files,
        dirs, ledger, model, opaque`` — or, for a control, ``host`` in place of
        ``model`` — with ``tier`` before ``opaque`` only when one was read."""
        out: dict = {"params": [list(row) for row in self.params],
                     "files": dict(sorted(self.files.items())),
                     "dirs": dict(sorted(self.dirs.items())),
                     "ledger": dict(sorted(self.ledger.items()))}
        if control:
            out["host"] = [list(row) for row in self.host]
        else:
            out["model"] = self.model
        if self.tier is not None:
            out["tier"] = int(self.tier)
        out["opaque"] = sorted(self.opaque)
        return _clean(out)

    def with_opaque(self, *names: str) -> "Reads":
        """A copy with ``names`` added to its opaque channels."""
        return dataclasses.replace(self, opaque=sorted(set(self.opaque) | set(names)))

    def keyed(self, *, control: bool = False) -> dict:
        """The read set as rho sees it: display values dropped."""
        out = self.to_dict(control=control)
        out["params"] = [row[:2] for row in out["params"]]
        return out


def _as_reads(reads: Any) -> Reads:
    if isinstance(reads, Reads):
        return reads
    return Reads.from_dict(reads or {})


def _read_tier(reads: Any) -> int | None:
    """The tier an entry's or a control entry's ``reads`` block recorded, or
    ``None`` when its run never read ``ctx.tier``."""
    tier = (reads or {}).get(_TIER_READ) if isinstance(reads, Mapping) else None
    return None if isinstance(tier, bool) or not isinstance(tier, int) else tier


def rho(gate_id: str, spine: str, code: Any, reads: Any) -> str:
    """The content address of a verdict: sha256 of canonical JSON of
    ``{"schema", "gate", "spine", "code", "params", "files", "dirs", "ledger",
    "model", "opaque"}``, plus ``"tier"`` when the gate read ``ctx.tier`` — the
    gate, the spine digest, the code digest (a ``CodeRef`` or its digest string)
    and what the gate read (``Reads`` or an entry's ``reads`` block). Display
    values never enter it; instruments never do (Q1.3); a prerequisite's outcome
    never does (Q1.7, which keeps P2's ``needs`` additive)."""
    code_digest_ = code.digest if isinstance(code, CodeRef) else str(code or "")
    keyed = _as_reads(reads).keyed()
    return _digest_of({"schema": SCHEMA, "gate": gate_id, "spine": spine or "",
                       "code": code_digest_, **keyed})


def rho_control(gate_id: str, static: str, reads: Any, good_reads: Any = None) -> str:
    """The content address of a qualification: sha256 of canonical JSON of
    ``{"schema", "gate", "static", "reads"}`` — the static part (spine, code,
    the owner's ``selftest/`` walk, the NegativeControl fields) and what the
    known-bad fixture and the gate read on the control (display values dropped)
    — plus ``"good_reads"``, what the known-good half read, every mutated run's
    reads folded in at their known-good digests, when there is a known-good
    half (P2.3-D11). The fixture's code closure is NOT in it: that is a lookup
    hint, so re-qualifying after the model moved writes no new file when the
    values did not move (§3.8). *Rejected:* the known-good reads out of rho — a
    re-run whose known-good outcome moved while the known-bad reads stood would
    share the old name and read "two outcomes for identical inputs",
    unqualified for a misleading reason."""
    form = {"schema": SCHEMA, "gate": gate_id, "static": static or "",
            "reads": _as_reads(reads).keyed(control=True)}
    if good_reads is not None:
        form["good_reads"] = _as_reads(good_reads).keyed(control=True)
    return _digest_of(form)


def _outcome_form(passed: Any, measured: Any, limit: Any, units: Any) -> list:
    return _clean([passed, measured, limit, units or ""])


def out8(verdict: Any) -> str:
    """The first ``OUT_CHARS`` hex of sha256 over ``[passed, measured, limit,
    units]`` — the OUTCOME, never the text: a detail-only difference is the same
    outcome and keeps the first file (D-05). Takes a ``Verdict`` or an entry's
    ``verdict`` block."""
    if isinstance(verdict, Mapping):
        form = _outcome_form(verdict.get("passed") is True, verdict.get("measured"),
                             verdict.get("limit"), verdict.get("units"))
    else:
        form = _outcome_form(verdict.outcome == "pass", _number(verdict.measured, "measured"),
                             _number(verdict.limit, "limit"), verdict.units)
    return _digest_of(form)[:OUT_CHARS]


def _control_out8(bad: str, measured: Any, limit: Any, units: Any, *, good: Any = None,
                  mutation: Any = None) -> str:
    """The control's outcome digest. With no known-good half and no walk —
    P2.2's shape, the forged reject-only form — the known-bad half's tuple as
    before; otherwise also the known-good half's outcome and numbers and the
    walk's tally — conclusive fails, conclusive, inconclusive, its boundary —
    so two runs at one `rho_control` that differ in either half are two
    outcomes (P2.3-D11). Never an `after` value: float drift at a bisection's
    edge across platforms would mint two outcomes for one input; a detail-only
    difference keeps the first file and warns (D-05)."""
    if good is None and mutation is None:
        return _digest_of(_outcome_form(bad, measured, limit, units))[:OUT_CHARS]
    good = good or {}
    walk = mutation or {}
    results = list(walk.get("results") or ())
    tally = None if mutation is None else [
        sum(1 for r in results if r.get("outcome") == "fail"), len(results),
        len(walk.get("inconclusive") or ()), walk.get("boundary") or ""]
    return _digest_of(_clean([bad, measured, limit, units or "", good.get("outcome"),
                              good.get("measured"), good.get("limit"), tally]))[:OUT_CHARS]


# --------------------------------------------------------------------------- #
# entries
# --------------------------------------------------------------------------- #
def _number(value: Any, what: str) -> Any:
    """``None``, or ``value`` as a plain finite ``int``/``float`` — else
    ``NopekitError``. ``run_gate`` already refuses the rest (U02); this is the
    same rule at the door of a tracked file, for a verdict that never went
    through it."""
    if value is None:
        return None
    item = _v._scalar_item(value)
    if item is not _v._MISSING:
        value = item
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise NopekitError(f"a verdict entry's {what} must be a real number or null, "
                            f"not {value!r} ({type(value).__name__})")
    number = int(value) if isinstance(value, numbers.Integral) else float(value)
    if isinstance(number, float) and not math.isfinite(number):
        raise NopekitError(f"a verdict entry's {what} must be finite, not {number!r}")
    return number


def _locator_form(locator: Any, anchors: Anchors | None) -> dict:
    form = locator.to_dict() if hasattr(locator, "to_dict") else dict(locator)
    return {key: _v.portable(value, anchors) if isinstance(value, str) else value
            for key, value in form.items()}


def _verdict_block(verdict: Verdict, anchors: Anchors | None) -> dict:
    """The whitelisted, portable ``verdict`` block of an entry."""
    evidence = [str(path) for path in verdict.evidence or ()]
    return _clean({
        "passed": verdict.outcome == "pass",
        "measured": _number(verdict.measured, "measured"),
        "limit": _number(verdict.limit, "limit"),
        "units": str(verdict.units or ""),
        "comparator": str(getattr(verdict, "comparator", "") or ""),
        "settles": str(getattr(verdict, "settles", "") or ""),
        "detail": _v.portable(str(verdict.detail or ""), anchors),
        "evidence": anchors.evidence(evidence) if anchors is not None else evidence,
        "locators": [_locator_form(loc, anchors) for loc in verdict.locators or ()],
        "claims": [str(c) for c in verdict.claims or ()],
        "tier": int(verdict.tier),
        "pack": str(verdict.pack or ""),
    })


def _problem_in_block(block: Any) -> str:
    """Why a ``verdict`` block cannot be read as one, or ``""``."""
    if not isinstance(block, dict):
        return "verdict is not an object"
    if list(block) not in (list(_VERDICT_FIELDS), list(_LEGACY_VERDICT_FIELDS)):
        return (f"verdict keys are {list(block)}, not the whitelist "
                f"{list(_VERDICT_FIELDS)}")
    if "comparator" in block:
        from .gates import COMPARATORS               # gates imports this module
        if block["comparator"] not in ("", *COMPARATORS):
            return (f"verdict.comparator must be one of {['', *COMPARATORS]}, not "
                    f"{block['comparator']!r}")
        if not isinstance(block["settles"], str):
            return "verdict.settles must be a string"
    if not isinstance(block["passed"], bool):
        return f"verdict.passed must be true or false, not {block['passed']!r}"
    for what in ("measured", "limit"):
        value = block[what]
        if value is not None and (isinstance(value, bool)
                                  or not isinstance(value, (int, float))
                                  or not math.isfinite(value)):
            return f"verdict.{what} must be a number or null, not {value!r}"
    for what in ("units", "detail", "pack"):
        if not isinstance(block[what], str):
            return f"verdict.{what} must be a string"
    for what in ("evidence", "claims"):
        if not isinstance(block[what], list) or not all(isinstance(v, str) for v in block[what]):
            return f"verdict.{what} must be a list of strings"
    if not isinstance(block["locators"], list) or not all(isinstance(v, dict)
                                                          for v in block["locators"]):
        return "verdict.locators must be a list of objects"
    tier = block["tier"]
    if isinstance(tier, bool) or not isinstance(tier, int) or tier not in {t.value for t in Tier}:
        return f"verdict.tier must be one of {[t.value for t in Tier]}, not {tier!r}"
    return ""


def _problem_in_reads(reads: Any, *, control: bool) -> str:
    keys = list(_CONTROL_READ_FIELDS if control else _READ_FIELDS)
    tiered = keys[:-1] + [_TIER_READ] + keys[-1:]
    if not isinstance(reads, dict) or list(reads) not in (keys, tiered):
        return f"reads must be an object with keys {keys} ({_TIER_READ!r} before 'opaque' " \
               f"when ctx.tier was read)"
    if _TIER_READ in reads:
        tier = reads[_TIER_READ]
        if isinstance(tier, bool) or not isinstance(tier, int) \
                or tier not in {t.value for t in Tier}:
            return f"reads.tier must be one of {[t.value for t in Tier]}, not {tier!r}"
    for row in reads["params"]:
        if not (isinstance(row, list) and len(row) in (2, 3) and isinstance(row[0], list)
                and isinstance(row[1], str)):
            return f"reads.params has a malformed row {row!r}"
    for what in ("files", "dirs", "ledger"):
        table = reads[what]
        if not isinstance(table, dict) or not all(
                isinstance(k, str) and (isinstance(v, str) or (v is None and what != "ledger"))
                for k, v in table.items()):
            return f"reads.{what} must map paths to digests"
    if control:
        if not isinstance(reads["host"], list) or not all(
                isinstance(row, list) and len(row) == 2 for row in reads["host"]):
            return "reads.host must be a list of [path, digest]"
    elif reads["model"] is not None and not isinstance(reads["model"], str):
        return "reads.model must be a digest or null"
    if not isinstance(reads["opaque"], list) or not all(isinstance(v, str)
                                                        for v in reads["opaque"]):
        return "reads.opaque must be a list of strings"
    return ""


@dataclass
class Entry:
    """One cached verdict: ``.nopekit/verdicts/<gate>/<rho16>-<out8>.json``.

    Fields in file order — ``schema`` (always ``SCHEMA``, not stored here),
    ``gate``, ``rho`` (64 hex), ``code`` (``{"digest", "files", "fallback"}``),
    ``spine``, ``reads`` (``Reads.to_dict()``), ``instruments``, ``verdict``
    (the whitelist) — then ``digest``, sha256 of canonical JSON of all the
    others: integrity against a hand edit, not a defence against forgery (R-9
    is: ``check --force`` re-executes at every boundary that costs money).
    ``path`` is where it was read from; it is not part of the file.
    """

    gate: str
    rho: str
    code: dict
    spine: str
    reads: dict
    instruments: dict
    verdict: dict
    digest: str = ""
    path: str = field(default="", compare=False, repr=False)
    score: dict | None = None

    @property
    def name(self) -> str:
        """``<rho16>-<out8>``: the file name without ``.json``."""
        return f"{self.rho[:RHO_CHARS]}-{out8(self.verdict)}"

    def body(self) -> dict:
        """Every field but ``digest``, in file order."""
        out: dict[str, Any] = {
            "schema": SCHEMA, "gate": self.gate, "rho": self.rho, "code": self.code,
            "spine": self.spine, "reads": self.reads, "instruments": self.instruments,
            "verdict": self.verdict,
        }
        if self.score is not None:
            out["score"] = self.score
        return out

    def to_verdict(self) -> Verdict:
        """The cached verdict: ``rho`` the full address, ``duration_s`` and
        ``cpu_s`` 0.0 — a cache hit never replays a cost (obs has the runs)."""
        v = self.verdict
        return Verdict(gate=self.gate, passed=v["passed"] is True,
                       claims=list(v.get("claims") or []), measured=v.get("measured"),
                       limit=v.get("limit"), units=v.get("units") or "",
                       detail=v.get("detail") or "", evidence=list(v.get("evidence") or []),
                       tier=Tier(int(v.get("tier") or 0)), pack=v.get("pack") or "",
                       locators=[Locator.from_dict(loc) for loc in v.get("locators") or []],
                       rho=self.rho, duration_s=0.0, cpu_s=0.0,
                       comparator=str(v.get("comparator") or ""),
                       settles=str(v.get("settles") or ""))

    def read_set(self) -> Reads:
        return Reads.from_dict(self.reads)


@dataclass(frozen=True)
class WriteResult:
    """What a writer did: ``status`` ``"written"`` (a new file), ``"exists"``
    (these bytes, or the same entry recorded under other instruments or with
    another fixture hint, were already there — no write) or ``"kept-first"``
    (same name, different bytes: the first is kept, and ``warnings`` says
    why); the file's ``path`` and ``name``; the full ``rho``; ``warnings`` —
    two outcomes for one rho, a detail that is not deterministic."""

    status: str
    path: str
    name: str
    rho: str
    warnings: tuple = ()

    @property
    def written(self) -> bool:
        return self.status == "written"


def _write_once(directory: str, filename: str, data: bytes) -> tuple[str, bytes | None]:
    """Create ``directory/filename`` holding ``data`` unless it exists:
    ``("written", None)``, ``("exists", None)`` or ``("differs", <its bytes>)``.

    O_EXCL semantics, and never a torn file: the bytes go to a temporary file
    in the same directory, flushed, which is then hard-linked to the final name
    — ``link(2)`` fails when the name exists, exactly like ``O_EXCL``, and the
    name only ever holds complete bytes. Where the filesystem has no hard links
    it falls back to a plain ``O_CREAT | O_EXCL`` write. The temporary name ends
    in ``.tmp``, which every project's ``.nopekit/.gitignore`` ignores.
    """
    os.makedirs(directory, exist_ok=True)
    final = os.path.join(directory, filename)

    def seen() -> tuple[str, bytes | None]:
        existing = _file_bytes(final)
        if existing is None:
            raise NopekitError(f"{final} exists and cannot be read")
        return ("exists", None) if existing == data else ("differs", existing)

    if os.path.lexists(final):
        return seen()
    fd, tmp = tempfile.mkstemp(prefix=f".{filename}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        try:
            os.link(tmp, final)
        except FileExistsError:
            return seen()
        except (OSError, NotImplementedError):
            try:
                out = os.open(final, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                              | getattr(os, "O_BINARY", 0), 0o644)
            except FileExistsError:
                return seen()
            try:
                with os.fdopen(out, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(final)
                raise
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    return "written", None


def _siblings(directory: str, name: str, rho_full: str, *, control: bool) -> list[Any]:
    """The readable entries (or control entries) in ``directory`` with the same
    full rho as ``name`` and a different outcome."""
    prefix = name[:name.rindex("-") + 1]
    pattern = _CONTROL_NAME if control else _ENTRY_NAME
    found = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return found
    for other in names:
        if other == name + ".json" or not other.startswith(prefix) or not pattern.match(other):
            continue
        loader = _load_control if control else _load_entry
        parsed, _why = loader(os.path.join(directory, other), None)
        if parsed is not None and parsed.rho == rho_full:
            found.append(parsed)
    return found


def _existing_differs(existing: bytes, body: dict, gate: str, name: str,
                      *, hint: str) -> tuple[str, str]:
    """Same name, different bytes: ``("exists", note)`` when the only difference
    is ``hint`` (a gate entry's instruments, a control's fixture closure),
    ``("kept-first", warning)`` otherwise. The first file is kept either way."""
    try:
        parsed = _strict_json(existing.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return "kept-first", (f"{gate}: {name}.json exists and does not parse ({exc}); "
                              f"the first file is kept")
    if not isinstance(parsed, dict) or parsed.get("rho") != body.get("rho"):
        return "kept-first", (f"{gate}: {name}.json holds a different rho with the same "
                              f"{RHO_CHARS}-character prefix; the first file is kept")
    moved = [key for key in body if parsed.get(key) != body[key]]
    allowed = {hint} | ({"score"} if hint == "instruments" else set())
    if moved and set(moved) <= allowed:
        if "instruments" in moved:
            return "exists", (f"{gate}: {name} was recorded under other instruments "
                              f"({_v._canonical_json(parsed.get('instruments'))}; here "
                              f"{_v._canonical_json(body['instruments'])}); the first entry is kept")
        return "exists", ""
    return "kept-first", (f"nondeterministic detail: {gate} {name} — the same inputs and "
                          f"the same outcome wrote different bytes in {', '.join(moved)}; "
                          f"the first entry is kept")


def _entry_body(entry: Entry) -> dict:
    """``entry``'s fields, validated and in file order — or ``NopekitError``:
    the writer never puts something on disk its own reader would refuse."""
    _check_gate_id(entry.gate)
    body = _clean(entry.body())
    if not isinstance(body["rho"], str) or not _HEX64.match(body["rho"]):
        raise NopekitError(f"{entry.gate}: an entry's rho must be 64 hex characters")
    code = body["code"]
    if not isinstance(code, dict) or not all(k in code for k in _CODE_FIELDS):
        raise NopekitError(f"{entry.gate}: an entry's code block needs {list(_CODE_FIELDS)}")
    body["code"] = {"digest": str(code["digest"]), "files": [str(f) for f in code["files"]],
                    "fallback": str(code["fallback"])}
    body["reads"] = _as_reads(body["reads"]).to_dict()
    body["instruments"] = {str(k): str(v) for k, v in sorted((body["instruments"] or {}).items())}
    body["verdict"] = {key: body["verdict"].get(key) if isinstance(body["verdict"], dict)
                       else None for key in _VERDICT_FIELDS}
    why = (_problem_in_block(body["verdict"]) or _problem_in_reads(body["reads"], control=False))
    if why:
        raise NopekitError(f"{entry.gate}: refusing to write an entry its reader would "
                            f"refuse: {why}")
    return body


def write_entry(root: str, entry: Entry) -> WriteResult:
    """Write ``entry`` at ``.nopekit/verdicts/<gate>/<rho16>-<out8>.json``, once.

    The bytes: keys in file order, ``indent=2``, ``ensure_ascii=False``,
    ``allow_nan=False``, a trailing newline, ``digest`` computed here (whatever
    ``entry.digest`` said). Never rewritten (O_EXCL, see ``_write_once``):

    * the same bytes already there — ``"exists"``, nothing written;
    * the same name, bytes differing only in ``instruments`` — ``"exists"``,
      with a note: the same outcome under another library version, and either
      copy is correct (§8);
    * the same name, other bytes — ``"kept-first"`` with the warning
      ``"nondeterministic detail"`` (D-05: same inputs, same outcome tuple,
      different text);
    * another outcome already recorded for this rho — written, with the
      warning ``"two outcomes recorded for identical inputs"`` (equal
      instruments) or ``"outcome differs across instruments"``. Both files stay;
      neither outcome is silently picked (``TWO_OUTCOMES_IS_ERROR``).
    """
    body = _entry_body(entry)
    data = _dump({**body, "digest": _digest_of(body)})
    name = f"{body['rho'][:RHO_CHARS]}-{out8(body['verdict'])}"
    directory = _gate_dir(root, body["gate"])
    warnings: list[str] = []
    for other in _siblings(directory, name, body["rho"], control=False):
        if other.instruments == body["instruments"]:
            warnings.append(f"{body['gate']}: two outcomes recorded for identical inputs "
                            f"({other.name}, {name})")
        else:
            warnings.append(f"{body['gate']}: outcome differs across instruments "
                            f"({other.name} under {_v._canonical_json(other.instruments)}, "
                            f"{name} under {_v._canonical_json(body['instruments'])})")
    status, existing = _write_once(directory, name + ".json", data)
    if status == "differs":
        status, note = _existing_differs(existing, body, body["gate"], name, hint="instruments")
        if note:
            warnings.append(note)
    return WriteResult(status=status, path=os.path.join(directory, name + ".json"),
                       name=name, rho=body["rho"], warnings=tuple(warnings))


def _load_entry(path: str, gate_id: str | None) -> tuple[Entry | None, str]:
    """``(entry, "")`` or ``(None, why it is ignored)``."""
    data_bytes = _file_bytes(path)
    if data_bytes is None:
        return None, "unreadable"
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, f"not strict JSON ({exc})"
    if not isinstance(data, dict):
        return None, "not a JSON object"
    if list(data) not in (list(_ENTRY_FIELDS), list(_ENTRY_FIELDS_SCORED)):
        return None, f"keys are {list(data)}, not {list(_ENTRY_FIELDS)}"
    if data["schema"] != SCHEMA or isinstance(data["schema"], bool):
        return None, f"schema {data['schema']!r} is not {SCHEMA}: written by another spine"
    if not isinstance(data["gate"], str) or (gate_id is not None and data["gate"] != gate_id):
        return None, f"gate {data['gate']!r} is not the directory's {gate_id!r}"
    if not isinstance(data["rho"], str) or not _HEX64.match(data["rho"]):
        return None, "rho is not 64 hex characters"
    code = data["code"]
    if not (isinstance(code, dict) and list(code) == list(_CODE_FIELDS)
            and isinstance(code["digest"], str) and isinstance(code["fallback"], str)
            and isinstance(code["files"], list)
            and all(isinstance(f, str) for f in code["files"])):
        return None, f"code must be an object with keys {list(_CODE_FIELDS)}"
    if not isinstance(data["spine"], str):
        return None, "spine must be a string"
    why = _problem_in_reads(data["reads"], control=False)
    if why:
        return None, why
    if not isinstance(data["instruments"], dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data["instruments"].items()):
        return None, "instruments must map module names to versions"
    why = _problem_in_block(data["verdict"])
    if why:
        return None, why
    score_val = data.get("score")
    if "score" in data:
        if (not isinstance(score_val, dict)
                or isinstance(score_val.get("score"), bool)
                or not isinstance(score_val.get("score"), int)
                or not (0 <= score_val["score"] <= 100)):
            return None, "score must be an object with integer score 0..100"
    keys = _ENTRY_FIELDS_SCORED if "score" in data else _ENTRY_FIELDS
    body = {key: data[key] for key in keys if key != "digest"}
    if data["digest"] != _digest_of(body):
        return None, "hand-edited entry: its digest does not match its content"
    entry = Entry(gate=data["gate"], rho=data["rho"], code=code, spine=data["spine"],
                  reads=data["reads"], instruments=data["instruments"],
                  verdict=data["verdict"], digest=data["digest"], path=path,
                  score=score_val)
    if os.path.basename(path) != entry.name + ".json":
        return None, f"its name does not match its content (it holds {entry.name}.json)"
    return entry, ""


def read_entries(root: str, gate_id: str, *, problems: list | None = None,
                 instruments: Mapping[str, str] | None = None) -> list[Entry]:
    """Every readable verdict entry of ``gate_id``, sorted by name. Strict.

    A file that is not strict JSON (NaN, a duplicate key), has a key too many or
    too few, a non-bool ``passed``, a non-number ``measured``/``limit``, a name
    its content does not produce, or a ``digest`` that does not match its
    content (``"hand-edited entry"``) is IGNORED — the gate is then a cache miss
    and runs — and one line naming the file and the reason is appended to
    ``problems`` (``doctor`` shows them). Control entries are ``read_controls``'.

    Two outcomes for one rho are both returned, with a problem line: ``"two
    outcomes recorded for identical inputs"`` when their instruments are equal,
    ``"outcome differs across instruments"`` otherwise. With ``instruments``
    (this machine's), the latter case keeps only the entry recorded under
    exactly these instruments, or none — a local re-run, never a pick.
    """
    notes = problems if problems is not None else []
    directory = _gate_dir(root, gate_id)
    try:
        names = sorted(os.listdir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        notes.append(f"{_shown(root, directory)}: cannot be listed ({exc})")
        return []
    found: list[Entry] = []
    for filename in names:
        if not filename.endswith(".json") or filename.startswith(_CONTROL_PREFIX):
            continue
        path = os.path.join(directory, filename)
        if not _ENTRY_NAME.match(filename):
            notes.append(f"{_shown(root, path)}: not a verdict entry name "
                         f"(<rho16>-<out8>.json); ignored")
            continue
        entry, why = _load_entry(path, gate_id)
        if entry is None:
            notes.append(f"{_shown(root, path)}: {why}; ignored")
            continue
        found.append(entry)

    groups: dict[str, list[Entry]] = {}
    for entry in found:
        groups.setdefault(entry.rho, []).append(entry)
    kept: list[Entry] = []
    for group in groups.values():
        if len(group) == 1:
            kept.extend(group)
            continue
        names_ = ", ".join(e.name for e in group)
        if len({_v._canonical_json(e.instruments) for e in group}) == 1:
            notes.append(f"{gate_id}: two outcomes recorded for identical inputs ({names_})")
            kept.extend(group)
            continue
        notes.append(f"{gate_id}: outcome differs across instruments ({names_})")
        if instruments is None:
            kept.extend(group)
            continue
        local = [e for e in group if e.instruments == dict(instruments)]
        if len(local) > 1:
            notes.append(f"{gate_id}: two outcomes recorded for identical inputs "
                         f"({', '.join(e.name for e in local)})")
        kept.extend(local)
    return sorted(kept, key=lambda e: e.name)


def record_verdict(root: str, spec: Any, fn: Any, verdict: Verdict, *,
                   trace: GateTrace | None = None, reads: Any = None,
                   anchors: Anchors | None = None,
                   digests: FileDigests | None = None) -> WriteResult | None:
    """Cache ``verdict`` if it is a measurement; return what the writer did.

    Only a gate that RAN and passed or failed is cached. A skip proves nothing
    and an error proves less (invariants 1 and 2): for those this returns
    ``None`` and writes nothing — the caller ``remember``-s them. For a pass or
    a fail it computes the code digest (``code_digest``; ``spec=None`` or
    ``fn=None`` — a verdict planted without its gate — is
    ``CodeRef.unrecorded()``, and the entry names ``code: ...`` as an opaque
    channel), the spine digest, the read set (``reads``, else ``trace``
    classified by ``Reads.from_trace``, else nothing), rho, and
    ``instruments_for``; writes the entry (``write_entry``); and clears the
    gate's remembered outcomes at the entry's rho and at ``""`` (never ran) — a
    cacheable outcome at these inputs is newer than the crash it supersedes
    (§3.9), and says nothing about a crash at other inputs (``forget``). The
    sweep clears more: every rho current before its run (``_superseded``),
    which only it has.

    ``anchors`` defaults to ``root``'s, with the pack ``fn`` came from; pass the
    sweep's (``anchors_for``). ``digests`` defaults to a fresh
    ``util.FileDigests`` (no stat cache: correct, and slower).
    """
    if verdict.outcome not in ("pass", "fail"):
        return None
    gate_id = spec.id if spec is not None else verdict.gate
    if verdict.gate != gate_id:
        raise NopekitError(f"a verdict for {verdict.gate!r} cannot be recorded as "
                            f"{gate_id!r}'s")
    anchors = anchors if anchors is not None else _default_anchors(root, spec, fn)
    keyed = _keyed(gate_id, spec, fn, trace=trace, reads=reads, anchors=anchors,
                   digests=digests)
    result = write_entry(root, _entry_for(spec, verdict, keyed, anchors, root=root))
    forget(root, gate_id, ("", keyed.rho))
    return result


@dataclass(frozen=True)
class _Keyed:
    """One run, keyed: its code, its classified read set, the spine, its rho."""

    gate: str
    code: CodeRef
    reads: Reads
    spine: str
    rho: str


def _keyed(gate_id: str, spec: Any, fn: Any, *, trace: GateTrace | None, reads: Any,
           anchors: Anchors, digests: FileDigests | None) -> _Keyed:
    """``record_verdict``'s addressing, without the write: the sweep keys every
    run it executes — a crash's rho is shown on its row — and under
    ``record=False`` writes none of them (S-32)."""
    code = _v.code_digest(spec, fn, anchors=anchors) if spec is not None and fn is not None \
        else CodeRef.unrecorded()
    if reads is not None:
        read_set = _as_reads(reads)
    elif trace is not None:
        read_set = Reads.from_trace(trace, anchors=anchors, digests=digests)
    else:
        read_set = Reads()
    if code.opaque:
        read_set = read_set.with_opaque(f"code: {code.opaque}")
    spine = _v.spine_digest()
    return _Keyed(gate_id, code, read_set, spine, rho(gate_id, spine, code, read_set))


def _entry_for(spec: Any, verdict: Verdict, keyed: _Keyed, anchors: Anchors, *,
               root: str | None = None, ledger_track: Any = None) -> Entry:
    """The entry a keyed pass or fail is written as, with the falsifier's
    current empirical score baked outside ``verdict`` (so score updates never
    change ``out8`` or trigger N04)."""
    baked_score = None
    if spec is not None:
        from . import scores as _scores
        pack_dir = None
        if getattr(spec, "pack", "") and anchors is not None:
            for pname, pdir in getattr(anchors, "packs", ()) or ():
                if pname == spec.pack:
                    pack_dir = pdir
                    break
        baked_score = _scores.for_gate(
            spec,
            root=root,
            pack_dir=pack_dir,
            current_code=keyed.code.digest,
            ledger_track=ledger_track,
        ).to_dict()
    return Entry(gate=keyed.gate, rho=keyed.rho, code=keyed.code.to_dict(), spine=keyed.spine,
                 reads=keyed.reads.to_dict(),
                 instruments=_v.instruments_for(spec, keyed.code) if spec is not None else {},
                 verdict=_verdict_block(verdict, anchors),
                 score=baked_score)


# --------------------------------------------------------------------------- #
# control entries
# --------------------------------------------------------------------------- #
def _walk_selftest(owner: str) -> list[str]:
    """Every walkable file under ``owner/selftest``, owner-relative and posix:
    no ``__pycache__``, no dot-directory (openmodelica's ``.generated/``), no
    bytecode."""
    base = os.path.join(owner, _SELFTEST)
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" and not d.startswith("."))
        for filename in sorted(filenames):
            rel = os.path.relpath(os.path.join(dirpath, filename), owner).replace(os.sep, "/")
            if _walkable(rel):
                found.append(rel)
    return found


def selftest_walk(owner_dir: str, *, digests: FileDigests | None = None) -> dict[str, str | None]:
    """``{owner-relative path: sha256}`` of every file under ``owner_dir/selftest``.

    ``owner_dir`` is the pack directory for a pack's gate and the project root
    for a project's. Which files: ``vcs.ls_files(owner_dir, ["selftest"])`` —
    tracked plus untracked-not-ignored, asked of the OWNER's own repository (a
    bundled pack's repository is nopekit's, not the project's) — or, where git
    cannot answer (no repository: verify.sh's ``--dir`` copies, a wheel), a walk
    that leaves out ``__pycache__/``, ``*.py[cod]`` and dot-directories. Git's
    answer is filtered by the same rules, so the two agree: a checked-out
    project with no ignore rule for ``selftest/__pycache__`` would otherwise key
    its controls on bytecode, whose header embeds an mtime and the
    interpreter's name. Where git lists nothing and the walk finds files (the
    whole directory ignored), the walk wins: an input git was told to ignore is
    still an input. Each file is digested from its bytes (``digests``); a
    tracked file missing on disk digests ``None``, which is a change.
    """
    owner = os.path.abspath(owner_dir)
    listed = vcs.ls_files(owner, [_SELFTEST])
    walked = _walk_selftest(owner) if listed is None or not listed else None
    if listed is None or (not listed and walked):
        rels = walked or []
    else:
        rels = [rel for rel in listed if _walkable(rel)]
    digests = digests if digests is not None else FileDigests()
    return {rel: digests.digest(os.path.join(owner, *rel.split("/")))
            for rel in sorted(set(rels))}


def _owner_dir(fn: Any, root: str) -> str:
    """Whose ``selftest/`` a gate's control lives in: its pack's, else the
    project's (the same answer ``gates._fixture_root`` reaches through
    ``PACK_DIR``)."""
    return _v._pack_dir_of(fn) or os.path.abspath(root)


def _static(spec: Any, fn: Any, root: str, *, digests: FileDigests | None,
            anchors: Anchors | None, walks: dict | None = None) -> tuple[str, dict, CodeRef, str]:
    """``control_static``'s work, plus the code ref and the owner. ``walks`` —
    ``{owner: selftest_walk}`` — lets one reader judge every gate of a pack with
    ONE walk of its ``selftest/`` (a ``git ls-files`` each): the resolver asks
    for 54 bundled statics per ``status``."""
    anchors = anchors if anchors is not None else _default_anchors(root, spec, fn)
    code = _v.code_digest(spec, fn, anchors=anchors)
    owner = _owner_dir(fn, root)
    if walks is None:
        files = selftest_walk(owner, digests=digests)
    else:
        if owner not in walks:
            walks[owner] = selftest_walk(owner, digests=digests)
        files = dict(walks[owner])
    nc = getattr(spec, "negative_control", None)
    parts = _clean({
        "spine": _v.spine_digest(),
        "code": {"digest": code.digest, "files": list(code.files)},
        "selftest": {"digest": _digest_of(files), "files": files},
        "nc": None if nc is None else {"fixture": nc.fixture, "expect": nc.expect,
                                       "note": nc.note, "good": getattr(nc, "good", "") or "",
                                       "mutation": _v._mutation_applies(fn, root)},
    })
    return _digest_of({"schema": SCHEMA, **parts}), parts, code, owner


def _mutation_applies(fn: Any, root: str) -> bool:
    """Does the mutation pass apply to this evaluator (P2.3-D6)? To every one
    not loaded from the packs that ship with the spine (``packs.BUNDLED_PACKS``):
    a project's own ``gates/``, a project-local pack under ``.nopekit/packs``, a
    user pack under ``~/.nopekit/packs`` and one on ``$NOPEKIT_PACK_PATH`` —
    the origins PLAN D-32 calls the session's, wherever they sit. Part of the
    static part (``nc.mutation``): a pack that moves between a bundled and a
    session origin is re-qualified, never re-read under the other rule
    (critique of the P2.3 design: the same bytes promoted into ``packs/`` kept a
    recorded passing mutation and read Checked, the bit decided at read time).

    The stated limit: a bundled pack edited in place in a checkout reads
    bundled — its origin is read from where it sits, which D-32 rejects as a
    rule the proposer chooses. D-32's own rule, a content digest against a
    shipped release, needs a digest manifest the release bundle would carry
    (P3's bundle); a git-clean check was weighed and *rejected*: whoever holds
    the shell stages or commits as easily as it writes, so "clean against HEAD"
    is the location rule by another name, and it makes a suite's outcome turn
    on the checkout's staging state. On the check-in list.
    *Rejected:* project ``gates/`` only (a pack born under ``.nopekit/packs``,
    EXTENSION_PROTOCOL's path, escapes by one directory); every evaluator (§1.5
    places the pass on the evaluator the generator wrote; ~12 s per upgrade for
    54 lines nobody reads).

    Bundled only when the CODE is: the pack directory ``_pack_dir_of`` reads
    (whose module's own file is under it), the file ``fn`` was compiled from
    (``__code__.co_filename``, which no global reassigns), and the file of
    every module that registered it — all under ``BUNDLED_PACKS``. What
    slipped through (review of P2.3, ``br1``): the decision read the
    ``PACK_DIR`` global alone, so one line in a project gate module —
    ``PACK_DIR = os.path.join(BUNDLED_PACKS, "beam-analytic")`` — opted it out
    of the walk, and a gate keyed to its own control read Checked; deleting
    that line alone made it `mutation 0/1 fail → unqualified`. The stated
    limit stands beside D-32's: a module that rewrites its own ``__file__``
    and builds its function from code compiled under a bundled path is a
    forger the location rule cannot see."""
    pack_dir = _v._pack_dir_of(fn)
    if not pack_dir:
        return True
    from . import packs as _packs                  # packs imports gates, which imports this
    bundled = _packs.BUNDLED_PACKS
    if not _under(pack_dir, bundled):
        return True
    homes = [_defining_file(fn)]
    homes += [vars(module).get("__file__") for module in _v.modelio.registered_by(fn)]
    return not all(_under(home, bundled) for home in homes)


def control_static(spec: Any, fn: Any, root: str, *, digests: FileDigests | None = None,
                   anchors: Anchors | None = None) -> tuple[str, dict]:
    """``(static, parts)``: the part of ``rho_control`` known without running.

    ``parts`` = ``{"spine", "code": {"digest", "files"}, "selftest": {"digest",
    "files": {path: sha}}, "nc": {"fixture", "expect", "note"}}`` — the spine
    digest, the gate's code digest, the owner's ``selftest_walk`` and the
    NegativeControl fields; ``static`` = sha256 of canonical JSON of them. It
    moves when the gate's code, anything under its owner's ``selftest/``, the
    control's declaration or the spine moves — and NOT when the model does: the
    bracket's ``bed_xy`` edit leaves all six statics where they were (E4).
    """
    static, parts, _code, _owner = _static(spec, fn, root, digests=digests, anchors=anchors)
    return static, parts


@dataclass
class ControlEntry:
    """One qualification: ``.nopekit/verdicts/<gate>/control-<rhoC16>-<out8>.json``.

    ``rho`` is ``rho_control`` over both halves' reads; ``static``/
    ``static_parts`` the static part; ``host`` ``"known-good"`` or ``"live"`` —
    which context the known-bad fixture got; ``fixture`` ``{"digest", "files"}``
    — the recorded code closure of both halves' builders, a lookup HINT, not an
    input; ``reads`` — what the known-bad fixture and the gate read on it
    (``host`` keyed only when the host was live); ``bad`` — ``"fail"`` (the gate
    rejected its known-bad input, as declared) or ``"pass"`` (it did not);
    ``bad_extra`` — the ``ctx.extra`` keys that fixture handed the gate;
    ``good`` — the known-good half (``_GOOD_FIELDS``: ``pass``, ``fail``, or
    ``not-run`` when no known-good control exists), or ``None`` from a writer
    that ran no known-good half — P2.2's shape and the forged form, which every
    reader treats as incomplete at the current version (D19); ``mutation`` — the
    walk (``_WALK_FIELDS``), or ``None`` where it does not apply or a control did
    not hold; ``admitted`` — ``"paired"``, ``"reject-only"`` or ``"no"``, derived
    from those facts (``_admitted_from``); ``detail``, ``measured``, ``limit``,
    ``units`` from the known-bad run; ``digest`` as for an ``Entry``.
    ``legacy`` — read from a P2.2 file (its name and digest follow that shape).
    """

    gate: str
    rho: str
    static: str
    static_parts: dict
    host: str
    fixture: dict
    reads: dict
    bad: str
    good: Any = None
    admitted: str = ""
    detail: str = ""
    measured: Any = None
    limit: Any = None
    units: str = ""
    digest: str = ""
    path: str = field(default="", compare=False, repr=False)
    bad_extra: list = field(default_factory=list)
    mutation: Any = None
    legacy: bool = field(default=False, compare=False, repr=False)

    @property
    def name(self) -> str:
        """``control-<rhoC16>-<out8>``: the file name without ``.json``."""
        out = (_control_out8(self.bad, self.measured, self.limit, self.units)
               if self.legacy else
               _control_out8(self.bad, self.measured, self.limit, self.units,
                             good=self.good, mutation=self.mutation))
        return f"{_CONTROL_PREFIX}{self.rho[:RHO_CHARS]}-{out}"

    def body(self) -> dict:
        """Every field but ``digest``, in file order."""
        if self.legacy:
            return {"schema": SCHEMA, "kind": "control", "gate": self.gate, "rho": self.rho,
                    "static": self.static, "static_parts": self.static_parts,
                    "host": self.host, "fixture": self.fixture, "reads": self.reads,
                    "bad": self.bad, "good": self.good, "admitted": self.admitted,
                    "detail": self.detail, "measured": self.measured, "limit": self.limit,
                    "units": self.units}
        return {"schema": SCHEMA, "kind": "control", "gate": self.gate, "rho": self.rho,
                "static": self.static, "static_parts": self.static_parts, "host": self.host,
                "fixture": self.fixture, "reads": self.reads, "bad": self.bad,
                "bad_extra": list(self.bad_extra or ()), "good": self.good,
                "mutation": self.mutation, "admitted": self.admitted, "detail": self.detail,
                "measured": self.measured, "limit": self.limit, "units": self.units}

    def read_set(self) -> Reads:
        return Reads.from_dict(self.reads)


def _a_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _mutable_value(value: Any) -> bool:
    """What a walk record's ``before``/``after`` may hold: a JSON number, a flag,
    or a list of numbers."""
    return (isinstance(value, bool) or _a_number(value)
            or (isinstance(value, list) and all(_a_number(x) for x in value)))


def _problem_in_good(good: Any) -> str:
    if not isinstance(good, dict) or list(good) not in (list(_GOOD_FIELDS),
                                                        list(_LEGACY_GOOD_FIELDS)):
        return f"good must be null or an object with keys {list(_GOOD_FIELDS)}"
    # The type first, then the rows (review of P2.4: `"goalpost": 5` reached the
    # loop and raised TypeError out of every reader — check, status, doctor).
    if not isinstance(good.get("goalpost", []), list):
        return "good.goalpost must be a list"
    keys: set = set()
    for group in good.get("goalpost") or ():
        if isinstance(group, dict) and list(group) == list(_LEGACY_GOALPOST_FIELDS):
            continue
        if not isinstance(group, dict) or list(group) != list(_GOALPOST_FIELDS):
            return f"good.goalpost rows must have keys {list(_GOALPOST_FIELDS)}"
        if not isinstance(group["key"], str) or not isinstance(group["units"], str) \
                or not isinstance(group["runs"], list):
            return "good.goalpost rows hold a key, units and a list of runs"
        if group["key"] in keys:
            return f"good.goalpost moves {group['key']!r} twice"
        keys.add(group["key"])
        if group["measured"] is not None and not _a_number(group["measured"]):
            return "good.goalpost measured must be a number or null"
        for run in group["runs"]:
            if not isinstance(run, dict) or list(run) != list(_GOALPOST_RUN_FIELDS):
                return f"good.goalpost runs must have keys {list(_GOALPOST_RUN_FIELDS)}"
            if run["end"] not in ("limit", "limit_hi") or not isinstance(run["units"], str) \
                    or run["outcome"] not in ("pass", "fail", "error", "skipped"):
                return "good.goalpost runs hold an end, an outcome word and units"
            for what in ("limit", "measured"):
                if run[what] is not None and not _a_number(run[what]):
                    return f"good.goalpost {what} must be a number or null"
    if good["outcome"] not in _GOOD_OUTCOMES:
        return f"good.outcome must be one of {list(_GOOD_OUTCOMES)}, not {good['outcome']!r}"
    why = _problem_in_reads(good["reads"], control=True)
    if why:
        return f"good.{why}"
    extra = good["extra"]
    if not isinstance(extra, list) or not all(isinstance(k, str) for k in extra) \
            or extra != sorted(set(extra)):
        return "good.extra must be a sorted list of distinct keys"
    for what in ("measured", "limit"):
        if good[what] is not None and not _a_number(good[what]):
            return f"good.{what} must be a number or null, not {good[what]!r}"
    if not isinstance(good["units"], str) or not isinstance(good["detail"], str):
        return "good.units and good.detail must be strings"
    if good["outcome"] == "not-run" and (good["extra"] or any(good["reads"].get(k)
                                                             for k in _CONTROL_READ_FIELDS)):
        return "good.outcome 'not-run' recorded reads: a control that never ran read nothing"
    return ""


def _problem_in_walk(walk: Any, good: Any) -> str:
    """The strict reader's walk half: shapes, outcomes, and every result's key a
    param the known-good half read, or a leaf under a level it read whole (a walk
    changes "the parameters its run read", PLAN-v0.14 §1.5 — a key outside them
    is a result for nothing). What slipped through the first cut, which matched
    the key exactly: a gate reading ``json.loads(json.dumps(ctx.params))`` keys
    the level ``[]`` whole, the walk changed the leaf ``x`` under it — what
    ``gates._read_leaves`` walks — and the entry was refused at write. Counts
    are never stored: a tally is derived, so a stored one is refused."""
    if not isinstance(walk, dict) or list(walk) != list(_WALK_FIELDS):
        return f"mutation must be null or an object with keys {list(_WALK_FIELDS)}"
    if not isinstance(walk["runs"], int) or isinstance(walk["runs"], bool) or walk["runs"] < 0:
        return "mutation.runs must be a count"
    if not isinstance(walk["boundary"], str) or not _BOUNDARY.match(walk["boundary"]):
        return f"mutation.boundary {walk['boundary']!r} is not one the walk records"
    read = {_v._canonical_json(row[0]) for row in ((good or {}).get("reads") or {}).get("params")
            or ()}
    for name, fields in (("results", _RESULT_FIELDS), ("inconclusive", _INCONCLUSIVE_FIELDS),
                         ("not_mutated", _NOT_MUTATED_FIELDS)):
        rows = walk[name]
        if not isinstance(rows, list):
            return f"mutation.{name} must be a list"
        for row in rows:
            if not isinstance(row, dict) or list(row) != list(fields):
                return f"mutation.{name} rows must have keys {list(fields)}"
            if not isinstance(row["key"], list) or not row["key"] \
                    or not all(isinstance(p, str) for p in row["key"]):
                return f"mutation.{name} key must be a param path"
            if name != "not_mutated" and not any(
                    _v._canonical_json(row["key"][:i]) in read for i in range(len(row["key"]) + 1)):
                return (f"mutation.{name} key {row['key']!r} is not a param its known-good "
                        f"half read")
            if name == "results":
                if row["outcome"] not in ("pass", "fail"):
                    return f"mutation.results outcome {row['outcome']!r} is not pass or fail"
                for what in ("before", "after"):
                    if not _mutable_value(row[what]):
                        return f"mutation.results {what} {row[what]!r} is not a number, flag " \
                               f"or list of numbers"
                for what in ("measured", "limit"):
                    if row[what] is not None and not _a_number(row[what]):
                        return f"mutation.results {what} must be a number or null"
            elif name == "inconclusive":
                if row["outcome"] not in ("errored", "skipped"):
                    return f"mutation.inconclusive outcome {row['outcome']!r} is not errored " \
                           f"or skipped"
                if not _mutable_value(row["after"]) or not isinstance(row["why"], str):
                    return "mutation.inconclusive after must be a number, flag or list of " \
                           "numbers and why a string"
            elif row["why"] not in _NOT_MUTATED_WHY:
                return f"mutation.not_mutated why {row['why']!r} is not one the walk names"
    return ""


def _admitted_from(data: Mapping[str, Any]) -> str:
    """What ``admitted`` must say, from an entry's recorded facts alone — the one
    judge (``_qualification``) over ``_entry_facts``. The strict reader refuses a
    file where it says anything else: a valid digest is only what its writer
    wrote (R-9)."""
    entry = ControlEntry(gate=str(data.get("gate") or ""), rho="", static="",
                         static_parts=data.get("static_parts") or {}, host="", fixture={},
                         reads={}, bad=data.get("bad"), good=data.get("good"),
                         bad_extra=list(data.get("bad_extra") or ()),
                         mutation=data.get("mutation"))
    return _v._state_of(_v._qualification(_v._entry_facts(entry)))


def _admitted_problem(data: Mapping[str, Any]) -> str:
    """``""`` when ``admitted`` follows from the facts, else why not."""
    want = _admitted_from(data)
    if data["admitted"] != want:
        return (f"admitted {data['admitted']!r} does not follow from its recorded facts "
                f"(they say {want!r})")
    return ""


def _problem_in_control(data: Any) -> str:
    if not isinstance(data, dict):
        return "not a JSON object"
    legacy = list(data) == list(_LEGACY_CONTROL_FIELDS)
    if not legacy and list(data) != list(_CONTROL_FIELDS):
        return f"keys are {list(data)}, not {list(_CONTROL_FIELDS)}"
    if data["schema"] != SCHEMA or isinstance(data["schema"], bool):
        return f"schema {data['schema']!r} is not {SCHEMA}: written by another spine"
    if data["kind"] != "control":
        return f"kind {data['kind']!r} is not 'control'"
    for what in ("rho", "static"):
        if not isinstance(data[what], str) or not _HEX64.match(data[what]):
            return f"{what} is not 64 hex characters"
    parts = data["static_parts"]
    if not isinstance(parts, dict) or list(parts) != list(_STATIC_PARTS):
        return f"static_parts must be an object with keys {list(_STATIC_PARTS)}"
    if data["host"] not in _HOSTS:
        return f"host must be one of {list(_HOSTS)}, not {data['host']!r}"
    fixture = data["fixture"]
    if not (isinstance(fixture, dict) and list(fixture) == ["digest", "files"]
            and isinstance(fixture["files"], dict)):
        return "fixture must be an object with keys ['digest', 'files']"
    why = _problem_in_reads(data["reads"], control=True)
    if why:
        return why
    if data["bad"] not in ("fail", "pass"):
        return f"bad must be 'fail' or 'pass', not {data['bad']!r}"
    for what in ("measured", "limit"):
        value = data[what]
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value)):
            return f"{what} must be a number or null, not {value!r}"
    if not isinstance(data["detail"], str) or not isinstance(data["units"], str):
        return "detail and units must be strings"
    if legacy:
        # P2.2's shape (D19): the known-bad half alone.
        if data["good"] is not None:
            return "good must be null in an entry written before the known-good half"
        if data["admitted"] != ("reject-only" if data["bad"] == "fail" else "no"):
            return f"admitted {data['admitted']!r} does not follow from bad {data['bad']!r}"
        return ""
    extra = data["bad_extra"]
    if not isinstance(extra, list) or not all(isinstance(k, str) for k in extra) \
            or extra != sorted(set(extra)):
        return "bad_extra must be a sorted list of distinct keys"
    if data["good"] is not None:
        why = _problem_in_good(data["good"])
        if why:
            return why
    walk = data["mutation"]
    if walk is not None:
        held = (data["bad"] == "fail" and isinstance(data["good"], dict)
                and data["good"]["outcome"] == "pass")
        if not held:
            return "mutation is recorded where a control did not hold: nothing is walked then"
        nc = parts.get("nc") if isinstance(parts.get("nc"), dict) else {}
        if not nc.get("mutation"):
            return "mutation is recorded for an evaluator the walk does not apply to"
        why = _problem_in_walk(walk, data["good"])
        if why:
            return why
    elif _walk_applies(data):
        return ("mutation is null where the walk applies and both controls held: an "
                "entry missing its walk is not a qualification")
    elif isinstance(data["good"], dict) and data["good"].get("goalpost"):
        # Goalpost runs are walked with the mutation pass: an entry that moved a
        # goalpost where nothing was walked was not written by this spine.
        return "good.goalpost is recorded where the walk did not run"
    # No goalpost runs are REQUIRED here (review of P2.4): a goalpost no run
    # moved is simply not exempt from channels:ledger (`moved_goalposts`). The
    # rule this replaced — runs for every goalpost the folded trace read — made
    # the writer refuse its own entry whenever a walk run read one, and `check`
    # stopped at exit 2 for the whole project.
    if data["admitted"] not in _ADMITTED:
        return f"admitted must be one of {list(_ADMITTED)}, not {data['admitted']!r}"
    return _v._admitted_problem(data)


def _walk_applies(data: Mapping[str, Any]) -> bool:
    """Would the walk have run for this entry: it applies (``nc.mutation``), the
    known-bad control failed, the known-good one passed, and the two handed the
    gate the same channel, none of it ``ctx.extra``?"""
    parts = data.get("static_parts") or {}
    nc = parts.get("nc") if isinstance(parts.get("nc"), dict) else {}
    good = data.get("good")
    return bool(nc.get("mutation")) and data.get("bad") == "fail" \
        and isinstance(good, dict) and good.get("outcome") == "pass" \
        and not data.get("bad_extra") and not good.get("extra")


def _load_control(path: str, gate_id: str | None) -> tuple[ControlEntry | None, str]:
    data_bytes = _file_bytes(path)
    if data_bytes is None:
        return None, "unreadable"
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, f"not strict JSON ({exc})"
    why = _v._problem_in_control(data)
    if why:
        return None, why
    if not isinstance(data["gate"], str) or (gate_id is not None and data["gate"] != gate_id):
        return None, f"gate {data['gate']!r} is not the directory's {gate_id!r}"
    fields = _CONTROL_FIELDS if "bad_extra" in data else _LEGACY_CONTROL_FIELDS
    body = {key: data[key] for key in fields if key != "digest"}
    if data["digest"] != _digest_of(body):
        return None, "hand-edited entry: its digest does not match its content"
    entry = ControlEntry(**{key: data[key] for key in fields
                            if key not in ("schema", "kind")}, path=path,
                         legacy=fields is _LEGACY_CONTROL_FIELDS)
    if os.path.basename(path) != entry.name + ".json":
        return None, f"its name does not match its content (it holds {entry.name}.json)"
    return entry, ""


def _control_body(entry: ControlEntry) -> dict:
    body = _clean(entry.body())
    body["reads"] = _as_reads(body["reads"]).to_dict(control=True)
    return body


def entry_problem(entry: ControlEntry) -> str:
    """Why the strict reader would refuse ``entry`` as ``write_control`` would
    write it, or ``""``. Asked by ``_run_control`` before anything is filed,
    recorded or not, so a writer/reader disagreement holds that one evaluator
    unqualified (``control:unwritable``) instead of raising out of the check
    run (review of P2.4: one gate's refused entry stopped every `check` of the
    project at exit 2, nothing reported for any gate)."""
    return _v._problem_in_control({**_control_body(entry), "digest": ""})


def write_control(root: str, entry: ControlEntry) -> WriteResult:
    """Write ``entry`` at ``.nopekit/verdicts/<gate>/control-<rhoC16>-<out8>.json``,
    once — ``write_entry``'s rules, with one difference: bytes that differ only
    in ``fixture`` are the same control (``"exists"``, no warning). The fixture
    closure is a hint; a model edit moves it on every control, and re-verifying
    must write no new file when the control's values did not move (§3.8)."""
    _check_gate_id(entry.gate)
    body = _control_body(entry)
    why = _v._problem_in_control({**body, "digest": ""})
    if why:
        raise NopekitError(f"{entry.gate}: refusing to write a control entry its reader "
                            f"would refuse: {why}")
    data = _dump({**body, "digest": _digest_of(body)})
    name = dataclasses.replace(entry, rho=body["rho"]).name
    directory = _gate_dir(root, body["gate"])
    warnings = [f"{body['gate']}: two control outcomes recorded for identical inputs "
                f"({other.name}, {name})"
                for other in _siblings(directory, name, body["rho"], control=True)]
    status, existing = _write_once(directory, name + ".json", data)
    if status == "differs":
        status, note = _existing_differs(existing, body, body["gate"], name, hint="fixture")
        if note:
            warnings.append(note)
    return WriteResult(status=status, path=os.path.join(directory, name + ".json"),
                       name=name, rho=body["rho"], warnings=tuple(warnings))


def read_controls(root: str, gate_id: str, *, problems: list | None = None) -> list[ControlEntry]:
    """Every readable control entry of ``gate_id``, sorted by name; strict, as
    ``read_entries`` (a hand-edited or malformed file is ignored with a line in
    ``problems``). Two outcomes for one rho_control are both returned, with a
    problem line; admission (U20) reads that as not admitted."""
    notes = problems if problems is not None else []
    directory = _gate_dir(root, gate_id)
    try:
        names = sorted(os.listdir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        notes.append(f"{_shown(root, directory)}: cannot be listed ({exc})")
        return []
    found: list[ControlEntry] = []
    for filename in names:
        if not filename.startswith(_CONTROL_PREFIX) or not filename.endswith(".json"):
            continue
        path = os.path.join(directory, filename)
        if not _CONTROL_NAME.match(filename):
            notes.append(f"{_shown(root, path)}: not a control entry name; ignored")
            continue
        entry, why = _load_control(path, gate_id)
        if entry is None:
            notes.append(f"{_shown(root, path)}: {why}; ignored")
            continue
        found.append(entry)
    by_rho: dict[str, list[ControlEntry]] = {}
    for entry in found:
        by_rho.setdefault(entry.rho, []).append(entry)
    for group in by_rho.values():
        if len(group) > 1:
            notes.append(f"{gate_id}: two control outcomes recorded for identical inputs "
                         f"({', '.join(e.name for e in group)})")
    return found


def _control_outcome(spec: Any, result: Verdict) -> tuple[str | None, str]:
    """``(bad, "")`` for a measurement, ``(None, kind)`` for an outcome that is
    remembered and never cached."""
    outcome = result.outcome
    if outcome == "pass":
        return "fail", ""                              # the gate rejected its known-bad input
    if outcome == "skipped":
        return None, "availability"
    if outcome == "error":
        return None, ("self-skip" if (result.error or "").startswith(_SELF_SKIPPED)
                      else "error")
    if (result.detail or "").startswith(f"{spec.id} {_PASSED_ITS_KNOWN_BAD}"):
        return "pass", ""                              # a logger: measured, not admitted
    # crashed on its fixture, or disagreed with an expect="error" control: an
    # exception is not a measurement, and neither is a control that did not run
    return None, "error"


def _fixture_part(trace: Any, anchors: Anchors) -> dict:
    """The ``fixture`` hint of a control run under ``trace``: its recorded code
    closure, ``{"digest", "files": {portable path: sha}}``. A run whose fixture
    code no loader recorded — no closure, or one naming no file — files
    ``UNRECORDED_FIXTURE``, which never holds; only the forged form (no trace
    at all) files ``{}``."""
    closure = getattr(trace, "fixture_code", None) if trace is not None else None
    files: dict[str, str | None] = {}
    if isinstance(closure, _v.modelio.CodeClosure):
        for path, sha in closure.files + closure.data:
            files[_clean(_spell_code(path, anchors))] = sha or None
    if trace is not None and not files:
        files = {UNRECORDED_FIXTURE: None}
    files = dict(sorted(files.items()))
    return {"digest": _digest_of(files), "files": files}


def record_control(root: str, spec: Any, fn: Any, *, result: Verdict | None = None,
                   trace: GateTrace | None = None, host: str = "live",
                   bad: str | None = None, detail: str = "",
                   digests: FileDigests | None = None, anchors: Anchors | None = None,
                   when: str = "", good: Any = None, mutation: Any = None) -> WriteResult | None:
    """Record one control run of ``spec`` as a control entry; return what the
    writer did, or ``None`` when the outcome is not a measurement.

    **The known-bad half's form** passes the ``gates.selftest`` ``result`` and
    the ``trace`` it ran under, and writes what that half shows: a fired control
    (the gate rejected its known-bad input) is ``bad: "fail"``, a gate that
    PASSED its known-bad input ``bad: "pass"`` — with no known-good half
    (``good`` null), which every reader treats as incomplete at this version
    (D19): only the sweep's ``_run_control`` files a whole qualification. A
    crash, an unusable fixture, a self-skip with the tools present, or an
    availability skip proves nothing about the gate: it is ``remember``-ed
    under ``control:<gate id>``, keyed by the current static part and the path
    it failed on (``_control_key``; ``when`` from the caller: this module reads
    no clock), and ``None`` is returned.

    **The forged form** passes ``bad="fail"`` (and a ``detail``) with no result
    and no trace: an entry with empty reads, which a renderer test uses to plant
    a qualification — ``good="pass"`` (or ``"fail"``, ``"not-run"``) for the
    known-good half with empty reads, and ``mutation=()`` for a walk that ran and
    made none (required where the walk applies: the strict reader refuses an
    entry missing it). It forges only the inner loop; R-9's re-execution at
    every money boundary is the defence, not this function.

    ``host``: ``"known-good"`` (the spine handed a project fixture
    ``selftest/known_good.py``'s context, D-27) or ``"live"``; host-param reads
    are keyed in rho_control only when live. Writing a control entry clears the
    remembered control failures of this gate at the entry's static part on the
    path every tier shares and on the path its run read — never at another
    static, nor on another tier's path (``_answered_controls``, ``forget``).
    """
    if host not in _HOSTS:
        raise NopekitError(f"host must be one of {list(_HOSTS)}, not {host!r}")
    if good is not None and not isinstance(good, (str, _GoodHalf)):
        raise NopekitError(f"good must be a known-good outcome or a run, not {good!r}")
    if isinstance(good, str) and good not in _GOOD_OUTCOMES:
        raise NopekitError(f"good must be one of {list(_GOOD_OUTCOMES)}, not {good!r}")
    built = _control_entry(root, spec, fn, result=result, trace=trace, host=host, bad=bad,
                           detail=detail, digests=digests, anchors=anchors, good=good,
                           walk=mutation)
    key = f"control:{spec.id}"
    if built.entry is None:
        _v.remember(root, key, built.held, input_rho=built.failure_key, kind=built.kind,
                 when=when)
        return None
    written = write_control(root, built.entry)
    forget(root, key, _answered_controls(built.entry.static, built.tier))
    return written


@dataclass(frozen=True)
class _BuiltControl:
    """A control run as ``record_control`` would file it, before anything is
    written: ``entry`` for a measurement, else ``held`` — the verdict to
    remember — and its ``kind``; ``static`` the part it is keyed by, ``tier``
    the one its run read through ``ctx.tier`` (``None``: never looked)."""

    static: str
    entry: ControlEntry | None = None
    kind: str = ""
    held: Verdict | None = None
    tier: int | None = None

    @property
    def failure_key(self) -> str:
        """What a failure of this run is remembered under (``_control_key``)."""
        return _control_key(self.static, self.tier)


def _held_control(result: Verdict, kind: str) -> Verdict:
    """What a control that proved nothing is remembered as.

    A crash on the fixture comes back from ``gates.selftest`` as a failed
    selftest with no ``error`` — the selftest's verdict on the GATE. Remembered,
    it is what it is about the control: an error, never something that could
    read as a measured fail.
    """
    if result.outcome != "fail":
        return result
    first = (result.detail or "").splitlines()[0] if result.detail else ""
    return dataclasses.replace(result, error=f"control {kind}: {first}" if first
                               else f"control {kind}")


@dataclass
class _GoodHalf:
    """The known-good half of one qualification, as ``_run_control`` ran it:
    ``outcome`` — ``pass``, ``fail``, ``not-run`` (no known-good control
    exists), ``errored`` (the control or the gate crashed: ``line``),
    ``skipped`` (the gate skipped it, its tools present: ``line``), ``live`` (it
    read the candidate it was handed) or ``availability`` (the tools went
    missing); ``verdict`` the gate's verdict on it; ``ctx`` the context the
    gate ran on (the walk's base); ``trace`` its trace (the walk folds into
    it); ``extra`` the ``ctx.extra`` keys handed (``_extra_keys``); ``closure``
    the code it was built by (the lookup hint)."""

    outcome: str
    line: str = ""
    verdict: Any = None
    ctx: Any = None
    trace: Any = None
    extra: tuple = ()
    closure: Any = None
    goalpost: tuple = ()


def _good_record(good: Any, *, anchors: Anchors, digests: FileDigests,
                 static_files: list[str]) -> tuple[dict | None, Reads | None]:
    """``(the entry's good block, its reads)`` for a known-good half — a run
    (``_GoodHalf``), a forged outcome word, or ``None`` (no half: ``(None,
    None)``)."""
    if good is None:
        return None, None
    if isinstance(good, str):
        reads = Reads()
        return {"outcome": good, "reads": reads.to_dict(control=True), "extra": [],
                "measured": None, "limit": None, "units": "", "detail": "",
                "goalpost": []}, reads
    if good.outcome == "not-run":
        reads = Reads()
        return {"outcome": "not-run", "reads": reads.to_dict(control=True), "extra": [],
                "measured": None, "limit": None, "units": "", "detail": "",
                "goalpost": []}, reads
    reads = Reads.from_trace(good.trace, anchors=anchors, digests=digests, static=static_files)
    # The good half's host is the known-good design, the pack's baseline, or —
    # handed the live design — a run that read none of it (a `live` half is
    # never filed). Its host reads are never keyed, as a known-good host's are not.
    reads = dataclasses.replace(reads, host=[])
    verdict = good.verdict
    return {"outcome": good.outcome, "reads": reads.to_dict(control=True),
            "extra": sorted(good.extra), "measured": _number(verdict.measured, "measured"),
            "limit": _number(verdict.limit, "limit"), "units": str(verdict.units or ""),
            "detail": _v.portable(str(verdict.detail or ""), anchors),
            "goalpost": [{"key": str(group.key),
                          "measured": _number(group.measured, "measured"),
                          "units": str(group.units or ""),
                          "runs": [{"end": str(run.end), "limit": _number(run.limit, "limit"),
                                    "outcome": str(run.outcome),
                                    "measured": _number(run.measured, "measured"),
                                    "units": str(run.units or "")} for run in group.runs]}
                         for group in getattr(good, "goalpost", ()) or ()]}, reads


def _walk_record(walk: Any) -> dict | None:
    """The entry's mutation block for a walk (``gates.MutationPass``), ``()`` for
    the forged form's walk that made none, ``None`` for no walk."""
    if walk is None:
        return None
    if isinstance(walk, tuple) and not walk:
        return {"runs": 0, "boundary": "", "results": [], "inconclusive": [], "not_mutated": []}
    return _clean({
        "runs": int(walk.runs), "boundary": walk.boundary,
        "results": [{"key": list(r.key), "before": r.before, "after": r.after,
                     "outcome": r.outcome, "measured": _number(r.measured, "measured"),
                     "limit": _number(r.limit, "limit")} for r in walk.results],
        "inconclusive": [{"key": list(r.key), "after": r.after, "outcome": r.outcome,
                          "why": str(r.why or "")} for r in walk.inconclusive],
        "not_mutated": [{"key": list(key), "why": why} for key, why in walk.not_mutated],
    })


def _control_entry(root: str, spec: Any, fn: Any, *, result: Verdict | None,
                   trace: GateTrace | None, host: str, bad: str | None, detail: str,
                   digests: FileDigests | None, anchors: Anchors | None, good: Any = None,
                   walk: Any = None) -> _BuiltControl:
    """``record_control``'s work up to the write, so the sweep can judge a
    control run under ``record=False`` exactly as it would file it. ``good`` —
    the known-good half (a ``_GoodHalf``, a forged outcome word, or ``None``);
    ``walk`` — the mutation pass (a ``gates.MutationPass``, ``()``, or ``None``)."""
    anchors = anchors if anchors is not None else _default_anchors(root, spec, fn)
    digests = digests if digests is not None else FileDigests()
    static, parts, code, owner = _static(spec, fn, root, digests=digests, anchors=anchors)
    tier = _trace_tier(trace)
    measured = limit = None
    units = ""
    if bad is None:
        if result is None:
            raise NopekitError(f"{spec.id}: record_control needs the selftest result "
                                f"or an explicit bad=")
        bad, kind = _control_outcome(spec, result)
        if bad is None:
            return _BuiltControl(static, kind=kind, held=_held_control(result, kind),
                                 tier=tier)
    elif bad not in ("fail", "pass"):
        raise NopekitError(f"bad must be 'fail' or 'pass', not {bad!r}")
    if result is not None:
        measured = _number(result.measured, "measured")
        limit = _number(result.limit, "limit")
        units = str(result.units or "")
        detail = detail or str(result.detail or "")

    static_files = [os.path.join(owner, *rel.split("/")) for rel in parts["selftest"]["files"]]
    reads = (Reads.from_trace(trace, anchors=anchors, digests=digests, static=static_files)
             if trace is not None else Reads())
    if code.opaque:
        reads = reads.with_opaque(f"code: {code.opaque}")
    if host == "known-good":
        # reads of a design the fixture's own selftest files define: the static
        # walk already keys them. That holds because `_known_good` hands
        # `context` nothing of the live design (`_KNOWN_GOOD_BLANK`) and runs it
        # inside this trace — handed a copy of the live host, a `context` that
        # kept its params made these the live design's reads, dropped here
        # unkeyed (admission review, round 1).
        reads = dataclasses.replace(reads, host=[])
    good_block, good_reads = _good_record(good, anchors=anchors, digests=digests,
                                          static_files=static_files)
    if good_reads is not None and code.opaque:
        good_reads = good_reads.with_opaque(f"code: {code.opaque}")
        good_block["reads"] = good_reads.to_dict(control=True)
    handed = getattr(trace, "handed_extra", None) if trace is not None else None
    entry = ControlEntry(gate=spec.id, rho=rho_control(spec.id, static, reads, good_reads),
                         static=static, static_parts=parts, host=host,
                         fixture=_fixture_part(trace, anchors),
                         reads=reads.to_dict(control=True), bad=bad,
                         bad_extra=sorted(handed or ()), good=good_block,
                         mutation=_walk_record(walk),
                         detail=_v.portable(detail, anchors), measured=measured, limit=limit,
                         units=units)
    entry.admitted = _admitted_from(_clean(entry.body()))
    return _BuiltControl(static, entry=entry, tier=tier)


# --------------------------------------------------------------------------- #
# remembered outcomes (untracked)
# --------------------------------------------------------------------------- #
def _outcomes_path(root: str) -> str:
    return os.path.join(root, _STATE_DIR, _CACHE_DIR, _LAST_OUTCOMES)


def _read_outcomes(root: str) -> dict:
    path = _outcomes_path(root)
    data_bytes = _file_bytes(path)
    if data_bytes is None:
        return {}
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        data = exc
    if not isinstance(data, dict) or not all(
            isinstance(key, str) and isinstance(records, dict) and records
            and all(isinstance(input_rho, str) and isinstance(rec, dict)
                    and set(rec) == {"kind", "verdict", "when"}
                    and rec["kind"] in _REMEMBER_KINDS
                    and isinstance(rec["verdict"], dict) and isinstance(rec["when"], str)
                    for input_rho, rec in records.items())
            for key, records in (data.items() if isinstance(data, dict) else ())):
        # Loud, not empty: an unreadable file read as "nothing remembered" would
        # hand the next check the PASS a crash superseded (invariant 2).
        raise NopekitError(
            f"{_shown(root, path)} is not a remembered-outcomes file"
            f"{f' ({data})' if isinstance(data, Exception) else ''}. It is untracked: "
            f"delete it, then re-run every gate it named — a plain check would serve "
            f"any cached PASS a remembered crash had superseded")
    return data


def remember(root: str, key: str, verdict: Verdict, *, input_rho: str, kind: str,
             when: str, facts: Any = None) -> None:
    """Remember a non-cacheable outcome in ``.nopekit/cache/last_outcomes.json``.

    ``key`` is a gate id, or ``control:<gate id>``; ``kind`` ``"error"``,
    ``"self-skip"`` or ``"availability"``; ``when`` the CLI's clock. **Keyed by
    ``(key, input_rho)``** — ``input_rho`` the rho the sweep computed for that
    gate from current digests just BEFORE the run, at the tier the run took
    (the state's ``input_rho``: a Fresh entry's, the recomputed rho of the
    latest entry's read signature — of the latest one read at that tier, when
    the state's own was read at another — or ``""`` when none was); for a
    control, the current static part and the path it failed on
    (``_control_key``: ``<static>@<tier>`` when the run read ``ctx.tier``).
    *Rejected:* the failing run's own rho — a crash at partial reads has a
    different rho than the PASS it followed, so "supersede at the same rho"
    would never match and the next plain check would serve the old PASS.
    Nothing remembered is evidence, so remembering a pass or a fail is
    refused: those are cached.

    One record per ``(key, input_rho)``, the newest — except that an
    ``"availability"`` record never replaces an ``"error"`` or ``"self-skip"``
    one (``_SUPERSEDING_KINDS``): a check that could not run the gate has
    learned nothing that answers the crash. What slipped through (remembered
    outcomes, round 1): ONE record per gate. A skip for a missing tool
    overwrote the crash at the same rho, and a pass or fail at ANY rho forgot
    it (``forget`` took the gate, not the rho); either way the next check at
    the crashed inputs served the PASS the crash superseded — ``0 executed, 6
    cached``. *Rejected:* a cap on records per gate — the record a cap evicts
    is the PASS served again; the file is untracked and holds one small record
    per rho a gate crashed at and has not since measured.
    """
    if kind not in _REMEMBER_KINDS:
        raise NopekitError(f"a remembered outcome is one of {list(_REMEMBER_KINDS)}, "
                            f"not {kind!r}")
    if verdict.outcome in ("pass", "fail"):
        raise NopekitError(f"{verdict.gate}: a pass or a fail is a measurement and is "
                            f"cached (record_verdict), never remembered")
    gate_id = key.split(":", 1)[1] if key.startswith("control:") else key
    _check_gate_id(gate_id)
    input_rho = str(input_rho or "")
    data = _read_outcomes(root)
    records = data.setdefault(key, {})
    held = records.get(input_rho)
    if kind not in _SUPERSEDING_KINDS:
        if held is not None and held["kind"] in _SUPERSEDING_KINDS:
            return
        # One availability record per key, the newest: it supersedes nothing,
        # so nothing reads it for its rho. *Rejected:* one per rho, like a
        # crash — a machine without omc would grow the file by a record per
        # model edit per omc gate, for no reader.
        records = {r: rec for r, rec in records.items() if rec["kind"] in _SUPERSEDING_KINDS}
    stored = {k: v for k, v in verdict.to_dict().items() if k not in _NEVER_REMEMBERED}
    if facts is not None:
        # A control failure's qualification facts (P2.3): beside the verdict's
        # fields, under a key `Verdict.from_dict` drops — so an older spine reads
        # the record as the crash it is, and this one renders the line.
        stored["qualification"] = facts.to_dict()
    records[input_rho] = {"kind": kind, "verdict": _clean(stored), "when": str(when or "")}
    data[key] = dict(sorted(records.items()))
    atomic_write_json(_outcomes_path(root), data)


#: Verdict fields a remembered outcome never carries, written or read:
#: ``unqualified`` is the spine's mark for an evaluator refused at its version,
#: set fresh by every resolution from the control records. The file is untracked
#: and hand-editable, and this is its ONE reader (``remembered``), so a mark left
#: in it — by hand, or by a spine that stored it — is dropped here, for every
#: reader at once. What slipped through the first design (P2.1 review): the drop
#: sat in ``_as_spec``, which the orphan rung never calls, so a hand-edited
#: record for an unregistered gate read Gap instead of errored — a crash made
#: quieter than a skip. ``blocked_by`` and ``blocked_kind`` (P2.2-D9) on the same
#: terms: the prerequisite mark is set fresh by every resolution and sweep, and a
#: record carrying it — by hand, or from a spine that stored it — would make a
#: gate's own skip read as a prerequisite's, or (``"errored"``) louder than it
#: is, or name a root nobody has. Dropped on write too (``remember``), so the
#: file never holds what no reader may read.
_NEVER_REMEMBERED = frozenset({"unqualified", "blocked_by", "blocked_kind"})


def remembered(root: str) -> dict:
    """``{key: {input_rho: {"input_rho", "kind", "verdict": Verdict, "when"}}}``
    — every remembered outcome, per key one record per ``input_rho``. Raises
    ``NopekitError`` naming the file when it does not parse (see
    ``_read_outcomes``). A record's ``unqualified`` is dropped
    (``_NEVER_REMEMBERED``): a remembered crash reads as a crash."""
    return {key: {input_rho: {"input_rho": input_rho, "kind": rec["kind"],
                              "verdict": Verdict.from_dict(
                                  {k: v for k, v in rec["verdict"].items()
                                   if k not in _NEVER_REMEMBERED}),
                              "when": rec["when"],
                              "facts": rec["verdict"].get("qualification")
                              if key.startswith("control:") else None}
                  for input_rho, rec in sorted(records.items())}
            for key, records in sorted(_read_outcomes(root).items())}


def forget(root: str, key: str, input_rhos: Iterable[str]) -> bool:
    """Drop ``key``'s remembered outcomes at ``input_rhos``; ``True`` when there
    was one. Called when a cacheable outcome (or a control entry) is recorded
    at those inputs — and ONLY those: a pass at B says nothing about the crash
    at A, and forgetting A's there served A's superseded PASS once the inputs
    came back (``remember``). The caller names the rhos: the new entry's own,
    and the ones a crash at the inputs it ran on could be remembered under
    (``_superseded``)."""
    path = _outcomes_path(root)
    if not os.path.exists(path):
        return False
    data = _read_outcomes(root)
    records = data.get(key) or {}
    dropped = [rho_ for rho_ in {str(r or "") for r in input_rhos} if rho_ in records]
    if not dropped:
        return False
    for rho_ in dropped:
        del records[rho_]
    if records:
        data[key] = records
    else:
        del data[key]
    atomic_write_json(path, data)
    return True


def _control_key(static: str, tier: int | None) -> str:
    """What a failed control run is remembered under in ``control:<gate>``:
    the static part, and — when the run read ``ctx.tier`` — ``@<tier>``, the
    path it failed on. A failure that never read the tier (an unusable fixture,
    a crash before the gate looked) is on the path every tier shares, and keeps
    the bare static.

    What slipped through (review, remembered control failures by tier): the
    key was the static part alone, though rho_control keys the tier the
    control's gate read. ``check --tier 2 --force`` crashed the costlier path's
    control; an edit sent the next plain check down the cheap path, whose
    control fired and forgot that crash; the edit reverted, ``check --tier 2``
    served the tier-2 control entry the crash had superseded, admitted, and the
    PASS cached — while ``--force`` crashed again. *Rejected:* a tier field on
    the record — the file keeps one shape, one record per key, as the gate's
    records did (a signature's rho already names its tier); and a digest of
    ``(static, tier)`` — at ``at=None`` a reader must find every path's failure
    at one static (``_control_failures``), which a digest hides.
    """
    return static if tier is None else f"{static}@{int(tier)}"


def _trace_tier(trace: Any) -> int | None:
    """The tier a control run read through ``ctx.tier`` (``GateTrace.tier``),
    or ``None`` when it never looked — or there is no trace (the forged form)."""
    tier = getattr(trace, "tier", None) if trace is not None else None
    return None if isinstance(tier, bool) or not isinstance(tier, int) else int(tier)


def _answered_controls(static: str, *tiers: int | None) -> set[str]:
    """The failure keys a control entry at ``static`` answers: the shared
    path's, and the path of each tier in ``tiers`` it was run on or read —
    never another path's. A control firing on the tier-0 path says nothing
    about a crash of the control on the tier-2 one (``_control_key``)."""
    return {static} | {_control_key(static, tier) for tier in tiers if tier is not None}


def _control_failures(held: Mapping[str, Any], gate_id: str, static: str,
                      at: int | None) -> list[tuple[int | None, Mapping[str, Any]]]:
    """``gate_id``'s remembered control failures (a crash, an unusable fixture,
    a self-skip) standing against an admission asked at ``at``, as ``(the tier
    the failed run read, or None; the record)``, the shared path's first: at
    this static, on the path every tier shares or the one ``at`` picks — at
    ``at=None`` (a verdict that never read the tier, whose admission counts a
    control of any tier) on every path. An availability record is never one
    (it is re-evaluated where it is shown), nor a record at another static
    (that version's: remembered outcomes, round 1)."""
    found: list[tuple[int | None, Mapping[str, Any]]] = []
    for key, record in (held.get(f"control:{gate_id}") or {}).items():
        if record["kind"] not in _SUPERSEDING_KINDS:
            continue
        suffix = key[len(static) + 1:] if key.startswith(static + "@") else ""
        if key == static:
            tier = None
        elif suffix.isascii() and suffix.isdigit():
            tier = int(suffix)
        else:
            continue
        if tier is None or at is None or tier == at:
            found.append((tier, record))
    return sorted(found, key=lambda pair: (pair[0] is not None, pair[0] or 0))


# --------------------------------------------------------------------------- #
# obs: what runs cost (untracked)
# --------------------------------------------------------------------------- #
def _obs_path(root: str, gate_id: str, control: bool) -> str:
    suffix = ".control.json" if control else ".json"
    return os.path.join(root, _STATE_DIR, _OBS_DIR, _check_gate_id(gate_id) + suffix)


def read_obs(root: str, gate_id: str, *, control: bool = False) -> list[dict]:
    """The recorded runs of ``gate_id`` (or of its control), oldest first:
    ``[{"entry", "when", "duration_s", "cpu_s"}, ...]``, at most ``OBS_KEEP``.
    ``[]`` when there are none — or when the file is unreadable or belongs to
    another gate: obs is latency, never truth, and a mixed series is worse than
    none."""
    data_bytes = _file_bytes(_obs_path(root, gate_id, control))
    if data_bytes is None:
        return []
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("gate") != gate_id \
            or data.get("kind") != ("control" if control else "gate") \
            or not isinstance(data.get("runs"), list):
        return []
    keys = {"entry", "when", "duration_s", "cpu_s"}
    return [dict(run) for run in data["runs"] if isinstance(run, dict) and set(run) == keys]


def record_obs(root: str, gate_id: str, *, entry: str, when: str, duration_s: float,
               cpu_s: float, control: bool = False) -> None:
    """Append one executed run to ``.nopekit/obs/<gate>.json`` — or, for a
    control run, ``<gate>.control.json`` — keeping the last ``OBS_KEEP``.

    Split by kind because the run history mixed ``<gate>#selftest`` rows with
    sweep rows and no latency reader filtered them (S-31): a median over both
    is the cost of neither. Each file also names its gate and kind, so the one
    name two ids could share (gate ``x``'s control and a gate called
    ``x.control``) never yields a mixed series: the reader refuses the other's
    file, and the writer replaces it. ``entry`` is the entry name the run wrote
    or hit (``""`` for none); ``when`` arrives from the CLI.
    """
    runs = read_obs(root, gate_id, control=control)
    runs.append({"entry": str(entry or ""), "when": str(when or ""),
                 "duration_s": float(duration_s), "cpu_s": float(cpu_s)})
    atomic_write_json(_obs_path(root, gate_id, control),
                      {"gate": gate_id, "kind": "control" if control else "gate",
                       "runs": runs[-OBS_KEEP:]})


# --------------------------------------------------------------------------- #
# the evidence manifest: which bytes a recorded run cited (untracked; issue #15)
# --------------------------------------------------------------------------- #
#: Where a recorded run's evidence digests live: ``.nopekit/cache/evidence/
#: <gate>/<entry>.json``. Under ``cache/``, which the project's ignore block
#: ignores and no gate writes to (a gate writes under ``out/`` through
#: ``ctx.out_path``, so a manifest there could be a gate's own file). *Rejected:*
#: the digests in the tracked entry (``out8`` hashes the outcome only and the
#: body is kept-first, so a solver log with a timestamp would raise a
#: kept-first warning on every forced run); obs rows (``read_obs`` refuses any
#: other key, obs is latency and never truth, and it keeps ``OBS_KEEP`` rows, so
#: the binding would go after 20 runs); writing it from ``cli.check`` after the
#: sweep (no spine edit, but a later gate's write would land in an earlier
#: gate's manifest).
_EVIDENCE_DIR = "evidence"

#: The manifest's schema. 1: ``{"schema", "gate", "entry", "files": {portable
#: path: {"sha256", "bytes"}}}``, exactly these keys.
EVIDENCE_MANIFEST_SCHEMA = 1

_ENTRY_STEM = re.compile(rf"^[0-9a-f]{{{RHO_CHARS}}}-[0-9a-f]{{{OUT_CHARS}}}$")


def _manifest_path(root: str, gate_id: str, entry_name: str) -> str:
    return os.path.join(root, _STATE_DIR, _CACHE_DIR, _EVIDENCE_DIR,
                        _check_gate_id(gate_id), entry_name + ".json")


def _file_sha256(path: str) -> tuple[str, int] | None:
    """``(sha256, bytes)`` of a regular file, links followed, or ``None``."""
    try:
        if not stat_module.S_ISREG(os.stat(path).st_mode):
            return None
        digest = hashlib.sha256()
        size = 0
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
                size += len(block)
    except OSError:
        return None
    return digest.hexdigest(), size


def write_evidence_manifest(root: str, gate_id: str, entry_name: str,
                            evidence: Iterable[Any], anchors: Anchors) -> str:
    """Record the bytes a recorded run cited; return the manifest's path.

    ``evidence`` is the verdict's evidence as the run returned it (absolute
    paths, or paths relative to ``root``); each key is its portable spelling
    (``anchors.portable_path``, as the entry's ``evidence`` spells it), each
    value its sha256 and size. A path with no portable spelling, a directory or
    a file that is not there is left out. Written whole and atomically, and
    replaced by a later recorded run of the same entry name: the same rho and
    the same outcome tuple, so that run's files are as much this entry's
    evidence as the first's.

    What slipped through before it: ``page.evidence_plan`` copied whatever
    ``.nopekit/out`` held under a cited name, so a design that went A, B, A
    (a cache hit serving A over B's files) published B's bytes as A's evidence.
    """
    _check_gate_id(gate_id)
    if not _ENTRY_STEM.match(str(entry_name)):
        raise NopekitError(f"{gate_id}: {entry_name!r} is not an entry name")
    files: dict[str, dict] = {}
    for path in evidence or ():
        spelled = anchors.portable_path(path)
        if spelled is None:
            continue
        text = os.fsdecode(os.fspath(path))
        found = _file_sha256(text if os.path.isabs(text) else os.path.join(root, text))
        if found is not None:
            files[spelled] = {"sha256": found[0], "bytes": found[1]}
    target = _manifest_path(root, gate_id, entry_name)
    atomic_write_json(target, {"schema": EVIDENCE_MANIFEST_SCHEMA, "gate": gate_id,
                               "entry": entry_name, "files": files})
    return target


def evidence_manifest(root: str, gate_id: str, entry_name: str) -> dict | None:
    """``{portable path: {"sha256", "bytes"}}`` a recorded run of ``entry_name``
    on this computer cited, or ``None``: no such run (an entry from before the
    manifest, one a clone brought, a ``--no-record`` run), or a file that does
    not parse, has other keys, or names another gate or entry. Scratch: it says
    which bytes on this computer are an entry's evidence, never a verdict."""
    try:
        path = _manifest_path(root, gate_id, entry_name)
    except NopekitError:
        return None
    if not _ENTRY_STEM.match(str(entry_name)):
        return None
    data_bytes = _file_bytes(path)
    if data_bytes is None:
        return None
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "gate", "entry", "files"} \
            or data["schema"] != EVIDENCE_MANIFEST_SCHEMA or data["gate"] != gate_id \
            or data["entry"] != entry_name or not isinstance(data["files"], dict):
        return None
    files: dict[str, dict] = {}
    for key, row in data["files"].items():
        if not (isinstance(row, dict) and set(row) == {"sha256", "bytes"}
                and isinstance(row["sha256"], str) and _HEX64.match(row["sha256"])
                and isinstance(row["bytes"], int) and not isinstance(row["bytes"], bool)
                and row["bytes"] >= 0):
            return None
        files[str(key)] = {"sha256": row["sha256"], "bytes": row["bytes"]}
    return files


def last_read_sets(root: str) -> dict[str, set]:
    """``{gate id: {param path tuple, ...}}`` from each gate's latest executed
    entry — the newest obs run whose entry is still there, else the sole entry,
    else (several entries, no obs) the union of their reads.

    It feeds ``Param.gates`` and ``why`` ("which checks read this number"),
    never rho: a gate that did not execute this time (an availability skip)
    keeps the reads of its last executed run, where a full sweep used to erase
    them (S-30).
    """
    base = os.path.join(root, _STATE_DIR, _VERDICTS_DIR)
    try:
        gate_ids = sorted(os.listdir(base))
    except OSError:
        return {}
    out: dict[str, set] = {}
    for gate_id in gate_ids:
        try:
            entries = read_entries(root, gate_id)
        except NopekitError:
            continue
        if not entries:
            continue
        by_name = {entry.name: entry for entry in entries}
        chosen = None
        for run in reversed(read_obs(root, gate_id)):
            if run.get("entry") in by_name:
                chosen = [by_name[run["entry"]]]
                break
        if chosen is None:
            chosen = entries
        out[gate_id] = {tuple(row[0]) for entry in chosen
                        for row in entry.reads.get("params") or []}
    return out


# =========================================================================== #
# part three: freshness, admission state, the one resolver
# =========================================================================== #
#: How many moves one stale gate names before the rest are counted as
#: ``(+n more)``. Why 3: one stale gate stays one ``status`` line (``stale:
#: bracket.bed_fit — config.bed_xy 220.0 -> 250.0``), and three is enough to
#: show whether an edit was one input or a sweep of them. *Rejected:* every
#: reason — a projection-wide edit (a material switch) prints twenty paths for
#: one gate and buries the next gate's line.
MAX_STALE_REASONS = 3

#: The words a PASS carries while its gate's control is not demonstrated at the
#: gate's current version (PD-08, X14). A PASS from a gate nobody has shown can
#: fail is a logger's output: it reads stale — never PASS — until a check runs
#: the control. Pinned by ``tests/test_freshness.py``.
_UNDEMONSTRATED = "not yet qualified at this version — the next check run qualifies it"

#: The other fixed reasons a row reads stale for, in the spec's words (§3.10),
#: which the transcript and the readers' tests match on: a ledger verdict from
#: before 1.2 names no inputs (Q1.4); an unregistered gate's verdict still
#: reaches the page but never counts (tests:H2); §3.7's nondeterminism; S-21.
_LEGACY = "recorded before per-gate tracing"
_ORPHAN = "gate not registered in this project"
_TWO_OUTCOMES = "two outcomes recorded for identical inputs"
_NO_MODEL = "the model does not load"
_NO_SPINE = ("the spine cannot digest its own sources (nopekit installed without .py "
             "files), so no entry can say what semantics it was computed under")


def _undemonstrated(at: int | None) -> str:
    """``_UNDEMONSTRATED`` for an entry whose run took the path ``ctx.tier``
    ``at`` picks: the check that can settle it names that tier, ``… run
    nopekit check --tier 2``, since a sweep below it judges that path's control
    by the records alone and never runs it (Q1.6). ``at`` ``None`` (the gate
    never read the tier) or 0 is the plain words, which a default check settles.

    What slipped through (review, ``repro_undemonstrated``): the words said
    ``run nopekit check`` for a tier-2 entry. That check served the same stale
    row every time, and ``check --force`` re-proved only the cheap path, so the
    advice was a loop. *Rejected:* the admission's own reason (``no control
    entry at this version``) — it says why, not what settles it, and every
    reader matches the fixed words.

    Worded by ``report.HUMAN["qualification"]`` (P2.3-D16: one table), read at
    call time — ``_UNDEMONSTRATED`` is its plain form, kept for the readers
    that match it. What slipped through the first cut of P2.3: the words were
    typed here a second time, so a reworded table moved ``gate show`` and left
    every stale reason saying the old thing."""
    from .report import HUMAN                      # report imports this module
    q = HUMAN["qualification"]
    how = q["how"]["tier"].format(tier=at) if at else q["how"]["plain"]
    return q["reason"]["qualification:not-yet"].format(how=how)


def _pending_note(moved: tuple) -> str:
    """The note a pending admission's row carries — ``report.HUMAN``'s words for
    due to re-qualify, naming the files that moved (``Admission.moved``)."""
    from .report import HUMAN                      # report imports this module
    return HUMAN["qualification"]["pending"].format(
        moved=", ".join(moved) or "its fixture code")

