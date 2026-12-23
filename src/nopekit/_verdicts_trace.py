# SPDX-License-Identifier: Apache-2.0
"""Verdicts tracing: GateTrace, ParamTrace, LedgerView, ModelProxy, TierRead, file memo, audit hook, stat/process/env probes."""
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
# the trace
# --------------------------------------------------------------------------- #
@dataclass(eq=False)
class GateTrace:
    """Everything one gate (or one control: fixture plus gate) read.

    Filled by the views ``traced_context`` hands the gate and by the audit hook
    while ``tracing(trace)`` is open; turned into an entry's read set by
    ``Reads.from_trace`` (U16). Identity-compared: two empty traces are two
    traces, and the routing stack pops by identity.

    ``params`` maps a tuple path to the digest read there (``ABSENT``,
    ``PRESENT`` or a value/whole-level digest); ``values`` holds the small
    display values of leaf reads; ``whole`` the paths read in bulk (``()`` is
    the top level). ``ledger`` maps ``"claim:<id>"`` or a list name
    (``"claims"``) to a digest. ``files_read`` is in first-read order and never
    holds a path this window wrote first; ``stats`` likewise, for the paths it
    asked the existence, kind or size of (``os.stat`` and everything built on
    it), each with whether it existed when first asked; ``host_reads`` is what
    a control's fixture — or anyone reading through its host view — read from
    the HOST context (the seal detector's input). ``anchors`` makes path-valued
    param digests portable; the sweep sets it. ``tier`` is the value this window
    read through ``ctx.tier`` (a ``TierRead``), ``None`` when it never did; a
    second, different value makes the trace opaque (``tier: read at … and …``),
    since no single tier then names what it decided on. ``sources`` is the
    module sources the STOCK import system read while the window was open and no
    load was being recorded (``_on_import_read``): an input only under the
    project or a pack, so they are kept apart from ``files_read`` — whose
    outside paths are opaque — and classified on their own rule.
    """

    kind: str = "gate"
    params: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    whole: set = field(default_factory=set)
    ledger: dict = field(default_factory=dict)
    files_read: list = field(default_factory=list)
    files_written: set = field(default_factory=set)
    dirs: set = field(default_factory=set)
    stats: list = field(default_factory=list)
    opaque: set = field(default_factory=set)
    model_used: bool = False
    host_reads: dict = field(default_factory=dict)
    fixture_code: Any = None
    anchors: Any = None
    tier: Any = None
    sources: list = field(default_factory=list)
    #: The ``ctx.extra`` keys the context a control built handed its gate, the
    #: spine's own removed (``_extra_keys``), or ``None`` when no control built
    #: one on this trace: set by ``gates.selftest`` and the known-good half, read
    #: by channel parity (P2.3-D5). Not a read: what the fixture handed.
    handed_extra: Any = None
    #: The first line of what the gate itself said when it crashed or skipped
    #: itself on what a control built (``gates.selftest``), or ``None``: the
    #: known-bad half's line names the crash, never the selftest's prose about
    #: it (review of P2.3: the reason read `known-bad errored: <gate> CRASHED on
    #: … instead of failing`, *crashed* an outcome Never-say). Not a read.
    gate_said: Any = None
    #: ``{key: Acceptance}`` — the acceptance condition each ``ctx.acceptance(key)``
    #: on this trace returned (``LedgerView.acceptance``), in memory only, never
    #: an entry field: ``gates.run_gate`` holds a pass to every one of them
    #: (P2.4-D4) and the qualification moves each one (``gates.goalpost_runs``).
    #: Not a read either — the read is the ledger key it recorded.
    acceptances: dict = field(default_factory=dict)
    #: ``{key: gates.GoalpostSite}`` — where each goalpost a qualification run
    #: read was first read with a verdict: the known-good run's params, or a walk
    #: run's (``gates.note_goalpost_sites``). In memory only, never an entry
    #: field: ``gates.goalpost_runs`` moves each goalpost there (review of P2.4).
    acceptance_sites: dict = field(default_factory=dict)
    _read_set: set = field(default_factory=set, init=False, repr=False)
    _source_set: set = field(default_factory=set, init=False, repr=False)
    _existed: dict = field(default_factory=dict, init=False, repr=False)
    _host_whole: set = field(default_factory=set, init=False, repr=False)

    def self_modified(self) -> list[str]:
        """Paths this window read and THEN wrote, in read order.

        Their pre-write bytes are gone once the gate returns, so no digest taken
        afterwards is the input the gate saw: classification names each as an
        opaque ``self-modified:`` channel. (A path written first and read after
        is the gate's own output and never reaches ``files_read``.)
        """
        return [path for path in self.files_read if path in self.files_written]

    # -- recording, for the views and the hook ------------------------------ #
    def _note_read(self, path: str) -> None:
        if path in self.files_written or path in self._read_set:
            return
        self._read_set.add(path)
        self.files_read.append(path)

    def _note_source(self, path: str) -> None:
        if path in self.files_written or path in self._source_set:
            return
        self._source_set.add(path)
        self.sources.append(path)

    def _note_stat(self, path: str, existed: bool | None) -> None:
        """A path asked about: ``existed`` is what the question found the first
        time (``None`` when the asker cannot say, a C predicate's bool)."""
        if path in self.files_written or path in self._existed:
            return
        self._existed[path] = existed
        self.stats.append(path)

    def stat_existed(self, path: str) -> bool | None:
        """Whether ``path`` existed when this window first asked about it."""
        return self._existed.get(path)

    def _note_write(self, path: str) -> None:
        self.files_written.add(path)

    def _note_tier(self, value: int) -> None:
        if self.tier is None:
            self.tier = value
        elif self.tier != value:
            self.opaque.add(f"tier: read at {self.tier} and {value}")


def _merge(table: dict, path: tuple, digest: str) -> None:
    """First read wins, except that a value supersedes a presence read."""
    old = table.get(path)
    if old is None or (old == _v.PRESENT and digest not in (_v.PRESENT, _v.ABSENT)):
        table[path] = digest


def _dotted(path: tuple) -> str:
    return ".".join(str(part) for part in path) or "(all params)"


def _render(path: tuple) -> str:
    return "ctx.params" + "".join(f"[{part!r}]" for part in path)


# --------------------------------------------------------------------------- #
# ParamTrace
# --------------------------------------------------------------------------- #
class _HostLink:
    """Where reads through a fixture's host view are recorded, and which paths
    the fixture has written (reads of those are its own values, not the host's).
    Shared by every view derived from one host view."""

    __slots__ = ("trace", "written", "path")

    def __init__(self, trace: Any, written: set, path: tuple) -> None:
        self.trace = trace
        self.written = written
        self.path = path

    def child(self, key: Any) -> "_HostLink":
        return _HostLink(self.trace, self.written, self.path + (key,))

    def covers(self, path: tuple) -> bool:
        written = self.written
        return any(path[:i] in written for i in range(len(path) + 1))


def _raw(view: dict) -> dict:
    """A shallow copy of a dict subclass's STORAGE, recording nothing.

    What slipped through while writing this: ``dict.copy(view)`` is not a raw
    copy. CPython's ``PyDict_Copy`` takes its fast path only when ``tp_iter`` is
    dict's own; for a ``ParamTrace`` it merges through ``keys()`` and
    ``__getitem__`` — a whole-level read plus a read of every key, recorded on
    the host every time a gate view was built over one. Iterating
    ``dict.items(view)`` walks the storage in C.
    """
    return dict(dict.items(view))


def _plain(value: Any, memo: dict | None = None) -> Any:
    """A deep copy made of plain dicts and lists, cycle-safe. Leaves are shared:
    projection leaves are immutable scalars (a mutable non-JSON leaf is the named
    residual — see ``ParamTrace``)."""
    if memo is None:
        memo = {}
    key = id(value)
    if key in memo:
        return memo[key]
    if isinstance(value, dict):
        out: dict = {}
        memo[key] = out
        for k, v in dict.items(value):
            out[k] = _plain(v, memo)
        return out
    if isinstance(value, list):
        items: list = []
        memo[key] = items
        items.extend(_plain(v, memo) for v in value)
        return items
    if isinstance(value, tuple):
        return tuple(_plain(v, memo) for v in value)
    return value


