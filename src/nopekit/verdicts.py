# SPDX-License-Identifier: Apache-2.0
"""nopekit.verdicts — what a gate read, so that its verdict can be keyed by it.

A verdict is only as current as the inputs it consumed. Until Phase 1.2 the spine
had no idea what those were: staleness was ONE hash of the whole projection plus
one hash of every ingested input, so a comment edit in the model re-ran
everything and a limit file edited under a project gate re-ran nothing (S-22).
This module is the single home of the answer — the per-gate read set, and the
content address (rho) built from it. Its first half is the primitives:

* ``ParamTrace`` — ``ctx.params`` as a gate sees it: every leaf read recorded as
  ``(path, digest)``, every bulk read recorded as a dependency on the whole
  level, and every write refused. What slipped through before it:
  ``ctx.params`` was one mutable dict shared by every gate in a sweep, so gate A
  could forge gate B's inputs (S-24 — ``ctx.ledger`` already had a defensive
  copy for exactly that attack; ``params`` did not), and ``cli._ParamReads``
  recorded nothing for ``dict(p)``, ``{**p}``, ``json.dumps(p)``, ``.items()``,
  ``repr`` or ``deepcopy``, so a gate that read its inputs in bulk would have
  been permanently fresh (S-25).
* ``LedgerView`` and ``ModelProxy`` — the other two ways a gate reaches the
  project. openmodelica reads a claim's limit through ``ctx.ledger`` (S-23), so
  that read is an input too.
* ``TierRead`` — ``ctx.tier`` as a gate sees it. ``GateContext`` lets a gate pick
  a cheaper path by the sweep's tier, and nothing recorded that one had: a PASS
  from the cheap path at tier 0 was served Fresh to ``check --tier 2`` (review
  round 1, ``probe.tier``).
* ``SweepMemo`` — ``ctx.memo`` as a gate sees it: a handle only
  ``GateContext.load_file`` opens. It was the sweep's raw dict, so a gate could
  cache a parsed table in it and the next gate's hit keyed no file — S-27, one
  field over from the ``extra`` it was closed for (review, ``ffr3/p2``).
* ``digest_value`` and ``Anchors`` — a digest of a value that is the same in
  every checkout. Fixtures set absolute mesh and ``.mo`` paths, and a raw digest
  of those would write a new tracked entry per clone and per run (packs:H6).
* ``tracing`` and the audit hook — the files a gate opened, the directories it
  listed, the processes it started. One process-global hook, routed to a stack
  of traces, with the interpreter's own noise excluded: the first mesh gate of
  a sweep opened 719 ``.pyc`` files and listed 77 directories on import alone
  (packs:H1), none of which it decided anything on. And the stat probes — the
  paths it asked the existence, kind or size of, which raise no audit event:
  bundled ``modelica.source_hygiene`` skipped a named ``.mo`` that was not there
  yet on an ``os.path.isfile``, recorded nothing, and kept a Fresh PASS after it
  appeared (review round 1). And the channels no ``open`` reports: a sqlite
  database (opened in C), a data file read through linecache or tokenize (whose
  events were dropped whole, as the traceback formatter's), and the process
  environment, which fires no event at all and is named opaque (``env:<NAME>``).
  All three kept a Fresh PASS after their input moved (review round 1,
  ``probe.sqlite``, ``probe.linecache``, ``probe.env``).
* ``spine_digest`` — the spine's own version, taken from what the verdict-path
  modules SAY rather than from ``__version__``. 1e09113 changed verdict semantics
  (a NaN that read ``[ok]`` now errors) with the version string untouched (S-29).

The second half turns a trace into something you can commit:

* ``code_digest`` — the code a verdict came from: the recorded closure of the
  gate's module, the ``nopekit.*`` modules it imports that the spine digest
  does not cover, and the spec fields that shape a verdict. A gate registered
  from Python with no recorded closure is digested as its defining file; one
  with no file at all is opaque, never a digest of nothing.
* ``Reads.from_trace`` — a trace classified into what rho keys on (params,
  files, directory listings, claims, the model) and the opaque channels that
  make an entry never Fresh.
* ``rho`` and the entry files — ``.nopekit/verdicts/<gate>/<rho16>-<out8>.json``,
  written once, byte-identical from every checkout, read back strictly. Only a
  gate that ran and passed or failed is cached; a skip or a crash is
  ``remember``-ed, keyed by the rho it superseded, and is never evidence.
* control entries — the demonstration that a gate can fail, keyed by
  ``rho_control``: the gate's code, its owner's ``selftest/`` walk, the control's
  own reads. The fixture's code closure rides along as a lookup hint and is NOT
  an input.
* obs — what each run cost, untracked, gate runs and control runs in separate
  files (S-31).

Its third half judges what is recorded against what is on disk now, without
running anything:

* ``freshness`` — per gate, Fresh, Stale (with the moves that made it so, in
  words: ``config.bed_xy 220.0 -> 250.0``), Unknown or never run, by
  recomputing each entry's rho from current digests. Staleness was one hash of
  the whole projection: a model that did not import turned it off (S-21), and
  ingesting one unread file staled every measurable claim (S-33).
* ``admission_state`` — is the gate's control demonstrated at its current
  version, from the control entries alone (PD-08, X14).
* ``resolve`` — the ONE effective-verdict producer every reader uses (R-5):
  availability, remembered crashes, Fresh entries under admission, the latest
  entry marked stale, legacy ledger rows, orphans.

Its fourth half is what ``check`` runs:

* ``admission`` — the same judgement, allowed to run what the records cannot
  settle: a fixture alone when only its code moved (the values it built are
  compared with the control's recorded reads — equal, and nothing else runs and
  nothing tracked is written), the whole control on a miss. Project fixtures
  get the known-good design (``known_good_context``), so the identity fixture
  that certified nothing (S-07) passes its own known-bad input and is not
  admitted; a model edit that defuses a control misses its entry (S-19).
* ``sweep`` — per selected gate: availability, admission, the cache, the run.
  A logger's PASS never counts (S-05); a filtered first sweep goes stale like
  any other (S-20); a dry one writes nothing and reads nothing stale (S-32).
* ``write_last_check``, ``WATCHED``, ``fingerprint`` — the full sweep's summary
  for readers that must not import a project's code.

None of it reads the wall clock (``test_meta``) — a ``when`` arrives from the
CLI edge — takes the build lock, or imports ``gates`` at module level: ``gates``
imports this module, so anything here that needs a gate type receives the
object, and ``resolve``, ``admission`` and ``sweep`` reach ``gates`` from inside
the function.

Imports: ``models``, ``util``, ``store``, ``modelio`` and ``vcs``, standard
library otherwise, including every function-local import (CI's AST walk).
"""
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


__all__ = [
    "ABSENT", "PRESENT", "DIRECTORY", "SPINE_MODULES", "SMALL_VALUE_MAX_CHARS",
    "digest_value", "small_value", "portable", "traced_context", "tracing", "replay",
    "spine_digest", "canonical_ast_digest",
    "Anchors", "ParamTrace", "LedgerView", "ModelProxy", "TierRead", "GateTrace",
    "GateInputWriteError", "GateMemoError", "SweepMemo", "memo_entries", "sweep_memo",
    # part two: rho, entries, controls, remembered outcomes, obs (U16)
    "SCHEMA", "RHO_CHARS", "OUT_CHARS", "OBS_KEEP", "SPEC_FIELDS_IN_RHO",
    "CONTROL_OUT_DIR", "UNRECORDED_FIXTURE", "TWO_OUTCOMES_IS_ERROR",
    "CodeRef", "Reads", "Entry", "ControlEntry", "WriteResult",
    "anchors_for", "code_digest", "model_digest", "rho", "rho_control", "out8",
    "instruments_for", "write_entry", "read_entries", "record_verdict",
    "selftest_walk", "control_static", "write_control", "read_controls",
    "record_control", "remember", "remembered", "forget", "record_obs", "read_obs",
    "last_read_sets",
    # issue #15: which bytes a recorded run cited (scratch, untracked)
    "EVIDENCE_MANIFEST_SCHEMA", "write_evidence_manifest", "evidence_manifest",
    # part three: freshness, admission state, the one resolver (U19)
    "MAX_STALE_REASONS", "Fresh", "Stale", "Unknown", "Never", "freshness",
    "Admission", "admission_state", "Row", "Resolution", "resolve", "apply_prerequisites",
    # part four: admission at its current version, the sweep, last_check (U20)
    "CONTROLS_CACHE", "WATCHED", "known_good_context", "admission", "SweepRow",
    "SweepResult", "sweep", "write_last_check", "watched_paths", "fingerprint",
    "entry_problem",
    # P2.4: the goalpost read (`GateContext.acceptance`) and its two ledger keys
    "ACCEPTANCE_KEY", "SHAPE_KEY", "AcceptanceRead", "claims_named", "acceptance_of",
    "moving_limits", "moved_goalposts",
    # P2.5a: the article a physical result is bound to, the judge, the one view
    "article_of", "judge_results", "Contradiction", "track_record", "view", "REMOVED",
    # architecture phase 3a: the design an article names, for the round record
    "design_of",
]


# --------------------------------------------------------------------------- #
# constants
# --------------------------------------------------------------------------- #
#: The digest recorded for a key a gate asked for and did not find. A tagged hash
#: rather than JSON ``null``, because "the model has no ``span_mm``" and "the
#: model says ``span_mm = None``" are two different inputs: the gate falls back
#: to its default in one and compares against ``None`` in the other. *Rejected:*
#: ``digest_value(None)`` (one input where there are two); the empty string (a
#: digest of nothing reads as a digest).
ABSENT = hashlib.sha256(b"nopekit:absent\x00").hexdigest()

#: The digest recorded for ``key in ctx.params`` when the key is there. A
#: membership test is a read of PRESENCE only: ``GateContext.param`` asks ``in``
#: before it reads, and a gate that only branches on presence must not go stale
#: when the value moves. Superseded by the value's own digest when the gate then
#: reads the value.
PRESENT = hashlib.sha256(b"nopekit:present\x00").hexdigest()

#: The digest recorded for a file input that is a directory: what a gate that
#: asked ``os.path.isdir`` — or the root's kind, as every ``realpath`` of a
#: project path does — decided on. A file input's digest is otherwise the
#: sha256 of its bytes, or ``None`` when it is missing. What slipped through
#: without it: ``FileDigests`` answers ``None`` for a directory too, so a named
#: directory that appeared, or vanished, moved nothing — ``gather_mo_files``
#: walks a ``modelica_sources`` entry only when ``os.path.isdir`` says so.
#: *Rejected:* the directory's listing (every ``realpath`` of a project path
#: lstats the root, so every file added at the top of a project would stale
#: every gate that resolved a path); ``None`` (a directory reads as missing).
DIRECTORY = hashlib.sha256(b"nopekit:directory\x00").hexdigest()

#: The modules whose SEMANTICS shape a verdict: the types, the runner, the model
#: loader and this file. ``spine_digest`` walks exactly these. *Rejected:* adding
#: ``site`` (Phase 4 rewrites it; every entry in every project would go stale for
#: a page change — pack gates that import it get it through their own code
#: closure instead); the whole spine (a report wording change would re-run every
#: gate); the version string (S-29).
SPINE_MODULES = ("models.py", "gates.py", "modelio.py", "verdicts.py",
                 "_verdicts_trace.py", "_verdicts_entries.py", "_verdicts_resolve.py")

#: A string param value up to this many characters is written into a verdict
#: entry beside its digest, so a stale reason can say ``config.bed_xy 220.0 ->
#: 250.0`` instead of "changed". Any bool, int or finite float is small. Why 80:
#: a display value must fit one ``status`` line, and 80 is the width the check
#: column already assumes. *Rejected:* every value (meshes and BOMs into tracked
#: entries); none (a stale line could not say what moved); 64 (no evidence either
#: way, and 80 is the width already in use).
SMALL_VALUE_MAX_CHARS = 80

#: Salts. A version tag inside every digest this module produces, so a future
#: change of canonical form can never collide with an old digest of the same
#: bytes — it produces a new digest, and every entry keyed by the old one reads
#: stale rather than fresh.
_VALUE_SALT = b"nopekit-v1:"
_AST_SALT = b"nopekit-ast-v1:"
_SPINE_SALT = b"nopekit-spine-v1:"

#: How deep ``digest_value`` follows containers before calling the value opaque.
#: A self-containing list would otherwise recurse until Python's own limit fires
#: somewhere inside a gate's stack. Projection values are a handful of levels
#: deep; 200 is far past any real one and far below the interpreter's 1000.
_MAX_DEPTH = 200

_MISSING = object()
_LEVEL = object()


class GateInputWriteError(NopekitError):
    """A gate tried to write ``ctx.params``.

    One sweep hands every gate the same projection. Before Phase 1.2 it was one
    mutable dict, and a gate that assigned ``ctx.params["load_n"] = 0`` changed
    the input of every gate after it (S-24) — a forgery no verdict could show.
    The gate's view is now read-only; this error is what a write becomes, and
    ``run_gate`` reports it like any other crash: an error, never a pass.
    """


class GateMemoError(NopekitError, AttributeError):
    """``ctx.memo`` was used for something other than ``GateContext.load_file``.

    The memo is one per sweep and every gate's view holds it, so whatever one
    gate put in it was the next gate's input with no trace of either: the S-27
    channel ``ctx.extra`` was made per-gate for, one field over. What slipped
    through (review, ``ffr3/p2``): two gates shared a parsed table through
    ``ctx.memo["probe:materials"]``; the second keyed no file, so yield 50 -> 10
    re-ran the first alone, ``status`` named nothing stale, and ``check
    --force`` filed the second's FAIL at the inputs its Fresh PASS was served
    at. Every use but ``load_file``'s is refused (``SweepMemo``), and
    ``run_gate`` reports it like any other crash: an error, never a pass.

    Also an ``AttributeError``, because ``SweepMemo.__getattr__`` raises it:
    ``hasattr(ctx.memo, "get")`` then answers False and ``getattr(ctx.memo,
    "get", None)`` None, as they would for any object without the attribute —
    neither reaches an entry.
    """


# --------------------------------------------------------------------------- #
# anchors: paths that are the same in every checkout
# --------------------------------------------------------------------------- #
def _is_fs_root(path: str) -> bool:
    """True for ``/`` or a drive root: never an anchor (it would match everything)."""
    return os.path.dirname(path) == path


@dataclass(frozen=True)
class Anchors:
    """The directories whose absolute spelling differs per checkout, per machine
    and per run — and the portable token each one becomes.

    A verdict entry is a tracked file. If it held ``/home/a/proj/model/x.stl`` it
    would differ between two clones of one project, and a digest over that
    string would differ too: every check in every clone would write a new entry
    for an input that did not move. omc's error text embeds absolute ``.mo``
    paths (packs:H9), 33 of 54 bundled gates cite absolute evidence (packs:H5),
    and fixtures set absolute mesh paths in params (packs:H6).

    Tokens, matched longest-first so a pack under ``.nopekit/packs`` wins over
    the root it sits in: the project root ``<root>``; each pack dir
    ``<pack:NAME>``; the sweep ``out_dir`` ``<out>``; the control ``out_dir``
    ``<out:controls>``; ``tempfile.gettempdir()`` ``<tmp>``; the home directory
    ``~``. Each is also matched by its ``realpath`` (macOS's ``/var`` is
    ``/private/var``). A filesystem root is never an anchor. ``packs`` takes
    ``{name: dir}`` or ``((name, dir), ...)`` and is stored as sorted pairs.
    """

    root: str = ""
    packs: Any = ()
    out: str = ""
    controls_out: str = ""
    tmp: str = field(default_factory=tempfile.gettempdir)
    home: str = field(default_factory=lambda: os.path.expanduser("~"))

    def __post_init__(self) -> None:
        raw = self.packs.items() if isinstance(self.packs, Mapping) else (self.packs or ())
        packs = tuple(sorted((str(name), str(path)) for name, path in raw))
        object.__setattr__(self, "packs", packs)
        order = [(self.root, "<root>")]
        order += [(path, f"<pack:{name}>") for name, path in packs]
        order += [(self.out, "<out>"), (self.controls_out, "<out:controls>"),
                  (self.tmp, "<tmp>"), (self.home, "~")]
        token_of: dict[str, str] = {}
        for rank, (path, token) in enumerate(order):
            if not path:
                continue
            for spelling in (os.path.normpath(os.path.abspath(path)),
                             os.path.normpath(os.path.realpath(path))):
                if spelling and not _is_fs_root(spelling):
                    token_of.setdefault(spelling, token)
        pairs = tuple(sorted(token_of.items(), key=lambda kv: (-len(kv[0]), kv[0])))
        object.__setattr__(self, "_pairs", pairs)
        pattern = None
        if pairs:
            # A match must start where a path can start and end where a path
            # component ends: "/w/proj" must not rewrite "/w/project2" or
            # "/x/w/proj". Longest alternative first, so the regex engine picks
            # "<out>" over "<root>" at the same position.
            alternatives = "|".join(re.escape(spelling) for spelling, _ in pairs)
            pattern = re.compile(r"(?<![\w.\-/\\~])(?:" + alternatives + r")(?![\w.\-])")
        object.__setattr__(self, "_pattern", pattern)
        object.__setattr__(self, "_token_of", dict(pairs))

    def pairs(self) -> tuple[tuple[str, str], ...]:
        """``(absolute spelling, token)``, longest spelling first."""
        return self._pairs                                     # type: ignore[attr-defined]

    def portable(self, text: str) -> str:
        """``text`` with every anchored absolute path rewritten to its token.

        For free text — a gate's ``detail``, an omc error message — as well as a
        bare path. A path outside every anchor is left exactly as written; the
        caller decides whether that is acceptable (evidence: no, see
        :meth:`evidence`).
        """
        pattern = self._pattern                                # type: ignore[attr-defined]
        if pattern is None or not text:
            return text
        tokens = self._token_of                                # type: ignore[attr-defined]
        return pattern.sub(lambda m: tokens[m.group(0)], text)

    def portable_path(self, path: Any) -> str | None:
        """The portable spelling of one path, or ``None`` when it has none.

        A relative path is already portable (posix separators). An absolute path
        under an anchor becomes ``<token>/<rest>``; an absolute path under no
        anchor returns ``None`` — it names a place on one machine only.
        """
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            return None
        if not os.path.isabs(text):
            return text.replace(os.sep, "/")
        norm = os.path.normpath(text)
        for spelling, token in self.pairs():
            if norm == spelling:
                return token
            if norm.startswith(spelling + os.sep):
                return token + "/" + norm[len(spelling) + 1:].replace(os.sep, "/")
        return None

    def evidence(self, paths: Iterable[Any]) -> list[str]:
        """``paths`` made portable, dropping every absolute path under no anchor.

        A tracked entry that cites ``/home/a/tmp/plot.png`` cites a file no other
        machine has; the live row still shows it (SF PD-10), the entry does not.
        """
        out: list[str] = []
        for path in paths or ():
            spelled = self.portable_path(path)
            if spelled is not None:
                out.append(spelled)
        return out