class ParamTrace(dict):
    """``ctx.params`` as a gate sees it: recorded, and read-only.

    ``ParamTrace(data, trace, *, path=(), readonly=True, host=False)``.

    **What each access records** on ``trace``:

    * a leaf read (``p[k]``, ``p.get(k)``) — ``(path, digest_value(v))``, plus a
      display value when small. A list leaf comes back as a copy, so a list can
      never become a cross-gate write channel.
    * a nested dict read — nothing: it returns a nested view at the extended
      path, identity-stable. A whole-value read here would stale
      ``bracket.deflection`` on every Config edit (packs:H11).
    * a miss — ``(path, ABSENT)``. ``k in p`` — presence only, ``PRESENT`` or
      ``ABSENT``.
    * any bulk access — ``__iter__``, ``keys``, ``values``, ``items``, ``len``,
      ``bool``, ``==``, ``!=``, ``repr``, ``copy``, ``copy.copy``,
      ``copy.deepcopy``, pickling, ``|`` either side, ``reversed`` — the digest of
      the WHOLE level, and the path goes into ``trace.whole``. ``__iter__`` has
      to be overridden for this to hold: CPython's dict-merge fast path reads a
      dict subclass's storage directly for ``dict(p)``, ``{**p}`` and
      ``f(**p)`` unless ``tp_iter`` is overridden, and those three were exactly
      the silent reads (S-25).

    Copies come back as plain dicts, never as a ``ParamTrace``: a subclass
    deepcopy would rebuild itself through ``__setitem__``, which raises.

    **Writes** (``__setitem__``, ``__delitem__``, ``update``, ``pop``,
    ``popitem``, ``clear``, ``setdefault``, ``|=``) raise ``GateInputWriteError``
    when ``readonly`` (S-24).

    **Host views** (``host=True``, which ``traced_context(..., readonly=False)``
    builds for a control's fixture) are writable private copies — a fixture's
    edit never reaches the sweep context — and record into
    ``trace.host_reads`` instead of ``trace.params``. A view built over a host
    view (the gate running on a context its fixture returned unchanged, or on
    ``dict(host.params)`` with one value layered on) keeps recording host reads
    too: ANY read through the host's data is a host read, except of a path the
    fixture itself wrote.

    It stays a ``dict`` subclass because ``GateContext._exact`` checks
    ``isinstance(x, dict)`` (R-4: no bundled gate checks ``type(x) is dict``).
    Named residuals: an explicit ``dict.__getitem__(p, k)`` bypasses the
    recording (children are still views), and a mutable non-JSON leaf (an array
    in a fixture-built context) is returned by reference.
    """

    __slots__ = ("_trace", "_path", "_readonly", "_host", "_children")

    def __init__(self, data: Any = None, trace: GateTrace | None = None, *,
                 path: tuple = (), readonly: bool = True, host: bool = False) -> None:
        link = None
        if isinstance(data, ParamTrace):
            link = data._host
            raw: Any = _raw(data)
            if not path:
                path = data._path
        else:
            raw = {} if data is None else data
        if not readonly:
            raw = _plain(raw)
        dict.__init__(self, raw)
        self._path = tuple(path)
        self._readonly = bool(readonly)
        self._children: dict = {}
        if host:
            self._trace = None
            self._host = _HostLink(trace, set(), self._path)
        else:
            self._trace = trace
            self._host = link

    # -- recording ---------------------------------------------------------- #
    def _record(self, key: Any, value: Any = _v._MISSING, marker: str = "",
                whole: bool = False) -> None:
        """Record one read at ``self._path + (key,)`` — or of the whole level —
        as a gate read on ``self._trace`` and/or a host read through the link.

        The two sides are told apart by ROLE, never by comparing traces: a
        control's fixture and its gate share one trace, so the gate side and the
        host side are usually the same object.
        """
        suffix = () if whole else (key,)
        jobs: list[tuple[GateTrace, tuple, bool]] = []
        trace = self._trace
        if trace is not None:
            path = self._path + suffix
            if not (whole and path in trace.whole):
                jobs.append((trace, path, True))
        link = self._host
        if link is not None and link.trace is not None:
            hpath = link.path + suffix
            if not link.covers(hpath) and not (whole and hpath in link.trace._host_whole):
                jobs.append((link.trace, hpath, False))
        for target, where, gate_side in jobs:
            table = target.params if gate_side else target.host_reads
            if marker:
                _merge(table, where, marker)
                continue
            if not whole and table.get(where, _v.PRESENT) != _v.PRESENT:
                continue                        # first read wins; a gate loop re-reads a lot
            digest, opaque = _v._digest(self if whole else value, target.anchors)
            _merge(table, where, digest)
            for name in dict.fromkeys(opaque):
                target.opaque.add(f"param {_dotted(where)}: {name} is not JSON")
            if not gate_side:
                if whole:
                    target._host_whole.add(where)
            elif whole:
                target.whole.add(where)
            else:
                small, shown = _v.small_value(value, target.anchors)
                if small:
                    target.values.setdefault(where, shown)

    def _whole(self) -> None:
        self._record(_v._LEVEL, whole=True)

    def _child(self, key: Any, value: dict) -> "ParamTrace":
        child = self._children.get(key)
        if child is not None:
            return child
        if isinstance(value, ParamTrace):
            link = value._host
            if link is None and self._host is not None:
                link = self._host.child(key)
            data: Any = _raw(value)
        else:
            link = self._host.child(key) if self._host is not None else None
            data = value
        child = ParamTrace.__new__(ParamTrace)
        dict.__init__(child, data)
        child._path = self._path + (key,)
        child._readonly = self._readonly
        child._children = {}
        child._trace = self._trace
        child._host = link
        self._children[key] = child
        if not self._readonly:
            # Store the view itself, so a fixture's write through it lands in THIS
            # copy — and a gate view built over this one later sees it.
            dict.__setitem__(self, key, child)
        return child

    def _wrap(self, key: Any, value: Any) -> Any:
        """What a read of ``value`` hands back, recording nothing."""
        if isinstance(value, dict):
            return self._child(key, value)
        if isinstance(value, list) and self._readonly:
            return _plain(value)
        return value

    def _lookup(self, key: Any) -> Any:
        try:
            value = dict.__getitem__(self, key)
        except KeyError:
            self._record(key, marker=_v.ABSENT)
            return _v._MISSING
        if isinstance(value, dict):
            return self._child(key, value)
        self._record(key, value)
        return self._wrap(key, value)

    # -- single-key reads --------------------------------------------------- #
    def __getitem__(self, key: Any) -> Any:
        value = self._lookup(key)
        if value is _v._MISSING:
            raise KeyError(key)
        return value

    def get(self, key: Any, default: Any = None) -> Any:
        value = self._lookup(key)
        return default if value is _v._MISSING else value

    def __contains__(self, key: Any) -> bool:
        present = dict.__contains__(self, key)
        self._record(key, marker=_v.PRESENT if present else _v.ABSENT)
        return present

    # -- bulk reads: a dependency on the whole level ------------------------- #
    def __iter__(self):
        self._whole()
        return dict.__iter__(self)

    def keys(self):
        self._whole()
        return dict.keys(self)

    def values(self):
        self._whole()
        return {k: self._wrap(k, v) for k, v in dict.items(self)}.values()

    def items(self):
        self._whole()
        return {k: self._wrap(k, v) for k, v in dict.items(self)}.items()

    def __len__(self) -> int:
        self._whole()
        return dict.__len__(self)

    def __bool__(self) -> bool:
        self._whole()
        return dict.__len__(self) > 0

    def __eq__(self, other: Any) -> Any:
        self._whole()
        if isinstance(other, ParamTrace):
            other._whole()
        return dict.__eq__(self, other)

    def __ne__(self, other: Any) -> Any:
        self._whole()
        if isinstance(other, ParamTrace):
            other._whole()
        return dict.__ne__(self, other)

    __hash__ = None                                            # type: ignore[assignment]

    def __repr__(self) -> str:
        self._whole()
        return dict.__repr__(self)

    def __reversed__(self):
        self._whole()
        return dict.__reversed__(self)

    def copy(self) -> dict:
        self._whole()
        return _plain(self)

    def __copy__(self) -> dict:
        return self.copy()

    def __deepcopy__(self, memo: dict) -> dict:
        self._whole()
        return copy.deepcopy(_plain(self), memo)

    def __reduce_ex__(self, protocol: Any) -> tuple:
        self._whole()
        return (dict, (_plain(self),))

    def __reduce__(self) -> tuple:
        return self.__reduce_ex__(2)

    def __or__(self, other: Any) -> Any:
        if not isinstance(other, Mapping):
            return NotImplemented
        self._whole()
        out = _plain(self)
        out.update(other)
        return out

    def __ror__(self, other: Any) -> Any:
        if not isinstance(other, Mapping):
            return NotImplemented
        self._whole()
        out = dict(other)
        out.update(_plain(self))
        return out

    @classmethod
    def fromkeys(cls, iterable: Iterable[Any], value: Any = None) -> dict:  # type: ignore[override]
        return dict.fromkeys(iterable, value)

    # -- writes: refused on a gate's view, recorded on a host view ----------- #
    def _refuse(self, key: Any = _v._LEVEL) -> None:
        if self._readonly:
            path = self._path if key is _v._LEVEL else self._path + (key,)
            raise _v.GateInputWriteError(
                f"a gate cannot write another gate's inputs: {_render(path)}")

    def _wrote(self, key: Any = _v._LEVEL) -> None:
        if key is _v._LEVEL:
            self._children.clear()
            suffix: tuple = ()
        else:
            self._children.pop(key, None)
            suffix = (key,)
        if self._host is not None:
            self._host.written.add(self._host.path + suffix)

    def __setitem__(self, key: Any, value: Any) -> None:
        self._refuse(key)
        self._wrote(key)
        dict.__setitem__(self, key, value)

    def __delitem__(self, key: Any) -> None:
        self._refuse(key)
        self._wrote(key)
        dict.__delitem__(self, key)

    def update(self, *args: Any, **kwargs: Any) -> None:
        self._refuse()
        incoming = dict(*args, **kwargs)
        for key in incoming:
            self._wrote(key)
        dict.update(self, incoming)

    def __ior__(self, other: Any) -> "ParamTrace":
        self._refuse()
        self.update(other)
        return self

    def pop(self, key: Any, *default: Any) -> Any:
        self._refuse(key)
        self._lookup(key)
        self._wrote(key)
        return dict.pop(self, key, *default)

    def popitem(self) -> tuple:
        self._refuse()
        self._whole()
        key, value = dict.popitem(self)
        self._wrote(key)
        return key, value

    def clear(self) -> None:
        self._refuse()
        self._wrote()
        dict.clear(self)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        self._refuse(key)
        value = self._lookup(key)
        if value is not _v._MISSING:
            return value
        self._wrote(key)
        dict.__setitem__(self, key, default)
        return default


# --------------------------------------------------------------------------- #
# LedgerView
# --------------------------------------------------------------------------- #
_LEDGER_FIELDS = tuple(f.name for f in dataclasses.fields(Ledger))
_LEDGER_FIELD_SET = frozenset(_LEDGER_FIELDS)

#: Reading one of these through ``ctx.ledger`` makes the whole list an input.
#: openmodelica's ``claims_addressable`` walks ``claims``: honest (packs:H21).
#: SPEC decision 12 adds ``requirements``: a gate that reads what the person
#: asked for is honest, and traced like ``milestones``; untraced, an edit to a
#: requirement would leave its verdict Fresh.
_LEDGER_WHOLE = frozenset({"claims", "params", "inputs", "needs", "decisions",
                           "views", "meta", "milestones", "requirements"})

#: Never an input: a gate that read other gates' verdicts would put verdicts
#: inside rho, a staleness that feeds itself. (The ledger's run record — the
#: previous sweep's hashes — was hidden here for the same reason until 1.2
#: removed it from the ledger altogether.) P2.5b hides the export records for
#: the same reason (D22): a gate that read the boundary's record would key on
#: its own spend, and every export after a check would invalidate any gate
#: that read the ledger whole. *Rejected:* hiding `milestones` too (a gate that
#: reads what a spend requires is honest, and traced like `decisions`).
#: Architecture phase 5 (SPEC 17) hides the groups: a gate that read board
#: membership would re-key on a regroup, so presentation would move evidence;
#: a gate that reads ``ctx.ledger.groups`` gets ``[]``.
_LEDGER_HIDDEN = frozenset({"verdicts", "exports", "groups"}) & _LEDGER_FIELD_SET

#: Filled in memory from somewhere other than the record: `Claim.gates` from
#: registry coverage, `physical_result`, `results` and `attributions` from
#: `results/`, `standing` from the judge (P2.5a), `Param.gates` from the last
#: read sets. A coverage change is not something a gate read. Phase 2 adds
#: `Decision.preferences` (from `preferences/`): a gate never keys on a
#: person's act (`Decision.to_dict` drops it too).
_IN_MEMORY_FIELDS = {"claims": ("gates", "physical_result", "results", "attributions",
                                "standing"),
                     "params": ("gates",),
                     "decisions": ("preferences",)}

#: In-memory fields a gate's copy never holds: out of the digest is not
#: enough, because a field the gate can read but rho never keys on is a read no
#: invalidation follows. What slipped through (review of phase 2): `decisions`
#: reached the gate with each `Decision.preferences` attached, so a gate that
#: branched on one kept its cached pass Fresh after `nopekit prefer` — a
#: person's act moving a verdict nothing re-keyed (invariants 7 and 13).
#: *Rejected:* every `_IN_MEMORY_FIELDS` entry — `Claim.gates`,
#: `physical_result` and the rest have been on a gate's copy since P2.1, and
#: what the bundled and project gates read of them is not phase 2's question;
#: `preferences` is new, so nothing reads it yet.
_HIDDEN_FROM_THE_COPY = {"decisions": ("preferences",)}


def _without(item: Any, names: tuple) -> Any:
    """``item`` with each in-memory field in ``names`` back at its default."""
    if not dataclasses.is_dataclass(item) or isinstance(item, type):
        return item
    blank = {}
    for spec in dataclasses.fields(item):
        if spec.name in names:
            blank[spec.name] = (spec.default_factory()            # type: ignore[misc]
                                if spec.default_factory is not dataclasses.MISSING
                                else spec.default)
    return dataclasses.replace(item, **blank)


#: Fields a gate's read of a record leaves out of the digest while they hold
#: their default: ``Claim.owner`` (P2.1), ``Claim.fallback`` (P2.4),
#: ``Claim.terminal`` and ``Claim.authority`` (P2.5a), so a
#: claim no file names an owner or a fallback for digests exactly as it did
#: before the field existed, and only an edit that names one moves the gates
#: that read the claim.
_ABSENT_WHEN_EMPTY = frozenset({"owner", "fallback", "terminal", "authority",
                                # P2.5b-D4: a declared latency, empty ({}).
                                "expected_latency",
                                # Phase 1 (SPEC 12, 13): empty lists, so a claim
                                # that names neither digests as before.
                                "evaluators", "requirements",
                                # Phase 2 (SPEC 22): an input no proposer
                                # produced digests as before.
                                "proposer",
                                # Phase 3a (SPEC 19): a physical claim naming no
                                # assumption it resolves digests as before —
                                # without this, every gate that reads a claim
                                # would re-key the day the field existed.
                                "resolves"})


def _record_form(item: Any, strip: tuple = ()) -> Any:
    form = item.to_dict() if hasattr(item, "to_dict") else item
    if isinstance(form, dict):
        form = {k: v for k, v in form.items()
                if k not in strip and not (k in _ABSENT_WHEN_EMPTY
                                           and (v == "" or v == {} or v == []))}
    return form


def _ledger_digest(name: str, value: Any) -> str:
    """The digest of one ledger list (or ``meta``) as a gate would read it."""
    strip = _IN_MEMORY_FIELDS.get(name, ())
    if isinstance(value, list):
        return _v.digest_value([_record_form(item, strip) for item in value])
    return _v.digest_value(_record_form(value, strip))


def _claim_digest(claim: Any) -> str:
    return _v.ABSENT if claim is None else _v.digest_value(
        _record_form(claim, _IN_MEMORY_FIELDS["claims"]))


def _peek(ledger: Any, name: str) -> Any:
    """A ledger field without recording a read on it."""
    if isinstance(ledger, LedgerView):
        return ledger._lv_value(name)
    return getattr(ledger, name)


#: The two ledger keys a goalpost read records (P2.4-D1, and critique 1 of its
#: design). ``acceptance:<key>`` — the digest of the sorted ``[id, acceptance
#: condition]`` pairs ``<key>`` names: the condition ALONE, never the claim
#: record, so moving a limit re-keys exactly the gates that read it and editing
#: a statement re-keys none (measured on ``f2d4754``: through
#: ``ctx.ledger.claim`` every goalpost edit re-keyed the whole record and read
#: ``channels:ledger``). ``acceptance-shape:<key>`` — the same pairs with the
#: limits left out: which claims, their quantity, comparator and units. A
#: goalpost is MEANT to differ between calibration and use, so only the first is
#: exempt from ``channels:ledger`` (``_ledger_unseen``); the shape must be one a
#: qualification run read, or a gate keyed to whether its claim exists — its
#: controls see none — would count (critique 1's presence variant).
ACCEPTANCE_KEY = "acceptance:"
SHAPE_KEY = "acceptance-shape:"


class AcceptanceRead(NamedTuple):
    """One goalpost read: the ``condition`` it returns (``None`` when it cannot
    return one), the two digests it records (``digest``, ``shape``: ``ABSENT``
    when nothing is named), the claim ids it named, and the ``problem`` a gate
    is told when it cannot settle (``""`` when it can)."""

    condition: Any
    digest: str
    shape: str
    ids: tuple = ()
    problem: str = ""


def claims_named(claims: Iterable[Any], key: str) -> list:
    """The claims ``key`` names, as ``GateContext.acceptance`` reads it: the claim
    whose id is ``key``, else every claim carrying ``key`` as a tag (the binding
    rule ``claims.covers`` uses for a gate). Record order."""
    claims = list(claims or ())
    exact = [c for c in claims if getattr(c, "id", None) == key]
    if exact:
        return exact
    return [c for c in claims if key in (getattr(c, "tags", None) or ())]


def _acceptance_form(acceptance: Any) -> dict:
    form = acceptance.to_dict() if hasattr(acceptance, "to_dict") else dict(acceptance or {})
    return {k: form.get(k) for k in ("quantity", "comparator", "limit", "limit_hi", "units")}


def moving_limits(form: Mapping[str, Any]) -> tuple[str, ...]:
    """The limits of an acceptance condition (``_acceptance_form``) that are MEANT
    to differ between calibration and use — what the qualification moves
    (``gates.goalpost_runs``) and the shape leaves out: ``limit``, and
    ``limit_hi`` only for a ``between`` condition that states one. A
    ``limit_hi`` on a one-sided condition moves nothing a reader can see —
    ``render`` and ``holds`` ignore it — so it is shape, never a limit. What
    slipped through when the shape left out both whatever the comparator (review
    of P2.4): a gate keyed to ``acc.limit_hi is not None`` read Checked once a
    live ``<=`` claim gained ``"limit_hi": 0.0``, its value made up, while the
    claim still rendered ``<= 0.5 mm``; no qualification run moves a ``None``."""
    band = str(form.get("comparator") or "") == "between" and form.get("limit_hi") is not None
    return ("limit", "limit_hi") if band else ("limit",)


def _shape_form(form: Mapping[str, Any]) -> dict:
    """An acceptance condition's shape: the condition with each moving limit
    (``moving_limits``) replaced by whether it is there. Presence is shape — a
    condition with no limit cannot be read (``acceptance_of``'s problem), so a
    gate that catches that problem takes another path than one handed a limit,
    and a known-good control stating no limit qualifies nothing about one that
    does. A ``between`` condition that states no ``limit_hi`` judges an exact
    value: stating one turns it into a band, which is shape too."""
    out = dict(form)
    for k in moving_limits(form):
        out[k] = form.get(k) is not None
    return out


def _bad_limit(form: Mapping[str, Any]) -> str:
    """The first limit of a condition that is there and is not a finite number
    (``limit``; ``limit_hi`` of a band), or ``""``. A claim file is JSON a hand
    or an agent edits: ``"limit_hi": "0.8"`` reads, and ``holds`` raises
    ``TypeError`` on it wherever it is judged (review of P2.4: `check`,
    `status` and `report` died with a traceback from ``claims.cross_check``)."""
    for key in moving_limits(form):
        value = form.get(key)
        if value is not None and not _v._a_number(value):
            return key
    return ""


def acceptance_of(claims: Iterable[Any], key: str) -> AcceptanceRead:
    """THE goalpost rule (P2.4-D1), shared by ``LedgerView.acceptance`` — which
    records it — and ``_ledger_now`` — which re-reads it — so a gate's read and
    a reader's re-read cannot disagree. Membership is part of both digests: a
    claim that gains ``key`` as a tag re-keys every gate that read it. No claim,
    two different conditions under one key, or a condition with no limit is a
    ``problem``: the gate cannot settle without one goalpost, and errors —
    honestly — rather than judging against a guess."""
    named = sorted(claims_named(claims, key), key=lambda c: str(getattr(c, "id", "")))
    if not named:
        return AcceptanceRead(None, _v.ABSENT, _v.ABSENT, (), (
            f"no claim is named or tagged {key!r}: an acceptance condition lives in claims/ "
            f"— read it by a claim's id or a tag it carries"))
    forms = [[str(c.id), _acceptance_form(c.acceptance)] for c in named]
    digest = _v.digest_value(forms)
    ids = tuple(cid for cid, _form in forms)
    distinct = {_v._canonical_json(form): cid for cid, form in forms}
    # The shape also says whether the read returns ONE condition: two claims
    # under a tag that differ only by a limit are two conditions here (the
    # gate is told so, and errors) and one wherever their limits agree, so the
    # count is shape, or a gate that catches the problem on its controls would
    # take another path on a check run whose limits agree (review of P2.4).
    shape = _v.digest_value([[cid, _v._shape_form(form)] for cid, form in forms]
                         + [["conditions", len(distinct)]])
    if len(distinct) > 1:
        said = " and ".join(f"{c.id} ({c.acceptance.render()})" for c in named)
        return AcceptanceRead(None, digest, shape, ids,
                              f"{key!r} names {said}: read one claim by its id")
    acceptance = named[0].acceptance
    if getattr(acceptance, "limit", None) is None:
        who = ", ".join(ids)
        return AcceptanceRead(None, digest, shape, ids,
                              f"{who}'s acceptance condition has no limit to judge against "
                              f"({key!r}): state one in claims/")
    bad = _bad_limit(forms[0][1])
    if bad:
        who = ", ".join(ids)
        return AcceptanceRead(None, digest, shape, ids,
                              f"{who}'s acceptance condition has a {bad} that is not a finite "
                              f"number ({forms[0][1].get(bad)!r}): state it as one in claims/")
    return AcceptanceRead(copy.deepcopy(acceptance), digest, shape, ids, "")