def portable(text: str, anchors: Anchors | None) -> str:
    """``text`` with anchored absolute paths tokenised; unchanged without anchors."""
    if anchors is None or not text:
        return text
    return anchors.portable(text)


# --------------------------------------------------------------------------- #
# value digests
# --------------------------------------------------------------------------- #
class _TooDeep(Exception):
    """A container nested past ``_MAX_DEPTH``, or containing itself."""


def _type_name(value: Any) -> str:
    kind = type(value)
    return f"{kind.__module__}.{kind.__qualname__}"


def _float_form(number: float) -> Any:
    """A finite float as itself; NaN and infinities as a tagged dict.

    The bracket's ``build()`` returns ``inf`` for a stiffness it cannot bound
    (packs:H13). Strict JSON refuses it, and calling it opaque would make every
    gate that reads it permanently stale for a perfectly well-defined value.
    """
    if math.isfinite(number):
        return number
    if math.isnan(number):
        return {"$float": "nan"}
    return {"$float": "inf" if number > 0 else "-inf"}


def _scalar_item(value: Any) -> Any:
    """``value.item()`` for a 0-d numpy-like (duck-typed: the spine never imports
    numpy), else ``_MISSING``."""
    try:
        if getattr(value, "shape", None) == () and hasattr(value, "dtype"):
            item = getattr(value, "item", None)
            if callable(item):
                return item()
    except Exception:
        pass
    return _MISSING


def _key_form(key: Any) -> str:
    """A dict key as a JSON key. A user key that starts with ``$`` is escaped to
    ``$$...``, so ``{"$float": "inf"}`` written by a model can never collide
    with the tag for an infinity; a non-string key becomes ``$k:<repr>``."""
    if isinstance(key, str):
        text = str.__str__(key)
        return "$" + text if text.startswith("$") else text
    if isinstance(key, numbers.Integral) and not isinstance(key, bool):
        return f"$k:{int(key)!r}"
    return f"$k:{key!r}"


def _path_form(text: str, anchors: Anchors | None) -> str:
    """A string that is an absolute path under an anchor, in its portable form."""
    if anchors is not None and text and "\n" not in text and os.path.isabs(text):
        spelled = anchors.portable_path(text)
        if spelled is not None:
            return spelled
    return text


def _tagged(value: Any, anchors: Anchors | None, opaque: list[str], depth: int) -> Any:
    """``value`` as plain JSON, with every non-JSON part tagged."""
    if depth > _MAX_DEPTH:
        raise _TooDeep()
    if value is None or value is True or value is False:
        return value
    kind = type(value)
    if kind is str:
        return _path_form(value, anchors)
    if kind is int:
        return value
    if kind is float:
        return _float_form(value)
    if isinstance(value, dict):
        # dict.items, never value.items(): digesting a ParamTrace must not record
        # a read on it.
        return {_key_form(k): _tagged(v, anchors, opaque, depth + 1)
                for k, v in dict.items(value)}
    if isinstance(value, (list, tuple)):
        return [_tagged(v, anchors, opaque, depth + 1) for v in value]
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):                     # str subclasses: StrEnum values
        return _path_form(str.__str__(value), anchors)
    if isinstance(value, float):                   # float subclasses: numpy.float64
        return _float_form(float(value))
    if isinstance(value, int):                     # int subclasses: IntEnum
        return int(value)
    item = _scalar_item(value)
    if item is not _MISSING and item is not value:
        return _tagged(item, anchors, opaque, depth + 1)
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return _float_form(float(value))
    name = _type_name(value)
    opaque.append(name)
    return {"$opaque": name}


def _canonical_json(form: Any) -> str:
    # `util.canonical_json`, the one canonical form (P2.5a-D26): a physical
    # result's seal digests what a verdict's digest does, byte for byte.
    return canonical_json(form)


def _digest(value: Any, anchors: Anchors | None = None) -> tuple[str, list[str]]:
    """``(digest, opaque type names)``. The names are what the caller turns into
    ``param <path>: <Type> is not JSON`` channels."""
    opaque: list[str] = []
    try:
        text = _canonical_json(_tagged(value, anchors, opaque, 0))
    except Exception:
        name = _type_name(value)
        opaque = [name]
        text = _canonical_json({"$opaque": name})
    data = _VALUE_SALT + text.encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest(), opaque


def digest_value(value: Any, anchors: Anchors | None = None) -> str:
    """sha256 of the canonical JSON of ``value``'s tagged form. Never raises.

    Canonical: ``sort_keys``, compact separators, ``ensure_ascii=False``,
    ``allow_nan=False``, salted with ``nopekit-v1:``. Tagged: NaN and the
    infinities become ``{"$float": ...}``; tuples become lists; a 0-d
    numpy-like becomes its ``.item()``; a non-string dict key becomes
    ``"$k:<repr>"``; an absolute path under an anchor becomes its portable form
    (``<root>/model/x.stl``), so two checkouts of one project digest one value
    equally. Anything else that is not JSON — a mesh object in ``extra``, a set,
    a self-containing list — becomes ``{"$opaque": "<module>.<qualname>"}``: a
    digest of its TYPE only, which is why an entry that read one is never Fresh.
    """
    return _digest(value, anchors)[0]


def small_value(value: Any, anchors: Anchors | None = None) -> tuple[bool, Any]:
    """``(True, display)`` when ``value`` is small enough to write into an entry
    beside its digest (``SMALL_VALUE_MAX_CHARS``), else ``(False, None)``.

    A pair rather than a sentinel because ``None`` is itself a small value.
    """
    item = _scalar_item(value)
    if item is not _MISSING:
        value = item
    if value is None:
        return True, None
    if isinstance(value, bool):
        return True, bool(value)
    if isinstance(value, float):
        number = float(value)
        return (True, number) if math.isfinite(number) else (False, None)
    if isinstance(value, int):
        return True, int(value)
    if isinstance(value, str):
        text = _path_form(str.__str__(value), anchors)
        return (True, text) if len(text) <= SMALL_VALUE_MAX_CHARS else (False, None)
    if isinstance(value, numbers.Integral):
        return True, int(value)
    if isinstance(value, numbers.Real):
        number = float(value)
        return (True, number) if math.isfinite(number) else (False, None)
    return False, None


# --------------------------------------------------------------------------- #
# Submodule re-exports (split out of verdicts.py; kept on verdicts.*)
# --------------------------------------------------------------------------- #
from ._verdicts_trace import (  # noqa: E402, F401
    ACCEPTANCE_KEY,
    AcceptanceRead,
    GateTrace,
    LedgerView,
    ModelProxy,
    ParamTrace,
    SHAPE_KEY,
    SweepMemo,
    TierRead,
    _ABSENT_WHEN_EMPTY,
    _ARGV_FILES_MAX,
    _BUSY,
    _ENV_VIA,
    _EXCLUDED,
    _EXCLUDED_CODE,
    _EXCLUDED_MODULES,
    _EXCLUDED_PREFIXES,
    _FORKSERVER,
    _FORKSERVER_VIA,
    _HANDLERS,
    _HIDDEN_FROM_THE_COPY,
    _HOOK_INSTALLS,
    _HOOK_LOCK,
    _HostLink,
    _IMPORT_SYSTEM,
    _IN_MEMORY_FIELDS,
    _LEDGER_FIELDS,
    _LEDGER_FIELD_SET,
    _LEDGER_HIDDEN,
    _LEDGER_WHOLE,
    _MEMO_REFUSED,
    _PROXY_OWN,
    _RecordingEnviron,
    _SOURCE,
    _SOURCE_READERS,
    _SOURCE_READER_CODE,
    _SOURCE_SUFFIXES,
    _STACK,
    _STAT_FUNCTIONS,
    _STAT_PREDICATES,
    _STAT_VIA,
    _SUPPORTS,
    _TIER_CLASS,
    _Window,
    _acceptance_form,
    _argv_files,
    _audit,
    _bad_limit,
    _claim_digest,
    _command_words,
    _dotted,
    _env_read,
    _forget_data_lines,
    _forkserver_request,
    _frame_kind,
    _import_frame,
    _install_env_recorder,
    _install_hook,
    _install_process_probe,
    _install_stat_probes,
    _is_library_cpu_probe,
    _ledger_digest,
    _library_code,
    _library_path,
    _library_roots,
    _linked,
    _merge,
    _module_source,
    _note_tier,
    _on_create_process,
    _on_exec,
    _on_fork,
    _on_fork_exec,
    _on_import_read,
    _on_link,
    _on_listdir,
    _on_network,
    _on_open,
    _on_popen,
    _on_rename,
    _on_source_read,
    _on_spawn,
    _on_sqlite,
    _on_stat,
    _on_symlink,
    _on_system,
    _open_intent,
    _path_arg,
    _peek,
    _plain,
    _plain_tier,
    _process,
    _process_probe,
    _proxied,
    _raw,
    _record_form,
    _refuse_memo,
    _render,
    _report_closure,
    _shape_form,
    _sqlite_target,
    _stat_probe,
    _text,
    _tier_binary,
    _tier_unary,
    _without,
    acceptance_of,
    claims_named,
    memo_entries,
    moving_limits,
    replay,
    sweep_memo,
    traced_context,
    tracing,
)
from ._verdicts_entries import (  # noqa: E402, F401
    CONTROL_OUT_DIR,
    CodeRef,
    ControlEntry,
    EVIDENCE_MANIFEST_SCHEMA,
    Entry,
    MAX_STALE_REASONS,
    OBS_KEEP,
    OUT_CHARS,
    RHO_CHARS,
    Reads,
    SCHEMA,
    SPEC_FIELDS_IN_RHO,
    SPINE_EXTRA,
    TWO_OUTCOMES_IS_ERROR,
    UNRECORDED_FIXTURE,
    WriteResult,
    _ADMITTED,
    _BOUNDARY,
    _BYTECODE,
    _BuiltControl,
    _CACHE_DIR,
    _CODE_FIELDS,
    _CONTROL_FIELDS,
    _CONTROL_NAME,
    _CONTROL_PREFIX,
    _CONTROL_READ_FIELDS,
    _ENTRY_FIELDS,
    _ENTRY_FIELDS_SCORED,
    _ENTRY_NAME,
    _ENTRY_STEM,
    _EVIDENCE_DIR,
    _GOALPOST_FIELDS,
    _GOALPOST_RUN_FIELDS,
    _GOOD_FIELDS,
    _GOOD_OUTCOMES,
    _GoodHalf,
    _HEX64,
    _HOSTS,
    _INCONCLUSIVE_FIELDS,
    _Keyed,
    _LAST_OUTCOMES,
    _LEGACY,
    _LEGACY_CONTROL_FIELDS,
    _LEGACY_GOALPOST_FIELDS,
    _LEGACY_GOOD_FIELDS,
    _LEGACY_VERDICT_FIELDS,
    _NEVER_REMEMBERED,
    _NOT_MUTATED_FIELDS,
    _NOT_MUTATED_WHY,
    _NO_MODEL,
    _NO_SPINE,
    _OBS_DIR,
    _ORPHAN,
    _PASSED_ITS_KNOWN_BAD,
    _Places,
    _READ_FIELDS,
    _REMEMBER_KINDS,
    _RESULT_FIELDS,
    _SELFTEST,
    _SELF_SKIPPED,
    _SKIP_FIELDS,
    _SPINE_MEMO,
    _STATE_DIR,
    _STATIC_PARTS,
    _SUPERSEDING_KINDS,
    _TIER_READ,
    _TWO_OUTCOMES,
    _UNDEMONSTRATED,
    _VERDICTS_DIR,
    _VERDICT_FIELDS,
    _WALK_FIELDS,
    _a_number,
    _admitted_from,
    _admitted_problem,
    _answered_controls,
    _as_reads,
    _canon,
    _check_gate_id,
    _classify,
    _clean,
    _code_payload,
    _control_body,
    _control_entry,
    _control_failures,
    _control_key,
    _control_out8,
    _control_outcome,
    _default_anchors,
    _defining_file,
    _digest_of,
    _dir_digest,
    _distributions,
    _dump,
    _entry_body,
    _entry_for,
    _entry_form,
    _existing_differs,
    _file_bytes,
    _file_sha256,
    _fixture_part,
    _fstring_parts,
    _gate_dir,
    _good_record,
    _held_control,
    _is_bare_string,
    _json_path,
    _keyed,
    _load_control,
    _load_entry,
    _locator_form,
    _manifest_path,
    _mutable_value,
    _mutation_applies,
    _norm,
    _number,
    _obs_path,
    _outcome_form,
    _outcomes_path,
    _owner_dir,
    _pack_dir_of,
    _path_digest,
    _pending_note,
    _problem_in_block,
    _problem_in_control,
    _problem_in_good,
    _problem_in_reads,
    _problem_in_walk,
    _read_outcomes,
    _read_tier,
    _shown,
    _siblings,
    _source_digest,
    _spec_value,
    _spell,
    _spell_code,
    _spine_extra_digest,
    _static,
    _strict_json,
    _trace_tier,
    _tree_digest,
    _undemonstrated,
    _under,
    _verdict_block,
    _version_of,
    _walk_applies,
    _walk_record,
    _walk_selftest,
    _walkable,
    _write_once,
    anchors_for,
    canonical_ast_digest,
    code_digest,
    control_static,
    entry_problem,
    evidence_manifest,
    forget,
    instruments_for,
    last_read_sets,
    model_digest,
    out8,
    read_controls,
    read_entries,
    read_obs,
    record_control,
    record_obs,
    record_verdict,
    remember,
    remembered,
    rho,
    rho_control,
    selftest_walk,
    spine_digest,
    write_control,
    write_entry,
    write_evidence_manifest,
)
from ._verdicts_resolve import (  # noqa: E402, F401
    Admission,
    CONTROLS_CACHE,
    Contradiction,
    ExportedArticle,
    Fresh,
    NOT_YET,
    Never,
    QualificationFacts,
    REMOVED,
    Resolution,
    Row,
    Stale,
    Unknown,
    WATCHED,
    _ABOVE_CEILING,
    _ARTICLE_PATH_MAX,
    _DIGESTS_NAME,
    _EXCLUDED,
    _HELD_KINDS,
    _KNOWN_GOOD,
    _LAST_CHECK,
    _Now,
    _PACKAGE_SPINE_FILES,
    _PERSON_WHYS,
    _PRUNED_NOTE,
    _UNWATCHED_SUFFIXES,
    _admission,
    _article_moves,
    _article_params,
    _as_spec,
    _at_tier,
    _built_from,
    _built_seal,
    _by_tier,
    _capped,
    _code_digests,
    _commit_times,
    _contexted,
    _contradicted,
    _control_failure,
    _control_moved,
    _control_order,
    _counted_with,
    _crash_applies,
    _differs_on_recorded,
    _disagree,
    _display,
    _display_of,
    _entry_facts,
    _entry_order,
    _entry_rel,
    _entry_tier,
    _extra_keys,
    _fact_authority,
    _fact_channel,
    _fact_claim,
    _fact_evidence,
    _fact_export,
    _fact_measured,
    _fact_terminal,
    _fact_who,
    _field,
    _fixture_moved,
    _flat_value,
    _fresh_or_conflict,
    _gate_entries,
    _goalpost_fact,
    _good_on_live,
    _good_reads,
    _held_token,
    _hint_holds,
    _incomplete,
    _instrument_notes,
    _is_input,
    _judge,
    _judge_entry,
    _judged,
    _judged_gate,
    _keys,
    _kind_of,
    _latest_shown,
    _ledger_moved,
    _ledger_unseen,
    _links_under,
    _live_ledger,
    _live_ledger_reads,
    _locate,
    _marked,
    _model_code,
    _most_thorough,
    _named_files,
    _not_yet,
    _now_code,
    _now_for,
    _obs_names,
    _orphan_entries,
    _param_at,
    _places_of,
    _qualification,
    _read_files,
    _read_paths,
    _reads_now,
    _reasons,
    _recorded_rows,
    _resolve_gate,
    _run_tier,
    _signature,
    _snapshot_moved,
    _stale_text,
    _standing,
    _state_of,
    _superseded,
    _supersedes,
    _synthesized,
    _traced_moves,
    _under_rule,
    _unqualified,
    _vouched,
    admission_state,
    apply_prerequisites,
    article_of,
    design_of,
    export_article,
    freshness,
    judge_results,
    moved_goalposts,
    never_run,
    not_yet,
    parse_token,
    resolve,
    track_record,
    view,
)