class LedgerView(Ledger):
    """``ctx.ledger`` as a gate sees it: a private copy, recorded.

    ``LedgerView(ledger, trace)``. Fields are copied lazily, on first access, so a
    gate that never looks at the ledger costs nothing. ``verdicts`` reads
    empty: a gate reading other gates' verdicts would put verdicts inside rho. ``claim(cid)`` records ``"claim:<cid>"`` with
    the digest of THAT claim — its in-memory ``gates`` and ``physical_result``
    stripped — or ``ABSENT``. Reading ``claims``, ``params``, ``inputs``,
    ``needs``, ``decisions``, ``views`` or ``meta`` records the whole list.
    Every copy out of it (``deepcopy``, pickling) is a plain ``Ledger``.

    ``dataclasses.replace`` still works: it reads every field (recorded) and
    builds an untraced view from them.
    """

    def __init__(self, ledger: Any = None, trace: GateTrace | None = None,
                 **fields: Any) -> None:
        object.__setattr__(self, "_lv_source", ledger)
        object.__setattr__(self, "_lv_trace", trace)
        object.__setattr__(self, "_lv_values", {})
        if ledger is None:
            Ledger.__init__(self, **fields)

    def _lv_value(self, name: str) -> Any:
        """This view's copy of field ``name``, made on first use; never recorded."""
        values = object.__getattribute__(self, "_lv_values")
        if name in values:
            return values[name]
        source = object.__getattribute__(self, "_lv_source")
        if name in _LEDGER_HIDDEN or source is None:
            spec = Ledger.__dataclass_fields__[name]              # type: ignore[attr-defined]
            if spec.default_factory is not dataclasses.MISSING:
                value = spec.default_factory()                    # type: ignore[misc]
            elif spec.default is not dataclasses.MISSING:
                value = copy.copy(spec.default)
            else:
                value = None
        else:
            value = copy.deepcopy(_peek(source, name))
            if name in _v._HIDDEN_FROM_THE_COPY and isinstance(value, list):
                value = [_without(item, _v._HIDDEN_FROM_THE_COPY[name]) for item in value]
        values[name] = value
        return value

    def _lv_record(self, key: str, compute: Callable[[], str]) -> None:
        trace = object.__getattribute__(self, "_lv_trace")
        if trace is not None and object.__getattribute__(self, "_lv_source") is not None \
                and key not in trace.ledger:
            trace.ledger[key] = compute()

    def __getattribute__(self, name: str) -> Any:
        if name in _LEDGER_FIELD_SET:
            if name in _v._LEDGER_WHOLE:
                source = object.__getattribute__(self, "_lv_source")
                object.__getattribute__(self, "_lv_record")(
                    name, lambda: _ledger_digest(name, _peek(source, name)))
            return object.__getattribute__(self, "_lv_value")(name)
        return object.__getattribute__(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _LEDGER_FIELD_SET:
            object.__getattribute__(self, "_lv_values")[name] = value
        else:
            object.__setattr__(self, name, value)

    def claim(self, cid: str) -> Any:
        source = object.__getattribute__(self, "_lv_source")
        self._lv_record(f"claim:{cid}", lambda: _v._claim_digest(
            next((c for c in _peek(source, "claims") if c.id == cid), None)))
        return next((c for c in self._lv_value("claims") if c.id == cid), None)

    def acceptance(self, key: str) -> Any:
        """The acceptance condition ``key`` names (``acceptance_of``), a copy,
        recorded as ``acceptance:<key>`` and ``acceptance-shape:<key>`` BEFORE a
        problem is raised — as a file's absence is a read, so is a goalpost's —
        and kept on the trace (``GateTrace.acceptances``) for the run's rule
        (P2.4-D4). Raises ``NopekitError`` naming the problem."""
        source = object.__getattribute__(self, "_lv_source")
        claims = (_peek(source, "claims") if source is not None
                  else self._lv_value("claims")) or ()
        found = acceptance_of(claims, key)
        self._lv_record(f"{ACCEPTANCE_KEY}{key}", lambda: found.digest)
        self._lv_record(f"{SHAPE_KEY}{key}", lambda: found.shape)
        if found.problem:
            raise NopekitError(found.problem)
        trace = object.__getattribute__(self, "_lv_trace")
        if trace is not None and isinstance(getattr(trace, "acceptances", None), dict):
            trace.acceptances.setdefault(key, copy.deepcopy(found.condition))
        return copy.deepcopy(found.condition)

    def _plain_ledger(self, memo: dict | None = None) -> Ledger:
        values = {name: getattr(self, name) for name in _LEDGER_FIELDS}
        return Ledger(**copy.deepcopy(values, memo if memo is not None else {}))

    def __copy__(self) -> Ledger:
        return Ledger(**{name: getattr(self, name) for name in _LEDGER_FIELDS})

    def __deepcopy__(self, memo: dict) -> Ledger:
        return self._plain_ledger(memo)

    def __reduce_ex__(self, protocol: Any) -> tuple:
        return (Ledger.from_dict, (self.to_dict(),))

    def __reduce__(self) -> tuple:
        return self.__reduce_ex__(2)


# --------------------------------------------------------------------------- #
# ModelProxy
# --------------------------------------------------------------------------- #
#: What the proxy answers itself, without calling it a use of the model: copying
#: a context must not count as reading its model, or every sealed fixture that
#: copies ``ctx`` would tie its gate to the whole projection.
_PROXY_OWN = frozenset({"_mp_target", "_mp_trace", "__deepcopy__", "__copy__",
                        "__bool__"})


class ModelProxy:
    """``ctx.model`` as a gate sees it: the first real use is recorded.

    ``ModelProxy(target, trace)``. Any attribute access, ``repr``, comparison,
    call or iteration sets ``trace.model_used``; rho then carries the whole
    projection's digest and the model's code closure (U16), because a gate that
    reaches the model directly could have read anything in it. Copying the
    proxy (``copy.copy``, ``copy.deepcopy``, ``dataclasses.replace`` of the
    context) and truth-testing it do not count. ``None`` is never proxied, so
    ``ctx.model is None`` stays true — and invisible to rho (a named residual:
    no bundled gate touches ``ctx.model``). *Rejected:* ``__getattribute__`` on
    the context itself — ``run_gate``'s ``dataclasses.replace`` and every sealed
    fixture read every field (packs:H10).
    """

    __slots__ = ("_mp_target", "_mp_trace")

    def __init__(self, target: Any, trace: GateTrace | None) -> None:
        object.__setattr__(self, "_mp_target", target)
        object.__setattr__(self, "_mp_trace", trace)

    def _mp_use(self) -> Any:
        trace = object.__getattribute__(self, "_mp_trace")
        if trace is not None:
            trace.model_used = True
        return object.__getattribute__(self, "_mp_target")

    def __getattribute__(self, name: str) -> Any:
        if name in _PROXY_OWN:
            return object.__getattribute__(self, name)
        return getattr(ModelProxy._mp_use(self), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(ModelProxy._mp_use(self), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(ModelProxy._mp_use(self), name)

    def __bool__(self) -> bool:
        return bool(object.__getattribute__(self, "_mp_target"))

    def __deepcopy__(self, memo: dict) -> "ModelProxy":
        return self

    def __copy__(self) -> "ModelProxy":
        return self

    def __repr__(self) -> str:
        return repr(ModelProxy._mp_use(self))

    def __str__(self) -> str:
        return str(ModelProxy._mp_use(self))

    def __dir__(self) -> list:
        return dir(ModelProxy._mp_use(self))

    def __eq__(self, other: Any) -> Any:
        if isinstance(other, ModelProxy):
            other = ModelProxy._mp_use(other)
        return ModelProxy._mp_use(self) == other

    def __ne__(self, other: Any) -> Any:
        return not self.__eq__(other)

    def __hash__(self) -> int:
        return hash(ModelProxy._mp_use(self))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return ModelProxy._mp_use(self)(*args, **kwargs)

    def __getitem__(self, key: Any) -> Any:
        return ModelProxy._mp_use(self)[key]

    def __iter__(self):
        return iter(ModelProxy._mp_use(self))

    def __len__(self) -> int:
        return len(ModelProxy._mp_use(self))

    def __contains__(self, item: Any) -> bool:
        return item in ModelProxy._mp_use(self)

    def __reduce_ex__(self, protocol: Any) -> Any:
        return ModelProxy._mp_use(self).__reduce_ex__(protocol)


def _proxied(value: Any) -> Any:
    """``value`` with every ``ModelProxy`` around it unwrapped WITHOUT using it
    — for the spine's own comparisons, as ``_plain_tier`` is for a tier.
    ``type(...) is``, never ``isinstance``: an ``isinstance`` miss asks the
    object for ``__class__``, which a proxy answers by using its model."""
    while type(value) is ModelProxy:
        value = object.__getattribute__(value, "_mp_target")
    return value


# --------------------------------------------------------------------------- #
# TierRead
# --------------------------------------------------------------------------- #
def _plain_tier(value: Any) -> Any:
    """``value`` with a ``TierRead`` unwrapped WITHOUT recording a read — for
    the spine's own comparisons, which are not the gate's. Anything else is
    returned as it is."""
    if type(value) is TierRead:
        return object.__getattribute__(value, "_tr_value")
    return value


def _note_tier(trace: Any, value: int) -> None:
    """``value`` was read as ``ctx.tier``: record it on ``trace`` and on every
    trace opened inside ``trace``'s window since — a ``load_file`` loader's (its
    hit replays it to the next gate) or a nested gate's. Never on the traces
    around it: a tier a gate hands a nested gate is the gate's own choice."""
    if trace is None:
        return
    targets = [trace]
    for index, open_trace in enumerate(_STACK):
        if open_trace is trace:
            targets.extend(t for t in _STACK[index + 1:] if t is not trace)
            break
    for target in targets:
        target._note_tier(value)


#: What ``ctx.tier.__class__`` reports: an ``int`` subclass that is never
#: instantiated, named for the view. ``isinstance(ctx.tier, int)`` holds through
#: it, and an error that names the type names this one: with plain ``int`` there,
#: ``json.dumps(ctx.tier)`` said "Object of type int is not JSON serializable",
#: which reads as a bug in json (found writing this). ``type(ctx.tier)`` is still
#: ``TierRead``.
_TIER_CLASS = type("TierRead", (int,), {"__module__": __name__,
                                        "__doc__": "What ctx.tier reports as its class."})


def _tier_binary(fn: Callable[[Any, Any], Any], *, reflected: bool = False) -> Callable:
    def method(self: "TierRead", other: Any) -> Any:
        value = TierRead._tr_use(self)
        if type(other) is TierRead:
            other = TierRead._tr_use(other)
        return fn(other, value) if reflected else fn(value, other)
    return method


def _tier_unary(fn: Callable[..., Any]) -> Callable:
    def method(self: "TierRead", *args: Any) -> Any:
        return fn(TierRead._tr_use(self), *args)
    return method


class TierRead:
    """``ctx.tier`` as a gate sees it: the sweep's tier, and every use of the
    value is a read.

    ``TierRead(value, trace)``. ``GateContext`` tells a gate it may use the tier
    "to pick a cheaper path", and ``sweep`` stamps the sweep's own — but no view
    recorded that a gate had looked, so rho never keyed it. A gate passing on
    its tier-0 path was served ``pass cached fresh`` to ``check --tier 2``,
    whose path never ran; ``--force`` there FAILed it (review round 1,
    ``probe.tier``). Now comparing, hashing, formatting, converting, indexing
    with it, arithmetic, truth, pickling and any ``int`` attribute record the
    value on ``trace`` (``GateTrace.tier``), and rho carries it (``Reads.tier``).
    Copying it (``copy``, ``deepcopy``, ``dataclasses.replace`` of the context)
    and passing it around are not reads; ``isinstance(t, int)`` is, and is True.

    Not an ``int`` subclass, on purpose. CPython serves an ``int`` subclass's
    value from its digits without calling a method wherever it wants an index —
    ``table[ctx.tier]``, ``range(ctx.tier)``, a slice — so the natural way to
    "pick a path" would have recorded nothing. Here every extraction goes
    through ``__index__``, ``__int__`` or an operator. The cost: C code that
    type-checks for ``int`` — ``json.dumps(ctx.tier)`` — raises (loudly: the gate
    errors, never passes); ``int(ctx.tier)`` is the plain value, and a read.
    *Rejected:* recording at attribute access on the context (``run_gate``'s
    ``dataclasses.replace`` and every fixture read every field, as for the
    model); keying rho on the tier for every gate (the six bracket gates never
    read it, and would re-run and re-write per tier); a static scan for
    ``.tier`` in the gate's closure (blind to ``getattr`` and to a helper
    outside it, and it keys a gate on a branch it did not take).
    """

    __slots__ = ("_tr_value", "_tr_trace")

    def __init__(self, value: Any, trace: Any) -> None:
        object.__setattr__(self, "_tr_value", int(_plain_tier(value)))
        object.__setattr__(self, "_tr_trace", trace)

    def _tr_use(self) -> int:
        value = object.__getattribute__(self, "_tr_value")
        _note_tier(object.__getattribute__(self, "_tr_trace"), value)
        return value

    @property                                      # type: ignore[misc]
    def __class__(self) -> type:                   # isinstance(ctx.tier, int): a read, True
        TierRead._tr_use(self)
        return _TIER_CLASS

    def __getattr__(self, name: str) -> Any:        # bit_length, real, to_bytes, ...
        if name.startswith("_tr_"):
            raise AttributeError(name)
        return getattr(TierRead._tr_use(self), name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("ctx.tier is read-only in a gate's view")

    def __copy__(self) -> "TierRead":
        return self

    def __deepcopy__(self, memo: dict) -> "TierRead":
        return self

    def __reduce_ex__(self, protocol: Any) -> tuple:
        return (int, (TierRead._tr_use(self),))

    def __reduce__(self) -> tuple:
        return self.__reduce_ex__(2)

    __lt__ = _tier_binary(operator.lt)
    __le__ = _tier_binary(operator.le)
    __eq__ = _tier_binary(operator.eq)             # type: ignore[assignment]
    __ne__ = _tier_binary(operator.ne)             # type: ignore[assignment]
    __gt__ = _tier_binary(operator.gt)
    __ge__ = _tier_binary(operator.ge)
    __add__ = _tier_binary(operator.add)
    __radd__ = _tier_binary(operator.add, reflected=True)
    __sub__ = _tier_binary(operator.sub)
    __rsub__ = _tier_binary(operator.sub, reflected=True)
    __mul__ = _tier_binary(operator.mul)
    __rmul__ = _tier_binary(operator.mul, reflected=True)
    __truediv__ = _tier_binary(operator.truediv)
    __rtruediv__ = _tier_binary(operator.truediv, reflected=True)
    __floordiv__ = _tier_binary(operator.floordiv)
    __rfloordiv__ = _tier_binary(operator.floordiv, reflected=True)
    __mod__ = _tier_binary(operator.mod)
    __rmod__ = _tier_binary(operator.mod, reflected=True)
    __divmod__ = _tier_binary(divmod)
    __rdivmod__ = _tier_binary(divmod, reflected=True)
    __pow__ = _tier_binary(operator.pow)
    __rpow__ = _tier_binary(operator.pow, reflected=True)
    __lshift__ = _tier_binary(operator.lshift)
    __rlshift__ = _tier_binary(operator.lshift, reflected=True)
    __rshift__ = _tier_binary(operator.rshift)
    __rrshift__ = _tier_binary(operator.rshift, reflected=True)
    __and__ = _tier_binary(operator.and_)
    __rand__ = _tier_binary(operator.and_, reflected=True)
    __or__ = _tier_binary(operator.or_)
    __ror__ = _tier_binary(operator.or_, reflected=True)
    __xor__ = _tier_binary(operator.xor)
    __rxor__ = _tier_binary(operator.xor, reflected=True)
    __neg__ = _tier_unary(operator.neg)
    __pos__ = _tier_unary(operator.pos)
    __abs__ = _tier_unary(abs)
    __invert__ = _tier_unary(operator.invert)
    __bool__ = _tier_unary(bool)
    __int__ = _tier_unary(int)
    __index__ = _tier_unary(int)
    __float__ = _tier_unary(float)
    __complex__ = _tier_unary(complex)
    __hash__ = _tier_unary(hash)                   # type: ignore[assignment]
    __round__ = _tier_unary(round)
    __trunc__ = _tier_unary(math.trunc)
    __floor__ = _tier_unary(math.floor)
    __ceil__ = _tier_unary(math.ceil)
    __str__ = _tier_unary(str)
    __repr__ = _tier_unary(repr)
    __format__ = _tier_unary(format)


# --------------------------------------------------------------------------- #
# the sweep's file memo, as a gate holds it
# --------------------------------------------------------------------------- #
#: What every refused use of ``ctx.memo`` says: what the memo is, and the one way
#: to share a file between gates that keeps it an input of each.
_MEMO_REFUSED = ("ctx.memo is the sweep's file memo, and only ctx.load_file may use it: "
                 "share a file between gates with ctx.load_file(path, loader), which "
                 "records it as a read of every gate that asks — a value one gate "
                 "leaves in the memo is the next gate's input with no trace of either")


def _refuse_memo(*_args: Any, **_kw: Any) -> Any:
    raise _v.GateMemoError(_MEMO_REFUSED)


class SweepMemo:
    """``ctx.memo`` as every context holds it: a handle to the sweep's file memo
    that only ``GateContext.load_file`` opens (``memo_entries``).

    ``load_file`` keeps each entry's read set and replays it on every hit, so a
    file several gates share is an input of each. Anything else a gate did with
    the dict itself was a channel between two gates that no trace records — the
    review's ``ffr3/p2`` repro (``GateMemoError``) — so every mapping use raises
    ``GateMemoError``, naming ``load_file``: ``get``, ``[k]``, ``[k] = v``,
    ``in``, ``len``, iteration, ``{**m}``, ``dict(m)``, ``m | {}``, and any
    other attribute. It answers two things, neither of which is an entry:
    ``is None`` (a context no sweep made has no memo, and fdm-print asks), and
    truth, always True. Copying a context shares its memo (``copy`` and
    ``deepcopy`` return it, as ``dataclasses.replace`` does); pickling one — a
    gate shipping its context to a worker process — hands the worker an EMPTY
    memo of its own, so the entries never leave the sweep (and a worker's own
    reads are the gate's opaque channel already).

    Not a ``dict`` and not a mapping, on purpose: every protocol a dict answers
    would have to be refused one by one, and ``ParamTrace`` shows how many there
    are (S-25) — an object with none of them refuses the one nobody listed too.
    *Rejected:* recording an opaque channel on each direct use instead of
    refusing it. The gate would run, never be Fresh, and still hand the next
    gate a value it computed — a cost paid on every check for a channel with no
    use ``load_file`` does not already serve; and the plain ``dict`` the view
    held until now is the defect itself. Named residual: ``SweepMemo._entries``,
    the private slot, is reachable by a gate that goes looking for it — that is
    no longer plausible code.
    """

    __slots__ = ("_entries",)

    def __init__(self, entries: dict | None = None) -> None:
        object.__setattr__(self, "_entries", {} if entries is None else entries)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)      # a protocol probe: the plain answer
        raise _v.GateMemoError(f"ctx.memo.{name}: {_MEMO_REFUSED}")

    def __setattr__(self, name: str, value: Any) -> None:
        raise _v.GateMemoError(_MEMO_REFUSED)

    __delattr__ = __getitem__ = __setitem__ = __delitem__ = _refuse_memo
    __contains__ = __iter__ = __reversed__ = __len__ = _refuse_memo
    __or__ = __ror__ = __ior__ = _refuse_memo

    def __bool__(self) -> bool:
        return True

    def __copy__(self) -> "SweepMemo":
        return self

    def __deepcopy__(self, memo: dict) -> "SweepMemo":
        return self

    def __reduce_ex__(self, protocol: Any) -> tuple:
        return (SweepMemo, ())

    def __reduce__(self) -> tuple:
        return self.__reduce_ex__(2)

    def __repr__(self) -> str:
        return "SweepMemo(<ctx.load_file's>)"


def memo_entries(memo: Any) -> dict | None:
    """The dict behind ``memo``: a ``SweepMemo``'s entries, a plain dict itself (a
    context a caller built by hand, as the tests do), else ``None`` — no memo,
    and ``load_file`` simply loads."""
    if type(memo) is SweepMemo:
        return object.__getattribute__(memo, "_entries")
    return memo if isinstance(memo, dict) else None


def sweep_memo(memo: Any = None) -> SweepMemo:
    """``memo`` as the handle a sweep hands its gates: a ``SweepMemo`` as it is, a
    plain dict wrapped with its entries shared (a caller that brought one sees
    what the sweep loaded into it), anything else a new, empty one."""
    if type(memo) is SweepMemo:
        return memo
    return SweepMemo(memo if isinstance(memo, dict) else None)


# --------------------------------------------------------------------------- #
# the traced context
# --------------------------------------------------------------------------- #
def traced_context(ctx: Any, trace: GateTrace, *, readonly: bool = True) -> Any:
    """The context a gate (``readonly=True``) or a control's fixture
    (``readonly=False``) actually receives.

    ``dataclasses.replace`` of ``ctx`` — the same type, every other field
    untouched — with ``params`` a ``ParamTrace`` (read-only for a gate; a
    writable host copy recording host reads for a fixture), ``ledger`` a
    ``LedgerView``, ``extra`` a shallow private copy (fdm-print's mesh cache
    rode on a shared ``extra``, S-27), ``model`` a ``ModelProxy`` (``None``
    stays ``None``), and ``trace`` set when the context type has that field.
    ``memo`` is shared — one per sweep is the point of it — but as a
    ``SweepMemo``, the handle only ``load_file`` opens: a plain dict there (a
    context a caller or a fixture built by hand) is wrapped, entries shared, and
    a ``SweepMemo`` is kept as it is, so every view of one sweep holds the same
    one. What slipped through while it was the dict itself (review,
    ``ffr3/p2``): a gate cached a parsed table in ``ctx.memo`` directly, and
    the next gate's hit keyed no file — S-27, which the ``extra`` copy closed
    for ``extra`` only.

    ``tier``: a GATE's view wraps an integer tier in a ``TierRead`` on ``trace``.
    A ``TierRead`` already there is kept as it is — the host's tier passed
    through a fixture, or a gate's own view handed to a nested gate — so its
    reads land where the value came from. A CONTROL trace's views wrap nothing:
    the sweep's tier reaches a control already wrapped (``_control_host``), and
    a plain integer there is one the fixture chose — a constant of the fixture,
    not an input of the control. Keying it would miss the control entry at
    every other sweep tier and re-run it on every check.

    Not a ``GateContext`` subclass: defining one here would make this module
    import ``gates``, which imports this module.
    """
    names = {f.name for f in dataclasses.fields(ctx)}
    params = getattr(ctx, "params", None)
    changes: dict[str, Any] = {
        "params": ParamTrace({} if params is None else params, trace,
                             readonly=readonly, host=not readonly),
        "extra": dict(getattr(ctx, "extra", None) or {}),
    }
    memo = getattr(ctx, "memo", None)
    if isinstance(memo, dict):
        changes["memo"] = SweepMemo(memo)
    ledger = getattr(ctx, "ledger", None)
    changes["ledger"] = None if ledger is None else LedgerView(ledger, trace)
    model = getattr(ctx, "model", None)
    changes["model"] = None if model is None else ModelProxy(model, trace)
    tier = getattr(ctx, "tier", None)
    if (type(tier) is not TierRead and getattr(trace, "kind", "gate") != "control"
            and isinstance(tier, int) and not isinstance(tier, bool)):
        changes["tier"] = TierRead(tier, trace)
    if "trace" in names:
        changes["trace"] = trace
    return dataclasses.replace(ctx, **{k: v for k, v in changes.items() if k in names})


# --------------------------------------------------------------------------- #
# the audit hook
# --------------------------------------------------------------------------- #
#: Traces currently open, innermost last. Process-global on purpose: a fixture's
#: nested ``run_gate`` (fluids' ``transitional_line``, packs:H14) must feed both
#: traces, and a gate's worker threads read files too — thread-local routing
#: would miss them.
_STACK: list = []

#: How many times this process has called ``sys.addaudithook``: 0, then 1,
#: forever. Audit hooks cannot be removed; a second one would double every
#: record and every cost.
_HOOK_INSTALLS = 0
_HOOK_LOCK = threading.Lock()

#: Re-entrancy guard, per thread. What slipped through while writing the hook:
#: ``sys._getframe`` raises an audit event of its own, so a hook that asks for
#: its caller's frame re-enters itself — and a hook that raises aborts the
#: operation being audited, here every ``open`` in the process.
_BUSY = threading.local()

#: Modules whose OWN file activity is never a gate input, whatever it touches:
#: zipimport (an archive on ``sys.path`` is code) and importlib.metadata (below).
_EXCLUDED_MODULES = frozenset({"zipimport", "importlib.metadata"})

#: Modules that read a module's SOURCE on the program's behalf: import machinery
#: (the ``.pyc`` and source opens, the ``.pyc`` writes and the ``sys.path``
#: listings of every import — ``import bracket`` lists ``model/``, whose listing
#: changes once ``__pycache__`` appears), and linecache, tokenize, warnings and
#: traceback, which read source files to quote a line in a message (the first
#: warning only, which makes it order-dependent too). Everything they do is
#: dropped EXCEPT a read, or a stat, of a path that is not a module's source
#: (``_module_source``). What slipped through (review round 1, ``probe.
#: linecache``): these modules were excluded whole, so a gate that read its
#: limit with ``linecache.getline`` — or ``tokenize.open``, or
#: ``pkgutil.get_data``, which reads through ``FileLoader.get_data`` — recorded
#: ``files={}``, and a plain check served its PASS after the file went to 0.
#: *Rejected:* matching the path against ``sys.modules``' ``__file__``s (a
#: helper loaded by path with ``spec_from_file_location``, fdm-print's way, is
#: in no ``sys.modules``, and ``exec`` of a compiled file leaves no module at
#: all — both would have their tracebacks recorded as reads).
_SOURCE_READERS = frozenset({
    "importlib._bootstrap", "importlib._bootstrap_external",
    "_frozen_importlib", "_frozen_importlib_external",
    "linecache", "tokenize", "warnings", "traceback",
})

#: The import system proper among ``_SOURCE_READERS``: the modules that LOAD a
#: module's source, as against quoting a line of it. A read of a source by
#: these, while a window is open and no load is being recorded
#: (``modelio.recording``), is the stock import system loading code for the
#: gate that is running — ``_on_import_read``. The formatters stay out: a
#: warning reads its source on the first warning only, which would key a
#: gate on what warned before it.
_IMPORT_SYSTEM = frozenset({
    "importlib._bootstrap", "importlib._bootstrap_external",
    "_frozen_importlib", "_frozen_importlib_external",
})

#: What a module's source is spelled as: the suffixes ``SourceFileLoader``
#: compiles (``.pyw`` is Windows'; listed everywhere so an entry reads the same
#: on every machine). Bytecode is ``_library_path``'s. Named residual: a data
#: file named ``*.py`` read through linecache is taken for source and dropped.
_SOURCE_SUFFIXES = (".py", ".pyw")

#: And every submodule of these. ``importlib.metadata`` is import machinery in
#: all but name: distribution discovery. What slipped through the first list
#: (measured by U16's R-4 sweep over every bundled baseline): numpy.testing asks
#: ``importlib.metadata.distribution(...)`` at import time, which LISTS every
#: ``sys.path`` entry — the checkout's ``src/``, the script's directory, a pack's
#: ``gates/`` left on the path — so the first mesh gate of every process carried
#: ``file-outside-project`` channels no later gate did: never Fresh, and a
#: different entry for ``--only`` than for a full sweep. Library versions are
#: provenance (``instruments_for``), never rho.
_EXCLUDED_PREFIXES = tuple(f"{name}." for name in ("importlib.metadata",))
_EXCLUDED_CODE = frozenset({"<frozen zipimport>"})
_SOURCE_READER_CODE = frozenset({
    "<frozen importlib._bootstrap>", "<frozen importlib._bootstrap_external>",
})

#: ``_frame_kind``'s answers: a frame whose file activity is dropped whole, and
#: one that is a source reader.
_EXCLUDED = "excluded"
_SOURCE = "source"

#: Arguments beyond this many in one ``argv`` are not checked for files: a
#: process started with ten thousand arguments is opaque already.
_ARGV_FILES_MAX = 256


class _Window:
    """``with tracing(trace):`` — push on enter, pop (by identity) on exit.

    The pop runs before any ``except`` clause of the caller, so a traceback the
    caller formats after the block is never inside the window (packs:H2). The
    push forgets linecache's data lines first (``_forget_data_lines``), so a
    file read through it is opened, and seen, inside this window.
    """

    __slots__ = ("trace",)

    def __init__(self, trace: GateTrace) -> None:
        self.trace = trace

    def __enter__(self) -> GateTrace:
        _install_hook()
        _v._forget_data_lines()
        _STACK.append(self.trace)
        return self.trace

    def __exit__(self, *exc: Any) -> bool:
        for i in range(len(_STACK) - 1, -1, -1):
            if _STACK[i] is self.trace:
                del _STACK[i]
                break
        return False


def _module_source(path: str) -> bool:
    """Whether ``path`` is spelled as a module's source (``_SOURCE_SUFFIXES``)."""
    return os.path.normcase(path).endswith(_SOURCE_SUFFIXES)


def _forget_data_lines() -> None:
    """Drop every line linecache holds for a file that is not a module's source.

    linecache is a memo: ``getline`` serves a file it has read once from
    ``linecache.cache`` with no open and no stat. What slipped through with the
    source-reader rule alone: the admission control runs its gate first, in the
    same process, on the same root, so the gate's real run was a hit that opened
    nothing and keyed no file — the ``lru_cache`` hole of review round 2
    (``modelio.clear_caches``), in the standard library. Sources, and the lazy
    and pseudo-named entries (``<doctest ...>``, code registered by a tool) that
    cannot be read again, are kept: a traceback quotes those, and no gate
    decides on them. *Rejected:* ``linecache.clearcache()`` (it drops exactly
    those, and a traceback formatted later has nothing to quote).
    """
    cache = getattr(linecache, "cache", None)
    if not isinstance(cache, dict):
        return
    for name in list(cache):
        if (isinstance(name, str) and not (name.startswith("<") and name.endswith(">"))
                and not _module_source(name)):
            cache.pop(name, None)


def tracing(trace: GateTrace) -> _Window:
    """Route every file, directory, process and network event — and every
    existence, kind or size question (``_stat_probe``), every sqlite database
    opened and every environment variable read — to ``trace`` while the block
    runs (and to every enclosing trace as well).

    The hook is installed on the first push, at most once per process, and does
    nothing at all while no window is open.
    """
    return _Window(trace)


def replay(recorded: GateTrace, trace: GateTrace | None = None) -> None:
    """Record again what the hook and the stat probes routed to ``recorded``:
    its reads, module sources, stats, writes, listed directories and opaque
    channels — into
    every trace open now, and into ``trace`` (the calling view's own) even when
    no window is open around it.

    For work done once and consumed many times: ``GateContext.load_file`` runs a
    loader under a trace of its own on a miss and replays that trace on every
    hit, so each caller records every file the loader opened, not only the one
    it was handed. What slipped through before this existed: the hit reported
    the named file alone, so a ``.gltf``'s ``.bin`` buffers were inputs of the
    gate that missed and of no gate that hit — bundled ``fdm.bridge_span`` kept a
    Fresh PASS after its buffers moved, and failed at 54 mm against a 30 mm limit
    when forced (review round 1).

    Reads and stats go first and writes after, which rebuilds ``recorded``'s
    own view of each path: a path it read and then wrote is ``self_modified``
    here too, and one it wrote and then read is its output, never a read. The hook's filters
    (library paths, import machinery) already ran when ``recorded`` was filled.
    Params, the ledger and the model are the views' channels, not the hook's,
    and are not replayed. The tier is replayed: a loader closing over its
    gate's view that reads ``ctx.tier`` records it on the loader's own trace
    (``_note_tier`` routes a read to the traces opened inside its view's), so
    the value it loaded is keyed on the tier for every gate the entry serves.
    *Rejected:* re-raising the ``open`` events through
    ``sys.audit`` as ``_report_read`` does for one path (a listing and a child
    process have no event a replay could raise without running them).
    """
    targets: list = []
    for target in (*_STACK, trace):
        if target is None or target is recorded or any(t is target for t in targets):
            continue
        targets.append(target)
    for target in targets:
        for path in recorded.files_read:
            target._note_read(path)
        for path in recorded.sources:
            target._note_source(path)
        for path in recorded.stats:
            target._note_stat(path, recorded.stat_existed(path))
        for path in sorted(recorded.files_written):
            target._note_write(path)
        target.dirs.update(recorded.dirs)
        target.opaque.update(recorded.opaque)
        if recorded.tier is not None:
            target._note_tier(recorded.tier)


def _install_hook() -> None:
    global _HOOK_INSTALLS
    if _HOOK_INSTALLS:
        return
    with _HOOK_LOCK:
        if _HOOK_INSTALLS:
            return
        _library_roots()             # computed here, outside any window
        _install_env_recorder()
        sys.addaudithook(_audit)
        _HOOK_INSTALLS += 1
        _v._HOOK_INSTALLS = _HOOK_INSTALLS


@functools.lru_cache(maxsize=1)
def _library_roots() -> tuple[frozenset, tuple, tuple]:
    """``(roots, root + sep prefixes, kept prefixes)``: directories whose contents
    are never a gate input, and the one carve-out from them.

    The interpreter's prefixes and library directories, site-packages, the USER
    site (trimesh and numpy live in ``~/.local`` on the machine this was written
    on — without it every mesh gate's entry would name numpy's own files), the
    installed nopekit package, ``/proc``, ``/sys``, ``/dev``. Machine-specific
    reads no gate decides on; recording them would make every entry stale on
    every other machine. Their versions are provenance (``instruments``), never
    rho. *Rejected:* recording them as opaque (a gate touching any library that
    reads ``/proc`` would never be Fresh). Named residual: a project that lives
    inside the interpreter's prefix would have its own reads dropped.

    **Kept:** the packs that ship inside the wheel. ``pyproject.toml`` maps
    ``packs/`` onto ``nopekit/bundled/``, which sits under both site-packages
    and the nopekit package — so without this carve-out an installed spine
    would drop every read a bundled pack gate makes of its own data files, and a
    release that changed only a pack's data table would leave its PASSes Fresh.
    A pack is a pack (classification's pack-dir rule), wherever pip put it.
    """
    import site
    import sysconfig

    candidates: list[Any] = [sys.prefix, sys.base_prefix, sys.exec_prefix,
                             getattr(sys, "base_exec_prefix", "")]
    try:
        paths = sysconfig.get_paths()
        candidates += [paths.get(key) for key in ("stdlib", "platstdlib",
                                                  "purelib", "platlib")]
    except Exception:
        pass
    for getter in ("getsitepackages", "getusersitepackages"):
        try:
            found = getattr(site, getter)()
            candidates += [found] if isinstance(found, str) else list(found or ())
        except Exception:
            pass
    package = os.path.dirname(os.path.abspath(_v.__file__))
    candidates.append(package)
    if os.name == "posix":
        candidates += ["/proc", "/sys", "/dev"]
    roots: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        for spelling in (os.path.abspath(candidate), os.path.realpath(candidate)):
            spelling = os.path.normcase(os.path.normpath(spelling))
            if not _v._is_fs_root(spelling):
                roots.add(spelling)
    bundled = os.path.join(package, "bundled")
    kept = tuple(sorted({os.path.normcase(os.path.normpath(spelling)) + os.sep
                         for spelling in (os.path.abspath(bundled),
                                          os.path.realpath(bundled))}))
    return frozenset(roots), tuple(sorted(root + os.sep for root in roots)), kept


def _library_path(path: str) -> bool:
    roots, prefixes, kept = _library_roots()
    norm = os.path.normcase(path)
    if norm.endswith(".pyc"):
        return True
    if norm.startswith(kept):
        return False
    return norm in roots or norm.startswith(prefixes)


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, int):
        return None
    try:
        text = os.fspath(value)
    except TypeError:
        return None
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    if not isinstance(text, str) or not text or "\x00" in text:
        return None
    return text


def _path_arg(value: Any, base: str | None = None) -> str | None:
    text = _text(value)
    if text is None or (text.startswith("<") and text.endswith(">")):
        # A pseudo-filename ("<unknown>", "<string>") names code, not a file.
        # What slipped through on 3.13: traceback's caret anchors ast.parse a
        # line fragment, and the SyntaxError that often raises makes CPython
        # open "<unknown>" to quote the line — an `open` event from the `ast`
        # frame, during every traceback a gate formats.
        return None
    if base and not os.path.isabs(text):
        text = os.path.join(base, text)
    return os.path.abspath(text)


def _open_intent(mode: Any, flags: Any) -> tuple[bool, bool]:
    """``(reads prior bytes, writes)`` from an ``open`` event's mode, or from
    its flags when the mode is ``None`` (``os.open``)."""
    if isinstance(mode, str):
        plus = "+" in mode
        writes = plus or any(c in mode for c in "wax")
        reads = "r" in mode or ("a" in mode and plus) or not writes
        return reads, writes
    flags = flags if isinstance(flags, int) else 0
    access = flags & 3                      # O_RDONLY 0, O_WRONLY 1, O_RDWR 2
    writes = access in (1, 2) or bool(flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND))
    reads = access in (0, 2) and not flags & os.O_TRUNC
    return reads, writes


def _on_open(traces: tuple, args: tuple) -> None:
    path = _path_arg(args[0] if args else None)
    if path is None or _library_path(path):
        return
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    reads, writes = _open_intent(mode, flags)
    if mode is None and not writes and (
            isinstance(flags, int) and flags & getattr(os, "O_DIRECTORY", 0)
            or os.path.isdir(path)):
        return                              # a directory fd (rmtree, fsync): no bytes read
    for trace in traces:
        if reads:
            trace._note_read(path)
        if writes:
            trace._note_write(path)


def _on_source_read(traces: tuple, args: tuple) -> None:
    """An ``open`` by a source reader (``_SOURCE_READERS``): recorded only when
    it reads, writes nothing, and names a file that is not a module's source —
    a gate's data read through ``linecache.getline``, ``tokenize.open`` or
    ``pkgutil.get_data``. The ``.pyc`` an import writes, and the sources it and
    the formatters read, stay the import system's and the formatter's."""
    path = _path_arg(args[0] if args else None)
    if path is None or _module_source(path):
        return
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    reads, writes = _open_intent(mode, flags)
    if reads and not writes:
        _on_open(traces, args)


def _on_import_read(traces: tuple, args: tuple) -> None:
    """An ``open`` by the import system (``_IMPORT_SYSTEM``) while no load is
    being recorded: the STOCK import system loading a module for the code that
    is running — ``importlib.import_module(name)``, a lazy ``import`` in a gate
    body, ``spec_from_file_location`` by hand. Its source is noted
    (``GateTrace.sources``) when the open reads and writes nothing; so is the
    source of a ``__pycache__`` file it reads, because a valid bytecode file is
    read INSTEAD of the source, and the stock import asks for it first whether
    it exists or not — keyed by the pyc it would be missed exactly when a pyc
    was left behind. ``Reads.from_trace`` keys a source under the project or a
    pack and drops the rest.

    What slipped through (admission review, round 2, c): a module's source read
    by the import system was dropped whole, as the closure's business — and
    outside a recorded load no closure records it, so a gate's
    ``importlib.import_module(name)`` of a local helper keyed nothing of it.
    Named residual: the module is loaded once per process, so only the run that
    loaded it keys it; a later one is served it from ``sys.modules`` and opens
    nothing. A literal name is in the gate's code closure instead
    (``modelio``'s static walk), and ``doctor``'s ``dynamic-imports`` row names
    every name a value decides. *Rejected:* recording it in ``files_read`` —
    a module from anywhere else on ``sys.path`` (a test helper, a checkout of a
    library) would be an opaque ``file-outside-project`` channel, and the gate
    never Fresh, for code that is no input of this project."""
    path = _path_arg(args[0] if args else None)
    if path is None:
        return
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    reads, writes = _open_intent(mode, flags)
    if not reads or writes:
        return
    if os.path.normcase(path).endswith(_v._BYTECODE):
        try:
            path = importlib.util.source_from_cache(path)
        except (ValueError, NotImplementedError):
            return                          # sourceless, or no cache tag: not a source
    elif not _module_source(path):
        return                              # data through get_data: _on_source_read's
    if _library_path(path):
        return
    for trace in traces:
        trace._note_source(path)


def _sqlite_target(database: str) -> tuple[str | None, bool]:
    """``(file, writable)`` for ``sqlite3.connect(database)``: the file the
    connection opens — ``None`` for a private in-memory or temporary database,
    which nothing outside the gate can have written — and whether it may write
    it. A ``file:`` name is read as a URI (SQLite's own rule once ``uri=True``,
    which the audit event does not carry): its path percent-decoded, a
    ``localhost`` authority allowed, ``mode=ro`` or ``immutable=1`` read-only,
    ``mode=memory`` no file at all."""
    if database in ("", ":memory:"):
        return None, False
    if not database.startswith("file:"):
        return database, True
    rest = database[len("file:"):].split("#", 1)[0]
    rest, _, query = rest.partition("?")
    if rest.startswith("//"):
        authority, slash, tail = rest[2:].partition("/")
        if authority.lower() not in ("", "localhost"):
            return None, False                  # SQLite refuses it: nothing is opened
        rest = slash + tail
    options = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
    if options.get("mode") == "memory" or rest in ("", ":memory:"):
        return None, False
    readonly = (options.get("mode") == "ro"
                or options.get("immutable", "").lower() in ("1", "yes", "true", "on"))
    return urllib.parse.unquote(rest), not readonly


def _on_sqlite(traces: tuple, args: tuple) -> None:
    """``sqlite3.connect``: a read of the database file and of its ``-wal``.

    SQLite opens its files in C, so no ``open`` event ever named them. What
    slipped through (review round 1, ``probe.sqlite``): a gate that took its
    limit from a table recorded ``files={} opaque=[]``, and a plain check served
    its PASS after the row went to 0. The ``-wal`` is part of the database a
    reader sees — in WAL mode committed rows wait there until a checkpoint moves
    them into the main file — so it is read too, missing or not. A connection
    that may write is named opaque, ``sqlite-writable:<path>``: its writes are
    C-level as well, and nothing can tell whether the gate wrote what it read
    (a result memoised in the database it reads is the S-27 shape). Open it
    ``file:<path>?mode=ro`` with ``uri=True`` and the entry can be Fresh.
    *Rejected:* a read alone for every connection (a gate that updates the row
    it read keys the updated bytes, and is Fresh on an input it never saw).
    Named residual: a database ``ATTACH``-ed from SQL, and any file a C
    extension opens itself — no event names either.
    """
    text = _text(args[0] if args else None)
    if text is None:
        return
    target, writable = _sqlite_target(text)
    path = _path_arg(target) if target is not None else None
    if path is None or _library_path(path):
        return
    for trace in traces:
        trace._note_read(path)
        trace._note_read(path + "-wal")
        if writable:
            trace.opaque.add(f"sqlite-writable:{path}")


def _on_listdir(traces: tuple, args: tuple) -> None:
    raw = args[0] if args else None
    path = _path_arg(os.curdir if raw is None else raw)
    if path is None or _library_path(path):
        return
    for trace in traces:
        trace.dirs.add(path)


def _on_rename(traces: tuple, args: tuple) -> None:
    for raw in args[:2]:
        path = _path_arg(raw)
        if path is not None and not _library_path(path):
            for trace in traces:
                trace._note_write(path)


def _on_link(traces: tuple, args: tuple) -> None:
    """``os.link(src, dst, …)``: the source's bytes now sit at ``dst`` with no
    ``open`` naming them, so the source is a read and the link is written. What
    slipped through (review of P2.5b, finding 2): a generator that hard-linked
    a project mesh into its package recorded nothing of the mesh — the article
    stayed traced, its hash unmoved by any edit of the mesh, and a pass on the
    print counted for the new bytes. (A ``src_dir_fd``/``dst_dir_fd`` is not
    followed: a relative path is read against the working directory, as
    ``open``'s is — and a package file it misplaces is one no traced write put
    there, which ``export_article`` makes untraced.)"""
    _linked(traces, _path_arg(args[0] if args else None),
            _path_arg(args[1] if len(args) > 1 else None))


def _on_symlink(traces: tuple, args: tuple) -> None:
    """``os.symlink(src, dst, …)``: what the link names is read wherever the
    link is followed — a relative ``src`` against the link's own directory."""
    dst = _path_arg(args[1] if len(args) > 1 else None)
    raw = _text(args[0] if args else None)
    src = _path_arg(raw, os.path.dirname(dst)) if raw is not None and dst else None
    _linked(traces, src, dst)


def _linked(traces: tuple, src: str | None, dst: str | None) -> None:
    for trace in traces:
        if src is not None and not _library_path(src):
            trace._note_read(src)
        if dst is not None and not _library_path(dst):
            trace._note_write(dst)


def _argv_files(argv: Any, cwd: Any) -> list[str]:
    """Arguments that name existing files: what a subprocess was handed to read."""
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)):
        return []
    base = _text(cwd) or os.getcwd()
    out: list[str] = []
    for item in list(argv)[:_ARGV_FILES_MAX]:
        path = _path_arg(item, base)
        if path is not None and not _library_path(path) and os.path.isfile(path):
            out.append(path)
    return out


def _is_library_cpu_probe(shown: str) -> bool:
    """True when a third-party library (e.g. ``numpy.testing._private.utils``)
    runs ``lscpu`` at import time to probe CPU SIMD features — not a solver
    subprocess invoked by project or pack code."""
    if shown != "lscpu":
        return False
    frame = sys._getframe(2)
    while frame is not None:
        fname = frame.f_code.co_filename
        if fname and fname != _v.__file__ and not fname.endswith("subprocess.py") \
                and not fname.startswith("<"):
            return _library_path(os.path.abspath(fname))
        frame = frame.f_back
    return False


def _process(traces: tuple, executable: Any, argv: Any, cwd: Any = None) -> None:
    """A subprocess: opaque (its own reads are invisible here), plus its argv
    files as reads. The root / pack-dir filter on those is classification's
    (U16) — the hook knows no roots."""
    name = _text(executable)
    if name is None and isinstance(argv, (list, tuple)) and argv:
        name = _text(argv[0])
    shown = os.path.basename(name) if name else "?"
    # An undecodable byte in an executable name must not become a lone
    # surrogate in a channel name the entry writer later encodes as UTF-8.
    shown = shown.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    if _is_library_cpu_probe(shown):
        return
    channel = f"subprocess:{shown or '?'}"
    files = _argv_files(argv[1:] if isinstance(argv, (list, tuple)) else argv, cwd)
    for trace in traces:
        trace.opaque.add(channel)
        for path in files:
            trace._note_read(path)