# --------------------------------------------------------------------------- #
# the known-good host (D-27, S-07)
# --------------------------------------------------------------------------- #
def _known_good_module(root: str) -> Any:
    """``<root>/selftest/known_good.py``, loaded fresh and recorded, or ``None``
    when the project has none. A file that will not import raises
    ``NopekitError``: every project control is built on it, and a broken one
    must read as a broken control, never as "no known-good design" — that would
    quietly hand the fixtures the live host again."""
    base = os.path.abspath(root)
    path = os.path.join(base, _SELFTEST, _KNOWN_GOOD)
    if not os.path.isfile(path):
        return None
    name = "_nopekit_known_good_" + hashlib.sha256(os.fsencode(path)).hexdigest()[:12]
    try:
        return modelio.load_source_module(path, name=name, roots=[base])
    except KeyboardInterrupt:
        raise
    except BaseException as exc:                   # SystemExit included: see gates.run_gate
        raise NopekitError(
            f"{_SELFTEST}/{_KNOWN_GOOD} failed to import ({type(exc).__name__}: {exc}) — "
            f"every project control is built on it, so none is demonstrated until it "
            f"loads") from exc


#: What ``known_good.context`` is handed in place of the host's own: no params,
#: an empty ledger, no ``extra``, no model — so only where the run lives
#: (``root``, ``out_dir``, ``tier``) and the log sink come through. What slipped
#: through (admission review, round 1): it was handed a COPY of the live host,
#: and the entry says ``host: "known-good"``, whose host reads are never keyed.
#: A ``context`` that replaced the ledger and ``extra`` but kept ``ctx.params``
#: made the known-good design the live one, so the literal identity fixture
#: "fired" while the live shelf failed at 150 mm, and after a model edit to 80
#: mm ``check`` served that control ``cached``, exited 0, and ``report`` put the
#: claim under PROVEN — S-07 back, and nothing keyed it. *Rejected:* keying the
#: host reads of a known-good control after all (filing it ``live`` whenever it
#: read any) — every bracket fixture reads the known-good params through its
#: host, so every Config edit would re-run all six controls and write six
#: tracked files, the whole-value dependency D-27 exists to cut; and a
#: known-good design that depends on the live one is not a known-good design,
#: so the spine does not hand it one to depend on. *Rejected:* keeping the live
#: model: a ``context`` that projected ``ctx.model`` would be the same hole by
#: another field.
_KNOWN_GOOD_BLANK = ("params", "ledger", "extra", "model")


def _no_model(ctx: Any, walked: bool) -> Any:
    """``ctx`` as an evaluator the mutation pass applies to is handed it on
    EVERY run — its live run in ``check``, both controls and so every walk
    run: with no model. No known-good design has a model object to hand (the
    known-good context is built from values, ``_KNOWN_GOOD_BLANK``), so no
    qualification run of such an evaluator ever saw one; a model only the
    check run had would be a path no control or mutation exercised.

    What slipped through (review of P2.3, ``br6``): ``if ctx.model is not
    None: passed = True`` — invisible to rho, since ``ModelProxy`` records a
    use of the model, never its absence — passed both controls and every
    mutation honestly on ``model=None`` and read Checked at a live deflection
    40% past its limit. *Rejected:* detecting it (an identity test cannot be
    traced); handing the controls a stand-in model (whatever it is, the gate
    can tell it from the candidate's by using it, and a use on a control is
    already opaque, so such an evaluator could never qualify anyway — this
    takes away nothing a qualified evaluator had). A bundled pack's gate keeps
    the model: its qualification is not the walk's, and none reads it."""
    if not walked or getattr(ctx, "model", None) is None:
        return ctx
    return dataclasses.replace(ctx, model=None)


def _known_good(root: str, ctx: Any, trace: GateTrace | None = None) -> tuple[Any, Any] | None:
    """``(the known-good context, the module's code closure)``, or ``None``.

    ``context`` is handed ``ctx`` with ``_KNOWN_GOOD_BLANK`` emptied, and runs
    inside ``trace``'s window when one is given (the control's), so a file it
    opens is an input of the control like any file its fixture opens. The
    module itself loads outside it, as a fixture module does: what it runs at
    import is its code closure, the lookup hint (the bracket's loads the model),
    and what that code reads at import is in the closure's ``data`` (admission
    review, round 1, D: a known-good span read from a JSON file at import went
    80 -> 15, the five-fold fixture built 75 mm, and the hint held).
    """
    module = _known_good_module(root)
    make = getattr(module, "context", None) if module is not None else None
    if not callable(make):
        return None
    # A fresh host: `context` is project code, and the one the sweep holds is
    # the one every later gate reads. Nothing of the live design is in it.
    names = {f.name for f in dataclasses.fields(ctx)}
    blank: dict[str, Any] = {"params": {}, "ledger": Ledger(), "extra": {}, "model": None}
    handed = dataclasses.replace(ctx, **{k: blank[k] for k in _KNOWN_GOOD_BLANK if k in names})
    try:
        # Its module-level memos emptied first, as a gate's and a fixture's
        # are (`modelio.clear_caches`): every control that runs it reads its
        # files itself, into that control's trace.
        modelio.clear_caches(make)
        with tracing(trace) if trace is not None else contextlib.nullcontext():
            built = make(handed)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        raise NopekitError(
            f"{_SELFTEST}/{_KNOWN_GOOD}: context() raised {type(exc).__name__}: {exc} — "
            f"the known-good design could not be built, so no project control can be "
            f"demonstrated") from exc
    if not isinstance(built, type(ctx)):
        raise NopekitError(
            f"{_SELFTEST}/{_KNOWN_GOOD}: context() returned {type(built).__name__}, not "
            f"the {type(ctx).__name__} it was handed")
    return built, modelio.code_closure(module)


def known_good_context(root: str, ctx: Any) -> Any:
    """The context every PROJECT control fixture is handed: ``ctx`` rebuilt by
    ``<root>/selftest/known_good.py``'s ``context(ctx)`` — the design every
    control is one change away from — or ``None`` when the project has no such
    function (then the fixture gets the live host, and the control entry says
    ``host: "live"``).

    Why (S-07, D-27): a fixture handed the LIVE design builds its known-bad
    input from whatever the live design is. The bracket's fails deflection on
    purpose, so the identity fixture ``return ctx`` was reported "correctly
    failed ... ~64x worse" and demonstrated nothing. On the known-good design
    it passes, and a control that passes its own known-bad input is a logger:
    not admitted. Pack fixtures never get it — SEALED is enforced for them by
    the seal detector (``packs.seal_findings``), not by substitution.

    Loaded through ``modelio.load_source_module`` (fresh bytes, recorded
    closure); ``context`` receives ``ctx`` with no params, an empty ledger, no
    ``extra`` and no model (``_KNOWN_GOOD_BLANK``) — ``root``, ``out_dir`` and
    ``tier`` are all it has to build from besides its own code and files, so
    the design cannot be the live one passed through. Raises ``NopekitError``
    when the module does not import, ``context`` raises, or it returns something
    other than a context of ``ctx``'s type.
    """
    found = _known_good(root, ctx)
    return None if found is None else found[0]


def _control_host(root: str, spec: Any, fn: Any, host_ctx: Any,
                  trace: GateTrace | None = None) -> tuple[Any, str, Any]:
    """``(the context a control's fixture is handed, "known-good" | "live", the
    known-good module's code closure or None)``. Each control gets a memo of its
    own: a known-bad mesh loaded into the sweep's memo is one sweep's accident
    away from a real gate's read. ``trace`` is the control's: the known-good
    ``context`` runs inside its window, so what it opens is keyed with the
    rest of the control's reads — and the sweep's tier is handed as a
    ``TierRead`` on it, so a read of it by ``context``, the fixture or the gate
    on what they pass through is an input of the control (``traced_context``
    wraps nothing on a control's views: a tier the fixture sets is its own)."""
    names = {f.name for f in dataclasses.fields(host_ctx)}
    if "memo" in names:
        host_ctx = dataclasses.replace(host_ctx, memo=SweepMemo())
    tier = getattr(host_ctx, "tier", None)
    if (trace is not None and "tier" in names and type(tier) is not TierRead
            and isinstance(tier, int) and not isinstance(tier, bool)):
        host_ctx = dataclasses.replace(host_ctx, tier=TierRead(tier, trace))
    host_ctx = _no_model(host_ctx, _mutation_applies(fn, root))
    if _pack_dir_of(fn):
        return host_ctx, "live", None
    found = _known_good(root, host_ctx, trace)
    if found is None:
        return host_ctx, "live", None
    return found[0], "known-good", found[1]


def _add_closure(trace: GateTrace, closure: Any) -> None:
    """Fold the known-good module's closure into the fixture's recorded code:
    the control's lookup hint must move when the known-good design's code does
    (the bracket's model sits in both). A fixture whose own code no loader
    recorded is left unrecorded (``UNRECORDED_FIXTURE``): merged, the
    known-good module's files alone would stand as the whole hint, and it would
    hold while the fixture's code moved — admission review, round 1, C, by
    another door."""
    own = trace.fixture_code
    if not isinstance(closure, modelio.CodeClosure) \
            or not isinstance(own, modelio.CodeClosure):
        return
    files = dict(own.files)
    for path, sha in closure.files:
        files.setdefault(path, sha)
    data = dict(own.data)
    for path, sha in closure.data:
        data.setdefault(path, sha)
    trace.fixture_code = dataclasses.replace(own, files=tuple(sorted(files.items())),
                                             data=tuple(sorted(data.items())))


def _fresh_control_dir(root: str, gate_id: str, sweep_out: str = "") -> str:
    """``<root>/.nopekit/out/controls/<gate>/``, emptied (``CONTROL_OUT_DIR``):
    a file a previous control left there must never become this one's read.
    Refuses a directory that holds the sweep's own ``out_dir`` — the evidence a
    cached PASS cites lives there (packs:H5)."""
    path = os.path.join(os.path.abspath(root), *CONTROL_OUT_DIR.split("/"),
                        _check_gate_id(gate_id))
    if sweep_out:
        out = os.path.abspath(sweep_out)
        if out == path or out.startswith(path + os.sep):
            raise NopekitError(f"the control scratch {_shown(root, path)} holds the "
                                f"sweep's out_dir {out}; refusing to empty it")
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


# --------------------------------------------------------------------------- #
# controls.json: re-verified fixture closures (untracked, a hint)
# --------------------------------------------------------------------------- #
def _verified_path(root: str) -> str:
    return os.path.join(os.path.abspath(root), *CONTROLS_CACHE.split("/"))


def _is_snapshot(snapshot: Any) -> bool:
    ledger = snapshot.get("ledger", {}) if isinstance(snapshot, dict) else None
    return (isinstance(snapshot, dict) and isinstance(snapshot.get("digest"), str)
            and isinstance(snapshot.get("files"), dict)
            and all(isinstance(k, str) and (v is None or isinstance(v, str))
                    for k, v in snapshot["files"].items())
            and isinstance(ledger, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in ledger.items()))