def _on_popen(traces: tuple, args: tuple) -> None:
    padded = tuple(args) + (None,) * 3
    _process(traces, padded[0], padded[1], padded[2])


def _on_system(traces: tuple, args: tuple) -> None:
    command = _text(args[0] if args else None) or ""
    words = command.split()
    _process(traces, words[0] if words else "sh", words)


def _on_exec(traces: tuple, args: tuple) -> None:
    padded = tuple(args) + (None,) * 2         # os.exec / os.posix_spawn: (path, argv, env)
    _process(traces, padded[0], padded[1])


def _on_spawn(traces: tuple, args: tuple) -> None:
    padded = tuple(args) + (None,) * 3         # os.spawn: (mode, path, argv, env)
    _process(traces, padded[1], padded[2])


def _on_fork(traces: tuple, args: tuple) -> None:
    for trace in traces:
        trace.opaque.add("subprocess:fork")


def _on_fork_exec(traces: tuple, args: tuple) -> None:
    """``_posixsubprocess.fork_exec(argv, executable_list, close_fds, pass_fds,
    cwd, ...)`` — five leading arguments whose order every CPython since 3.8 has
    kept (what follows them has changed). Raised by
    ``_process_probe``, never by the interpreter (see ``_install_process_probe``)."""
    padded = tuple(args) + (None,) * 5
    candidates = padded[1]              # the PATH candidates, bytes; all share a basename
    executable = (candidates[0] if isinstance(candidates, (list, tuple)) and candidates
                  else None)
    _process(traces, executable, padded[0], padded[4])


def _command_words(command: Any) -> list[str]:
    """A Windows command line as its words, ``CommandLineToArgvW``'s quoting near
    enough: a double-quoted run is one word, its quotes dropped. Only names a
    channel and finds argv files — the entry is opaque whatever it finds."""
    text = _text(command)
    if text is None:
        return []
    return [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"?|(\S+)', text)
            if quoted or bare]


def _on_create_process(traces: tuple, args: tuple) -> None:
    """``_winapi.CreateProcess``: ``(application_name, command_line,
    current_directory)``. Every process Windows starts goes through it, and
    multiprocessing's spawn — the only start method there — calls it directly,
    with no ``subprocess.Popen`` event before it (review round 3, ``probe.mp``)."""
    padded = tuple(args) + (None,) * 3
    _process(traces, padded[0], _command_words(padded[1]), padded[2])


#: The module that asks a running forkserver for a child, and the modules its
#: request passes through on the way to the socket: this one (the hook's own
#: frames) and ``multiprocessing.reduction`` (``sendfds``, the ``sendmsg`` that
#: hands the child its fds).
_FORKSERVER = "multiprocessing.forkserver"
_FORKSERVER_VIA = frozenset({__name__, "multiprocessing.reduction"})


def _forkserver_request() -> bool:
    """Whether the socket event being handled is a request to a forkserver: the
    first frame outside ``_FORKSERVER_VIA`` is ``multiprocessing.forkserver``'s."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__") in _FORKSERVER_VIA:
        frame = frame.f_back
    return frame is not None and frame.f_globals.get("__name__") == _FORKSERVER


def _on_network(traces: tuple, args: tuple) -> None:
    """``network`` — or, for a request to a forkserver, ``subprocess:forkserver``.

    A forkserver (the default start method on Linux from 3.14) forks each child
    from a server process started once; a later gate's child is asked for over a
    unix socket, and that request is the only event this process raises for it.
    What slipped through (review round 3, ``probe.mp``): such a child was opaque
    only by accident, named ``network`` — a gate that reads nothing remote was
    reported as reading the network, and a fix that stopped treating local
    sockets as network would have made it invisible. *Rejected:* naming every
    ``AF_UNIX`` socket a subprocess (a unix socket to a database server is not
    one), and the server's ``_forkserver_address`` (private, and per version)."""
    channel = "subprocess:forkserver" if _forkserver_request() else "network"
    for trace in traces:
        trace.opaque.add(channel)


#: Event -> handler. ``os.replace`` audits as ``os.rename`` on CPython; both
#: names are here in case another implementation does not. ``os.link`` and
#: ``os.symlink`` came with the review of P2.5b (``_on_link``). ``os.fork`` and the
#: datagram sends go beyond the plan's table: a forked child's reads are as
#: invisible as a spawned one's, and a UDP send needs no ``connect``.
#: ``_winapi.CreateProcess`` and ``_posixsubprocess.fork_exec`` are how
#: multiprocessing's spawn and forkserver methods start an interpreter; what
#: slipped through without them is ``_install_process_probe``'s story.
_HANDLERS: dict[str, Callable[[tuple, tuple], None]] = {
    "open": _on_open,
    "os.listdir": _on_listdir,
    "os.scandir": _on_listdir,
    "os.rename": _on_rename,
    "os.replace": _on_rename,
    "os.link": _on_link,
    "os.symlink": _on_symlink,
    "subprocess.Popen": _on_popen,
    "os.system": _on_system,
    "os.exec": _on_exec,
    "os.posix_spawn": _on_exec,
    "os.spawn": _on_spawn,
    "os.startfile": _on_exec,
    "os.fork": _on_fork,
    "os.forkpty": _on_fork,
    "_winapi.CreateProcess": _on_create_process,
    "_posixsubprocess.fork_exec": _on_fork_exec,
    "socket.connect": _on_network,
    "socket.sendto": _on_network,
    "socket.sendmsg": _on_network,
    "sqlite3.connect": _on_sqlite,
}


def _frame_kind(frame: Any) -> str:
    """``_EXCLUDED``, ``_SOURCE`` (a source reader's frame) or ``""``."""
    if frame is None:
        return ""
    name = frame.f_globals.get("__name__")
    code = frame.f_code.co_filename
    if (name in _EXCLUDED_MODULES or code in _EXCLUDED_CODE
            or isinstance(name, str) and name.startswith(_EXCLUDED_PREFIXES)):
        return _EXCLUDED
    if name in _SOURCE_READERS or code in _SOURCE_READER_CODE:
        return _SOURCE
    return ""


def _import_frame(frame: Any) -> bool:
    """Is ``frame`` the import system's own (``_IMPORT_SYSTEM``)?"""
    return frame is not None and (frame.f_globals.get("__name__") in _IMPORT_SYSTEM
                                  or frame.f_code.co_filename in _SOURCE_READER_CODE)


def _audit(event: str, args: tuple) -> None:
    """The one audit hook. Never raises, never opens a file, and returns at once
    while no window is open, for an event it does not handle, and while the
    loader works for itself (``modelio.bookkeeping``: a digest it takes, a
    check that a closure still holds — nobody's input)."""
    if not _STACK:
        return
    handler = _HANDLERS.get(event)
    if handler is None or getattr(_BUSY, "on", False) or _v.modelio.bookkeeping():
        return
    _BUSY.on = True
    try:
        try:
            frame = sys._getframe(1)
        except ValueError:
            frame = None
        kind = _frame_kind(frame)
        traces = tuple(_STACK)
        call = tuple(args) if isinstance(args, tuple) else ()
        if kind == _SOURCE:
            if event == "open" and traces and not _v.modelio.recording() \
                    and _import_frame(frame):
                _on_import_read(traces, call)
            handler = _on_source_read if event == "open" else None
        if kind != _EXCLUDED and handler is not None and traces:
            handler(traces, call)
    except Exception:
        pass
    finally:
        _BUSY.on = False


def _report_closure(closure: Any) -> None:
    """``modelio``'s ``on_unrecorded_load`` listener: a module was run or served
    with no load being recorded — at RUN time, by a gate, a fixture's ``make``
    or ``known_good.context`` — so every file of its closure, its code and what
    that code read at its import, is a read of every window open now. A file a
    closure holds two versions of (digest ``""``) names no bytes, and the
    windows are opaque rather than keyed on whichever is on disk.

    What slipped through without it (admission review, round 2): such a module
    joined no closure, its source read was dropped as a module's source, and
    outside ``selftest/`` no static walk covered it. A ``known_good.context``
    that loaded the live model by path made the known-good design the live one
    with no key (S-07 again: an identity fixture admitted, C1 PROVEN, while
    ``gate selftest`` said PASSED its own known-bad); a fixture helper defused
    400 -> 40 mm stayed admitted; a gate's limit loaded by path kept its PASS
    Fresh after it moved. Served from the cache, the module is reported the
    same, so the second gate to ask keys it as the first did — no rho depends
    on which gate loaded it first. Named residual: the ``nopekit.*`` modules
    outside the spine digest that such a helper imports (``spine_extras``) —
    keyed for a module's own closure by ``code_digest``, not here."""
    if not _STACK or getattr(_BUSY, "on", False):
        return
    traces = tuple(_STACK)
    for path, digest in tuple(closure.files) + tuple(closure.data):
        for trace in traces:
            if digest:
                trace._note_read(path)
            else:
                trace.opaque.add(f"code loaded at run time: two versions of {path} ran")


modelio.on_unrecorded_load(_report_closure)


# --------------------------------------------------------------------------- #
# the stat probes
# --------------------------------------------------------------------------- #
# ``os.stat`` raises no audit event, and neither does anything built on it:
# ``os.path.exists``/``isfile``/``isdir``/``getsize``/``getmtime``/``samefile``
# (genericpath), ``lexists``/``islink``/``ismount``/``realpath`` (posixpath),
# ``pathlib``'s ``stat``/``exists``/``is_file``/``is_dir``, and ``glob`` of a
# literal path. So a gate that decided on a file's existence, kind or size
# recorded nothing. What slipped through (review round 1): ``gather_mo_files``
# skips a ``modelica_sources`` entry that ``os.path.isfile`` says is not there,
# so bundled ``modelica.source_hygiene`` recorded ``{model/A.mo}``, kept a Fresh
# PASS after ``model/B.mo`` appeared, and failed ``1/2 parameter(s)
# undefendable`` when forced; a project gate passing on ``os.path.isfile(
# "inputs/cert.pdf")`` stayed Fresh after the file was deleted. The hook cannot
# see these, so the functions themselves are replaced, once, by probes that
# record and then call the original.

#: The ``os`` functions the probes replace. Every question listed above looks
#: one of these up ON ``os`` at call time, so replacing the attribute reaches
#: them all; import machinery binds ``posix.stat`` itself and is not affected.
#: *Rejected:* wrapping each ``os.path`` function (dozens of names across
#: ``genericpath``, ``posixpath``, ``pathlib`` and ``glob``, and every one still
#: ends here); a ``sys.setprofile`` on C calls (it sees every call in the
#: process and is per-thread, so a gate's worker threads would escape it).
_STAT_FUNCTIONS = ("stat", "lstat")