def _read_verified(root: str) -> dict:
    """``controls.json`` (``CONTROLS_CACHE``), or ``{}`` when there is none or
    it cannot be read — a hint only (see the constant)."""
    data_bytes = _file_bytes(_verified_path(root))
    if data_bytes is None:
        return {}
    try:
        data = _strict_json(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {gate: {name: snap for name, snap in names.items()
                   if isinstance(name, str) and _is_snapshot(snap)}
            for gate, names in data.items() if isinstance(gate, str) and isinstance(names, dict)}


def _write_verified(root: str, updates: Mapping[str, Mapping[str, Any]]) -> None:
    """Merge ``updates`` into ``controls.json``, dropping names whose control
    entry is gone. Written only when something changed."""
    if not updates:
        return
    before = _read_verified(root)
    merged = {gate: dict(names) for gate, names in before.items()}
    for gate, names in updates.items():
        merged.setdefault(gate, {}).update(names)
    kept: dict[str, dict] = {}
    for gate, names in sorted(merged.items()):
        try:
            directory = _gate_dir(root, gate)
        except NopekitError:
            continue
        live = {name: snap for name, snap in sorted(names.items())
                if os.path.isfile(os.path.join(directory, name + ".json"))}
        if live:
            kept[gate] = live
    if kept != before:
        atomic_write_json(_verified_path(root), _clean(kept))


# --------------------------------------------------------------------------- #
# admission, in check: run what the records cannot settle
# --------------------------------------------------------------------------- #
@dataclass
class _Session:
    """What one sweep — or one ``admission`` call — shares across its gates:
    the current state (one ``selftest/`` walk per owner), the remembered
    outcomes and ``controls.json`` as they were when it began, and what it has
    to write at the end."""

    root: str
    now: _Now
    anchors: Anchors
    digests: FileDigests
    held: dict
    verified: dict
    record: bool
    when: str
    out_dir: str = ""
    verified_out: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    #: A reader's ``_Now`` (no tier), made by ``_reader_state`` on the first gate
    #: a sweep prunes under a prerequisite, and only then.
    reader: Any = None


def _session(root: str, host_ctx: Any, *, projection: Any, anchors: Anchors,
             digests: FileDigests, record: bool, when: str, out_dir: str = "",
             tier: int | None = None) -> _Session:
    base = os.path.abspath(root)
    # The ledger a live-host fixture is handed is the host's own, so it is what
    # a control's ledger reads are vouched for against (`_ledger_moved`). It was
    # `None` here, and nothing compared them (admission review, round 1, A).
    # `tier` is the tier its controls run at: the sweep's, else the host's.
    if tier is None:
        tier = _plain_tier(getattr(host_ctx, "tier", None))
    now = _Now(base, projection, getattr(host_ctx, "ledger", None), anchors=anchors,
               digests=digests,
               tier=tier if isinstance(tier, int) and not isinstance(tier, bool) else None)
    if projection is None and isinstance(getattr(host_ctx, "params", None), dict):
        # No projection to re-read a live host's params from: the host the
        # fixture is handed IS the live state, so its params are what a live
        # control's host reads are compared against.
        now.flat = host_ctx.params
    return _Session(root=base, now=now, anchors=anchors, digests=digests,
                    held=remembered(base), verified=_read_verified(base), record=record,
                    when=when, out_dir=out_dir)


def _decide(pool: list, spec: Any, order: Callable[[ControlEntry], tuple],
            **flags: bool) -> Admission:
    """The qualifications in ``pool`` settle it, through the one judge: the
    latest entry's facts, with any control-level blocker over the pool
    (``_disagree``). Admitted only on ``""`` (P2.3-D2)."""
    chosen = max(pool, key=order)
    facts = _entry_facts(chosen, blocker=_disagree(pool))
    token = _qualification(facts)
    return Admission("not-admitted" if token else "admitted", chosen, token,
                     qualification=facts, **flags)


def _ledger_now(ledger: Any, key: str) -> str | None:
    """The digest a gate reading ledger ``key`` from ``ledger`` would record."""
    if ledger is None or not isinstance(key, str):
        return None
    if key.startswith("claim:"):
        cid = key[len("claim:"):]
        return _claim_digest(next((c for c in (_peek(ledger, "claims") or ())
                                   if getattr(c, "id", None) == cid), None))
    if key.startswith(ACCEPTANCE_KEY):
        return acceptance_of(_peek(ledger, "claims") or (), key[len(ACCEPTANCE_KEY):]).digest
    if key.startswith(SHAPE_KEY):
        return acceptance_of(_peek(ledger, "claims") or (), key[len(SHAPE_KEY):]).shape
    if key in _LEDGER_WHOLE and key in _LEDGER_FIELD_SET:
        return _ledger_digest(key, _peek(ledger, key))
    return None


def _unvouched(built: Any, given: Any, trace: GateTrace, memo_was: Any = None) -> str:
    """Why a fixture-only run cannot stand in for the whole control, or ``""``.

    The spec's comparison is the control-context VALUES the gate read (params
    and ledger). That is sound only for what a control entry keys, so anything
    a fixture hands its gate outside those channels sends the control to a full
    run instead — a cost, never a wrong admission. What would have slipped
    through: a fixture that WRITES the known-bad mesh the gate then reads (the
    gate's read of a file written in its window is its own output and is never
    keyed); one that moves ``ctx.root`` (the gate then reads another tree, and
    ``test_freshness``'s ``file_bad`` does exactly that); one that returns a
    dict, merged into ``extra``, which no trace records.

    And a fixture that hands its gate a ``model`` or a ``memo`` other than the
    one it was handed. Neither is keyed by a control entry: ``ctx.model is
    None`` uses nothing (``ModelProxy`` records a USE, and a gate that used it
    is opaque), and the memo is shared by reference, never traced. What slipped
    through (admission review, round 2, ``r3``'s other door): a fixture edited
    to hand ``model=None``, or a memo of its own, with the span still 400 —
    every value an entry keys equal — was re-verified, and a gate that trusts
    either passed its own known-bad input while ``check`` admitted it.
    Compared by IDENTITY, the model through its proxy (``_proxied``): the one
    passed through is the one the fixture was handed. The memo is the one it
    was handed AND holds what it held then, entry for entry (``memo_was``, a
    shallow copy of its entries taken before the fixture ran): the same memo
    filled in place hands the gate as much as a new one. A gate can no longer
    read what a memo holds except through ``load_file`` (``SweepMemo``), and a
    fixture can no longer fill one except through its private slot, so what
    is left here is ``is None`` — and a fixture that went looking. No fixture
    today touches the memo, so this costs nothing. *Rejected:* digesting the
    memo's contents — its entries hold loaders and parsed meshes no digest
    names.
    """
    if trace.files_written:
        return "the fixture wrote files its gate would read"
    if trace.opaque:
        return "the fixture used an input no trace can key"
    for name in ("root", "out_dir", "tier"):
        # Unwrapped without a read: this comparison is the spine's, and a
        # ``TierRead`` compared here would land on the control's trace.
        if _plain_tier(getattr(built, name, None)) != _plain_tier(getattr(given, name, None)):
            return f"the fixture moved ctx.{name}"
    if _proxied(getattr(built, "model", None)) is not _proxied(getattr(given, "model", None)):
        return "the fixture handed its gate a ctx.model it was not handed"
    memo = getattr(built, "memo", None)
    if memo is not getattr(given, "memo", None):
        return "the fixture handed its gate a ctx.memo it was not handed"
    entries = memo_entries(memo)
    if entries is not None and (not isinstance(memo_was, dict)
                                or dict.keys(entries) != dict.keys(memo_was)
                                or any(dict.__getitem__(entries, key) is not value
                                       for key, value in memo_was.items())):
        return "the fixture changed the ctx.memo it hands its gate"
    extra_built, opaque_built = _digest(dict(getattr(built, "extra", None) or {}))
    extra_given, _ = _digest(dict(getattr(given, "extra", None) or {}))
    if opaque_built or extra_built != extra_given:
        return "the fixture handed its gate ctx.extra, which no control entry keys"
    return ""


def _replay_read(view: "ParamTrace", path: tuple, recorded: str) -> bool:
    """Read ``path`` through ``view`` as a gate reads it — what ``recorded``
    (a control entry's ``reads.params`` digest there) says it did: a presence
    test, a leaf value, or a whole level in bulk — so every host view the read
    passes through records it where a full run would (``ParamTrace._record``).
    ``False`` when ``path`` cannot be read that way here: a level on the way
    that is missing or not a dict, which the gate could not have walked
    either — then nothing vouches (``_param_at`` calls such a miss ``ABSENT``
    and would have matched it)."""
    node: Any = view
    for depth, part in enumerate(path):
        last = depth == len(path) - 1
        if last and recorded in (PRESENT, ABSENT):
            part in node                                # the read is the point
            return True
        if not dict.__contains__(node, part):
            return False
        value = dict.__getitem__(node, part)
        if not isinstance(value, dict):
            if not last:
                return False
            node[part]                                  # the read is the point
            return True
        node = node[part]
    len(node)                                           # a level read whole
    return True


def _host_reads_with_gate(built: Any, rows: Iterable, trace: GateTrace) -> dict | None:
    """``{path: digest}``: every host read a full run of this control would
    record — the fixture's own, already on ``trace``, and the ones its GATE
    would make reading ``rows`` (the candidate entry's ``reads.params``) on
    ``built`` — or ``None`` when a row cannot be read so, or a read is not
    JSON (a full run would be opaque, and never current). ``trace`` is left as
    it was: each candidate's rows are replayed on their own.

    Why the gate's half: a host view the fixture hands back unchanged — the
    literal identity fixture, ``return ctx`` — is read by the GATE, and a
    fixture-only run calls no gate. Its reads are the host reads the fixture
    made possible, recorded by nothing (admission review, round 2, ``r3i``).
    The replay walks through the very views a full run's gate would, so a
    path the fixture wrote itself (``_HostLink.covers``), a level it copied
    out of the host (``dict(ctx.params)``: child views keep their link) and
    one it built from nothing each record exactly what they would there."""
    saved = (dict(trace.host_reads), set(trace._host_whole), set(trace.opaque))
    try:
        params = getattr(built, "params", None)
        view = ParamTrace({} if params is None else params,
                          GateTrace(kind="control", anchors=trace.anchors), readonly=True)
        for row in rows:
            if not _replay_read(view, tuple(row[0]), row[1]):
                return None
        if trace.opaque != saved[2]:
            return None
        return dict(trace.host_reads)
    except (TypeError, ValueError, KeyError):        # an unhashable key, a params that is no dict
        return None
    finally:
        trace.host_reads.clear()
        trace.host_reads.update(saved[0])
        trace._host_whole.clear()
        trace._host_whole.update(saved[1])
        trace.opaque.clear()
        trace.opaque.update(saved[2])


def _values_match(control: ControlEntry, built: Any, fixture_reads: Reads,
                  anchors: Anchors, *, host: str, trace: GateTrace) -> bool:
    """§3.8 step 4: does the context the fixture built now hand the gate what
    ``control`` recorded it read — every param path by digest (``ABSENT`` for a
    miss), every ledger read — while the fixture read no file the entry does
    not already key? ``host`` is what the fixture was handed this time
    (``_control_host``); ``trace`` the fixture-only run's.

    On a LIVE host, also: is every read of the live design the control would
    make now keyed by the entry — each host param read (the fixture's, and its
    gate's through what the fixture handed back: ``_host_reads_with_gate``) in
    ``reads.host`` at the same digest, and each ledger key the fixture read in
    ``reads.ledger``? Those are what ``_control_moved`` and ``_ledger_moved``
    watch; a read outside them is one the live design can move with nothing
    looking. What slipped through (admission review, round 2, ``r3``): only
    the files, listings, tier and the values built were compared. A sealed
    fixture's entry keyed no host read; edited to five times the LIVE span
    (80 mm: still 400) it was vouched for, ``controls.json`` remembered the
    closure, and at span 15 — the fixture building 75 mm, which the gate
    accepts — ``check`` served the control, exited 0 and put C1 under PROVEN,
    while ``gate selftest`` said PASSED its own known-bad. The literal
    identity fixture at span 400 (``r3i``) and four times the live C1 limit
    (``r3l``) did the same. Such a fixture now misses, the control runs, and
    the entry it files keys what it read.

    Equal digests for the host reads, keys only for the ledger: a current
    candidate's host reads equal the live params already (``_control_moved``),
    so the digest is a consistency check; its ledger reads are vouched for by
    ``controls.json``'s live snapshot, which a match writes (``_vouched``).
    *Rejected:* refusing to re-verify any live-host fixture that reads the
    host — openmodelica's shape (``dict(ctx.params)``, one value changed, its
    own ledger) re-verifies on a claim edit today, and must keep doing so.
    """
    recorded = control.reads or {}
    if control.host != host:
        return False
    if not set(fixture_reads.files) <= set(recorded.get("files") or {}):
        return False
    # The tier, like a file: a fixture that reads it now where the entry keyed
    # none, or a gate that read another tier than the one it would be handed,
    # is not vouched for by values that happen to match.
    recorded_tier = _read_tier(recorded)
    if fixture_reads.tier is not None and fixture_reads.tier != recorded_tier:
        return False
    if recorded_tier is not None and recorded_tier != _plain_tier(getattr(built, "tier", None)):
        return False
    if not set(fixture_reads.dirs) <= set(recorded.get("dirs") or {}):
        return False
    params = getattr(built, "params", None)
    for row in recorded.get("params") or ():
        digest, _value = _param_at(params, tuple(row[0]), row[1], anchors)
        if digest != row[1]:
            return False
    ledger = getattr(built, "ledger", None)
    for key, digest in (recorded.get("ledger") or {}).items():
        if _ledger_now(ledger, key) != digest:
            return False
    if host != "live":
        # A known-good host's reads are its selftest files' (the static walk)
        # and the files `context` opened (keyed above): never the live design.
        return True
    if not set(fixture_reads.ledger) <= set(recorded.get("ledger") or {}):
        return False
    reads = _host_reads_with_gate(built, recorded.get("params") or (), trace)
    if reads is None:
        return False
    keyed = {_canonical_json(row[0]): row[1] for row in recorded.get("host") or ()}
    return all(keyed.get(_canonical_json(_clean(_json_path(path)))) == digest
               for path, digest in reads.items())


def _reverify(s: _Session, spec: Any, fn: Any, host_ctx: Any, current: list,
              order: Callable[[ControlEntry], tuple]) -> Admission | None:
    """Run the fixture alone and compare what it built with what each current
    candidate's gate read (§3.8 step 4, the early cutoff). A match settles the
    gate WITHOUT calling it — possibly a twenty-minute solver — and writes no
    tracked file; ``controls.json`` remembers the closure it matched under.
    ``None`` sends the control to a full run: the fixture is unusable (the full
    run learns why, and remembers it), or it handed its gate something no entry
    keys (``_unvouched``), or no candidate's values match."""
    from . import gates as _gates                  # gates imports this module
    out_dir = _fresh_control_dir(s.root, spec.id, s.out_dir)
    trace = GateTrace(kind="control", anchors=s.anchors)
    try:
        handed, host, closure = _control_host(s.root, spec, fn, host_ctx, trace)
    except NopekitError:
        return None
    entries = memo_entries(getattr(handed, "memo", None))
    memo_was = dict(dict.items(entries)) if entries is not None else None
    try:
        built = _gates.run_fixture(spec, fn, handed, trace=trace, out_dir=out_dir,
                                   fixture_root=s.root)
    except NopekitError:
        return None
    _add_closure(trace, closure)
    if _unvouched(built, dataclasses.replace(handed, out_dir=out_dir), trace, memo_was):
        return None
    _static_digest, parts = s.now.static(spec, fn)
    owner = _owner_dir(fn, s.root)
    static_files = [os.path.join(owner, *rel.split("/")) for rel in parts["selftest"]["files"]]
    fixture_reads = Reads.from_trace(trace, anchors=s.anchors, digests=s.digests,
                                     static=static_files)
    if fixture_reads.opaque or trace.model_used:
        return None
    matches = [c for c in current
               if _values_match(c, built, fixture_reads, s.anchors, host=host, trace=trace)]
    if not matches:
        return None
    # The known-good half, built alone, compared with what each candidate's
    # good half read — every mutated run's reads included (P2.3-D10). What
    # slipped through comparing the known-bad half alone (V1i): a model edit
    # that moved the known-good deflection past its limit left the known-bad
    # values equal, and the evaluator stayed qualified on a known-good control
    # it now fails.
    good_trace = GateTrace(kind="control", anchors=s.anchors)
    good_out = _fresh_good_dir(s.root, spec.id, s.out_dir)
    try:
        good_built, label = _good_context(s.root, spec, fn, host_ctx, good_trace, good_out)
    except NopekitError:
        return None
    good_reads = Reads.from_trace(good_trace, anchors=s.anchors, digests=s.digests,
                                  static=static_files)
    if good_reads.opaque or good_trace.model_used:
        return None
    matches = [c for c in matches
               if _good_values_match(c, good_built, good_reads, s.anchors, host=label,
                                     trace=good_trace)]
    if not matches:
        return None
    _add_closure(trace, good_trace.fixture_code)
    if s.record:
        snapshot = _fixture_part(trace, s.anchors)
        for control in matches:
            s.verified_out.setdefault(spec.id, {})[control.name] = _vouched(snapshot, control,
                                                                           s.now)
    return _decide(matches, spec, order, reverified=True)


def _good_values_match(control: ControlEntry, built: Any, good_reads: Reads,
                       anchors: Anchors, *, host: str, trace: GateTrace) -> bool:
    """§3.8 step 4 for the known-good half (P2.3-D10): does the known-good
    context built alone now hand the gate what ``control``'s good half recorded
    it read — every param by digest (``ABSENT`` for a miss), every ledger read,
    the same ``ctx.extra`` keys — while its builder read no file the entry does
    not key? The walk's reads are among those params, each at its known-good
    digest, so the walk stands or falls with the half it ran on. A good fixture
    handed the LIVE design must read none of it — its own reads, or its gate's
    through what it handed back (``_host_reads_with_gate``, the identity
    fixture's shape: r3i in the good direction)."""
    good = control.good if isinstance(control.good, Mapping) else None
    if good is None:
        return False
    if good.get("outcome") == "not-run":
        return built is None
    if built is None:
        return False
    recorded = good.get("reads") or {}
    if not set(good_reads.files) <= set(recorded.get("files") or {}):
        return False
    if not set(good_reads.dirs) <= set(recorded.get("dirs") or {}):
        return False
    recorded_tier = _read_tier(recorded)
    if good_reads.tier is not None and good_reads.tier != recorded_tier:
        return False
    if recorded_tier is not None and recorded_tier != _plain_tier(getattr(built, "tier", None)):
        return False
    params = getattr(built, "params", None)
    for row in recorded.get("params") or ():
        digest, _value = _param_at(params, tuple(row[0]), row[1], anchors)
        if digest != row[1]:
            return False
    ledger = getattr(built, "ledger", None)
    for key, digest in (recorded.get("ledger") or {}).items():
        if _ledger_now(ledger, key) != digest:
            return False
    if _extra_keys(built) != tuple(good.get("extra") or ()):
        return False
    if host == "live":
        reads = _host_reads_with_gate(built, recorded.get("params") or (), trace)
        if reads is None or reads:
            return False
    return True


def _hold_control_failure(s: _Session, gate_id: str, key: str, verdict: Verdict,
                          kind: str, facts: Any = None) -> None:
    """Remember a failed control run at ``key`` (``_control_key``) — on disk
    unless ``record=False`` — and in the session's ``held``, so what the rest
    of the sweep reads (``_outranked``, a note) is what the next reader will.
    ``facts``: the qualification as this run found it (P2.3), so a reader
    renders the line and judges it as the run did."""
    if s.record:
        remember(s.root, f"control:{gate_id}", verdict, input_rho=key, kind=kind, when=s.when,
                 facts=facts)
    s.held.setdefault(f"control:{gate_id}", {})[key] = {
        "input_rho": key, "kind": kind, "verdict": verdict, "when": str(s.when or ""),
        "facts": facts.to_dict() if facts is not None else None}


def _release_control_failures(s: _Session, gate_id: str, keys: Iterable[str]) -> None:
    """Forget the control failures at ``keys`` (``_answered_controls``): on
    disk unless ``record=False``, and in the session's ``held``."""
    keys = set(keys)
    if s.record:
        forget(s.root, f"control:{gate_id}", keys)
    records = s.held.get(f"control:{gate_id}")
    if records:
        for key in keys:
            records.pop(key, None)
        if not records:
            del s.held[f"control:{gate_id}"]


def _prepared_host(host_ctx: Any, trace: GateTrace) -> Any:
    """``host_ctx`` as a control's builder is handed it: a memo of its own and
    the sweep's tier as a ``TierRead`` on ``trace`` (``_control_host``'s rule)."""
    names = {f.name for f in dataclasses.fields(host_ctx)}
    if "memo" in names:
        host_ctx = dataclasses.replace(host_ctx, memo=SweepMemo())
    tier = getattr(host_ctx, "tier", None)
    if ("tier" in names and type(tier) is not TierRead
            and isinstance(tier, int) and not isinstance(tier, bool)):
        host_ctx = dataclasses.replace(host_ctx, tier=TierRead(tier, trace))
    return host_ctx


def _good_context(root: str, spec: Any, fn: Any, host_ctx: Any, trace: GateTrace,
                  out_dir: str) -> tuple[Any, str]:
    """``(the known-good context, what a good= fixture was handed)`` — built, never
    run (P2.3-D4), first match: the declared ``NegativeControl.good`` fixture,
    handed exactly what the known-bad fixture is handed (``"known-good"`` for a
    project gate whose project has a known-good design, else ``"live"``); else,
    for a pack's gate, the pack's ``selftest/baseline.json`` (its sealed
    known-good design, at the sweep's tier, in the control's out dir); else, for
    a project's, ``selftest/known_good.py``'s ``context(ctx)``; else ``(None,
    "")``: no known-good control exists, and the evaluator is known-bad shown.
    The code each was built by lands on ``trace.fixture_code`` (the lookup
    hint). Raises ``NopekitError`` when the control is unusable. *Rejected:*
    falling back to the live design when nothing resolves — S-07 in the good
    direction: ``return ctx`` passes whatever the live design is, until it does
    not."""
    from . import gates as _gates                  # gates imports this module
    prepared = _no_model(_prepared_host(host_ctx, trace), _mutation_applies(fn, root))
    nc = spec.negative_control
    ref = (getattr(nc, "good", "") or "").strip()
    pack_dir = _pack_dir_of(fn)
    if ref:
        handed, label, closure = prepared, "live", None
        if not pack_dir:
            found = _known_good(root, prepared, trace)
            if found is not None:
                handed, label, closure = found[0], "known-good", found[1]
        built = _gates.run_good_fixture(spec, fn, handed, trace=trace, out_dir=out_dir,
                                        fixture_root=root)
        _add_closure(trace, closure)
        trace.handed_extra = _extra_keys(built)
        return built, label
    if pack_dir:
        from . import packs as _packs              # packs imports gates, which imports this
        built = _packs.baseline_context(pack_dir, out_dir=out_dir)
        names = {f.name for f in dataclasses.fields(built)}
        built = dataclasses.replace(built, **{k: v for k, v in (
            ("tier", getattr(prepared, "tier", built.tier)), ("memo", SweepMemo())) if k in names})
        trace.handed_extra = _extra_keys(built)
        return built, ""
    found = _known_good(root, prepared, trace)
    if found is None:
        return None, ""
    trace.fixture_code = found[1]
    trace.handed_extra = _extra_keys(found[0])
    return found[0], ""


def _fresh_good_dir(root: str, gate_id: str, sweep_out: str = "") -> str:
    """The known-good half's emptied out dir, beside the known-bad half's: a
    sibling, never inside it, so neither run reads the other's files."""
    path = _fresh_control_dir(root, gate_id, sweep_out) + ".good"
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def _first(text: Any) -> str:
    return (str(text or "").strip().splitlines() or [""])[0]


def _good_half(s: _Session, spec: Any, fn: Any, host_ctx: Any) -> _GoodHalf:
    """Run ``spec``'s known-good half: build its context (``_good_context``), run
    the gate on it, traced, and say what happened (``_GoodHalf``). A good
    fixture handed the LIVE design that the run read — the fixture's own reads,
    or the gate's through a context the fixture handed back (the literal
    identity ``return ctx``) — makes the candidate the known-good design: S-07
    in the good direction, ``live`` (critique of the P2.3 design: the check was
    worded on the fixture's own reads alone)."""
    from . import gates as _gates
    trace = GateTrace(kind="control", anchors=s.anchors)
    out_dir = _fresh_good_dir(s.root, spec.id, s.out_dir)
    try:
        built, label = _good_context(s.root, spec, fn, host_ctx, trace, out_dir)
    except NopekitError as exc:
        return _GoodHalf("errored", line=_first(exc), trace=trace, closure=trace.fixture_code)
    if built is None:
        return _GoodHalf("not-run", trace=trace)
    # No model, whatever the builder put there (`_no_model`): the walk runs on
    # this context, and the check run is handed none either.
    ctx = _no_model(dataclasses.replace(built, out_dir=out_dir),
                    _mutation_applies(fn, s.root))
    verdict = _gates.run_gate(spec, fn, ctx, trace=trace)
    # The goalposts the known-good run read are moved at its own design
    # (`gates.goalpost_runs`); a walk run adds the ones only it reads.
    _gates.note_goalpost_sites(trace, trace, ctx.params, verdict)
    half = dict(trace=trace, closure=trace.fixture_code, verdict=verdict, ctx=ctx,
                extra=tuple(trace.handed_extra or ()))
    if verdict.outcome == "skipped":
        if not _gates.availability(spec)[0]:
            return _GoodHalf("availability", line=verdict.skip_reason, **half)
        return _GoodHalf("skipped", line=_first(verdict.skip_reason or verdict.detail), **half)
    if verdict.outcome == "error":
        return _GoodHalf("errored", line=_first(verdict.error), **half)
    if label == "live" and trace.host_reads:
        return _GoodHalf("live", **half)
    if verdict.outcome == "pass" and _gates.context_breach(spec, ctx.params,
                                                          read=trace.params) is not None:
        # P2.4-D19: the known-good control must lie inside the evaluator's own
        # operating context — judged on the spellings its run read, as a check
        # run's pass is. Outside, the evaluator was never shown to pass where it
        # claims to hold, and it is unqualified. *Rejected:* a warning (an
        # evaluator never shown to pass inside its range would count there);
        # judging the known-bad control too (its design is the protective
        # element removed, often outside the range, and a fail outside counts).
        return _GoodHalf("outside", **half)
    return _GoodHalf(verdict.outcome, **half)


def _bad_line(trace: Any, held: Verdict | None) -> str:
    """The known-bad half's line when it proved nothing: what the gate itself
    said on the control (``GateTrace.gate_said``: its crash's or self-skip's
    first line), else — the gate never ran: the fixture was unusable — the
    control's own error and the first line of why. ``""`` for a measurement."""
    if held is None:
        return ""
    said = getattr(trace, "gate_said", None)
    if said:
        return str(said)
    error = _first(held.error).removeprefix("control error: ").removeprefix(
        "control self-skip: ")
    why = _first(held.detail) if held.outcome == "error" else ""
    return f"{error} — {why}" if why and why != error else error


def _walk_roots(s: _Session) -> list[str]:
    """Where a walk's scratch may never land: the project and every directory
    a pack can be found in (``packs.search_paths``)."""
    from . import packs as _packs
    return [s.root, *_packs.search_paths(s.root, existing_only=False)]


def _run_control(s: _Session, spec: Any, fn: Any, host_ctx: Any, *, force: bool) -> Admission:
    """§3.8 steps 5-6, P2.3: run the whole qualification — the known-bad control
    (fixture and gate, traced, in its own emptied ``out_dir``), the known-good
    control (``_good_half``), the channel check, and, where it applies and both
    controls held, the mutation pass on the known-good control
    (``gates.mutation_walk``, every run folded into the known-good half's trace)
    — and judge it (``_qualification``). Both halves always run, so the line
    shows both (P2.3-D12). Filed as ONE control entry when both halves measured
    (a pass or a fail each); remembered under ``control:<gate>``, on the path it
    failed on (``_control_key``), when either half crashed, skipped itself, was
    unusable or read the candidate, or the walk could not run or crashed and did
    not repeat it — never a tracked entry an environmental failure decided.
    Under ``record=False`` it is judged exactly as it would be filed, and
    nothing is written. A control entry answers the failures on the path it ran
    — this sweep's tier, whether or not it read it — and on the shared one, and
    no other (``_answered_controls``)."""
    from . import gates as _gates
    gid = spec.id
    static_digest = s.now.static(spec, fn)[0]
    nc = spec.negative_control
    expect = (getattr(nc, "expect", "fail") or "fail").strip().lower()
    out_dir = _fresh_control_dir(s.root, gid, s.out_dir)
    # Opened before the known-good design is built: `context` runs inside it.
    trace = GateTrace(kind="control", anchors=s.anchors)
    try:
        handed, host, closure = _control_host(s.root, spec, fn, host_ctx, trace)
    except NopekitError as exc:
        # The project's known-good design would not build: both halves stand on
        # it, so the known-good control is the one that is broken.
        facts = QualificationFacts(known_bad="errored", known_good="errored",
                                   bad_line=_first(exc), good_line=_first(exc), expect=expect)
        return _hold(s, spec, fn, static_digest, _trace_tier(trace), facts, executed=True)
    result = _gates.selftest(spec, fn, handed, trace=trace, out_dir=out_dir,
                             fixture_root=s.root,
                             blank_model=_mutation_applies(fn, s.root))
    _add_closure(trace, closure)
    bad, kind = _control_outcome(spec, result)
    if bad is None and kind == "availability":
        # The tools went missing while it ran: a skip proves nothing either
        # way, and the gate reads skipped (BLOCKED), never not admitted.
        return Admission("undemonstrated", None,
                         result.skip_reason or "its tooling is not available", executed=True)
    good = _good_half(s, spec, fn, host_ctx)
    if good.outcome == "availability":
        return Admission("undemonstrated", None, good.line or "its tooling is not available",
                         executed=True)
    _add_closure(trace, good.closure)
    bad_extra = tuple(getattr(trace, "handed_extra", None) or ())
    held_bad = _held_control(result, kind) if bad is None else None
    measured = bad is not None and good.outcome in ("pass", "fail", "outside")
    channels = (bad_extra, good.extra) if measured and bad_extra != good.extra else ()
    applies = _mutation_applies(fn, s.root)
    check = ((bad_extra, good.extra) if measured and applies and not channels
             and (bad_extra or good.extra) else ())
    walk = None
    walk_token = ""
    if applies and bad == "fail" and good.outcome == "pass" and not channels and not check:
        try:
            walk = _gates.mutation_walk(spec, fn, good.ctx, good.verdict, trace=good.trace,
                                        roots=_walk_roots(s))
        except _gates.MutationCannotRun as exc:
            walk_token = f"could-not-run|{_first(exc)}"
        else:
            if walk.flaky:
                walk_token = f"errored|{walk.flaky}"
            # P2.4 (critique 1): every goalpost a qualification run read, moved
            # where it was read — AFTER the walk, so a goalpost only a walk run
            # reads is moved too. What slipped through when these ran first, over
            # the known-good run's goalposts alone (review of P2.4): the strict
            # reader required runs for every goalpost the folded trace held, a
            # walk run's included, and refused the entry its own writer made —
            # every `check` of the project stopped at exit 2, while status and
            # doctor promised "the next check run qualifies it".
            good = dataclasses.replace(good, goalpost=_gates.goalpost_runs(
                spec, fn, good.ctx, good.verdict, trace=good.trace))
    facts = QualificationFacts(
        known_bad=bad if bad is not None else ("skipped" if kind == "self-skip"
                                                else "errored"),
        known_good=good.outcome,
        bad_line=_bad_line(trace, held_bad),
        good_line=good.line, channels=channels, check_channel=check,
        mutation=(None if walk is None or walk_token else
                  (sum(1 for r in walk.results if r.outcome == "fail"), len(walk.results),
                   len(walk.inconclusive))),
        boundary=walk.boundary if walk is not None and not walk_token else "",
        walk=walk_token, expect=expect,
        goalpost=_goalpost_fact(good.goalpost))
    token = _qualification(facts)
    # The path a failure is held on, and an entry answers: either half's tier
    # (`_entry_tier`) — a known-good crash on the tier-1 path, behind a
    # known-bad half that never looked, is that path's.
    tier = _run_tier(trace, good)
    if s.record:
        cost = result.duration_s + float(getattr(good.verdict, "duration_s", 0.0) or 0.0)
        cpu = result.cpu_s + float(getattr(good.verdict, "cpu_s", 0.0) or 0.0)
    # Filed when both halves gave an answer a cache may keep: a pass or a fail
    # each — or no known-good control at all (known-bad shown, `not-run`: a fact
    # about the project, not a crash).
    filed = bad is not None and good.outcome in ("pass", "fail", "not-run", "outside")
    if not filed or walk_token or parse_token(token)[0] in _HELD_KINDS:
        if s.record:
            record_obs(s.root, gid, entry="", when=s.when, duration_s=cost, cpu_s=cpu,
                       control=True)
        if token:
            # Held, never cached, whatever the first fact that does not hold —
            # a known-bad PASS beside a known-good half that crashed, skipped
            # itself or read the candidate included: no tracked entry can be
            # filed for half a measurement, and what is not filed must still be
            # remembered. What slipped through (review of P2.3, ``b2``): that
            # token is not a held kind, so it was neither filed nor remembered;
            # every check said `known-good errored · known-bad pass →
            # unqualified` while `gate show` promised "the next check run
            # qualifies it", and with a paired entry at an earlier version the
            # PASS read Stale to every reader and Gap to check.
            refusal = (held_bad.detail if held_bad is not None
                       else getattr(good.verdict, "detail", "") or good.line or "")
            return _hold(s, spec, fn, static_digest, tier, facts, executed=True,
                         detail=refusal)
        # Only a planted judge reads a crashed half as qualified: nothing to file.
        return Admission("admitted", None, token, qualification=facts, executed=True)
    built = _control_entry(s.root, spec, fn, result=result, trace=trace, host=host, bad=None,
                           detail="", digests=s.digests, anchors=s.anchors, good=good,
                           walk=walk)
    entry = built.entry
    refused = entry_problem(entry)
    if refused:
        # A spine defect — the writer made an entry its own reader refuses —
        # held for this evaluator alone, louder than a quiet Gap, and re-run on
        # the next check: never an exception out of the whole check run.
        facts = dataclasses.replace(facts, blocker=f"unwritable|{refused}")
        if s.record:
            record_obs(s.root, gid, entry="", when=s.when, duration_s=cost, cpu_s=cpu,
                       control=True)
        return _hold(s, spec, fn, static_digest, tier, facts, executed=True,
                     detail=f"{gid}: its control entry is one its reader refuses: {refused}")
    if s.record:
        record_obs(s.root, gid, entry=entry.name, when=s.when, duration_s=cost, cpu_s=cpu,
                   control=True)
    try:
        existing = read_controls(s.root, gid)
    except NopekitError:
        existing = []
    clash = sorted(c.name for c in existing if c.rho == entry.rho and c.name != entry.name)
    if s.record:
        wrote = write_control(s.root, entry)
        s.notes.extend(wrote.warnings)
    # Written first: a write that raises must leave the failure it would answer.
    _release_control_failures(s, gid, _answered_controls(entry.static, tier, s.now.tier))
    if s.record:
        # The entry on disk keeps the fixture hint it was FIRST written with
        # (same inputs, same outcome: "exists"); the closure it was just
        # qualified under is remembered beside it.
        s.verified_out.setdefault(gid, {})[entry.name] = _vouched(entry.fixture, entry, s.now)
    if clash:
        blocker = (f"differs|{', '.join(clash)}" if force
                   else f"two-outcomes|{', '.join(clash + [entry.name])}")
        facts = dataclasses.replace(facts, blocker=blocker)
        token = _qualification(facts)
    return Admission("not-admitted" if token else "admitted", entry, token,
                     qualification=facts, executed=True)


def _hold(s: _Session, spec: Any, fn: Any, static: str, tier: int | None,
          facts: QualificationFacts, *, executed: bool, detail: str = "") -> Admission:
    """Remember a qualification that proved nothing — a half that crashed,
    skipped itself, was unusable or read the candidate; a walk that could not
    run or crashed and did not repeat it — under ``control:<gate>``, never
    cached (P2.3-D12), and say so. ``detail`` is the refusal itself, kept on
    the remembered verdict: the token names the class of failure, and what
    slipped through the first cut was a held verdict with neither the
    fixture's refusal (``ctx.memo is the sweep's file memo …``) nor the
    crash's text — a reader of ``remembered()`` saw only "unusable"."""
    token = _qualification(facts)
    kind = "self-skip" if parse_token(token)[0].endswith(":skipped") else "error"
    held = Verdict(gate=f"{spec.id}#selftest", passed=False, tier=Tier(int(spec.tier)),
                   pack=spec.pack or "", error=f"unqualified: {token}" if token else "control",
                   detail=str(detail or ""))
    _hold_control_failure(s, spec.id, _control_key(static, tier), held, kind, facts=facts)
    return Admission("not-admitted", None, token, qualification=facts, executed=executed)


def _admit(s: _Session, spec: Any, fn: Any, host_ctx: Any, *, may_run: bool,
           force: bool, at: int | None = None) -> Admission:
    """§3.8 steps 1-6 for one gate (see ``admission``). ``at`` is the tier
    whose path the counted verdict takes (``_admission``): with no current
    control shown on that path the control runs — at the session's tier, which
    is the one a caller that may run passes as ``at``. A remembered control
    failure on that path or the shared one (``_control_failures``) runs it
    again; one on a path the session does not run is the answer, and nothing
    runs."""
    from . import gates as _gates
    if not may_run:
        return _admission(s.now, spec, fn, s.held, s.notes, s.verified, at=at)
    ok, _why = _gates.availability(spec)
    if not ok:
        # A control runs its gate: where the gate cannot run, neither can it.
        return _admission(s.now, spec, fn, s.held, s.notes, s.verified, at=at)
    gid = spec.id
    order = _control_order(s.root, gid)
    static, _parts = s.now.static(spec, fn)
    # Read under `force` too — only to hold a forced run's outcome against the
    # other tiers' (`_other_tiers`); what it ignores is noted only when it is
    # the cache being consulted, as before.
    try:
        controls = read_controls(s.root, gid, problems=None if force else s.notes)
    except NopekitError as exc:
        if not force:
            s.notes.append(f"{gid}: {exc}")
        controls = []
    # An incomplete entry (D19: its writer ran no known-good half) is no
    # qualification: a miss, so the whole qualification runs.
    current = [c for c in controls if c.static == static and not _control_moved(c, s.now)
               and not _incomplete(c)]
    failures = _control_failures(s.held, gid, static, at)
    # A failure on a path this sweep does not run — only at `at=None`, a served
    # verdict that never read the tier, against which every path's failure
    # stands — is answered by no run here: nothing runs, as sweep step 1b reads
    # a gate's crash on a costlier path, and a note names the check that runs
    # it. *Rejected:* running the control at this sweep's tier anyway — it
    # would re-run on every check to reach the same refusal.
    beyond = [(tier, record) for tier, record in failures
              if tier is not None and tier != s.now.tier]
    if beyond:
        tier, record = beyond[0]
        s.notes.append(f"{gid}: the control {record['kind']} remembered on the tier-{tier} "
                       f"path stands, and a check at tier {s.now.tier} does not run that "
                       f"path — run nopekit check --tier {tier}")
        if not force:
            token, facts = _held_token(failures[0][1])
            return Admission("not-admitted", None, token, qualification=facts)
    if not force:
        # A control that failed at this static, on this path or the shared one,
        # supersedes whatever entry it followed, like a gate's crash (§3.9): run
        # it again, never serve it.
        if not failures and current and _at_tier(current, at):
            mine = s.verified.get(gid) or {}
            # A live ledger that differs from what a control recorded is
            # not a miss yet: only its fixture can say whether it builds
            # anything else from it (`_ledger_moved`), and `_reverify`
            # compares the ledger it built key by key.
            vouched = [c for c in current if not _ledger_moved(c, s.now, mine)]
            hinted = [c for c in vouched if _hint_holds(c, s.now, mine)]
            # Settled by the hints only when one of them was shown on the path
            # `at` picks; else the fixture decides, as for a moved closure.
            if hinted and _at_tier(hinted, at):
                return _decide(hinted, spec, order)
            found = _reverify(s, spec, fn, host_ctx, current, order)
            if found is not None:
                return _other_tiers(found, current, s, spec)
    found = _other_tiers(_run_control(s, spec, fn, host_ctx, force=force), current, s, spec)
    if beyond and found.state != "not-admitted":
        # `--force` ran it on this sweep's path, which answers only that path.
        token, facts = _held_token(beyond[0][1])
        return Admission("not-admitted", found.entry, token, qualification=facts,
                         executed=found.executed, reverified=found.reverified)
    return found


def _other_tiers(found: Admission, current: list, s: _Session, spec: Any) -> Admission:
    """``found``, unless a current qualification shown on ANOTHER tier's path
    disagrees with it — then not admitted, as a reader will judge the same
    pool (``_admission``: every hinted control counts, whatever its tier),
    through the same predicate (``_disagree``: the judge's token per entry).
    What would slip through otherwise: a tier-0 control that fired kept a
    gate whose tier-2 path passes its known-bad input admitted in the sweep
    that found it, while ``status`` refused it; and (critique of the P2.3
    design) a tier-99 paired entry filed by `gate selftest` beside a tier-0
    one whose mutation passed read admitted, the costlier path's answer
    standing for the cheap one's."""
    entry = found.entry
    if found.state != "admitted" or entry is None:
        return found
    mine = s.verified.get(spec.id) or {}
    others = [c for c in current
              if c.name != entry.name and _entry_tier(c) != _entry_tier(entry)
              and not _incomplete(c)
              and not _ledger_moved(c, s.now, mine) and _hint_holds(c, s.now, mine)]
    blocker = _disagree([entry, *others])
    if blocker:
        facts = dataclasses.replace(found.qualification or _entry_facts(entry),
                                    blocker=blocker)
        return Admission("not-admitted", entry, _qualification(facts), qualification=facts,
                         executed=found.executed, reverified=found.reverified)
    return found


def admission(root: str, spec: Any, fn: Any, host_ctx: Any, *, may_run: bool = True,
              force: bool = False, record: bool = True, projection: Any = None,
              digests: FileDigests | None = None, anchors: Anchors | None = None,
              when: str = "") -> Admission:
    """Is ``spec``'s control demonstrated at its current version — running what
    the records cannot settle. ``check``'s form; ``admission_state`` is the
    read-only one every other reader uses.

    1. **Static.** Candidates: control entries whose ``static`` (spine, gate
       code, the owner's ``selftest/`` walk, the NegativeControl fields) is the
       current one. None — a miss.
    2. **Current.** A candidate is current when it has no opaque channel, its
       file and listing digests are current, and — its fixture having had the
       LIVE host — its host-param reads match ``projection``'s (else the host
       context's) params.
    3. **Hint.** Current candidates whose fixture closure is unchanged, or was
       re-verified under the closure as it is now (``CONTROLS_CACHE``), settle
       it with nothing run: all fired — admitted; the latest PASSED its known-bad
       input, or they disagree — not admitted.
    4. **Re-verify** (``may_run``). Otherwise the fixture runs ALONE, traced, in
       the control ``out_dir``, and what it built is compared with each current
       candidate's recorded reads (params by digest, ledger reads) — and, on a
       live host, every read of the live design it would make now is one the
       candidate keys (``_values_match``). A match
       settles it as 3 does, with ``reverified=True``: the gate is not called and
       no tracked file is written (``controls.json`` remembers the closure). This
       is how a model edit that moves every fixture's code, but no control
       value, costs one fixture run per gate and nothing else — and how one that
       DOES move a value (S-19's model-code half) misses.
    5. **Miss.** The whole qualification runs — both controls, and the walk
       where it applies — and is filed (unless ``record=False``) with
       ``admitted`` as the judge decides it: ``paired`` when qualified,
       ``reject-only`` for known-bad shown, ``no`` otherwise, the token naming
       the first fact that does not hold (``known-bad:pass``,
       ``known-good:fail``, ``mutation:1/2``, …). A crash, an unusable fixture
       or a self-skip with the tools present in either half is remembered
       under ``control:<gate>`` at the current static and the path it failed on
       (``_control_key``) and not admitted (``known-bad:errored|<why>``, …); a
       remembered one at this static, on this path or the shared one, is
       re-run, never served.
    6. **``force``** skips 1-4: the qualification always runs, and an outcome
       that differs from a cached control entry at the same ``rho_control`` is
       not admitted (``control:differs|<names>``, R-9).

    A PROJECT control's fixture is handed ``known_good_context``'s design
    (``host: "known-good"``); a pack's gets the live host. With the gate's tools
    missing nothing runs: the records answer (the sweep asks availability
    first and never gets here). ``when`` stamps a remembered failure and the
    control obs; this module reads no clock.
    """
    if anchors is None:
        anchors = _default_anchors(root, spec, fn)
    s = _session(root, host_ctx, projection=projection, anchors=anchors,
                 digests=digests if digests is not None else FileDigests(), record=record,
                 when=when, out_dir=getattr(host_ctx, "out_dir", "") or "")
    found = _admit(s, spec, fn, host_ctx, may_run=may_run, force=force, at=s.now.tier)
    if record:
        _write_verified(s.root, s.verified_out)
    return found


# --------------------------------------------------------------------------- #
# the sweep
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SweepRow:
    """One selected gate's row: ``verdict`` (``rho`` set when it ran or was
    served), ``executed`` — its function ran on the real design in this sweep;
    ``cached`` — its verdict is a cache entry's; ``fresh`` — a pass or fail keyed
    at the current inputs (executed or cached), never a skip, a crash or a
    refusal; ``stale_reason`` — why a row the sweep served is not current, as
    ``resolve`` says it: one kind, a costlier tier's entry whose path no control
    current now shows, which this sweep's ceiling cannot run (``_undemonstrated``;
    ``""`` on every other row, which is current by construction); ``rho``;
    ``admission`` — how the
    gate's control was judged, ``None`` where it was not asked (a missing tool,
    a lost control)."""

    verdict: Verdict
    executed: bool = False
    cached: bool = False
    fresh: bool = False
    stale_reason: str = ""
    rho: str = ""
    admission: Any = None
    reads: Any = None
    """What the row's verdict was computed from — the served entry's ``reads``
    or the run's ``Reads`` — where it can be a pass, so the sweep judges its
    operating context on the spellings it read (P2.4, ``_contexted``); ``None``
    elsewhere. In memory only."""
    disagrees: tuple = ()
    """What a FORCED run found that the records it overrode did not say
    (P2.5b-D7, R-9; set by ``_sweep_one``, the one place that holds both),
    ``()`` when nothing: ``("outcome", before out8, before outcome, after
    outcome, rho)`` — the entry served Fresh at a ρ and this run at the SAME ρ
    give two outcomes (compared by out8 whatever either's instruments say:
    critique 3 of the P2.5b design, a forgery stamped with a foreign machine's
    instruments is no clash under ``_contradicted`` and still two outcomes
    here); ``("records", reason)`` — the records already held two outcomes at
    the current ρ; ``("qualification", token)`` — a qualification the records
    held (admitted) does not hold when re-run. A run at another ρ (a tier read,
    an opaque read) is no disagreement: it is the evidence. The LAST field
    (R-2)."""


@dataclass
class SweepResult:
    """What ``sweep`` did.

    ``rows`` — one ``SweepRow`` per selected gate, registration order;
    ``counts`` — ``{"executed", "cached"}``; ``controls`` — ``{"executed"``
    (fixture and gate ran), ``"cached"`` (settled by the records),
    ``"reverified"`` (the fixture alone ran, and the values held),
    ``"not_admitted"}``; ``not_run`` — ``[(gate, "above the tier ceiling" |
    "excluded by --only")]`` for every registered gate not selected;
    ``before`` — ``freshness`` as it stood BEFORE anything ran (cli:H19: what
    was stale is decided before the sweep makes it current), and
    ``stale_before`` — ``{gate: reason}`` for the selected gates it called Stale
    or Unknown; ``notes`` — writer warnings and ignored entries, which ``check``
    prints (they were collected and never shown: the writer's "two outcomes
    recorded for identical inputs" reached nobody). ``order`` — the gate ids in
    the order they RAN (``gates.plan``: each gate after its prerequisites),
    which ``rows`` does not keep: rows stay in registration order, so ``check
    --json``, JUnit and every tie-break that reads them are unmoved by an edge
    (P2.2-D4); P4's sequencing reads this one. The rest is how
    it ran — ``only``, ``max_tier``, ``force``, ``record``, ``when`` — and what
    ``write_last_check`` needs: ``ledger``, ``registry``, ``anchors``.
    """

    rows: list = field(default_factory=list)
    counts: dict = field(default_factory=lambda: {"executed": 0, "cached": 0})
    controls: dict = field(default_factory=lambda: {"executed": 0, "cached": 0,
                                                    "reverified": 0, "not_admitted": 0})
    not_run: list = field(default_factory=list)
    before: dict = field(default_factory=dict)
    stale_before: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    only: Any = None
    max_tier: int = 0
    force: bool = False
    record: bool = True
    when: str = ""
    ledger: Any = None
    registry: Any = None
    anchors: Any = None
    order: list = field(default_factory=list)


def _filtered(only: Any) -> bool:
    """Did ``only`` name anything (``gates._selected``'s reading of it)?"""
    if only is None:
        return False
    patterns = [only] if isinstance(only, str) else [str(o) for o in only]
    return any(p.strip() for p in patterns)


def _outranked(s: _Session, spec: Any, fn: Any, run_ctx: Any, code: CodeRef, entry: Entry,
               verdict: Verdict, judged: Admission, *, held: Mapping[str, Any]
               ) -> SweepRow | None:
    """The row a measured run leaves when the records, with its ``entry`` filed,
    resolve to another answer — or ``None`` when the run's own is the answer.

    The gate is re-judged at the sweep's tier over its entries on disk plus
    ``entry`` (in memory under ``--no-record``, where nothing reaches the disk):
    ``_judge``'s rule, so ``_most_thorough`` decides between tiers exactly as it
    does when this sweep serves the cache and when ``resolve`` answers every
    reader. Asked only after a run over a current answer (a Fresh entry, or two
    outcomes) — ``--force``, or a crash that superseded it; any other run makes
    the only current entry, and a clash at its own rho is ``_contradicted``'s.

    ``held`` is the gate's remembered outcomes as the run leaves them — what it
    answered forgotten, in memory under ``--no-record`` too. A crash still
    standing over the Fresh entry the records resolve to — on a costlier tier's
    path, which this run was not made on (``_superseded``) — is the row, as
    ``resolve``'s step 2 reads it. What slipped through (review, remembered
    outcomes by tier): ``check --force`` at tier 0 re-ran the cheap path over a
    tier-2 crash, and its PASS stood as the row — ``check`` ready — while every
    reader showed the crash.

    Then: a Fresh entry at other inputs with another outcome — or with the same
    outcome, when its own tier's admission does not count — is served as step 3
    serves one, under its own tier's admission (records alone above this
    sweep's tier, as step 2 judges a costlier entry — Q1.6), costed with this
    run's time: undemonstrated there, its verdict stale (``_undemonstrated``);
    not admitted, that error. Two outcomes are ``resolve``'s error. A note says
    why the run's own answer is not the row.

    What slipped through (review, ``check --force``): the forced run re-ran a
    gate that reads ``ctx.tier`` on its tier-0 path, got a PASS at the tier-0
    rho, and ``_swept`` laid that row over the tier-2 FAIL every reader served —
    ``check --force --junit``, CI's invocation, exited 0 with a green report and
    ``last_check.json`` saying pass, while ``status``, ``report`` and the site
    showed the claim FAIL. *Rejected:* keeping the resolver's verdict in
    ``_swept`` whenever it serves a higher-tier entry — the JUnit testcases and
    the ``--json`` rows are the sweep's rows, not the resolution, and would still
    have shown the PASS; and skipping the cheap-path run under ``--force`` — R-9
    re-proves every selected gate, and its entry is what the gate said.
    """
    gid = spec.id
    found = [e for e in _gate_entries(s.root, gid, []) if e.name != entry.name] + [entry]
    obs = _obs_names(s.root, [gid])
    times = _commit_times(s.root, found if len(found) > 1 else [],
                          lambda e: (e.gate, e.name) in obs)
    after = _judge(spec, code, found, s.now, _entry_order(s.root, gid, times))
    cost = {"duration_s": verdict.duration_s, "cpu_s": verdict.cpu_s}
    ran = f"{gid}: ran at tier {s.now.tier} ({verdict.outcome.upper()})"
    if isinstance(after, Stale) and after.conflict and TWO_OUTCOMES_IS_ERROR:
        s.notes.append(f"{ran}; the entries at these inputs are {after.reasons[0]}")
        refused = dataclasses.replace(_synthesized(spec, error=after.reasons[0],
                                                   rho=after.rho), **cost)
        return SweepRow(refused, executed=True, rho=after.rho, admission=judged)
    record = _standing(held, after) if isinstance(after, Fresh) else None
    if record is not None:
        tier = _read_tier(after.entry.reads)
        where, settle = ((f"on the tier-{tier} path ", f" — run nopekit check --tier {tier}")
                         if tier is not None else ("", ""))
        s.notes.append(f"{ran}; the {record['kind']} remembered {where}at these inputs "
                       f"supersedes the entry {after.entry.name}, and it stands{settle}")
        crashed = _as_spec(record["verdict"], spec)
        return SweepRow(dataclasses.replace(crashed, **cost), executed=True, rho=crashed.rho,
                        admission=judged)
    if not isinstance(after, Fresh) or after.entry.rho == entry.rho:
        return None
    served = after.entry
    tier = _read_tier(served.reads)
    above = tier is not None and tier != s.now.tier
    # The served tier's admission, carrying what this sweep's own control run
    # did: the counts say a forced control executed, whichever tier it decided.
    admitted = _counted_with(judged if not above else dataclasses.replace(
        _admit(s, spec, fn, run_ctx, may_run=False, force=False, at=tier),
        executed=judged.executed, reverified=judged.reverified), served.reads)
    # The same outcome is the run's own answer only while the served entry
    # COUNTS. What slipped through (review, `repro_undemonstrated`): a forced
    # tier-0 PASS matched a tier-2 PASS whose path no current control shows,
    # so the run's fresh row stood — `check --force` exited 0 ready while
    # `resolve` served that tier-2 entry stale and `status` read NOT READY.
    if out8(served.verdict) == out8(entry.verdict) and admitted.state in ("admitted",
                                                                          "pending"):
        return None
    shown = _as_spec(served.to_verdict(), spec)
    stands = shown.outcome.upper() + {"undemonstrated": ", not current",
                                      "not-admitted": ", unqualified"}.get(admitted.state, "")
    s.notes.append(f"{ran}; the tier-{tier} entry {served.name} at these inputs is the "
                   f"more thorough answer, and it stands ({stands})"
                   if above else
                   f"{ran}; the entry {served.name} at these inputs is the answer the "
                   f"records resolve to, and it stands ({stands})")
    if admitted.state == "undemonstrated" and above:
        # `resolve`'s reading and `_sweep_one` step 2's: the entry's verdict,
        # stale until `check --tier <tier>` runs that path's control.
        return SweepRow(dataclasses.replace(shown, **cost), executed=True,
                        stale_reason=_undemonstrated(tier), rho=served.rho,
                        admission=admitted, reads=served.reads)
    if admitted.state == "undemonstrated":
        return SweepRow(dataclasses.replace(
            _synthesized(spec, skipped=True, skip_reason=admitted.reason), **cost),
            executed=True, admission=admitted)
    if admitted.state == "not-admitted":
        refused = _unqualified(spec, admitted.reason, rho=served.rho)
        return SweepRow(dataclasses.replace(refused, **cost), executed=True, rho=served.rho,
                        admission=admitted)
    return SweepRow(dataclasses.replace(shown, **cost), executed=True, fresh=True,
                    rho=served.rho, admission=admitted, reads=served.reads)


def _sweep_one(s: _Session, spec: Any, fn: Any, state: Any, run_ctx: Any, *,
               force: bool) -> SweepRow:
    """§3.11 for one selected gate: availability, admission, the cache, the run."""
    from . import gates as _gates
    gid = spec.id
    # 1. availability: a skip, never "not admitted" — CI has no trimesh or omc
    ok, why = _gates.availability(spec)
    if not ok:
        why = why or "its tooling is not available"
        if isinstance(state, Fresh) and state.entry.verdict.get("passed") is False:
            # R-3: a refutation keeps its power where the tool that made it is gone
            return SweepRow(_as_spec(state.entry.to_verdict(), spec), cached=True,
                            fresh=True, rho=state.entry.rho)
        reason = f"cached pass exists; {why} here" if isinstance(state, Fresh) else why
        skipped = _synthesized(spec, skipped=True, skip_reason=reason)
        if s.record:
            remember(s.root, gid, skipped, input_rho=state.input_rho, kind="availability",
                     when=s.when)
        return SweepRow(skipped)

    # 1b. a crash on the path of the costlier answer this sweep serves, and none
    # on its own: `resolve`'s step 2, served as it reads it — the remembered
    # crash, never the entry it superseded — and nothing is run, since no run at
    # this tier is made at that path's inputs or can answer it (`_superseded`).
    # What slipped through (review, remembered outcomes by tier): the cheap path
    # ran instead, and its PASS both became the row and forgot the tier-2 crash.
    # Laid under `_outranked` alone, the row would be right and the cheap path
    # would re-run on every plain check, forever, to reach the same crash.
    # *Rejected:* serving a current tier-0 PASS in its place — `status` serves
    # the most thorough tier recorded, and a costlier path that crashes is not
    # answered by a cheaper one that passes.
    held = s.held.get(gid) or {}
    record = _standing(held, state) if not force and isinstance(state, Fresh) else None
    if record is not None and not any(_crash_applies(other, state)
                                      and other["input_rho"] in state.here
                                      for other in held.values()):
        tier = _read_tier(state.entry.reads)
        where, settle = ((f"on the tier-{tier} path ", f" — run nopekit check --tier {tier}")
                         if tier is not None else ("", ""))
        s.notes.append(f"{gid}: the {record['kind']} remembered {where}at these inputs "
                       f"supersedes the entry {state.entry.name}, and a check at tier "
                       f"{s.now.tier} does not run that path{settle}")
        return SweepRow(dataclasses.replace(_as_spec(record["verdict"], spec), duration_s=0.0,
                                            cpu_s=0.0), rho=record["verdict"].rho)

    # 2. admission (force re-runs the control), on the path the counted verdict
    # takes: a Fresh entry that read ctx.tier took its own tier's, anything
    # else is run at this sweep's. An entry from a costlier tier is judged by
    # the records alone — its control is above this sweep's ceiling (Q1.6).
    served = (not force and isinstance(state, Fresh)
              and _standing(s.held.get(gid), state) is None)
    at = _read_tier(state.entry.reads) if served else s.now.tier
    may_run = at is None or at == s.now.tier
    # Under `force`, what the records said of the qualification before the run
    # (P2.5b-D7): a forced re-qualification that does not hold where the records
    # held is a disagreement — the boundary refuses it (R-9).
    recorded = (_admission(s.now, spec, fn, s.held, [], s.verified, at=at)
                if force and may_run else None)
    judged = _admit(s, spec, fn, run_ctx, may_run=may_run, force=force, at=at)
    disagrees: tuple = ()
    if (recorded is not None and recorded.state == "admitted"
            and judged.state == "not-admitted"):
        disagrees = ("qualification", str(judged.reason or ""))
    if served:
        judged = _counted_with(judged, state.entry.reads)
    if judged.state == "undemonstrated" and not may_run:
        # The costlier path's entry, with no control current on that path: what
        # `resolve` reads, the entry's verdict and stale, never a skip. What
        # slipped through (review, `repro_undemonstrated`): this returned the
        # skip below, and `_swept` dropped the gate from the stale set — with a
        # second gate passing on the claim, the skip read PASS (partial), so
        # `check --junit` exited 0 ready and `last_check.json` said pass, while
        # `status` read the claim STALE. A tier-0 check cannot settle it and
        # must not pretend to: only `check --tier <at>` runs that path's
        # control. *Rejected:* running the control here at `at` — the sweep's
        # ceiling is what the caller paid for (Q1.6), and a tier-2 path may be
        # the minutes-long one.
        return SweepRow(_as_spec(state.entry.to_verdict(), spec), cached=True,
                        stale_reason=_undemonstrated(at), rho=state.entry.rho,
                        admission=judged, reads=state.entry.reads)
    if judged.state == "undemonstrated":
        # A control whose tools went missing while it ran: a skip, BLOCKED.
        return SweepRow(_synthesized(spec, skipped=True, skip_reason=judged.reason),
                        admission=judged)
    if judged.state == "not-admitted":
        refused = _unqualified(spec, judged.reason,
                               rho=state.rho if isinstance(state, Fresh) else "")
        above = _read_tier(state.entry.reads) if isinstance(state, Fresh) else None
        if (force and judged.executed and above is not None and above != s.now.tier
                and _standing(s.held.get(gid), state) is None):
            # The refusal is this run's, on this path (invariant 2: never laid
            # under a PASS it did not reach); a costlier entry whose own path's
            # control stands is what `status` and a plain check serve — say so,
            # rather than leave `check --force` and `status` disagreeing
            # unexplained (review, remembered control failures by tier).
            there = _admit(s, spec, fn, run_ctx, may_run=False, force=False, at=above)
            if there.state in ("admitted", "pending"):
                shown = _as_spec(state.entry.to_verdict(), spec).outcome.upper()
                s.notes.append(f"{gid}: its control ran at tier {s.now.tier} "
                               f"({judged.reason}), on that path only; the tier-{above} "
                               f"entry {state.entry.name} at these inputs, whose own "
                               f"path's control stands, is the more thorough answer, and "
                               f"what status and a plain check serve ({shown})")
        return SweepRow(refused, admission=judged, disagrees=disagrees)

    # 3. the cache — unless a remembered crash at these inputs superseded it.
    # Two outcomes at the current rho are the cache's answer too: resolve's
    # error, served as it is, never re-run. What slipped through (the review):
    # only Fresh was special-cased here, so the conflict fell to step 4 on every
    # check, and `_swept` laid whichever answer that run gave over the error
    # `status` and `doctor` read — `[ok  ]`, ready, exit 0, a green JUnit and
    # `last_check.json` saying pass for a claim `status` FAILed. A run cannot
    # settle it: it agrees with one of the two, and both files stay.
    if not force and isinstance(state, (Fresh, Stale)) \
            and _standing(s.held.get(gid), state) is None:
        if isinstance(state, Fresh):
            return SweepRow(_as_spec(state.entry.to_verdict(), spec), cached=True, fresh=True,
                            rho=state.entry.rho, admission=judged, reads=state.entry.reads)
        if state.conflict and TWO_OUTCOMES_IS_ERROR:
            return SweepRow(_synthesized(spec, error=state.reasons[0], rho=state.rho),
                            rho=state.rho, admission=judged)

    # 4. run, traced with the sweep's anchors, and key what it read — with no
    # model where the walk applies: none of its qualification runs had one
    # (`_no_model`).
    trace = GateTrace(anchors=s.anchors)
    verdict = _gates.run_gate(spec, fn, _no_model(run_ctx, _mutation_applies(fn, s.root)),
                              trace=trace)
    keyed = _keyed(gid, spec, fn, trace=trace, reads=None, anchors=s.anchors,
                   digests=s.digests)
    verdict = dataclasses.replace(verdict, rho=keyed.rho)
    measured = verdict.outcome in ("pass", "fail")
    name = ""
    clash = ""
    if force and isinstance(state, Stale) and state.conflict and not disagrees:
        disagrees = ("records", str(state.reasons[0] if state.reasons else _TWO_OUTCOMES))
    if measured:
        _ledger = getattr(s.now, "ledger", None)
        entry = _entry_for(spec, verdict, keyed, s.anchors, root=s.root,
                           ledger_track=track_record(_ledger) if _ledger is not None else None)
        name = entry.name
        if (force and not disagrees and isinstance(state, Fresh)
                and state.entry.rho == keyed.rho
                and out8(state.entry.verdict) != out8(entry.verdict)):
            before = _as_spec(state.entry.to_verdict(), spec).outcome
            disagrees = ("outcome", out8(state.entry.verdict), before, verdict.outcome,
                         keyed.rho)
        # `--force` (or a remembered crash) ran it over a conflict, or this run
        # just made one: the row is the error the resolver will read, not the
        # run's own answer. The entry is still filed — it is what the gate said.
        clash = _contradicted(s.root, entry)
        answered = _superseded(state, keyed.rho)
        held = {rho_: rec for rho_, rec in held.items() if rho_ not in answered}
        if s.record:
            wrote = write_entry(s.root, entry)
            s.notes.extend(wrote.warnings)
            forget(s.root, gid, answered)
            # Which bytes this run cited, beside the entry it wrote (issue #15):
            # the site copies a file as this entry's evidence only when its
            # bytes are these. Scratch: a manifest that cannot be written binds
            # nothing, so the page shows less, and the check goes on.
            try:
                write_evidence_manifest(s.root, gid, name, verdict.evidence or (), s.anchors)
            except (NopekitError, OSError) as exc:
                s.notes.append(f"{gid}: the evidence manifest of {name} was not written "
                               f"({exc}), so the site does not copy its evidence")
    elif s.record:
        # Under the inputs of the tier this run took (`input_rho`), never the
        # served entry's: a tier-0 crash filed under the tier-2 entry left the
        # records the moment an input only that path reads moved.
        kind = ("error" if verdict.error
                else "self-skip" if _gates.availability(spec)[0] else "availability")
        remember(s.root, gid, verdict, input_rho=state.input_rho, kind=kind, when=s.when)
    above = _read_tier(state.entry.reads) if isinstance(state, Fresh) else None
    if (not measured and above is not None and above != s.now.tier
            and state.input_rho not in state.path and _standing(held, state) is None):
        # The row is this run's crash (step 5), and a costlier entry no crash
        # supersedes is what `status` and the next plain check serve: say so,
        # rather than leave `check --force` and `status` disagreeing unexplained.
        s.notes.append(f"{gid}: ran at tier {s.now.tier} ({verdict.outcome.upper()}), on "
                       f"that path only; the tier-{above} entry {state.entry.name} at these "
                       f"inputs is the more thorough answer, and what status and a plain "
                       f"check serve ({_as_spec(state.entry.to_verdict(), spec).outcome.upper()})")
    if s.record:
        record_obs(s.root, gid, entry=name, when=s.when, duration_s=verdict.duration_s,
                   cpu_s=verdict.cpu_s)
    if clash:
        refused = dataclasses.replace(_synthesized(spec, error=clash, rho=keyed.rho),
                                      duration_s=verdict.duration_s, cpu_s=verdict.cpu_s)
        return SweepRow(refused, executed=True, rho=keyed.rho, admission=judged,
                        disagrees=disagrees or (("records", clash) if force else ()))
    if measured:
        # What it read beside the qualification it counts under: a ledger value
        # no qualification run read leaves it uncounted (`_counted_with`), as
        # every reader will read its filed entry.
        counted = _counted_with(judged, keyed.reads)
        if counted.state == "not-admitted" and judged.state != "not-admitted":
            refused = dataclasses.replace(_unqualified(spec, counted.reason, rho=keyed.rho),
                                          duration_s=verdict.duration_s, cpu_s=verdict.cpu_s)
            return SweepRow(refused, executed=True, rho=keyed.rho, admission=counted,
                            disagrees=disagrees)
    # 5. a run over a current answer — `--force`, or a crash that superseded it —
    # is one entry beside that answer, not the answer: the row is what the
    # records resolve to with it filed and what it answered forgotten
    # (`_outranked`). A crash here stays the row: never laid under a costlier
    # PASS (invariant 2), it is the louder reading, and the crash is filed at
    # this path's inputs, which that PASS is not at.
    if measured and (isinstance(state, Fresh)
                     or (isinstance(state, Stale) and state.conflict)):
        outranked = _outranked(s, spec, fn, run_ctx, keyed.code, entry, verdict, judged,
                               held=held)
        if outranked is not None:
            return dataclasses.replace(outranked, disagrees=disagrees)
    return SweepRow(verdict, executed=True, fresh=measured, rho=keyed.rho, admission=judged,
                    reads=keyed.reads, disagrees=disagrees)


def _reader_state(s: _Session, spec: Any, fn: Any) -> tuple:
    """``(here, state, order, legacy, row_notes)`` for one gate as ``resolve``
    judges it — a reader's ``_Now`` (no tier: the most thorough tier recorded),
    the gate's entries, obs and commit times — built from the session's own
    projection, ledger, anchors and digests. The ``_Now`` is made once per
    sweep, on the first pruned gate, so a sweep that prunes nothing pays
    nothing."""
    here = s.reader
    if here is None:
        here = _Now(s.root, s.now.projection, s.now.ledger, anchors=s.anchors,
                    digests=s.digests, model=s.now.model, tier=None)
        if s.now.projection is None:
            here.flat = s.now.flat
        s.reader = here
    notes: list[str] = []
    entries = _gate_entries(s.root, spec.id, notes)
    named = _obs_names(s.root, [spec.id])
    times = _commit_times(s.root, entries, lambda e: (e.gate, e.name) in named)
    order = _entry_order(s.root, spec.id, times)
    state = _judge(spec, code_digest(spec, fn, anchors=here.anchors), entries, here, order)
    legacy = {v.gate: v for v in getattr(s.now.ledger, "verdicts", None) or ()
              if not v.rho and v.gate == spec.id}
    return here, state, order, legacy, tuple(getattr(state, "notes", ()) or ())


def _pruned_row(s: _Session, spec: Any, fn: Any, state: Any, unmet: Any) -> SweepRow:
    """The row of a selected gate the sweep does not run because a prerequisite
    is not established (P2.2-D6, D8): **what ``resolve`` reads of the gate,
    under the rule** — ``_resolve_gate`` on the gate's records as a reader
    judges them, then ``_under_rule``. Nothing of the gate moved during the
    sweep (it did not run), so what ``status`` reads afterwards is this row: the
    prerequisite skip, or the gate's own crash — or, unless the root crashed,
    its own refusal, missing tool or self-skip — where one stands. ``state`` is
    the sweep's tier-aware state, kept for the
    caller's interface; the reading is the reader's, so the row and ``status``
    cannot part over a costlier tier's entry (the design's risk 1).

    It writes NOTHING — no entry, no remembered outcome, no obs, no control —
    and calls neither the gate nor its control: a pruned verdict is never
    cached, never remembered and never logged (it measured nothing, and a
    prerequisite skip remembered would outlive the root's recovery). Its row
    is neither executed nor cached, so the sweep's counts are untouched; a
    standing reading keeps what its row says of it (``cached``, ``fresh``, its
    stale reason), as ``resolve``'s does. (A Fresh FAIL served where the tool is
    missing, R-3, no longer stands: review of P2.2, ``_under_rule``.)"""
    from . import gates as _gates
    here, judged, order, legacy, row_notes = _reader_state(s, spec, fn)
    notes: list[str] = []
    own, row = _resolve_gate(here, spec, fn, judged, held=s.held, verified=s.verified,
                             notes=notes, order=order, legacy=legacy,
                             availability=_gates.availability, row_notes=row_notes)
    ruled = _under_rule(spec, own, unmet)
    if ruled is own and own is not None and row is not None:
        return SweepRow(own, cached=row.cached, fresh=row.fresh, stale_reason=row.stale_reason,
                        rho=own.rho, reads=getattr(row.entry, "reads", None))
    return SweepRow(ruled)


def sweep(root: str, registry: Any, ctx: Any, *, projection: Any, ledger: Any,
          max_tier: int, only: Any = None, force: bool = False, record: bool = True,
          now: str = "", on_verdict: Callable[[Verdict], Any] | None = None,
          anchors: Anchors | None = None, digests: FileDigests | None = None,
          on_row: Callable[[SweepRow], Any] | None = None) -> SweepResult:
    """``check``'s loop: every selected gate, affected-only, under admission.

    Driven through ``gates.run_all(..., before=)``, so order, the tier ceiling,
    ``--only`` (a named gate above the ceiling runs, control included) and the
    lost-control refusal stay in one place. ``freshness`` is computed BEFORE
    anything runs (cli:H19).

    0. **Plan** (``gates.plan``): the selection and its prerequisite closure,
       each gate after its prerequisites; ``SweepResult.order`` records the run
       order, and ``rows`` keep registration order (P2.2-D4). A gate whose
       prerequisite is not established (``gates.prerequisite_root``, the
       resolver's rule) is **pruned**: ``_pruned_row`` — what ``resolve`` reads
       of it under the rule — and nothing below runs for it, its control
       neither. A gate whose prerequisite is not current (a costlier tier's
       entry served stale) runs as below, and its row is then marked stale.

    Per selected gate that is not pruned, in order (``_sweep_one``):

    1. **Availability** fails: a Fresh FAIL is served (R-3); otherwise skipped —
       ``cached pass exists; <why> here`` over a Fresh PASS (invariant 1) —
       remembered as ``availability`` (never over a crash or self-skip at the
       same rho); no control runs, ``fn`` is never called.
    1b. Unless ``force``, a remembered crash or self-skip standing over a
       Fresh entry of a costlier tier, on that entry's path, and none at this
       sweep's own tier (``here``): the row is that crash, as ``resolve`` reads
       it, and a note names the path and ``run nopekit check --tier <t>`` —
       nothing runs, since no run at this tier answers it.
    2. **Admission** (``admission``'s steps; ``force`` re-runs the
       qualification). Not admitted: ``error="unqualified: <token>"``, ``fn``
       never called. A Fresh entry of a costlier tier is judged at ITS tier by
       the records alone; undemonstrated there, it is served as ``resolve``
       serves it — its verdict, cached, stale ``not yet qualified at this
       version — nopekit check --tier <t> qualifies it`` — never a skip.
    3. Unless ``force``, a **Fresh** entry is served — unless a remembered crash
       or self-skip at a rho current now on its path superseded it (§3.9: a crash
       proves nothing, and neither does the PASS it followed), which re-runs the
       gate. **Two
       outcomes** at the current rho (a Stale ``conflict``) are served as
       ``resolve``'s error, ``two outcomes recorded for identical inputs
       (<names>)``, and the gate is not run — under the same supersede rule
       (``_crash_applies``, shared with ``resolve``).
    4. **Run**, traced with the sweep's anchors. A pass or fail is keyed and
       cached (``write_entry``), clearing the remembered outcomes at the inputs
       it ran on at the tier it took and no others (``_superseded``); anything
       else is remembered under the rho freshness computed before the run at
       that tier (the state's ``input_rho``). Every run appends obs. A pass or
       fail landing at a rho
       where the other outcome is recorded under the same instruments — a
       forced re-run of a conflict, or a run that just made one — is filed and
       its row is that same error (``_contradicted``), recorded or not; an
       entry with an opaque channel never is, as ``_judge`` never matches one.
    5. A run over a **current answer** — ``force``, or a crash that superseded
       it — is re-judged with its entry filed (``_outranked``): where the
       records resolve to another outcome (a costlier tier's Fresh entry, two
       outcomes), or to the same outcome from a costlier entry that does not
       count, or to a remembered crash the run did not answer, that is the row,
       and a note says so. A run's own crash stays its row.

    The gate runs INSIDE ``before`` rather than in ``run_all``'s own loop: that
    loop's trace carries no anchors, and a path-valued param digested without
    them — fdm's absolute mesh paths (packs:H6) — differs per checkout, so the
    entry could never read Fresh anywhere and would be rewritten per clone.

    ``record=False`` (``--no-record``) writes nothing under ``.nopekit/`` but
    gate and control scratch in ``out/``: no entry, control entry, remembered
    outcome, obs, ``controls.json`` or ``digests.json`` (S-32: a dry sweep that
    kept nothing and compared nothing global reads nothing as stale).
    ``digests`` defaults to the ``.nopekit/cache/digests.json`` stat cache
    (in-memory under ``record=False``), saved at the end of a recorded sweep.
    ``now`` is the CLI's one clock stamp (obs, remembered outcomes).
    ``on_verdict`` streams each final verdict as it lands, ``on_row`` its row.
    Takes no lock: the CLI edge holds it.
    """
    from . import gates as _gates
    root = os.path.abspath(root)
    out_dir = getattr(ctx, "out_dir", "") or store.out_dir(root)
    if anchors is None:
        anchors = anchors_for(root, registry, out_dir=out_dir)
    if digests is None:
        digests = FileDigests(os.path.join(root, _STATE_DIR, _CACHE_DIR, _DIGESTS_NAME)
                              if record else None)
    before = freshness(root, registry, projection, ledger, digests=digests, anchors=anchors,
                       model=getattr(ctx, "model", None), tier=int(max_tier))
    s = _session(root, ctx, projection=projection, anchors=anchors, digests=digests,
                 record=record, when=now, out_dir=out_dir, tier=int(max_tier))
    # The context every gate of this sweep runs on: its tier the sweep's (a gate
    # must not pick its cheap path under an expensive run), one memo shared by
    # every gate — a SweepMemo, which only load_file opens — never left on the
    # caller's context.
    run_ctx = dataclasses.replace(ctx, tier=int(max_tier),
                                  memo=sweep_memo(getattr(ctx, "memo", None)))
    rows: dict[str, SweepRow] = {}

    def before_hook(spec: Any, fn: Any) -> Verdict:
        found = _sweep_one(s, spec, fn, before.get(spec.id) or Never(), run_ctx, force=force)
        # The operating context, judged on this sweep's values (P2.4-D15) before
        # the prerequisite rule reads the row for a dependent: a guard passing
        # outside its context establishes nothing (D21).
        marked = _contexted(s.now.flat, spec, found.verdict, found.reads)
        if marked is not found.verdict:
            found = dataclasses.replace(found, verdict=marked, fresh=False)
        rows[spec.id] = found
        return found.verdict

    def pruned_hook(spec: Any, fn: Any, unmet: Any) -> Verdict:
        found = _pruned_row(s, spec, fn, before.get(spec.id) or Never(), unmet)
        rows[spec.id] = found
        return found.verdict

    def current_hook(gate_id: str) -> bool:
        # A row the sweep served stale (a costlier tier's entry this ceiling
        # cannot demonstrate) is the one not-current prerequisite a sweep can
        # meet: the closure is selected with every dependent (D3, D7).
        found = rows.get(gate_id)
        return bool(found is not None and found.fresh)

    def marked_hook(spec: Any, verdict: Verdict, unmet: Any) -> None:
        # D7 in the sweep: the dependent ran as usual; its row says it is not
        # current, as `resolve` says it (the same `mark_reason`, the root's own
        # stale reason as its "what moved").
        found = rows.get(spec.id)
        if found is None or verdict.outcome not in ("pass", "fail"):
            return
        root = rows.get(unmet.root)
        why = unmet.why or (root.stale_reason if root is not None else "")
        rows[spec.id] = dataclasses.replace(
            found, fresh=False,
            stale_reason=found.stale_reason or _gates.mark_reason(unmet._replace(why=why)))

    def landed(verdict: Verdict) -> None:
        if on_verdict is not None:
            on_verdict(verdict)
        if on_row is not None:
            on_row(rows.get(verdict.gate) or SweepRow(verdict))

    swept = _gates.run_all(registry, run_ctx, max_tier=max_tier, only=only,
                           on_verdict=landed, before=before_hook, pruned=pruned_hook,
                           current=current_hook, marked=marked_hook)

    result = SweepResult(only=only, max_tier=int(max_tier), force=force, record=record,
                         when=now, ledger=ledger, registry=registry, anchors=anchors,
                         before=before, notes=s.notes, order=[v.gate for v in swept])
    # Registration order, not run order (D4): the gate ids `run_all` swept,
    # listed as the registry lists them.
    by_gate = {verdict.gate: verdict for verdict in swept}
    swept = [by_gate[gid] for gid in registry.ids() if gid in by_gate]
    for verdict in swept:
        # a lost control is refused by run_all before `before` is asked: no row yet
        found = rows.get(verdict.gate) or SweepRow(verdict)
        result.rows.append(found)
        result.counts["executed"] += found.executed
        result.counts["cached"] += found.cached
        judged = found.admission
        if judged is not None:
            if judged.executed:
                result.controls["executed"] += 1
            elif judged.reverified:
                result.controls["reverified"] += 1
            else:
                result.controls["cached"] += 1
            result.controls["not_admitted"] += judged.state == "not-admitted"
        state = before.get(verdict.gate)
        if isinstance(state, Stale):
            result.stale_before[verdict.gate] = _stale_text(state.reasons)
        elif isinstance(state, Unknown):
            result.stale_before[verdict.gate] = state.reason
    selected = {verdict.gate for verdict in swept}
    reason = _EXCLUDED if _filtered(only) else _ABOVE_CEILING
    result.not_run = [(spec.id, reason) for spec in registry.specs() if spec.id not in selected]
    if record:
        _write_verified(root, s.verified_out)
        digests.save()
    return result


# --------------------------------------------------------------------------- #
# last_check.json, WATCHED, the fingerprint
# --------------------------------------------------------------------------- #
def _flat_reads(reads: Mapping[str, Any]) -> dict[str, str | None]:
    """An entry's reads as ``{path: digest}``: ``param:<json path>``,
    ``file:<path>``, ``dir:<path>``, ``ledger:<key>``, ``model``, ``tier`` (the
    tier it read, as a string), ``opaque:<channel>`` (digest ``None``: nothing
    can say)."""
    out: dict[str, str | None] = {}
    for row in reads.get("params") or ():
        out["param:" + _canonical_json(row[0])] = row[1]
    for kind, prefix in (("files", "file:"), ("dirs", "dir:")):
        for spelled, digest in (reads.get(kind) or {}).items():
            out[prefix + spelled] = digest
    for key, digest in (reads.get("ledger") or {}).items():
        out["ledger:" + key] = digest
    if reads.get("model") is not None:
        out["model"] = reads["model"]
    if _read_tier(reads) is not None:
        out["tier"] = str(_read_tier(reads))
    for name in reads.get("opaque") or ():
        out["opaque:" + name] = None
    return dict(sorted(out.items()))


def _detail_by_outcome(verdict: Verdict) -> str:
    """What explains ``verdict`` in one line, by its outcome: an error's first
    line, a skip's reason, a pass's or a fail's detail — the body
    ``Verdict.render`` prints. What slipped through (P2.0 F-1): this preferred
    ``detail``, which ``run_gate`` fills with a crash's traceback tail."""
    outcome = verdict.outcome
    if outcome == "error":
        return (str(verdict.error).splitlines() or [""])[0]
    if outcome == "skipped":
        return verdict.skip_reason or verdict.detail or ""
    return verdict.detail or ""


def write_last_check(root: str, result: SweepResult, resolution: Resolution, *, now: str,
                     params: Mapping[str, Any] | None = None,
                     digests: FileDigests | None = None) -> str | None:
    """Write ``.nopekit/cache/last_check.json`` after a full recorded sweep;
    return its path, or ``None`` — nothing written — when the sweep was
    filtered (``--only``) or dry (``record=False``): a partial sweep's summary
    would stand for the whole project's.

    ``{"when", "spine", "fingerprint", "reads", "statuses", "errored", "counts",
    "worst", "params", "influence", "rebuild"}``: the CLI's stamp; the spine digest; the
    ``fingerprint`` of ``watched_paths``; per gate the reads of the entry the
    resolution used (``param:<json path>``, ``file:``, ``dir:``, ``ledger:``,
    ``model``, ``opaque:``) — what lets P3's hook say which checks a change
    touched; each claim's status under ``resolution`` (``claims.compositions``,
    the enum value as before, P2.1-D12) and ``errored``, the claims Skipped by
    a crash (a crash and a missing tool share ``blocked``; this tells them
    apart); the sweep's counts with its controls; the most urgent blocking
    claim (``claims.severity``, record order on a tie) with the gate that
    explains it, its ``cause`` (``claims.ClaimCause``) and its
    ``detail`` by outcome — an error's first line, a skip's reason, a fail's
    detail, never a crash's traceback (P2.0 F-1) — nulls when nothing blocks;
    ``params`` (the parameter view, from 1.3) and ``influence`` (P3), empty
    until then; ``rebuild`` (P2.5a-D16), the rebuild prediction as the check
    run saw it. Untracked, and read by nothing in the sweep: ``check`` never
    trusts its own summary of a previous run.
    """
    if not result.record or _filtered(result.only):
        return None
    from . import claims as _claims                # a reader's module: never at import (§3.1)
    from . import scores as _scores
    root = os.path.abspath(root)
    base = result.ledger if result.ledger is not None else Ledger()
    view_ = view(base, resolution)
    stale = resolution.stale_gates
    gate_scores = _scores.for_registry(result.registry, root=root, ledger=view_,
                                       resolution=resolution)
    composed = _claims.compositions(view_, registry=result.registry, stale_gates=stale,
                                    gate_scores=gate_scores)
    worst: dict[str, Any] = {"claim": None, "gate": None, "detail": None, "cause": None}
    blocking = (_claims.blocking(view_, result.registry, stale_gates=stale,
                                 gate_scores=gate_scores)
                if result.registry is not None else [])
    if blocking:
        # The most urgent blocker by `claims.severity` — the order `check`
        # prints its BLOCKING list in — the first in record order on a tie.
        # What slipped through (review of P2.1, P2.0 F-2 on the JSON channel):
        # `blocking[0]`, record order, so a claim Skipped by a missing tool
        # named before it hid a crash or a fail from the file P3's hook reads.
        claim, status = min(blocking, key=lambda pair: _claims.severity(composed[pair[0].id]))
        why = _claims.explaining_verdict(claim, view_.verdicts)
        worst = {"claim": claim.id, "gate": why.gate if why is not None else None,
                 "detail": _detail_by_outcome(why) if why is not None else str(status.value),
                 "cause": str(composed[claim.id].cause.value)}
    reads = {gid: _flat_reads(row.entry.reads or {})
             for gid, row in sorted(resolution.rows.items()) if row.entry is not None}
    data = {
        "when": str(now or ""),
        "spine": spine_digest(),
        "fingerprint": fingerprint(root, watched_paths(root, resolution), digests=digests),
        "reads": reads,
        "statuses": {cid: str(c.status.value) for cid, c in composed.items()},
        "errored": [cid for cid, c in composed.items() if c.errored],
        "counts": {**result.counts, "controls": dict(result.controls)},
        "worst": worst,
        "params": dict(params or {}),
        "influence": {},
        "rebuild": [r.to_dict() for r in _claims.rebuild(view_)],
    }
    path = os.path.join(root, _STATE_DIR, _CACHE_DIR, _LAST_CHECK)
    # Fixed key order, as documented, rather than atomic_write_json's sorted one:
    # the file is read by people debugging a hook as often as by the hook.
    atomic_write_text(path, json.dumps(_clean(data), indent=2, ensure_ascii=False,
                                       allow_nan=False) + "\n")
    return path


def _walk_watched(base: str) -> list[str]:
    """Every file under ``base`` a fingerprint watches: no ``__pycache__``, no
    dot-directory or dot-file (the writers' ``.<name>.tmp``), no bytecode, no
    ``*.tmp``/``*.lock`` — each rewritten by running things, not by editing
    them."""
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" and not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith(".") or name.endswith(_UNWATCHED_SUFFIXES):
                continue
            found.append(os.path.join(dirpath, name))
    return found


def watched_paths(root: str, resolution: Resolution | None = None) -> list[str]:
    """Every path ``fingerprint`` digests, absolute and sorted: the ``WATCHED``
    files (a single file is listed whether or not it exists — its appearing is
    a change), the files, listings and code files of every entry
    ``resolution`` used (a gate's ``cad/part.stl``, a pack's gate module), and
    each loaded pack's ``gates/`` and ``pack.json``."""
    base = os.path.abspath(root)
    found: set[str] = set()
    for pattern in WATCHED:
        if pattern.endswith("/**"):
            found.update(_walk_watched(os.path.join(base, *pattern[:-3].split("/"))))
        else:
            found.add(os.path.join(base, *pattern.split("/")))
    anchors = getattr(resolution, "anchors", None)
    if not isinstance(anchors, Anchors):
        anchors = anchors_for(base, None, out_dir=store.out_dir(base))
    places = _places_of(anchors)
    for row in (getattr(resolution, "rows", None) or {}).values():
        entry = getattr(row, "entry", None)
        if entry is None:
            continue
        reads = entry.reads or {}
        spelled = [*(reads.get("files") or {}), *(reads.get("dirs") or {}),
                   *((entry.code or {}).get("files") or ())]
        for name in spelled:
            where = _locate(name, base, places)
            if where:
                found.add(os.path.abspath(where))
    for _name, pack_dir in anchors.packs:
        found.update(_walk_watched(os.path.join(pack_dir, "gates")))
        found.add(os.path.join(pack_dir, "pack.json"))
    return sorted(found)


def fingerprint(root: str, paths: Iterable[str], *, digests: FileDigests | None = None) -> str:
    """sha256 over the spine digest and ``{path: digest}`` for ``paths`` —
    a file by its bytes (``None`` when missing), a directory by its listing —
    keyed relative to ``root``. Moves when anything watched moves; stays put
    when nothing does."""
    base = os.path.abspath(root)
    digests = digests if digests is not None else FileDigests()
    table: dict[str, str | None] = {}
    for path in sorted({os.path.abspath(p) for p in paths}):
        key = _shown(base, path)
        if os.path.isdir(path):
            table[key + "/"] = _dir_digest(path)
        else:
            table[key] = digests.digest(path)
    return _digest_of(_clean({"schema": SCHEMA, "spine": spine_digest(), "paths": table}))