#: ``os.path`` predicates that are C on some platforms — ``nt._path_isdir`` and
#: its siblings on Windows since 3.12 — and never reach ``os.stat``. Probed only
#: where they are builtins, so POSIX records each question once.
_STAT_PREDICATES = ("exists", "lexists", "isfile", "isdir", "islink", "isjunction",
                    "isdevdrive")

#: Modules a stat passes THROUGH on its way from the question to ``os.stat``.
#: The frame that decides whether the question was import machinery's or
#: linecache's (``_frame_kind``) is the first one outside these: linecache
#: calls ``os.stat`` itself, importlib.metadata asks through ``pathlib``.
_STAT_VIA = frozenset({"os", "genericpath", "posixpath", "ntpath", "pathlib",
                       "pathlib._local", "pathlib._abc", "glob"})

def _on_stat(args: tuple, kwargs: dict, existed: bool | None) -> None:
    """Record one question on every open trace. Called with ``_BUSY`` set, so
    nothing it does — ``abspath``, the frame walk — records itself."""
    raw = args[0] if args else kwargs.get("path")
    text = _text(raw)
    if text is None or kwargs.get("dir_fd") is not None and not os.path.isabs(text):
        return            # an fd, or a path relative to a dir_fd: named, as for os.open
    path = _path_arg(text)
    if path is None or _library_path(path):
        return
    frame = sys._getframe(2)                    # past this function and the probe
    while frame is not None and frame.f_globals.get("__name__") in _STAT_VIA:
        frame = frame.f_back
    kind = _frame_kind(frame)
    if kind == _EXCLUDED or kind == _SOURCE and _module_source(path):
        return
    for trace in tuple(_STACK):
        trace._note_stat(path, existed)


def _stat_probe(original: Callable[..., Any], *, predicate: bool) -> Callable[..., Any]:
    """``original``, recording its path on every open trace first — and, for
    ``os.stat``/``os.lstat``, whether it existed. Outside a window, or inside
    the hook's own work, it is one attribute check and the original call."""

    @functools.wraps(original)
    def probe(*args: Any, **kwargs: Any) -> Any:
        if not _STACK or getattr(_BUSY, "on", False) or _v.modelio.bookkeeping():
            return original(*args, **kwargs)
        existed: bool | None = None
        try:
            result = original(*args, **kwargs)
            existed = None if predicate else True
            return result
        except OSError:
            existed = False
            raise
        finally:
            _BUSY.on = True
            try:
                _on_stat(args, kwargs, existed)
            except Exception:
                pass
            finally:
                _BUSY.on = False

    probe.__nopekit_probe__ = True             # type: ignore[attr-defined]
    return probe


#: The capability sets that name ``os`` functions by identity. What would slip
#: through without this: ``os.stat in os.supports_dir_fd`` turns False once
#: ``os.stat`` is a probe, and a library that asks (``shutil``'s fd-based
#: ``rmtree`` does, at its own import) quietly takes its slower, racier path.
_SUPPORTS = ("supports_dir_fd", "supports_fd", "supports_follow_symlinks",
             "supports_effective_ids")


def _install_stat_probes() -> None:
    """Replace ``os.stat``, ``os.lstat`` and any C ``os.path`` predicate with a
    probe — once per process, at import.

    At import rather than on the first window, as the hook is: a gate module
    that says ``from os import stat`` binds whatever ``os.stat`` is when it is
    imported, and the registry imports every gate module before the sweep opens
    a single window. The spine is imported before any of them. A probe with no
    window open costs one attribute check. Named residual: a module that bound
    the original before the spine was imported, and ``os.DirEntry.stat()``,
    which is C and calls nothing (``_dir_digest`` keys a listing on each
    entry's kind and size instead).
    """
    for name in _STAT_FUNCTIONS:
        original = getattr(os, name)
        if getattr(original, "__nopekit_probe__", False):
            continue
        probe = _stat_probe(original, predicate=False)
        for supports in _SUPPORTS:
            known = getattr(os, supports, None)
            if isinstance(known, set) and original in known:
                known.add(probe)
        setattr(os, name, probe)
    # Python 3.10's pathlib asks through ``_NormalAccessor``, whose ``stat`` and
    # ``lstat`` are class attributes bound to the originals when pathlib was
    # imported — before the spine. What slipped through (CI on 3.10, 2026-10-16):
    # ``Path.exists``/``is_file``/``is_dir``/``stat`` recorded nothing, so a PASS
    # that decided on ``Path(p).exists()`` stayed Fresh after ``p`` appeared.
    # 3.11 dropped the accessor and looks ``os.stat`` up at call time.
    accessor = getattr(sys.modules.get("pathlib"), "_NormalAccessor", None)
    for name in _STAT_FUNCTIONS if accessor is not None else ():
        original = accessor.__dict__.get(name)
        if original is not None and not getattr(original, "__nopekit_probe__", False):
            # staticmethod: a probe is a Python function, and on a class it would
            # bind the accessor as the path.
            setattr(accessor, name, staticmethod(getattr(os, name)))
    for name in _STAT_PREDICATES:
        original = getattr(os.path, name, None)
        if (original is None or not isinstance(original, type(len))
                or getattr(original, "__nopekit_probe__", False)):
            continue                            # a Python function: it reaches os.stat
        setattr(os.path, name, _stat_probe(original, predicate=True))


_install_stat_probes()


# --------------------------------------------------------------------------- #
# the process probe
# --------------------------------------------------------------------------- #
# On POSIX, ``_posixsubprocess.fork_exec`` is how Python execs a new program
# without ``os.exec*`` or ``os.posix_spawn``, and it raises no audit event.
# ``subprocess.Popen`` raises its own first; multiprocessing does not. What
# slipped through (review round 3, ``probe.mp``): a gate that read its limit in
# a spawn-context ``ProcessPoolExecutor`` worker — spawn is the default start
# method on macOS and Windows — recorded ``files={} opaque=[]``; after the file
# went to 0 a plain check served the PASS ``cached``, ``status`` named nothing
# stale, ``doctor`` said ``opaque-inputs ok``, and ``check --force`` failed it
# at the same rho. On Windows the same start raises
# ``_winapi.CreateProcess``, which no handler took. And a forkserver child was
# opaque only by accident, as ``network`` (``_on_network``).


def _process_probe(original: Callable[..., Any]) -> Callable[..., Any]:
    """``original``, first reported to the hook as the event
    ``_posixsubprocess.fork_exec`` — through ``_audit`` itself, so the
    re-entrancy guard, the loader's bookkeeping and every open window are the
    hook's own. Outside a window it is one list check and the original call."""

    @functools.wraps(original)
    def probe(*args: Any, **kwargs: Any) -> Any:
        if _STACK:
            _audit("_posixsubprocess.fork_exec", args)
        return original(*args, **kwargs)

    probe.__nopekit_probe__ = True             # type: ignore[attr-defined]
    return probe


def _install_process_probe() -> None:
    """Replace ``_posixsubprocess.fork_exec`` with ``_process_probe`` — once per
    process, at import, for the stat probes' reason: a module that binds the
    function binds whatever it is then.

    multiprocessing looks it up on the module at every call
    (``util.spawnv_passfds``: each spawn worker, a forkserver's server, the
    resource tracker), so replacing the attribute reaches them all.
    ``subprocess`` bound the original at its own import and is not affected; it
    audits ``subprocess.Popen`` itself. *Rejected:* wrapping
    ``spawnv_passfds`` (multiprocessing's door only — any other caller of
    ``fork_exec`` would still be invisible); calling every import of
    multiprocessing opaque (a gate whose library merely imports it would never
    be Fresh). Windows has no ``_posixsubprocess`` and needs no probe:
    ``_winapi.CreateProcess`` audits itself. Named residual: a module that
    bound ``fork_exec`` before the spine was imported, and a C extension that
    forks or execs in C.
    """
    try:
        import _posixsubprocess
    except ImportError:
        return
    original = getattr(_posixsubprocess, "fork_exec", None)
    if original is None or getattr(original, "__nopekit_probe__", False):
        return
    _posixsubprocess.fork_exec = _process_probe(original)


_install_process_probe()


# --------------------------------------------------------------------------- #
# the environment
# --------------------------------------------------------------------------- #
# An environment read fires no audit event, so a gate that decided on a
# variable recorded nothing at all. What slipped through (review round 1,
# ``probe.env``): a gate passing while ``os.environ.get("PROBE_MODE", "ok") ==
# "ok"`` recorded ``files={} opaque=[]``, a plain check served its PASS after
# the variable moved, and a forced run failed it. rho does not key a variable's
# value (§8: an environment differs per machine and per shell, and a digest of
# it would make every entry stale in every other terminal); the entry NAMES the
# variable instead, as the opaque channel ``env:<NAME>`` — ``env:*`` for the
# whole environment (``dict(os.environ)``, a ``keys()``, ``len``) — and an
# entry with an opaque channel is never Fresh. ``doctor``'s ``env-reads`` row
# still names each read statically: every one costs a re-run per check.

#: Modules an environment read passes THROUGH on its way to ``os.environ``:
#: ``os.getenv``, ``Mapping.get``/``__contains__``/``keys()`` (``_collections_abc``),
#: ``os.path.expanduser``/``expandvars`` and ``pathlib``'s ``home()``. The first
#: frame outside them is the one whose read it is.
_ENV_VIA = _STAT_VIA | {"_collections_abc", "collections.abc"}


class _RecordingEnviron(os._Environ):
    """``os.environ``'s own class, recording each variable read while a window
    is open.

    Installed by changing the CLASS of the one ``os.environ`` object (and of
    ``os.environb``), never by replacing it: every binding of it — ``from os
    import environ`` in a gate module, ``os.getenv``'s global — sees the change,
    and the object, its data and the ``putenv`` each write makes stay exactly
    what they were, so a subprocess a gate starts inherits what it always did.
    That is the reason ``doctor``'s ``env-reads`` row gave for rejecting a
    dynamic proxy (the omc gates' tool inherits the environment), and it held
    against a replacement object, not against this. A read is the gate's only
    when the first frame outside ``_ENV_VIA`` is not library code: the
    variables ``shutil.which`` (``PATH``), ``tempfile`` (``TMPDIR``) and
    ``subprocess`` read on a gate's behalf are theirs, and a gate that asks
    them is not made opaque by it (``t.outside``).
    """

    def __getitem__(self, key: Any) -> Any:
        if _STACK and not getattr(_BUSY, "on", False):
            _env_read(key)
        return super().__getitem__(key)

    def __iter__(self) -> Any:
        if _STACK and not getattr(_BUSY, "on", False):
            _env_read(None)
        return super().__iter__()

    def __len__(self) -> int:
        if _STACK and not getattr(_BUSY, "on", False):
            _env_read(None)
        return super().__len__()


def _env_read(key: Any) -> None:
    """Record ``env:<key>`` (``env:*`` for ``None``) on every open trace, when the
    read is the gate's. Called from a ``_RecordingEnviron`` method; never raises."""
    _BUSY.on = True
    try:
        if key is None:
            name = "*"
        elif isinstance(key, (str, bytes)):
            text = os.fsdecode(key)
            # an undecodable byte must not become a lone surrogate in a channel
            # name the entry writer encodes as UTF-8 (``_process``'s rule)
            name = text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
        else:
            return                              # the lookup raises TypeError itself
        frame = sys._getframe(2)                # past this function and the method
        while frame is not None and frame.f_globals.get("__name__") in _ENV_VIA:
            frame = frame.f_back
        if frame is None or _frame_kind(frame) or _library_code(frame):
            return
        whole = "env:*"
        for trace in tuple(_STACK):
            if whole not in trace.opaque:
                trace.opaque.add(f"env:{name}")
    except Exception:
        pass
    finally:
        _BUSY.on = False


def _library_code(frame: Any) -> bool:
    """Whether ``frame`` runs library code: frozen (the standard library's
    ``<frozen os>``), or from a file under the library roots. Code with any
    other pseudo-filename (``<string>``) is not — its reads are the gate's."""
    filename = frame.f_code.co_filename
    if not isinstance(filename, str) or filename.startswith("<frozen "):
        return True
    path = _path_arg(filename)
    return path is not None and _library_path(path)


def _install_env_recorder() -> None:
    """Give ``os.environ`` and ``os.environb`` the recording class — once, with
    the hook (the same object is changed, so no binding made earlier misses it).
    Named residual: an ``environ`` that is not ``os._Environ`` (replaced by a
    test's ``mock.patch.object``, or another implementation's) records nothing."""
    for name in ("environ", "environb"):
        env = getattr(os, name, None)
        if type(env) is os._Environ:
            try:
                env.__class__ = _RecordingEnviron
            except TypeError:
                pass

