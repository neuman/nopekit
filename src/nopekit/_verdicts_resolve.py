# SPDX-License-Identifier: Apache-2.0
"""Verdicts resolution: cache states, _Now, entry judging, qualification facts, physical results, exported articles, resolve()."""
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
# the four states of a gate's cache
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Fresh:
    """An entry whose rho, recomputed from what is on disk now, is its own: the
    gate would read exactly what it read then, under the same code and spine.

    ``notes`` — what does not make it stale but is worth saying (another
    library version recorded it, Q1.3: provenance, never rho). ``rho`` — the
    recomputed address (the entry's). ``current`` — every rho recomputable now
    across the gate's read signatures. ``path`` — the rhos of ``current`` on
    the served entry's path: signatures read at its tier, or that never read
    ``ctx.tier`` — the set a remembered crash is matched against (§3.9;
    ``_crash_applies``). ``here`` and ``input_rho`` — the asking sweep's
    (``_by_tier``): what a measurement there clears, and what a crash there
    is remembered under. For a gate that never reads the tier, ``path`` and
    ``here`` are ``current`` and ``input_rho`` is ``rho``.
    """

    entry: _v.Entry
    notes: tuple = ()
    rho: str = ""
    current: frozenset = frozenset()
    path: frozenset = frozenset()
    here: frozenset = frozenset()
    input_rho: str = ""
    state: ClassVar[str] = "fresh"


@dataclass(frozen=True)
class Stale:
    """No entry's rho is current. ``entry`` is the latest one (obs, then commit
    time, then name) and ``reasons`` what moved since it: param moves as
    ``config.bed_xy 220.0 -> 250.0``, then files, code, spine — at most
    ``MAX_STALE_REASONS``, then ``(+n more)``. ``rho`` is the latest entry's
    read signature recomputed now; ``input_rho`` the one a crash of the asking
    sweep is remembered under — ``rho``, unless that signature read another
    tier than the sweep's (``_by_tier``). ``conflict`` holds the entries when
    two outcomes were recorded for the current inputs (§3.7) — stale while
    ``TWO_OUTCOMES_IS_ERROR`` is False, an error once it is True."""

    entry: _v.Entry
    reasons: tuple = ()
    rho: str = ""
    current: frozenset = frozenset()
    conflict: tuple = ()
    here: frozenset = frozenset()
    input_rho: str = ""
    state: ClassVar[str] = "stale"


@dataclass(frozen=True)
class Unknown:
    """Nothing can say whether the entry is current: the model does not load
    and it read parameters (S-21); it has an opaque channel (a subprocess's own
    reads, a non-JSON value); the spine cannot digest itself (S-29); or the
    gate's code cannot be keyed. Resolves like stale, never fresh. ``rho`` is
    the recomputed address when one exists (an opaque signature still has one:
    a crash there is matched by it), else ``""``; ``here`` and ``input_rho`` as
    ``Stale``'s."""

    entry: Any
    reason: str
    rho: str = ""
    current: frozenset = frozenset()
    here: frozenset = frozenset()
    input_rho: str = ""
    state: ClassVar[str] = "unknown"


@dataclass(frozen=True)
class Never:
    """The gate has no entry: never ran here, or only crashed or skipped
    (those are remembered, never cached)."""

    state: ClassVar[str] = "never"
    entry: ClassVar[Any] = None
    rho: ClassVar[str] = ""
    current: ClassVar[frozenset] = frozenset()
    here: ClassVar[frozenset] = frozenset()
    input_rho: ClassVar[str] = ""


# --------------------------------------------------------------------------- #
# what is current: gathered once per call
# --------------------------------------------------------------------------- #
def _places_of(anchors: Anchors) -> dict[str, str]:
    """``{token: absolute spelling}``, the anchors read backwards."""
    places: dict[str, str] = {}
    for spelling, token in anchors.pairs():
        places.setdefault(token, spelling)
    return places


def _locate(spelled: Any, root: str, places: Mapping[str, str]) -> str | None:
    """The absolute path a portable spelling names here, or ``None`` when this
    checkout has no such anchor (a pack not loaded)."""
    if not isinstance(spelled, str) or not spelled:
        return None
    if spelled.startswith("<"):
        token, sep, rest = spelled.partition(">")
        base = places.get(token + sep)
        if base is None or (rest and not rest.startswith("/")):
            return None
        rest = rest[1:]
        return os.path.join(base, *rest.split("/")) if rest else base
    if spelled == "~" or spelled.startswith("~/"):
        base = places.get("~")
        if base is None:
            return None
        return os.path.join(base, *spelled[2:].split("/")) if len(spelled) > 2 else base
    if os.path.isabs(spelled):
        return spelled
    if spelled == ".":
        return root
    return os.path.join(root, *spelled.split("/"))


def _param_at(flat: Any, path: tuple, recorded: str, anchors: Anchors) -> tuple[str, Any]:
    """``(digest, value or _MISSING)`` at ``path`` in ``flat`` — walked by
    ``ParamTrace``'s own rules: through dicts only, ``ABSENT`` for a miss,
    presence alone where only presence was recorded, else the digest of
    whatever is there (a leaf, or a whole level read in bulk — the same
    ``digest_value`` either way). ``flat`` may itself be a ``ParamTrace`` (a
    fixture that handed back its host view): the walk reads storage through
    ``dict``'s own methods, so it records nothing on it."""
    node: Any = flat
    for part in path:
        if isinstance(node, dict):
            try:
                if dict.__contains__(node, part):
                    node = dict.__getitem__(node, part)
                    continue
            except TypeError:                        # an unhashable key: not there
                pass
        node = _v._MISSING
        break
    if recorded == _v.PRESENT:
        return (_v.ABSENT if node is _v._MISSING else _v.PRESENT), node
    if node is _v._MISSING:
        return _v.ABSENT, node
    return _v._digest(node, anchors)[0], node


class _Now:
    """What is on disk and in memory NOW, for one ``freshness``, ``resolve`` or
    ``admission_state`` call: the spine digest, the flattened projection (the
    one ``modelio.flat_params``, so a param is compared in exactly the shape a
    gate was handed it — S-28), the ledger, file digests, the anchors read
    backwards, and one ``selftest/`` walk per owner. ``tier`` is the sweep's
    tier when a sweep is asking, ``None`` for a reader — which has no tier of
    its own, and judges a tier-reading entry by the most thorough tier recorded
    (``_judge``)."""

    def __init__(self, root: str, projection: Any, ledger: Any, *, anchors: _v.Anchors,
                 digests: FileDigests | None, model: Any = None,
                 tier: int | None = None) -> None:
        self.root = os.path.abspath(root)
        self.tier = None if tier is None else int(_v._plain_tier(tier))
        self.anchors = anchors
        self.digests = digests if digests is not None else FileDigests()
        self.projection = projection
        if projection is None:
            self.flat: dict | None = None
            self.config_keys: frozenset = frozenset()
        else:
            self.flat, _conflicts = _v.modelio.flat_params(projection)
            config = projection.get("config") if isinstance(projection, Mapping) else None
            self.config_keys = frozenset(config) if isinstance(config, Mapping) else frozenset()
        self.ledger = ledger
        # The articles `exports/` holds (P2.5b-D15): a pass on one counts only
        # while its export is on record. Here, beside the ledger it is read
        # from, so ``_judge_entry`` keeps the one signature every caller (and
        # every planted judge) has.
        self.exported = frozenset(
            str((getattr(e, "article", None) or {}).get("hash") or "")
            for e in getattr(ledger, "exports", None) or ()) - {""}
        # What each held article's exports printed (`_built_seal`), for
        # supersession (review of P2.5b): an article exported twice keeps both.
        built: dict[str, set] = {}
        for e in getattr(ledger, "exports", None) or ():
            digest = str((getattr(e, "article", None) or {}).get("hash") or "")
            files = (getattr(e, "package", None) or {}).get("files")
            if digest and isinstance(files, Mapping):
                built.setdefault(digest, set()).add(_built_seal(files))
        self.built = {digest: tuple(sorted(seals)) for digest, seals in built.items()}
        self.model = model
        self.spine = _v.spine_digest()
        self.walks: dict = {}
        self._model: Any = _v._MISSING
        self._places = _places_of(anchors)

    def locate(self, spelled: Any) -> str | None:
        """The absolute path an entry's portable spelling names here, or
        ``None`` when this checkout has no such anchor (a pack not loaded)."""
        return _locate(spelled, self.root, self._places)

    def param(self, path: tuple, recorded: str) -> tuple[str, Any]:
        """``(digest now, value or _MISSING)`` at ``path`` in the projection's
        flat params (``_param_at``)."""
        return _param_at(self.flat, path, recorded, self.anchors)

    def ledger_digest(self, key: str) -> str | None:
        """The digest a gate reading ledger ``key`` would record now, or
        ``None`` when it cannot be re-read (no ledger, a key this spine does
        not know). One rule with ``_values_match``'s (``_ledger_now``)."""
        return _v._ledger_now(self.ledger, key)

    def model_digest(self) -> str | None:
        if self._model is _v._MISSING:
            found = None
            if self.model is not None and self.projection is not None:
                found = model_digest(self.projection, self.model, anchors=self.anchors) or None
            self._model = found
        return self._model

    def static(self, spec: Any, fn: Any) -> tuple[str, dict]:
        static, parts, _code, _owner = _v._static(spec, fn, self.root, digests=self.digests,
                                              anchors=self.anchors, walks=self.walks)
        return static, parts


def _now_for(root: str, registry: Any, projection: Any, ledger: Any, *,
             anchors: Anchors | None, digests: FileDigests | None, model: Any,
             tier: int | None = None) -> _Now:
    if anchors is None:
        anchors = _v.anchors_for(root, registry, out_dir=store.out_dir(root) if root else "")
    return _Now(root, projection, ledger, anchors=anchors, digests=digests, model=model,
                tier=tier)


# --------------------------------------------------------------------------- #
# judging one gate's entries
# --------------------------------------------------------------------------- #
def _signature(entry: Entry) -> str:
    """What an entry read, without the values: the addresses its rho is
    recomputed over. Entries of one gate that read different paths (a branch on
    a mode switch) are judged each against its own paths. A presence-only read
    is its own kind of address: ``k in p`` recomputes to PRESENT/ABSENT, a value
    read to the value's digest. The tier an entry read is part of its address
    as a VALUE: the tier is not re-read from anything, so each group is one
    tier, judged against the asking sweep's (``_judge``)."""
    reads = entry.reads or {}
    return _v._canonical_json({
        "tier": _v._read_tier(reads),
        "params": [[row[0], row[1] == _v.PRESENT] for row in reads.get("params") or ()],
        "files": sorted(reads.get("files") or {}),
        "dirs": sorted(reads.get("dirs") or {}),
        "ledger": sorted(reads.get("ledger") or {}),
        "model": reads.get("model") is not None,
        "opaque": sorted(reads.get("opaque") or ()),
    })


def _reads_now(reads: Mapping[str, Any], now: _Now) -> tuple[Reads | None, str]:
    """The read set ``reads`` names, digested NOW — or ``(None, why)`` when some
    part of it cannot be re-read here."""
    rows = reads.get("params") or []
    if rows and now.flat is None:
        return None, _v._NO_MODEL
    params = []
    for row in rows:
        digest, _value = now.param(tuple(row[0]), row[1])
        params.append([list(row[0]), digest])
    files: dict[str, str | None] = {}
    for spelled in reads.get("files") or {}:
        where = now.locate(spelled)
        if where is None:
            return None, f"cannot find {spelled} here"
        files[spelled] = _v._path_digest(where, now.digests)
    dirs: dict[str, str | None] = {}
    for spelled in reads.get("dirs") or {}:
        where = now.locate(spelled)
        if where is None:
            return None, f"cannot find {spelled} here"
        dirs[spelled] = _v._dir_digest(where)
    ledger: dict[str, str] = {}
    for key in reads.get("ledger") or {}:
        digest = now.ledger_digest(key)
        if digest is None:
            return None, f"cannot re-read ledger {key} here"
        ledger[key] = digest
    model = None
    if reads.get("model") is not None:
        model = now.model_digest()
        if model is None:
            return None, "it used ctx.model, and no loaded model was given to digest"
    # The tier is carried as recorded: what a sweep's own tier makes of it is
    # `_judge`'s serving rule, not a digest re-read here.
    return _v.Reads(params=params, files=files, dirs=dirs, ledger=ledger, model=model,
                 opaque=list(reads.get("opaque") or ()), tier=_v._read_tier(reads)), ""


def _display(digest: str, value: Any, small: bool) -> str | None:
    """A param's display for a stale reason, or ``None`` when it has none.
    (Not ``_shown``: that name is part two's path-for-a-message helper, and
    shadowing it here broke every "ignored" problem line ``read_entries``
    writes — caught by ``test_a_hand_edited_entry_is_ignored_and_named``.)"""
    if digest == _v.ABSENT:
        return "absent"
    if digest == _v.PRESENT:
        return "present"
    return repr(value) if small else None


def _is_input(path: tuple, now: _Now) -> bool:
    """A path into the model's INPUTS: ``config.*``, or a config field at the
    top level (``flat_params`` puts every one there, input over derived)."""
    return bool(path) and (path[0] == "config" or path[0] in now.config_keys)


def _capped(reasons: list[str]) -> tuple:
    if len(reasons) <= _v.MAX_STALE_REASONS:
        return tuple(reasons)
    return tuple(reasons[:_v.MAX_STALE_REASONS]) + (f"(+{len(reasons) - _v.MAX_STALE_REASONS} more)",)


def _stale_text(reasons: Iterable[str]) -> str:
    """``a, b, c (+2 more)`` — the one line a stale gate gets."""
    shown = [r for r in reasons if not (r.startswith("(+") and r.endswith(" more)"))]
    more = [r for r in reasons if r not in shown]
    return ", ".join(shown) + ("".join(f" {m}" for m in more))


def _reasons(entry: Entry, reads_now: Reads, code: CodeRef, now: _Now) -> tuple:
    """What moved between ``entry`` and now, in words, inputs first.

    A derived value that moved while an input it could follow from moved too is
    that input's consequence, and is named only when no input moved (then
    ``build()`` itself changed, and the derived value IS the news). What slipped
    through while writing this: ``bracket.bed_fit`` reads ``usable_bed`` as well
    as ``config.bed_xy``, so the transcript's one-cause line (``config.bed_xy
    220.0 -> 250.0``) came out as two, and a three-reason cap filled with echoes
    of one edit.
    """
    inputs: list[str] = []
    derived: list[str] = []
    recorded = (entry.reads or {}).get("params") or []
    for row, now_row in zip(recorded, reads_now.params):
        if row[1] == now_row[1]:
            continue
        path = tuple(row[0])
        old = _display(row[1], row[2] if len(row) > 2 else None, len(row) > 2)
        _digest_now, value = now.param(path, row[1])
        small, display = (False, None) if value is _v._MISSING else _v.small_value(value, now.anchors)
        new = _display(now_row[1], display, small)
        text = (f"{_v._dotted(path)} {old} -> {new}" if old is not None and new is not None
                else f"{_v._dotted(path)} changed")
        (inputs if _is_input(path, now) else derived).append(text)
    reasons = inputs or derived
    reads = entry.reads or {}
    recorded_tier = _v._read_tier(reads)
    if recorded_tier is not None and reads_now.tier != recorded_tier:
        reasons.append(f"ctx.tier {recorded_tier} -> {reads_now.tier}")
    if reads.get("model") != reads_now.model:
        reasons.append("model changed")
    recorded_ledger = reads.get("ledger") or {}
    for key, digest in sorted(recorded_ledger.items()):
        if reads_now.ledger.get(key) == digest:
            continue
        if key.startswith(_v.SHAPE_KEY):
            name = key[len(_v.SHAPE_KEY):]
            if f"{_v.ACCEPTANCE_KEY}{name}" in recorded_ledger:
                continue                 # the condition's own line says it once
            reasons.append(f"acceptance condition of {name} changed")
        elif key.startswith(_v.ACCEPTANCE_KEY):
            reasons.append(f"acceptance condition of {key[len(_v.ACCEPTANCE_KEY):]} changed")
        elif key.startswith("claim:"):
            reasons.append(f"claim {key[len('claim:'):]} changed")
        else:
            reasons.append(f"ledger {key} changed")
    for kind, table, table_now in (("", reads.get("files") or {}, reads_now.files),
                                   ("listing of ", reads.get("dirs") or {}, reads_now.dirs)):
        for key, digest in sorted(table.items()):
            here = table_now.get(key)
            if here == digest:
                continue
            what = "removed" if here is None else "added" if digest is None else "changed"
            reasons.append(f"{kind}{key} {what}")
    if (entry.code or {}).get("digest") != code.digest:
        reasons.append("gate code changed")
    if entry.spine != now.spine:
        reasons.append("nopekit spine changed")
    return _capped(reasons or ["inputs changed"])


def _instrument_notes(entry: Entry, local: Mapping[str, str]) -> tuple:
    """``recorded under trimesh 4.0.0; here 5.1.0`` per module that differs."""
    notes = []
    for name, was in sorted((entry.instruments or {}).items()):
        here = local.get(name) or _v._version_of(name)
        if was != here:
            notes.append(f"recorded under {name} {was}; here {here}")
    return tuple(notes)


def _entry_order(root: str, gate_id: str, times: Mapping[str, str]) -> Callable[[Entry], tuple]:
    """The key "latest" sorts entries by: the newest obs run that hit or wrote
    each (``when``, then its position), else the entry file's commit time, else
    nothing — then the name, so the answer never depends on listing order."""
    last: dict[str, tuple[str, int]] = {}
    for index, run in enumerate(_v.read_obs(root, gate_id)):
        last[run.get("entry", "")] = (str(run.get("when") or ""), index)

    def key(entry: _v.Entry) -> tuple:
        when, index = last.get(entry.name, ("", -1))
        return (when or times.get(_entry_rel(root, entry), ""), index, entry.name)

    return key


def _entry_rel(root: str, entry: Any) -> str:
    """An entry file's path relative to the project, posix (``vcs``'s form)."""
    return _v._shown(root, entry.path) if getattr(entry, "path", "") else ""


def _most_thorough(matches: list[Entry]) -> list[Entry]:
    """``matches`` narrowed to the entries of the highest tier any of them read;
    an entry that never read the tier is kept as it is.

    The serving rule for a gate that read ``ctx.tier``: a sweep at tier N may
    serve an entry recorded at t when ``t >= N`` (``_judge`` makes a group below
    N stale), the highest t first; a reader, with no tier of its own, takes the
    highest t there is. A gate "may use [the tier] to pick a cheaper path, but
    must not use it to lower its own standard" (``GateContext``), so the
    costlier path is the more thorough answer to the same question, and serving
    it costs nothing. What slipped through (review round 1, ``probe.tier``):
    nothing keyed the tier at all, and a tier-0 PASS was served to ``check
    --tier 2``. *Rejected:* exact match only (t == N) — a tier-0 ``check``
    would serve its cheap PASS over the costlier path's FAIL at the same inputs
    while ``status`` showed the FAIL, and a refutation keeps its power (R-3);
    calling two tiers' different outcomes "two outcomes for identical inputs" —
    they are not identical, and a cheap bound that FAILs where the solver
    PASSes is an honest gate.
    """
    tiers = [t for t in (_v._read_tier(e.reads) for e in matches) if t is not None]
    if not tiers:
        return matches
    top = max(tiers)
    return [e for e in matches if _v._read_tier(e.reads) in (None, top)]


def _judge(spec: Any, code: CodeRef, entries: list[Entry], now: _Now,
           order: Callable[[Entry], tuple]) -> Fresh | Stale | Unknown | Never:
    """One gate's state, from its entries. Never runs the gate. A group that
    read ``ctx.tier`` below the asking sweep's is not current: its rho now is
    the address a run at the sweep's tier would have, which none of its
    entries is at (``_most_thorough``). Each group's tier — the one it read,
    raised to the sweep's when below it — says which answer's inputs its rho
    is (``_by_tier``)."""
    if not entries:
        return Never()
    gate_id = spec.id
    blocked = _v._NO_SPINE if not now.spine else (
        f"its code cannot be keyed: {code.opaque}" if code.opaque else "")
    groups: dict[str, list[_v.Entry]] = {}
    for entry in entries:
        groups.setdefault(_signature(entry), []).append(entry)
    judged: dict[str, tuple[str, str, _v.Reads | None]] = {}
    level: dict[str, int | None] = {}
    current: set[str] = set()
    matches: list[_v.Entry] = []
    for sig, group in groups.items():
        tier = _v._read_tier(group[0].reads)
        level[sig] = (now.tier if tier is not None and now.tier is not None
                      and tier < now.tier else tier)
        reads_now, why = _reads_now(group[0].reads or {}, now)
        why = blocked or why
        if (not why and reads_now is not None and reads_now.tier is not None
                and now.tier is not None and reads_now.tier < now.tier):
            reads_now = dataclasses.replace(reads_now, tier=now.tier)
        rho_now = "" if why else _v.rho(gate_id, now.spine, code, reads_now)
        judged[sig] = (rho_now, why, reads_now)
        if rho_now:
            current.add(rho_now)
            if not (group[0].reads or {}).get("opaque"):
                matches.extend(e for e in group if e.rho == rho_now)
    known = frozenset(current)
    rhos = {sig: (found[0], level[sig]) for sig, found in judged.items()}
    if matches:
        thorough = _most_thorough(matches)
        served = max((t for t in (_v._read_tier(e.reads) for e in thorough) if t is not None),
                     default=None)
        return _by_tier(_fresh_or_conflict(spec, code, thorough, known, order),
                        groups, rhos, now, order, served=served)
    # An entry that read through an unseen channel is never Fresh, but one
    # whose SEEN reads are the current ones (its rho is the rho now) is the
    # answer to these inputs, and is served before any other: "unseen" is
    # said of it alone, and an opaque entry whose seen reads moved is Stale,
    # by what moved. What slipped through (review of the motorbike's first
    # round): the latest entry was served whatever its seen reads, and the
    # latest is the ignored obs/'s, else the commit time's, else the name's.
    # In a fresh clone, aero.regime's four entries came in one commit, so the
    # name chose one recorded at aero_timeout_s 3600 (now 10800). Every reader
    # called it "unseen inputs; only a check run can show", and the round
    # record read behind the one the author's machine wrote from the same
    # commit. *Rejected:* committing only the entries a round serves (a design
    # that goes A, B, A then serves B's answer for A again, on every machine);
    # "unseen" for an entry whose seen reads moved (invariant 12: unseen is the
    # cause only of a claim that is stale for nothing else).
    seen_now = [e for sig, group in groups.items() if judged[sig][0]
                and (group[0].reads or {}).get("opaque")
                for e in group if e.rho == judged[sig][0]]
    latest = max(_most_thorough(seen_now) if seen_now else entries, key=order)
    rho_now, why, reads_now = judged[_signature(latest)]
    if why:
        state: Stale | Unknown = Unknown(latest, why, "", known)
    elif (latest.reads or {}).get("opaque") and latest.rho == rho_now:
        opaque = list((latest.reads or {}).get("opaque") or ())
        state = Unknown(latest, "opaque inputs: " + ", ".join(opaque), rho_now, known)
    else:
        state = Stale(latest, _reasons(latest, reads_now, code, now), rho_now, known)
    return _by_tier(state, groups, rhos, now, order)


def _by_tier(state: Fresh | Stale | Unknown, groups: Mapping[str, list[Entry]],
             rhos: Mapping[str, tuple[str, int | None]], now: _Now,
             order: Callable[[Entry], tuple], *, served: int | None = None
             ) -> Fresh | Stale | Unknown:
    """``state`` with the rhos each read signature's tier puts where. ``rhos`` is
    ``{signature: (rho now or "", the tier it is judged at)}`` — the tier it
    read, raised to the asking sweep's when below it; ``None``, never read.

    ``here`` — the rhos of ``current`` at the asking sweep's tier, or of a
    signature that never read ``ctx.tier``: the inputs a run of that sweep is
    made at, and all that a pass or fail there answers (``_superseded``).
    ``input_rho`` — what a crash there is remembered under: ``rho`` when the
    state's own signature is at that tier, else the latest entry's among the
    signatures that are (a current entry first), else ``""`` (no entry was ever
    made on that path). A reader (``now.tier`` ``None``) never runs, so it never
    remembers or forgets: its ``here`` is ``current``, its ``input_rho``
    ``rho``. ``path``, a Fresh state's — the rhos of ``current`` at the tier the
    served entries read (``served``), or of a signature that never read it:
    what a remembered crash must be at to supersede the answer this state
    serves (``_crash_applies``). For a gate that never reads the tier all three
    are what they were before tiers were keyed: ``current``, ``current`` and
    ``rho``.

    What slipped through (review, remembered outcomes by tier): a tier-0 check
    serves a tier-2 entry (``_most_thorough``), so its ``rho`` was the costlier
    path's inputs and its ``current`` held every signature's, and the sweep
    remembered and forgot under those. A cheap-path PASS forgot the crash on the
    costlier path, and ``check --tier 2`` served, cached, the PASS that crash
    had superseded; a cheap-path crash was filed under the tier-2 entry, so an
    edit to an input only that path reads took it out of the current set, and
    the next plain check served the tier-0 PASS, cached, for the path that had
    just crashed at inputs that never moved. *Rejected:* a tier field on each
    remembered record — the signature's rho already names the tier it was read
    at, and one record per rho stays the file's one shape; and keeping
    ``current`` as what a crash supersedes over a Fresh entry — a cheap-path
    crash filed at its own inputs would then stand over the tier-2 answer for
    ``status`` (whose ``current`` holds the tier-0 signature as it was read)
    and not for ``check --tier 2`` (whose raised one is another rho): ``check``
    ready, ``status`` not, at one set of inputs.
    """
    if now.tier is None:
        here = state.current
    else:
        here = frozenset(rho_ for rho_, tier in rhos.values()
                         if rho_ and tier in (None, now.tier))
    sig_of = {entry.name: sig for sig, group in groups.items() for entry in group}
    if now.tier is None or rhos[sig_of[state.entry.name]][1] in (None, now.tier):
        input_rho = state.rho
    else:
        pool = [entry for sig, group in groups.items() for entry in group
                if rhos[sig][1] in (None, now.tier)]
        measured = [entry for entry in pool if entry.rho == rhos[sig_of[entry.name]][0]]
        pick = max(measured or pool, key=order) if pool else None
        input_rho = rhos[sig_of[pick.name]][0] if pick is not None else ""
    if isinstance(state, Fresh):
        path = frozenset(rho_ for rho_, tier in rhos.values()
                         if rho_ and tier in (None, served))
        return dataclasses.replace(state, path=path, here=here, input_rho=input_rho)
    return dataclasses.replace(state, here=here, input_rho=input_rho)


def _fresh_or_conflict(spec: Any, code: CodeRef, matches: list[Entry], current: frozenset,
                       order: Callable[[Entry], tuple]) -> Fresh | Stale:
    """Entries at the current rho: one outcome is Fresh; two are §3.7's case.

    Equal instruments — the same inputs, the same libraries, two answers: a
    stale "two outcomes" (an error once ``TWO_OUTCOMES_IS_ERROR`` flips, which
    ``resolve`` reads off ``conflict``). Different instruments — another numpy
    merged from another machine: the entry recorded under THIS machine's wins,
    and with none recorded here a local run decides. *Rejected:* "worse outcome
    wins", which picks silently.
    """
    chosen = max(matches, key=order)
    names = ", ".join(sorted(e.name for e in matches))
    if len({_v.out8(e.verdict) for e in matches}) == 1:
        return Fresh(chosen, _instrument_notes(chosen, _v.instruments_for(spec, code)),
                     chosen.rho, current)
    if len({_v._canonical_json(e.instruments) for e in matches}) == 1:
        return Stale(chosen, (f"{_v._TWO_OUTCOMES} ({names})",), chosen.rho, current,
                     conflict=tuple(sorted(matches, key=lambda e: e.name)))
    local = _v.instruments_for(spec, code)
    here = [e for e in matches if e.instruments == local]
    if here and len({_v.out8(e.verdict) for e in here}) == 1:
        pick = max(here, key=order)
        return Fresh(pick, (f"outcome differs across instruments ({names}); the entry "
                            f"recorded under this machine's is used",), pick.rho, current)
    if here:
        return Stale(max(here, key=order), (f"{_v._TWO_OUTCOMES} ({names})",), chosen.rho,
                     current, conflict=tuple(sorted(here, key=lambda e: e.name)))
    return Stale(chosen, (f"outcome differs across instruments ({names}), and none was "
                          f"recorded under this machine's: a run here decides",),
                 chosen.rho, current)


def _gate_entries(root: str, gate_id: str, notes: list) -> list[Entry]:
    try:
        return _v.read_entries(root, gate_id, problems=notes)
    except NopekitError as exc:
        notes.append(f"{gate_id}: {exc}")
        return []


def _commit_times(root: str, entries: Iterable[Entry], obs_named: Callable[[Entry], bool]
                  ) -> dict[str, str]:
    """One ``git log`` walk for every entry no obs run names — a fresh clone's
    entries all arrive that way — or nothing, when every entry has a run."""
    wanted = sorted({_entry_rel(root, e) for e in entries if not obs_named(e)} - {""})
    return vcs.commit_times(root, wanted) if wanted else {}


def _obs_names(root: str, gate_ids: Iterable[str]) -> set[tuple[str, str]]:
    return {(gate_id, run.get("entry", "")) for gate_id in gate_ids
            for run in _v.read_obs(root, gate_id)}


def freshness(root: str, registry: Any, projection: Any, ledger: Any, *,
              digests: FileDigests | None = None, anchors: Anchors | None = None,
              model: Any = None, tier: int | None = None
              ) -> dict[str, Fresh | Stale | Unknown | Never]:
    """``{gate id: Fresh | Stale | Unknown | Never}`` for every registered gate.

    **It never runs a gate or a fixture** (the verifying-trace shape, M11.11):
    a gate's entries are grouped by read signature, and each group's rho is
    recomputed from what is current — the spine digest now, the code closure of
    the LOADED module (a newly added import counts), the params at each recorded
    path in ``modelio.flat_params(projection)`` walked by ``ParamTrace``'s own
    leaf/presence/bulk rules, file and listing digests (``digests``, a
    ``util.FileDigests``), the claim records. An entry whose rho is the
    recomputed one is Fresh.

    Unknown — never Fresh — when the projection is ``None`` (the model does not
    load, S-21) and the entry read params; when it has any opaque channel; when
    the spine digest is ``""``; when the code cannot be keyed. What slipped
    through before: ONE hash of the projection decided every gate, and a model
    that failed to import made it compare equal — status said "unchanged" and
    listed three PROVEN claims for a design that could not be built (S-21);
    and one hash of every input made an unread datasheet stale every measurable
    claim (S-33).

    ``anchors`` defaults to ``anchors_for(root, registry, out_dir=<root's>)`` —
    the sweep's; entries recorded under other anchors spell paths differently
    and read stale. ``model`` is the loaded model (``modelio.LoadedModel``): an
    entry of a gate that used ``ctx.model`` is Unknown without it.

    ``tier`` is the asking sweep's (``sweep`` passes its ``max_tier``): an entry
    whose gate read ``ctx.tier`` below it is Stale — ``ctx.tier 0 -> 2`` — and
    one at or above it is served, the highest first (``_most_thorough``).
    ``None``, a reader's, serves the highest tier recorded.
    """
    now = _now_for(root, registry, projection, ledger, anchors=anchors, digests=digests,
                   model=model, tier=tier)
    pairs = list(registry.pairs()) if registry is not None else []
    problems: list[str] = []
    entries = {spec.id: _gate_entries(now.root, spec.id, problems) for spec, _fn in pairs}
    obs = _obs_names(now.root, entries)
    times = _commit_times(now.root, (e for es in entries.values() if len(es) > 1 for e in es),
                          lambda e: (e.gate, e.name) in obs)
    return {spec.id: _v._judge(spec, _v.code_digest(spec, fn, anchors=now.anchors),
                            entries[spec.id], now, _entry_order(now.root, spec.id, times))
            for spec, fn in pairs}


# --------------------------------------------------------------------------- #
# admission, outside check: read, never run
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# qualification: the facts, and the one judge (P2.3-D2)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class QualificationFacts:
    """What is recorded about one qualification, and nothing worded: the facts
    ``_qualification`` judges and ``report.qualification_line`` renders.

    ``known_bad`` — the known-bad control's outcome: ``fail`` (rejected —
    or errored, as an ``expect="error"`` control declares; ``expect`` says
    which), ``pass``, ``errored``, ``skipped`` (itself, its tools present);
    ``known_good`` — ``pass``, ``fail``, ``errored``, ``skipped``, ``not-run``
    (no known-good control exists: known-bad shown) or ``live`` (it read the
    candidate it was handed); ``bad_line``/``good_line`` — the first line of a
    crash or self-skip; ``channels`` — ``()`` when both controls handed the
    gate the same ``ctx.extra`` keys, else ``(known-bad keys, known-good
    keys)``; ``check_channel`` — the same pair when they agree with each other
    and the walk applies but either is not empty (a check run hands
    ``extra={}``: both controls take a path the live run never takes);
    ``mutation`` — ``(conclusive fails, conclusive, inconclusive)``, or ``None``
    for no mutation segment (not walked: it does not apply, or a control did
    not hold); ``boundary`` — why nothing, or not everything, was walked;
    ``walk`` — ``could-not-run|<why>`` or ``errored|<line>`` (a crash a re-run
    did not repeat); ``blocker`` — a control-level fact over the entries:
    ``two-outcomes|<names>``, ``tier|<names>``, ``differs|<names>``;
    ``ledger`` — the ledger keys the counted verdict read at a value no
    qualification run read (``_ledger_unseen``), ``()`` when it read none or
    the walk does not apply: a fact of the verdict beside the qualification,
    judged in the channels' place; ``goalpost`` — ``moves|<key>`` when the
    known-good control's value or units moved with a goalpost it read (P2.4,
    ``gates.goalpost_runs``), ``""`` when none moved or none was read.

    Named for what it holds, not ``Qualification``: GLOSSARY §8's rename pass
    gives that name to ``Admission`` (critique of the P2.3 design)."""

    known_bad: str
    known_good: str
    bad_line: str = ""
    good_line: str = ""
    channels: tuple = ()
    check_channel: tuple = ()
    mutation: tuple | None = None
    boundary: str = ""
    walk: str = ""
    blocker: str = ""
    expect: str = "fail"
    ledger: tuple = ()
    goalpost: str = ""

    def to_dict(self) -> dict:
        return {"known_bad": self.known_bad, "known_good": self.known_good,
                "bad_line": self.bad_line, "good_line": self.good_line,
                "channels": [list(k) for k in self.channels],
                "check_channel": [list(k) for k in self.check_channel],
                "mutation": None if self.mutation is None else list(self.mutation),
                "boundary": self.boundary, "walk": self.walk, "blocker": self.blocker,
                "expect": self.expect, "ledger": list(self.ledger),
                "goalpost": self.goalpost}

    @classmethod
    def from_dict(cls, data: Any) -> "QualificationFacts | None":
        if not isinstance(data, Mapping):
            return None
        try:
            return cls(known_bad=str(data["known_bad"]), known_good=str(data["known_good"]),
                       bad_line=str(data.get("bad_line") or ""),
                       good_line=str(data.get("good_line") or ""),
                       channels=tuple(tuple(k) for k in data.get("channels") or ()),
                       check_channel=tuple(tuple(k) for k in data.get("check_channel") or ()),
                       mutation=(None if data.get("mutation") is None
                                 else tuple(int(x) for x in data["mutation"])),
                       boundary=str(data.get("boundary") or ""),
                       walk=str(data.get("walk") or ""),
                       blocker=str(data.get("blocker") or ""),
                       expect=str(data.get("expect") or "fail"),
                       ledger=tuple(str(k) for k in data.get("ledger") or ()),
                       goalpost=str(data.get("goalpost") or ""))
        except (KeyError, TypeError, ValueError):
            return None


def _keys(found: tuple) -> str:
    return ",".join(str(k) for k in found)


def _qualification(facts: QualificationFacts) -> str:
    """THE judge (P2.3-D2, §3's rule as one table): ``""`` when the facts make
    the evaluator qualified, else the token (``Verdict.unqualified``,
    ``parse_token``) naming the FIRST fact that does not hold, in the rule's
    order (D15). Every reader and every writer asks this — the writer fills
    ``admitted`` from it, the strict reader re-derives it, the sweep and every
    resolution decide by it — so nothing qualifies on half the rule. What
    slipped through when each caller decided for itself: P1 and P2.0 drifted
    at every copy (``_crash_applies``, ``_outranked``, S-68), and P2.1's
    ``_decide`` and ``_admission`` both read ``bad`` alone, so an evaluator that
    failed everything (S-04) — failing its known-bad control by construction —
    counted, its claim Failing on a design nothing had shown it could pass.

    1. A control-level blocker: two outcomes for identical inputs, a
       qualification that differs by tier, a forced run that contradicts its
       cached entry.
    2. The known-bad control: crashed or skipped itself (unless it errored as
       an ``expect="error"`` control declares), or passed.
    3. The known-good control: crashed, skipped itself, read the candidate it
       was handed, failed, does not exist (known-bad shown), or passed outside
       the evaluator's own operating context (P2.4-D19: never shown to pass
       inside the range it claims).
    4. The channels: the two controls hand the gate different ``ctx.extra``
       keys (D-26), or — where the walk applies — keys a check run never hands,
       or a counted verdict read ledger values no qualification run read; and
       (P2.4) the known-good value moved with a goalpost it read.
    5. The walk: it could not run, or crashed and did not repeat it; a
       conclusive mutation passed; the budget ran out with a value that moves
       the evaluator's value unwalked.
    Otherwise qualified: every conclusive mutation failed, or none was
    conclusive (PLAN-v0.14 §1.5's panel default: qualified on the controls,
    the line saying ``mutation 0 conclusive``)."""
    if facts.blocker:
        return f"control:{facts.blocker}"
    bad = facts.known_bad
    if bad in ("errored", "skipped") and not (bad == "errored" and facts.expect == "error"):
        return f"known-bad:{bad}|{facts.bad_line}"
    if bad == "pass":
        return "known-bad:pass"
    good = facts.known_good
    if good in ("errored", "skipped"):
        return f"known-good:{good}|{facts.good_line}"
    if good in ("live", "fail", "not-run", "outside"):
        return f"known-good:{good}"
    if good != "pass":
        return f"known-good:errored|{good}"
    if facts.channels:
        return f"channels:differ|{_keys(facts.channels[0])}/{_keys(facts.channels[1])}"
    if facts.check_channel:
        return (f"channels:check|{_keys(facts.check_channel[0])}/"
                f"{_keys(facts.check_channel[1])}")
    if facts.ledger:
        return f"channels:ledger|{_keys(facts.ledger)}"
    if getattr(facts, "goalpost", ""):
        return f"goalpost:{facts.goalpost}"
    if facts.walk:
        return f"mutation:{facts.walk}"
    if facts.mutation is not None:
        fails, conclusive, _inconclusive = facts.mutation
        if fails < conclusive:
            return f"mutation:pass|{fails}/{conclusive}"
        if facts.boundary == "budget":
            from . import gates as _gates           # gates imports this module
            return f"mutation:could-not-finish|{_gates.MUTATION_RUNS_MAX}"
    return ""


def _state_of(token: str) -> str:
    """The record value ``admitted`` holds for a judge's token (D23: record
    values keep their names until the rename pass)."""
    if not token:
        return "paired"
    return "reject-only" if token == "known-good:not-run" else "no"


def parse_token(token: Any) -> tuple[str, str]:
    """``(kind, text)`` of a ``Verdict.unqualified`` token: split on the first
    ``|`` — the text after it may be a gate's own words (a crash's first line),
    so nothing splits it again. The one inverse of the tokens ``_qualification``
    mints; ``report`` words the kind and never splits the string itself."""
    head, _sep, text = str(token or "").partition("|")
    return head, text


#: The token kind of an evaluator not yet qualified at any version (``_not_yet``).
NOT_YET = "qualification:not-yet"


def not_yet(verdict: Any) -> bool:
    """Whether ``verdict`` is "not yet qualified": the evaluator was never
    qualified at any version, and the next check run qualifies it. Not a
    refusal of the evaluator — nothing it did was judged — so the prerequisite
    rule reads it as an unrun root, never a negative one (``gates.prerequisite_root``)."""
    return parse_token(getattr(verdict, "unqualified", "") or "")[0] == NOT_YET


def never_run(verdict: Any) -> bool:
    """Whether ``verdict`` is the resolver's word for a gate with nothing
    recorded at all: not yet qualified, and no entry behind it (no ``rho``). A
    reader that asks "has anything been evaluated" counts no such verdict."""
    return not_yet(verdict) and not getattr(verdict, "rho", "")


def _extra_keys(ctx: Any) -> tuple:
    """The ``ctx.extra`` keys a context hands its gate, the spine's own removed
    (``SPINE_EXTRA``): every PRESENT key, not the keys a fixture added — a
    known-bad fixture that passes a host key through while the known-good
    control lacks it differs in channel and added nothing (critique of the
    P2.3 designs: parity on keys added missed exactly that)."""
    extra = getattr(ctx, "extra", None)
    return tuple(sorted(str(k) for k in (extra or {}) if str(k) not in _v.SPINE_EXTRA))


def _entry_facts(entry: Any, *, blocker: str = "") -> QualificationFacts:
    """The facts a control entry records, for the judge. A good half of
    ``None`` reads ``not-run`` here; a reader asks ``_incomplete`` first."""
    parts = entry.static_parts if isinstance(entry.static_parts, Mapping) else {}
    nc = parts.get("nc") if isinstance(parts.get("nc"), Mapping) else {}
    applies = bool(nc.get("mutation"))
    good = entry.good if isinstance(entry.good, Mapping) else None
    bad_extra = tuple(entry.bad_extra or ())
    good_extra = tuple((good or {}).get("extra") or ())
    measured = good is not None and good.get("outcome") in ("pass", "fail", "outside")
    channels = (bad_extra, good_extra) if measured and bad_extra != good_extra else ()
    check = ((bad_extra, good_extra) if measured and applies and not channels
             and (bad_extra or good_extra) else ())
    walk = entry.mutation if isinstance(entry.mutation, Mapping) else None
    mutation = None
    boundary = ""
    if walk is not None:
        results = list(walk.get("results") or ())
        mutation = (sum(1 for r in results if r.get("outcome") == "fail"), len(results),
                    len(walk.get("inconclusive") or ()))
        boundary = str(walk.get("boundary") or "")
    return QualificationFacts(
        known_bad=str(entry.bad), known_good=(good or {}).get("outcome") or "not-run",
        channels=channels, check_channel=check, mutation=mutation, boundary=boundary,
        blocker=blocker, expect=str(nc.get("expect") or "fail"),
        goalpost=_goalpost_fact((good or {}).get("goalpost") or ()))


def _field(record: Any, name: str) -> Any:
    """``name`` of a goalpost record: an entry's row (a mapping) or a
    ``gates.GoalpostRuns``/``GoalpostRun``."""
    return record.get(name) if isinstance(record, Mapping) else getattr(record, name, None)


def _goalpost_fact(groups: Iterable[Any]) -> str:
    """``moves|<key>`` for the first goalpost (sorted) one of whose runs reported
    another value or other units than where it was read with nothing moved — or
    gave no verdict (an error or a skip) — else ``""`` (P2.4, critique 1).
    ``groups`` are ``gates.GoalpostRuns`` records or an entry's rows. The pass
    flag may differ (the limit moved, so may the verdict): only the value and
    its units must not. Each goalpost is compared with its OWN site — the
    known-good run's value, or the walk run's that read it (review of P2.4)."""
    moved: list[str] = []
    for group in groups or ():
        base = (_field(group, "measured"), str(_field(group, "units") or ""))
        for run in _field(group, "runs") or ():
            if (_field(run, "outcome") not in ("pass", "fail")
                    or (_field(run, "measured"), str(_field(run, "units") or "")) != base):
                moved.append(str(_field(group, "key")))
                break
    return f"moves|{sorted(moved)[0]}" if moved else ""


def moved_goalposts(control: Any) -> frozenset:
    """The goalposts ``control``'s qualification moved in full: every limit it
    names (``moving_limits``: the runs' ``end``s, ``limit`` among them) by each
    of ``gates.GOALPOST_FACTORS``. Only these may hold another limit on a check
    run (``_ledger_unseen``). An entry that moved a goalpost in part, or not at
    all — hand placed, an older spine's, a goalpost read only where no run gave
    a verdict — exempts nothing: what no run moved stays under
    ``channels:ledger``. What it replaced (review of P2.4): the strict reader
    REQUIRED runs for every goalpost the folded trace held and refused the entry
    otherwise; a goalpost only a walk run read was in the trace and in no run,
    so the writer refused its own entry and `check` stopped at exit 2 for the
    whole project."""
    from .gates import GOALPOST_FACTORS            # gates imports this module
    good = getattr(control, "good", None)
    if not isinstance(good, Mapping):
        return frozenset()
    done = set()
    for group in good.get("goalpost") or ():
        if not isinstance(group, Mapping):
            continue
        runs = [r for r in group.get("runs") or () if isinstance(r, Mapping)]
        ends: dict[str, int] = {}
        for run in runs:
            ends[str(run.get("end"))] = ends.get(str(run.get("end")), 0) + 1
        if "limit" in ends and all(n == len(GOALPOST_FACTORS) for n in ends.values()):
            done.add(str(group.get("key")))
    return frozenset(done)


def _incomplete(entry: Any) -> bool:
    """D19: an entry no reader may qualify on at the current version — one whose
    writer ran no known-good half (``good`` null: P2.2's shape, never current, or
    the forged form). Read as not yet qualified, and a miss for ``check``, which
    runs the whole qualification. What slipped through without it: a forged
    reject-only entry stood until ``--force``, its claim a Gap for a false
    reason. (A walk that applies and is missing is refused outright by the
    strict reader.)"""
    return not isinstance(entry.good, Mapping)


def _ledger_unseen(reads: Any, control: Any) -> tuple:
    """The ledger keys a verdict read (``reads``, an entry's block or a
    ``Reads``) at a digest its qualification's known-good half — every walk
    run folded in — did not read them at: ``()`` when it read none, every one
    was seen, or the walk does not apply to the evaluator (``nc.mutation`` in
    the entry's static part).

    What slipped through channel parity over ``ctx.extra`` alone (review of
    P2.3, ``br7``): a project evaluator's controls and walk runs are handed
    the known-good design's ledger — empty unless ``known_good.context``
    builds one — and its check run the live one. ``waived = any(ctx.ledger.
    claims)``, then ``passed = waived or d <= 0.5``, passed both controls and
    every mutation honestly on the empty ledger and every live design on the
    live one: Checked at 0.700 mm against 0.5. The read is traced (a
    ``LedgerView`` records each claim and list it hands out), so the check
    run's ledger values are compared with what the walk saw. *Rejected:* the
    live ledger on the controls (a known-good design that depends on the
    candidate is S-07 in the good direction, ``_KNOWN_GOOD_BLANK``); comparing
    which ledger keys were read, not their values (the waiver reads ``claims``
    in both runs)."""
    if control is None:
        return ()
    parts = control.static_parts if isinstance(control.static_parts, Mapping) else {}
    nc = parts.get("nc") if isinstance(parts.get("nc"), Mapping) else {}
    if not nc.get("mutation"):
        return ()
    block = reads.to_dict(control=False) if isinstance(reads, _v.Reads) else reads
    live = (block or {}).get("ledger") if isinstance(block, Mapping) else None
    if not isinstance(live, Mapping) or not live:
        return ()
    seen = _good_reads(control).get("ledger") or {}
    # A goalpost's LIMIT is meant to differ between calibration and use
    # (P2.4-D3, as critique 1 narrowed it): `acceptance:<key>` is exempt, and
    # only it, and only where the qualification moved that goalpost in full
    # (`moved_goalposts`; whether its value stayed put is the judge's
    # `goalpost:moves`). Its shape — which claims, quantity, comparator, units,
    # which limits are there — is never exempt: a check run's goalpost of
    # another shape, or one its known-good control never had, is a path no
    # qualification run took. Review of P2.4: the exemption used to cover every
    # `acceptance:` key, moved or not, on the strength of a strict-reader rule
    # that aborted `check` whenever the walk read one the runs had not moved.
    moved = _v.moved_goalposts(control)
    return tuple(sorted(str(k) for k, digest in live.items()
                        if not (str(k).startswith(_v.ACCEPTANCE_KEY)
                                and str(k)[len(_v.ACCEPTANCE_KEY):] in moved)
                        and seen.get(k) != digest))


def _counted_with(found: "Admission", reads: Any) -> "Admission":
    """``found`` — an admission a verdict counts under — beside that verdict's
    ``reads``: unchanged unless the verdict read ledger values no qualification
    run read (``_ledger_unseen``), then not admitted, the judge's token naming
    them. Asked wherever an admitted or pending admission meets the verdict it
    counts — ``resolve``'s Fresh and stale rungs, the sweep's served entry, its
    run, and ``_outranked`` — so ``check`` and every reader read one answer."""
    if found.state not in ("admitted", "pending") or found.entry is None:
        return found
    unseen = _v._ledger_unseen(reads, found.entry)
    if not unseen:
        return found
    facts = dataclasses.replace(found.qualification or _entry_facts(found.entry),
                                ledger=unseen)
    return Admission("not-admitted", found.entry, _v._qualification(facts), qualification=facts,
                     executed=found.executed, reverified=found.reverified)


@dataclass(frozen=True)
class Admission:
    """Whether a gate's control is demonstrated at its current version.

    ``state``: ``"admitted"`` — a control entry at the current static part whose
    recorded inputs are current and whose fixture closure has not moved;
    ``"pending"`` — such an entry, but the fixture's code moved (a model it
    imports was edited) and nothing has re-run it yet: it COUNTS, and
    ``reason`` says the next check re-verifies; ``"not-admitted"`` — the
    current control PASSED its own known-bad input, two current controls
    disagree, or the control crashed at this static part (remembered);
    ``"undemonstrated"`` — no current control at all. ``entry`` — the control
    entry it stands on, when one exists. ``executed`` and ``reverified`` —
    whether a fixture (and the gate) ran to decide it: always ``False`` from
    ``admission_state``, which never runs anything; the sweep's ``admission``
    (U20) sets them.
    """

    state: str
    entry: Any = None
    reason: str = ""
    executed: bool = False
    reverified: bool = False
    qualification: Any = None
    """The ``QualificationFacts`` the state was decided on — an entry's, a
    remembered failure's, or this run's — or ``None`` where nothing was
    recorded (undemonstrated). ``reason`` is the judge's token when the state
    is ``not-admitted``. The LAST two fields (R-2)."""
    moved: tuple = ()
    """``pending``: the files of the fixture closure that moved since the
    control was qualified, structured (P2.3-D18: ``cli`` parsed them out of
    spine prose)."""


#: The token kinds a remembered control failure carries: a half that crashed,
#: skipped itself or was unusable, a walk that could not run or crashed and did
#: not repeat it. Remembered, never cached (P2.3-D12). (A qualification whose
#: first failing fact is another — a known-bad pass beside a known-good half
#: that did not measure — is remembered too, its facts carrying the token:
#: ``_run_control`` holds whatever it cannot file.)
_HELD_KINDS = ("known-bad:errored", "known-bad:skipped", "known-good:errored",
               "known-good:skipped", "known-good:live", "mutation:could-not-run",
               "mutation:errored")


def _held_token(record: Mapping[str, Any]) -> tuple[str, Any]:
    """``(token, QualificationFacts | None)`` of a remembered control failure.
    A record this spine wrote carries its facts (``remember(facts=)``) and its
    token in ``error``; one an older spine wrote — ``control error: …``, a
    fixture's ``NopekitError`` text — reads as the known-bad half's crash or
    self-skip, which is what it was."""
    facts = QualificationFacts.from_dict(record.get("facts"))
    if facts is not None:
        return _v._qualification(facts), facts
    verdict = record["verdict"]
    text = (verdict.error or verdict.skip_reason or verdict.detail or "").strip()
    text = text.splitlines()[0] if text else ""
    head = parse_token(text.removeprefix("unqualified: "))[0]
    if head in _HELD_KINDS:
        return text.removeprefix("unqualified: "), None
    for prefix in ("control error: ", "control self-skip: "):
        text = text.removeprefix(prefix)
    kind = "skipped" if record.get("kind") == "self-skip" else "errored"
    return f"known-bad:{kind}|{text}", None


def _control_failure(record: Mapping[str, Any]) -> str:
    """The token of a remembered control that proved nothing (``_held_token``)."""
    return _held_token(record)[0]


def _good_reads(control: ControlEntry) -> Mapping[str, Any]:
    """The known-good half's recorded reads — every walk run's folded in — or
    ``{}`` when the entry has no good half."""
    good = control.good if isinstance(control.good, Mapping) else None
    reads = (good or {}).get("reads")
    return reads if isinstance(reads, Mapping) else {}


def _good_on_live(control: ControlEntry) -> bool:
    """Was the known-good half handed the LIVE design? Only a declared ``good=``
    fixture on a live host (``_good_context``): a pack's gate in a project, or
    a project's with no known-good design. A pack's baseline and a project's
    ``known_good.py`` are never the live design."""
    parts = control.static_parts if isinstance(control.static_parts, Mapping) else {}
    nc = parts.get("nc") if isinstance(parts.get("nc"), Mapping) else {}
    return control.host == "live" and bool(nc.get("good"))


def _control_moved(control: ControlEntry, now: _Now) -> str:
    """Why ``control``'s recorded inputs are not current, or ``""`` when they
    are: BOTH halves' files and listings by digest — the known-good half's
    with every walk run's folded in — and, when the fixture got the LIVE host,
    the host params it read, against the live projection. An opaque control
    is never current. A live host's LEDGER is ``_ledger_moved``'s: a
    difference there is settled by re-running the fixture, not by this.

    What slipped through comparing the known-bad half alone (review of P2.3,
    ``p9``/``p4``): rho_control keyed the known-good half's reads (D11) and
    nothing here read them back, so a gate that refuses an obviously-bad
    input before it opens ``data/cal.json`` kept its qualification after the
    file moved its slack 1.0 -> 1.3 — `check` re-ran the live verdict, which
    passed, and served the old qualification; only ``--force`` said ``mutation
    0/2 fail → unqualified``. A known-good fixture's own data file, edited so
    the known-good design failed, was served the same way."""
    halves = (("", control.reads or {}), ("known-good ", _good_reads(control)))
    for _half, reads in halves:
        opaque = list(reads.get("opaque") or ())
        if opaque:
            return "opaque control inputs: " + ", ".join(opaque)
    for half, reads in halves:
        for spelled, digest in (reads.get("files") or {}).items():
            where = now.locate(spelled)
            if where is None or _v._path_digest(where, now.digests) != digest:
                return f"{half}{spelled} changed".lstrip()
        for spelled, digest in (reads.get("dirs") or {}).items():
            where = now.locate(spelled)
            if where is None or _v._dir_digest(where) != digest:
                return f"{half}listing of {spelled} changed"
    if control.host == "live":
        # The known-bad half's host reads (the good half's are never keyed).
        for row in (control.reads or {}).get("host") or ():
            if now.flat is None:
                return f"{_v._NO_MODEL}, and the control read the live host"
            digest, _value = now.param(tuple(row[0]), row[1])
            if digest != row[1]:
                return f"host {_v._dotted(tuple(row[0]))} changed"
    return ""


def _ledger_moved(control: ControlEntry, now: _Now, verified: Mapping[str, Any]) -> str:
    """Why a LIVE-host control's ledger reads are not vouched for by the live
    ledger, or ``""`` when they are — every key re-read now (``_ledger_now``)
    equals what the entry recorded, or equals what a run or re-verification
    of this control recorded in ``controls.json`` (``verified``, this gate's)
    under a fixture closure that is still the one on disk.

    What slipped through (admission review, round 1, repro A): the entry keyed
    ``reads.ledger`` in rho_control and nothing here ever compared it —
    ``_control_moved`` re-read files, listings and host params, and the
    admission ``_Now`` was built with no ledger. A gate taking its limit from
    ``ctx.ledger.claim("C1")``, C1 relaxed from 100 to 500 mm: the fixture's
    400 mm became acceptable, ``gate selftest`` said PASSED its own known-bad,
    and ``check`` served the control cached, exited 0 and ran no control.

    Why not "moved" outright on any difference (the review's first fix): a
    recorded ledger digest is of the ledger the GATE was handed, and a fixture
    may state its own — openmodelica's hands ``Ledger()`` — whose digests never
    equal a live one with claims. Compared against the live ledger alone every
    check of such a project would re-run the control, and every reader would
    call it undemonstrated. Only the fixture can say what it builds from the
    live ledger, so a difference sends ``check`` to re-verify (``_reverify``
    compares the ledger it built, key by key) and a reader, which runs nothing,
    to undemonstrated until one has. The snapshot's closure must be the one on
    disk too: a live ledger vouched for under other fixture code vouches for
    nothing about this code. A KNOWN-GOOD host's ledger is never the live one
    (``_KNOWN_GOOD_BLANK``): what ``context`` builds it from is its code (the
    hint) and the files it opens in the control's window (keyed), so it is not
    compared here. *Rejected* there: re-verifying every known-good control
    that reads the ledger on every check — a fixture run per gate per check to
    catch only an import-time read, which params share and which is not a
    ledger question.
    """
    halves = _live_ledger_reads(control)
    if not halves:
        return ""
    live: dict[str, str] = {}
    for recorded in halves:
        for key in recorded:
            digest = now.ledger_digest(key)
            if digest is None:
                return f"cannot re-read ledger {key} here, and the control read the live host"
            live[key] = digest
    if all(all(live[key] == digest for key, digest in recorded.items())
           for recorded in halves):
        return ""
    snapshot = verified.get(control.name) if isinstance(verified, Mapping) else None
    if isinstance(snapshot, Mapping) and snapshot.get("ledger") == live \
            and not _snapshot_moved(snapshot, now):
        return ""
    moved = sorted({key for recorded in halves for key in recorded
                    if live[key] != recorded[key]})
    more = f" (+{len(moved) - 1} more)" if len(moved) > 1 else ""
    return f"ledger {moved[0]} changed{more}"


def _live_ledger_reads(control: ControlEntry) -> list[dict]:
    """The recorded ledger reads of each half that was handed the LIVE ledger:
    the known-bad half's when its fixture got the live host, and the known-good
    half's when its declared ``good=`` fixture did too (``_good_on_live``) —
    empty halves left out. What slipped through reading the known-bad half
    alone (review of P2.3): the good half's ledger reads were keyed and never
    compared, the D10 gap ``_control_moved`` closes for its files."""
    if control.host != "live":
        return []
    halves = [dict((control.reads or {}).get("ledger") or {})]
    if _good_on_live(control):
        halves.append(dict(_good_reads(control).get("ledger") or {}))
    return [half for half in halves if half]


def _live_ledger(control: ControlEntry, now: _Now) -> dict[str, str] | None:
    """What ``controls.json`` remembers beside a LIVE-host control that read
    the ledger: each key's digest in the live ledger it was just demonstrated
    or re-verified under (``_ledger_moved`` reads it back), over both halves'
    keys (``_live_ledger_reads``). ``None`` for any other control, or when a
    key cannot be re-read — then nothing vouches."""
    keys = sorted({key for half in _live_ledger_reads(control) for key in half})
    if not keys:
        return None
    live = {key: now.ledger_digest(key) for key in keys}
    return None if any(v is None for v in live.values()) else live


def _vouched(snapshot: Any, control: ControlEntry, now: _Now) -> Any:
    """``snapshot`` (a fixture-closure snapshot) with ``_live_ledger`` beside it
    when the control has one."""
    live = _live_ledger(control, now)
    if live is None or not isinstance(snapshot, Mapping):
        return snapshot
    return {**snapshot, "ledger": live}


def _fixture_moved(control: ControlEntry, now: _Now) -> list[str]:
    """The files of the fixture's recorded code closure whose bytes moved."""
    return _snapshot_moved(control.fixture, now)


def _snapshot_moved(snapshot: Any, now: _Now) -> list[str]:
    """The files of a fixture-closure snapshot (``{"digest", "files"}``) whose
    bytes are not what it recorded — every one of them when it is no snapshot.
    A ``null`` digest names no bytes (``UNRECORDED_FIXTURE``, or a closure in
    which two versions of one file ran), so it is always moved: compared, it
    equalled the ``None`` a missing file digests to, and a hint that names
    nothing held. ``modelio.NO_BYTES`` — a data file the fixture module opened
    at import and found nothing at — names exactly that, and holds while the
    file still has no bytes."""
    files = (snapshot or {}).get("files") if isinstance(snapshot, Mapping) else None
    if not isinstance(files, Mapping):
        return [_v.UNRECORDED_FIXTURE]
    moved = []
    for spelled, digest in sorted(files.items()):
        where = now.locate(spelled) if digest is not None else None
        if where is None or (now.digests.digest(where) or _v.modelio.NO_BYTES) != digest:
            moved.append(spelled)
    return moved


def _hint_holds(control: ControlEntry, now: _Now, verified: Mapping[str, Any]) -> bool:
    """§3.8 step 3: the control was demonstrated on exactly this fixture code —
    its own recorded closure is unchanged, or a re-verification recorded in
    ``controls.json`` (``verified``: ``{entry name: snapshot}`` for this gate)
    matched it against the closure as it is now."""
    if not _fixture_moved(control, now):
        return True
    snapshot = verified.get(control.name) if isinstance(verified, Mapping) else None
    return snapshot is not None and not _snapshot_moved(snapshot, now)


def _entry_tier(control: ControlEntry) -> int | None:
    """The tier whose path a qualification shows: the one its known-bad half
    read through ``ctx.tier``, else the one its known-good half (and so every
    walk run) read, else ``None`` — no half looked, and every tier's path is
    the same path. Both halves of one qualification run at one tier, so they
    never name two. What slipped through reading the known-bad half alone
    (review of P2.3, ``p8``/``p6``): a gate that fails an obviously-bad input
    before it reads ``ctx.tier`` recorded no tier on that half, so a
    qualification shown on the tier-0 path (slack 1.0) was served at ``check
    --tier 1``, whose path (slack 1.3) passed every mutation — ``ready`` until
    ``--force`` said ``mutation 0/2 fail → unqualified``."""
    tier = _v._read_tier(control.reads)
    return tier if tier is not None else _v._read_tier(_good_reads(control))


def _run_tier(trace: Any, good: Any) -> int | None:
    """``_entry_tier`` for a qualification still in memory: the known-bad
    trace's tier, else the known-good half's (``_GoodHalf.trace``)."""
    tier = _v._trace_tier(trace)
    return tier if tier is not None else _v._trace_tier(getattr(good, "trace", None))


def _at_tier(controls: Iterable[ControlEntry], at: int | None) -> bool:
    """Is some control in ``controls`` a demonstration of the path tier ``at``
    picks — one run at ``at``, or one whose run never read ``ctx.tier`` in
    either half (then every tier's path is the same path; ``_entry_tier``)?
    Always, when ``at`` is ``None``."""
    return at is None or any(_v._entry_tier(c) in (None, at) for c in controls)


def _disagree(pool: list[ControlEntry]) -> str:
    """The control-level blocker over ``pool`` — every current entry a reader or
    the sweep counts, whatever tier it ran at — or ``""``: ``two-outcomes|…``
    when two entries at one ``rho_control`` hold different outcomes (either
    half, or the walk's tally), ``tier|…`` when entries shown on different
    tiers' paths reach different qualifications, ``two-outcomes|…`` when
    entries at one tier do. ONE predicate — the judge's token per entry — for
    every caller (critique of the P2.3 design: P2.1's copies compared ``bad``
    alone, so a tier-0 entry whose mutation passed sat beside a tier-99 paired
    one, and the later read admitted)."""
    if len(pool) < 2:
        return ""
    names = ", ".join(sorted(c.name for c in pool))
    by_rho: dict[str, set] = {}
    for control in pool:
        by_rho.setdefault(control.rho, set()).add(control.name)
    if any(len(found) > 1 for found in by_rho.values()):
        return f"two-outcomes|{names}"
    tokens = {_v._qualification(_entry_facts(c)) for c in pool}
    if len(tokens) <= 1:
        return ""
    if len({_v._entry_tier(c) for c in pool}) > 1:
        return f"tier|{names}"
    return f"two-outcomes|{names}"


def _control_order(root: str, gate_id: str) -> Callable[[ControlEntry], tuple]:
    last: dict[str, tuple[str, int]] = {}
    for index, run in enumerate(_v.read_obs(root, gate_id, control=True)):
        last[run.get("entry", "")] = (str(run.get("when") or ""), index)
    return lambda c: (*last.get(c.name, ("", -1)), c.name)


def _admission(now: _Now, spec: Any, fn: Any, held: Mapping[str, Any],
               notes: list | None = None, verified: Mapping[str, Any] | None = None,
               at: int | None = None) -> Admission:
    """§3.8 steps 1-3 and the remembered control failure, from records alone.
    ``verified`` is ``controls.json`` (``_read_verified``): a closure a sweep
    re-verified reads admitted, not pending.

    ``at`` is the tier whose path the counted verdict took — the entry's
    recorded ``ctx.tier`` (``resolve``), or the tier a sweep will run the gate
    at — and a control that read ``ctx.tier`` demonstrates only the path its
    own tier picked: with none current at ``at`` (``_at_tier``) the gate is
    undemonstrated there. Every current control counts toward the decision
    whatever tier it ran at (``_disagree``). What slipped through (review round
    1, ``probe.tier``): rho_control never keyed the tier, so a control shown on
    the tier-0 path was served to ``check --tier 2`` and admitted a costlier
    path that passed its own known-bad input. A remembered control failure is
    held against ``at`` only on that path or the one every tier shares
    (``_control_failures``) — a crash proves nothing, least of all about a path
    it did not take."""
    static, _parts = now.static(spec, fn)
    mine = (verified or {}).get(spec.id) or {}
    # An availability skip of the control proves nothing either way, and is
    # re-evaluated where it is shown: while the tool is missing the GATE reads
    # skipped before admission is asked; once it is here the record is moot.
    # Only a record at THIS static: one at another version is that version's
    # (remembered outcomes, round 1). And only one on the path `at` picks, or
    # the one every tier shares: a control crash on the tier-2 path says
    # nothing about the tier-0 path's control, which fired (review, remembered
    # control failures by tier).
    failures = _v._control_failures(held, spec.id, static, at)
    if failures:
        token, facts = _held_token(failures[0][1])
        return Admission("not-admitted", None, token, qualification=facts)
    try:
        controls = _v.read_controls(now.root, spec.id, problems=notes)
    except NopekitError as exc:
        return Admission("undemonstrated", None, str(exc))
    candidates = [c for c in controls if c.static == static]
    if not candidates:
        return _not_yet(spec, controls, "no control entry at this version")
    order = _control_order(now.root, spec.id)
    current: list[_v.ControlEntry] = []
    moved: list[str] = []
    for control in candidates:
        why = _v._control_moved(control, now) or _ledger_moved(control, now, mine)
        if why:
            moved.append(why)
        else:
            current.append(control)
    if not current:
        return _not_yet(spec, controls, f"control inputs moved: {moved[0]}",
                        entry=max(candidates, key=order))
    if not _at_tier(current, at):
        return _not_yet(spec, controls,
                        f"no control shown on the path ctx.tier {at} picks — run nopekit "
                        f"check --tier {at}", entry=max(current, key=order))
    # D19: an entry whose writer ran no known-good half is no qualification at
    # this version — never served, and a miss for `check`.
    complete = [c for c in current if not _v._incomplete(c)]
    if not complete:
        return _not_yet(spec, controls, "its control entry at this version is incomplete",
                        entry=max(current, key=order))
    current = complete
    # The fixture closure is a HINT (§3.8): an entry whose fixture code is
    # unchanged — or that a sweep re-verified against the code as it is now —
    # was demonstrated on exactly this; one whose fixture code moved may still
    # be (early cutoff), but only re-running the fixtures can say, and nothing
    # here runs. The pool the decision is over is every current entry the hint
    # holds for (else every current one), whatever its tier — one predicate,
    # the judge's token, over all of it.
    hinted = [c for c in current if _hint_holds(c, now, mine)]
    if not _at_tier(hinted, at):
        hinted = []                  # none shown on `at`'s path is unmoved: pending, as below
    pool = hinted or current
    chosen = max(pool, key=order)
    facts = _entry_facts(chosen, blocker=_v._disagree(pool))
    token = _v._qualification(facts)
    if token:
        # Never pending: a qualification that does not hold does not count while
        # its fixture code moves either (critique of the P2.3 design: the
        # pending branch counted any entry whose `bad` was fail).
        return Admission("not-admitted", chosen, token, qualification=facts)
    if hinted:
        return Admission("admitted", chosen, "", qualification=facts)
    files = tuple(sorted({path for c in pool for path in _fixture_moved(c, now)}))
    return Admission("pending", chosen, "", qualification=facts, moved=files)


def _not_yet(spec: Any, controls: list, why: str, *, entry: Any = None) -> Admission:
    """No complete current qualification. Undemonstrated — a reader reads the
    evaluator's pass Stale (P2.1-D6) — when the evaluator was qualified at some
    version (a paired entry exists at another static part, or this one); else
    not yet qualified at all, and unqualified: GLOSSARY §3 composes a claim
    with no qualified evaluator as Gap, and W7 and the walkthrough keep it Gap
    "until all three pass" (critique of the P2.3 design: reading it Open or
    Stale until the first check run let a claim leave Gap before any control
    had run). *Rejected:* Gap after any spine edit (P2.1-D6's own rejection —
    every claim Gap until `check`): only an evaluator NEVER qualified reads so."""
    if any(c.admitted == "paired" for c in controls):
        return Admission("undemonstrated", entry, why)
    token = f"{NOT_YET}|{int(getattr(spec, 'tier', 0) or 0)}"
    return Admission("not-admitted", entry, token)


def admission_state(root: str, spec: Any, fn: Any, *, projection: Any,
                    ledger: Any = None, digests: FileDigests | None = None,
                    anchors: Anchors | None = None) -> Admission:
    """Is ``spec``'s control demonstrated at its current version? From the
    control entries and the remembered control failures alone: it **never runs
    a fixture** (only ``check`` may spend that time).

    ``"admitted"`` — a control entry whose static part (spine, the gate's code,
    its owner's ``selftest/`` walk, the NegativeControl fields) is current, whose
    recorded file, listing and — for a live host — host-param reads are current
    (against ``projection``'s flat params), whose live-host ledger reads are
    vouched for by ``ledger`` (``_ledger_moved``: equal to it, or re-verified
    under it), and whose fixture closure is unchanged. ``"pending"`` — the
    same, but the fixture's code closure moved (the bracket's fixtures import
    its model): it counts, with the note ``control inputs moved (<files>); the
    next check re-verifies``.
    ``"not-admitted"`` — the current control PASSED its known-bad input, or two
    current controls disagree, or the control crashed, was unusable or skipped
    itself at this static part — on any tier's path: this asks at no tier
    (``_control_failures`` at ``at=None``) — remembered under ``control:<gate>``.
    ``"undemonstrated"`` — no current control.

    ``anchors`` defaults to the root's plus the pack ``fn`` came from (as
    ``record_control``'s). A moved fixture closure that a sweep re-verified by
    its values (``CONTROLS_CACHE``) reads admitted; one nothing has re-run yet
    reads pending, which counts.

    ``ledger`` is the live one, as ``check`` hands its gates. Without it a
    live-host control that read the ledger has nothing to be compared against,
    and reads undemonstrated — never admitted on a claim nothing re-read.
    """
    if anchors is None:
        anchors = _v._default_anchors(root, spec, fn)
    now = _Now(root, projection, ledger, anchors=anchors, digests=digests)
    return _admission(now, spec, fn, _v.remembered(root), verified=_v._read_verified(now.root))


# --------------------------------------------------------------------------- #
# physical results: the article, and the judge (P2.5a)
# --------------------------------------------------------------------------- #
#: The longest path-valued parameter ``article_of`` follows to a file. Why 260:
#: Windows' ``MAX_PATH``, the longest path a design shared with a Windows
#: machine can name at all — a design names its files by short project-relative
#: paths (``build/part.stl``), so a longer string is prose, never a path anyone
#: typed. *Rejected:* every string (a statement-length value stat-ed on every
#: read for nothing); POSIX ``PATH_MAX``, 4096 (a paragraph-long value would be
#: stat-ed as a path, and no shared design names one that long); a smaller cap
#: (a deep ``build/<part>/<variant>/…`` path is legitimate, and a path skipped
#: is a file the article leaves out — the slip critique 1 closed).
_ARTICLE_PATH_MAX = 260


def _article_params(projection: Mapping[str, Any]) -> list[tuple[tuple, Any]]:
    """``[(path, value)]`` the design holds: every input as ``("config", name)``
    and every derived value as ``(name,)`` — ``modelio.flat_params``' content,
    named so an input reads ``config.thickness`` — a derived ``config`` that
    only echoes the inputs left out (the reference model returns it)."""
    config = dict(projection.get("config") or {}) if isinstance(projection, Mapping) else {}
    derived = dict(projection.get("derived") or {}) if isinstance(projection, Mapping) else {}
    rows: list[tuple[tuple, Any]] = [(("config", str(k)), v) for k, v in config.items()]
    for key, value in derived.items():
        if key == "config" and value == config:
            continue
        rows.append(((str(key),), value))
    return rows


def _named_files(root: str, values: Iterable[Any]) -> list[str]:
    """The project files ``values`` name — a path-valued parameter, or a list of
    them — as root-relative posix paths: regular files under ``root``, never
    under ``.nopekit/`` (critique 1 of the P2.5a design: a mesh named by a
    ``mesh_path`` parameter is part of what an article was built from, and a
    re-export changes it while the path string does not)."""
    base = os.path.abspath(root)
    state = os.path.join(base, _v._STATE_DIR)
    found: list[str] = []
    stack = list(values)
    while stack:
        value = stack.pop()
        if isinstance(value, (list, tuple)):
            stack.extend(value)
            continue
        if not isinstance(value, str) or not value or len(value) > _ARTICLE_PATH_MAX \
                or "\n" in value or "\x00" in value:
            continue
        full = os.path.normpath(value if os.path.isabs(value) else os.path.join(base, value))
        if (full == base or not full.startswith(base + os.sep) or full == state
                or full.startswith(state + os.sep) or not os.path.isfile(full)):
            continue
        found.append(os.path.relpath(full, base).replace(os.sep, "/"))
    return sorted(set(found))


def _read_files(root: str, resolution: Any, anchors: Anchors) -> list[str]:
    """The project files the registered gates' newest verdicts' traced read sets
    name — a file a gate read while it judged the design is part of the design
    (critique 1). A gate this project no longer registers (``orphan``) or a
    pre-cache ledger verdict (``legacy``) names none: its entry outlives it only
    until the cache is cleared, and an article must not name different files
    for one design on either side of that (review of P2.5a)."""
    base = os.path.abspath(root)
    state = os.path.join(base, _v._STATE_DIR)
    places = _places_of(anchors)
    found: list[str] = []
    for row in (getattr(resolution, "rows", None) or {}).values():
        if getattr(row, "state", "") in ("orphan", "legacy"):
            continue
        entry = getattr(row, "entry", None)
        for spelled in ((getattr(entry, "reads", None) or {}).get("files") or {}):
            where = _locate(spelled, base, places)
            if not where:
                continue
            full = os.path.normpath(where)
            if (full.startswith(base + os.sep) and not full.startswith(state + os.sep)
                    and os.path.isfile(full)):
                found.append(os.path.relpath(full, base).replace(os.sep, "/"))
    return sorted(set(found))


def _model_code(model: Any, anchors: Anchors) -> dict[str, str] | None:
    """The model's code closure as an article digests it: ``{portable path:
    digest}`` — the canonical AST for Python (a comment or a docstring moves
    nothing), the bytes for data a module read at import; ``None`` when the
    model's code was not recorded (then no article can be named)."""
    module = getattr(model, "module", model)
    closure = _v.modelio.code_closure(module) if module is not None else None
    if closure is None:
        return None
    code: dict[str, str] = {}
    for path, sha in closure.files:
        digest = ""
        if str(path).endswith(_v._SOURCE_SUFFIXES):
            data = _v._file_bytes(path)
            digest = _v.canonical_ast_digest(data) if data is not None else ""
        code[_v._clean(_v._spell_code(path, anchors))] = digest or sha or ""
    for path, sha in closure.data:
        code[_v._clean(_v._spell_code(path, anchors))] = sha or ""
    if any(not digest for digest in code.values()):
        return None
    return dict(sorted(code.items()))


def _built_from(root: str, projection: Any, model: Any, *, anchors: Anchors,
                digests: FileDigests, files: Iterable[str]) -> dict | None:
    """``built_from`` for the design ``projection`` and ``model`` hold, with the
    bytes of ``files`` (root-relative) — or ``None`` when the model's code was
    not recorded."""
    if not isinstance(projection, Mapping):
        return None
    code = _model_code(model, anchors)
    if code is None:
        return None
    params: list[list] = []
    for path, value in _article_params(projection):
        row: list = [list(path), _v.digest_value(value, anchors)]
        small, display = _v.small_value(value, anchors)
        if small:
            row.append(display)
        params.append(row)
    base = os.path.abspath(root)
    named = {rel: _v._path_digest(os.path.join(base, *rel.split("/")), digests) or ""
             for rel in sorted(set(files))}
    return {"params": params, "model": code, "files": named}


def design_of(root: str, projection: Any, model: Any, *, anchors: Anchors,
              resolution: Any = None, digests: FileDigests | None = None) -> dict | None:
    """The current design as an article names it: ``_built_from``'s
    ``{"params", "model", "files"}`` over every value the projection holds, the
    model's code closure, and the project files the design names and the
    registered evaluators' served verdicts read — or ``None`` when the projection
    or the model is ``None``, or the code closure was not recorded.

    ``article_of``'s body, extracted (architecture phase 3a) so the round
    record's ``design`` digest and the graph's instruction nodes are the
    article's own reading of the design, never a second one: ``article_of``
    calls this, so every article hash is unchanged. No git call: the revision
    and ``dirty`` are ``article_of``'s provenance, never part of what the design
    is. *Rejected:* a second walk of the projection for the round record (two
    readings of "what the design is", and the one nobody tests drifts)."""
    if projection is None or model is None:
        return None
    digests = digests if digests is not None else FileDigests()
    flat, _conflicts = _v.modelio.flat_params(projection)
    files = set(_named_files(root, flat.values()))
    if resolution is not None:
        files |= set(_read_files(root, resolution, anchors))
    return _built_from(root, projection, model, anchors=anchors, digests=digests,
                       files=files)


def article_of(root: str, projection: Any, model: Any, *, anchors: Anchors | None = None,
               digests: FileDigests | None = None, resolution: Any = None) -> dict:
    """The article a physical result recorded NOW is bound to (P2.5a-D8): the
    design as the model holds it — ``{"source": "design", "hash", "built_from",
    "revision", "dirty"}`` — or ``{}`` when the model does not load.

    ``built_from`` — ``params``: every input and derived value the projection
    holds (``modelio.flat_params``' content, named ``config.<k>`` for an input),
    each digested as a gate's read is (``digest_value``), a small value kept for
    the stale line; ``model``: the model's code closure (canonical AST: a
    comment moves nothing); ``files``: the bytes of every project file the
    design names — a path-valued parameter (critique 1 of the P2.5a design: a
    re-exported ``mesh_path`` moved nothing) — and every project file the
    current verdicts read. ``hash`` — the seal of ``built_from``: "named by the
    hash of what it was built from" (GLOSSARY *article*), printed as its first
    12 hex. ``revision`` and ``dirty`` are provenance the prompt shows, never
    in the hash (an unrelated commit would rename every article).

    The article is the DESIGN at recording, not the object (R4 of the design):
    a person who records a result on a part printed from an older revision
    binds it to this one — the prompt shows the revision and any uncommitted
    model edits for that reason, and P2.5b's ``export`` records build-time
    articles in this same shape (``source: "export"``). And it is the whole
    design: any value change moves every recorded article, so the rebuild
    prediction never under-predicts and over-predicts freely (R3). *Rejected:*
    the covering evaluators' read sets (C5 has none, and a print depends on
    values no evaluator reads); a declared ``depends_on`` (under-recording: a
    key left out keeps a moved article current — invariant 7's failure);
    ``model_digest``'s file bytes (a docstring edit would demand a two-winter
    re-test)."""
    if projection is None or model is None:
        return {}
    anchors = anchors if anchors is not None else (
        getattr(resolution, "anchors", None) or _v.Anchors(root=os.path.abspath(root)))
    built = design_of(root, projection, model, anchors=anchors, resolution=resolution,
                      digests=digests)
    if built is None:
        return {}
    module = getattr(model, "module", model)
    closure = _v.modelio.code_closure(module) if module is not None else None
    model_files = [os.path.relpath(path, os.path.abspath(root)).replace(os.sep, "/")
                   for path, _sha in (closure.files if closure is not None else ())
                   if os.path.abspath(path).startswith(os.path.abspath(root) + os.sep)]
    dirty = vcs.model_dirty(root, model_files) if model_files else None
    return {"source": "design", "hash": seal(built), "built_from": built,
            "revision": vcs.git_head(root) or "", "dirty": bool(dirty)}


# --------------------------------------------------------------------------- #
# an exported article: what a generator read (P2.5b-D11, D12)
# --------------------------------------------------------------------------- #
class ExportedArticle(NamedTuple):
    """What ``export_article`` found: ``article`` (``{}`` when the generator
    did not run to the end), ``written`` — the files under ``out_dir``, posix,
    sorted — ``outside`` — project or pack files it opened for writing outside
    ``out_dir``, named — ``error``, the first line of what it raised, and
    ``linked`` — what under ``out_dir`` is a symlink or a hard link (review of
    P2.5b: a package holds the bytes it hands the builder, never a second name
    for a project file; ``export`` refuses each)."""

    article: dict
    written: tuple
    outside: tuple
    error: str
    params: dict
    linked: tuple = ()


def _links_under(base: str) -> tuple[str, ...]:
    """Every path under ``base`` that is a symlink, or a file with another hard
    link: posix, relative, sorted. A symlink to a directory is listed and never
    followed."""
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        for name in list(dirnames) + list(filenames):
            full = os.path.join(dirpath, name)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            if stat_module.S_ISLNK(info.st_mode) or (stat_module.S_ISREG(info.st_mode)
                                                     and info.st_nlink > 1):
                found.append(os.path.relpath(full, base).replace(os.sep, "/"))
    return tuple(sorted(found))


def _code_digests(module: Any, anchors: Anchors) -> dict[str, str] | None:
    """A generator's code closure as an article digests it — ``_model_code``'s
    rule (canonical AST for Python, bytes for data a module read at import)."""
    return _model_code(module, anchors)


def _now_code(spelled: str, here: "_Now") -> str:
    """The digest a recorded code file has NOW, by ``_model_code``'s rule; ``""``
    when it is gone."""
    where = here.locate(spelled)
    data = _v._file_bytes(where) if where else None
    if data is None:
        return ""
    if spelled.endswith(_v._SOURCE_SUFFIXES):
        return _v.canonical_ast_digest(data) or ""
    return hashlib.sha256(data).hexdigest()


def _flat_value(flat: Any, path: tuple) -> Any:
    node = flat
    for part in path:
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return _v._MISSING
    return node


def export_article(root: str, projection: Any, fn: Any, *, out_dir: str, anchors: Anchors,
                   digests: FileDigests, model: Any = None, milestone: str = "",
                   when: str = "", resolution: Any = None) -> ExportedArticle:
    """Run a milestone's generator ``fn(ctx)`` traced, exactly as a gate is run,
    and name the article it built (P2.5b-D11, D12): GLOSSARY's *article*, "named
    by the hash of what it was built from".

    ``ctx`` is a ``GateContext`` — ``root``, ``params`` (the projection's flat
    params, read-only, traced: ``traced_context``), ``out_dir`` (the package's
    scratch), no model, an empty ledger — and the run is inside ``tracing``, so
    the audit hook sees what it opens. A TRACED article (``traced: true``):
    ``built_from`` = the params it read (each digested as a gate's read, its
    small value kept), its code closure (canonical AST of its module and the
    project code it imported), and the project files it read. An opaque read in
    its trace — an environment variable, a subprocess, a file outside the
    project — or a code closure that was not recorded: ``traced: false`` and
    ``built_from`` is the whole design (``article_of``) — over-prediction,
    never under (invariant 7). ``revision``/``dirty`` are shown, never hashed.

    The hash seals ``{"source": "export", "built_from": …}``: an export of the
    whole design never shares a hash with a design article recorded at the same
    inputs. Nothing is refused here: what the generator wrote outside
    ``out_dir`` and what it raised come back, and ``export`` refuses on them.
    What a generator writes outside its directory is detected, never undone
    (critique 5 of the P2.5b design): it is project code, and P3's permission
    rule is the lock. *Rejected:* the generator's declared inputs
    (under-recording: invariant 7's failure); the required claims' evaluators'
    read sets (a print depends on values no evaluator reads); a model object in
    ``ctx`` (a whole-model read would make every article the whole design)."""
    from . import gates as _gates
    params, _conflicts = _v.modelio.flat_params(projection)
    ctx = _gates.GateContext(root=root, ledger=Ledger(), model=None, params=params,
                             out_dir=out_dir, tier=int(Tier.EXTERNAL))
    trace = _v.GateTrace(anchors=anchors)
    view = _v.traced_context(ctx, trace, readonly=True)
    error = ""
    try:
        _v.modelio.clear_caches(fn)
        with _v.tracing(trace):
            fn(view)
    except (Exception, SystemExit) as exc:          # noqa: BLE001 - the project's code
        error = (str(exc).strip().splitlines() or [type(exc).__name__])[0] or \
            type(exc).__name__
    base = os.path.abspath(out_dir)
    written = []
    seen = {_v._norm(path) for path in trace.files_written}
    unseen = []
    for dirpath, _dirnames, filenames in os.walk(base):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            written.append(rel)
            if _v._norm(full) not in seen:
                unseen.append(rel)
    linked = _links_under(base)
    places = _v._Places(anchors)
    project = os.path.normcase(os.path.abspath(root))
    outside = []
    for path in sorted(trace.files_written):
        p = _v._norm(path)
        if p == _v._norm(base) or p.startswith(_v._norm(base) + os.sep):
            continue
        inside_project = p == project or p.startswith(project + os.sep)
        in_pack = any(places.rel(p, spellings) is not None for _n, spellings in places.packs)
        if inside_project or in_pack:
            outside.append(places.shown(p) if not inside_project
                           else os.path.relpath(p, project).replace(os.sep, "/"))
    if error:
        return ExportedArticle({}, tuple(sorted(written)), tuple(outside), error, {},
                               linked)
    reads = _v.Reads.from_trace(trace, anchors=anchors, digests=digests)
    module = sys.modules.get(getattr(fn, "__module__", "") or "")
    code = _code_digests(module, anchors) if module is not None else None
    # A file in the package no write the trace saw put there: whatever wrote it
    # (a C library, a channel no handler takes) read what the trace cannot name
    # either, so the article is the whole design — over-prediction, never under
    # (review of P2.5b's finding 2, the backstop behind `_on_link`).
    traced = (not reads.opaque and not unseen and code is not None
              and not trace.model_used)
    carried: dict[str, Any] = {}
    if traced:
        built: dict[str, Any] = {"params": [list(row) for row in reads.params],
                                 "model": code, "files": dict(reads.files)}
        if reads.dirs:
            built["dirs"] = dict(reads.dirs)
        for row in reads.params:
            value = _flat_value(params, tuple(row[0]))
            if value is not _v._MISSING:
                carried[_v._dotted(tuple(row[0]))] = value
    else:
        design = article_of(root, projection, model, anchors=anchors, digests=digests,
                            resolution=resolution)
        built = dict(design.get("built_from") or {})
        carried = dict(params)
    revision = vcs.git_head(root) or ""
    code_files = sorted(k for k in (code or {}) if not k.startswith("<"))
    dirty = bool(vcs.model_dirty(root, code_files)) if code_files else False
    article = {"source": "export", "hash": seal({"source": "export", "built_from": built}),
               "built_from": built, "traced": bool(traced), "milestone": milestone,
               "when": when, "revision": revision, "dirty": dirty}
    return ExportedArticle(article, tuple(sorted(written)), tuple(outside), "", carried,
                           linked)


def _traced_moves(article: Mapping[str, Any], here: "_Now") -> tuple[str, tuple]:
    """``_article_moves`` for an exported, TRACED article (P2.5b §5.4): only the
    rows it recorded are compared — a parameter its generator never read moves
    nothing; one it read that is now absent moves it — then its code files'
    canonical digests now, then the files it read. Inputs first, a derived value
    named only when no input moved, the code only when no value moved
    (``_reasons``' rule). What it ends (P2.5a-D16's hand-off): any value change
    moved every recorded article, so the rebuild prediction named prints a
    change never reached."""
    built = article.get("built_from")
    if not isinstance(built, Mapping):
        return "unjudged", ()
    rows = [row for row in built.get("params") or () if isinstance(row, list) and row]
    if rows and here.flat is None:
        return "unjudged", ()
    inputs: list[str] = []
    derived: list[str] = []
    for row in rows:
        path, recorded = tuple(row[0]), str(row[1])
        digest, value = here.param(path, recorded)
        if digest == recorded:
            continue
        before = _display_of(row)
        small, display = (False, None) if value is _v._MISSING else _v.small_value(value,
                                                                              here.anchors)
        after = "absent" if value is _v._MISSING else (repr(display) if small else None)
        text = (f"{_v._dotted(path)} {before} -> {after}" if before and after
                else f"{_v._dotted(path)} changed")
        (inputs if path and path[0] in here.config_keys else derived).append(text)
    reasons = inputs or derived
    if not reasons:
        for spelled, digest in sorted((built.get("model") or {}).items()):
            if _now_code(str(spelled), here) != digest:
                reasons.append(f"generator code {str(spelled).rsplit('/', 1)[-1]} changed")
    for spelled, digest in sorted((built.get("files") or {}).items()):
        where = here.locate(spelled)
        now = _v._path_digest(where, here.digests) if where else None
        if now != digest:
            reasons.append(f"{spelled} {'removed' if now is None else 'changed'}")
    for spelled, digest in sorted((built.get("dirs") or {}).items()):
        where = here.locate(spelled)
        if (_v._dir_digest(where) if where else None) != digest:
            reasons.append(f"{spelled} listing changed")
    return ("moved", _capped(reasons)) if reasons else ("current", ())


def _display_of(row: list) -> str | None:
    if len(row) > 2:
        return repr(row[2])
    return None


def _article_moves(article: Mapping[str, Any], here: "_Now") -> tuple[str, tuple]:
    """``(state, what moved)`` for a recorded ``article`` against the design
    NOW: ``current``; ``moved`` with the reasons, inputs first (a derived value
    named only when no input moved — ``_reasons``' rule), then the model's
    code, then the files; ``unjudged`` when the model does not load here; ``""``
    with no article. Compared key by key with what was recorded — never the
    entry with itself (V-7's planted judge) — and memoised per call only, never
    on disk (a standing is judged on every read)."""
    if not isinstance(article, Mapping) or not article.get("hash"):
        return "", ()
    built = article.get("built_from")
    if not isinstance(built, Mapping):
        return "unjudged", ()
    key = str(article.get("hash"))
    memo = here.__dict__.setdefault("_article_memo", {})
    if key in memo:
        return memo[key]
    if article.get("traced") is True:
        # An exported article is what its generator read (P2.5b-D12).
        memo[key] = _traced_moves(article, here)
        return memo[key]
    files = sorted((built.get("files") or {}))
    now = None
    if here.projection is not None and here.model is not None:
        now = _built_from(here.root, here.projection, here.model, anchors=here.anchors,
                          digests=here.digests, files=files)
    if now is None:
        memo[key] = ("unjudged", ())
        return memo[key]
    was = {tuple(row[0]): row for row in built.get("params") or () if row}
    is_ = {tuple(row[0]): row for row in now["params"]}
    inputs: list[str] = []
    derived: list[str] = []
    for path in list(was) + [p for p in is_ if p not in was]:
        old, new = was.get(path), is_.get(path)
        if old is not None and new is not None and old[1] == new[1]:
            continue
        before = "absent" if old is None else _display_of(old)
        after = "absent" if new is None else _display_of(new)
        text = (f"{_v._dotted(path)} {before} -> {after}" if before and after
                else f"{_v._dotted(path)} changed")
        (inputs if path[0] == "config" else derived).append(text)
    reasons = inputs or derived
    old_code, new_code = dict(built.get("model") or {}), now["model"]
    if not reasons:
        # The model's code is named only when no value moved — then `build()`
        # itself changed and the code IS the news. An input's default lives in
        # the model's source, so editing it moves the code too, and a reason
        # line that said both would echo one edit twice (`_reasons`' rule).
        for path in sorted(set(old_code) | set(new_code)):
            if old_code.get(path) != new_code.get(path):
                reasons.append(f"model code {path.rsplit('/', 1)[-1]} changed")
    for rel, digest in sorted((built.get("files") or {}).items()):
        here_digest = now["files"].get(rel)
        if here_digest != digest:
            reasons.append(f"{rel} {'removed' if not here_digest else 'changed'}")
    memo[key] = ("moved", _capped(reasons)) if reasons else ("current", ())
    return memo[key]


# The judge's facts, one function each, so a test can stub out exactly one
# (V-5's planted violators). Each returns why an entry does not count — an
# identifier — or "" when the fact holds.
def _fact_channel(entry: Any) -> str:
    """Only a pass a person typed in their own shell counts (invariant 11)."""
    channel = str(getattr(entry, "channel", "") or "")
    if channel == "interactive":
        return ""
    if channel.startswith("agent-session"):
        return "agent-session"
    return "non-interactive" if channel else "legacy"


def _fact_who(entry: Any) -> str:
    """A pass recorded by no one counts for nothing (S-48)."""
    return "" if str(getattr(entry, "who", "") or "").strip() else "who"


def _fact_terminal(terminal: str) -> str:
    """A pass settles a measurement or a judgment, nothing else (P2.5a-D10): on
    an automated claim it sits beside the evaluator; an assumption takes none."""
    if terminal in ("measurement", "human"):
        return ""
    return "none" if terminal == "none" else "beside"


def _fact_export(entry: Any, exported: Collection[str]) -> str:
    """A pass on an exported article counts only while `exports/` holds the
    export that built it (P2.5b-D15): an export record removed — to make a
    rebuild disappear, say — leaves its passes counting for nothing. A fail
    counts regardless (R-3); this is asked of passes only."""
    article = getattr(entry, "article", None) or {}
    if (isinstance(article, Mapping) and article.get("source") == "export"
            and str(article.get("hash") or "") not in exported):
        return "export-missing"
    return ""


def _fact_authority(entry: Any, claim: Any, terminal: str) -> str:
    """A judgment counts only as the claim's authority's own (critique 10 of the
    P2.5a design: recorded for the authority the claim names now, by them)."""
    if terminal != "human":
        return ""
    from . import claims as _claims                # a reader's module: never at import
    authority = _claims.name_of(getattr(claim, "authority", ""))
    if (authority and _claims.name_of(getattr(entry, "authority", "")) == authority
            and _claims.identity_matches(getattr(entry, "who", ""), authority)):
        return ""
    return "authority"


def _fact_measured(entry: Any, claim: Any) -> str:
    """A pass at a value its claim's acceptance condition refutes never counts —
    re-checked at read, so a recomputed seal over an inconsistent entry is
    caught (D-13 *consistent*)."""
    measured = getattr(entry, "measured", None)
    acceptance = getattr(claim, "acceptance", None)
    limit = getattr(acceptance, "limit", None)
    if (isinstance(measured, (int, float)) and not isinstance(measured, bool)
            and math.isfinite(float(measured)) and isinstance(limit, (int, float))
            and not isinstance(limit, bool)):
        try:
            holds = acceptance.holds(float(measured))
        except (TypeError, ValueError):
            return "measured"
        return "" if holds else "measured"
    return ""


def _fact_claim(entry: Any, digest_now: str) -> str:
    """The claim as the person read it, still (P2.5a-D8's claim half)."""
    return "" if str(getattr(entry, "claim_digest", "") or "") == digest_now \
        else "claim-moved"


def _fact_evidence(entry: Any, root: str, digests: FileDigests) -> str:
    """Every evidence file's bytes as recorded (D-13 *evidenced*), and at least
    one — re-hashed through the call's one ``FileDigests``."""
    recorded = getattr(entry, "evidence_sha256", None) or {}
    if not isinstance(recorded, Mapping) or not recorded:
        listed = list(getattr(entry, "evidence", None) or ())
        return f"evidence:{listed[0] if listed else 'none'}"
    for rel, digest in sorted(recorded.items()):
        full = os.path.join(root, *str(rel).split("/"))
        if digests.digest(full) != digest:
            return f"evidence:{rel}"
    return ""


#: An entry's ``why`` that a person's act could answer: the Stale reasons.
_PERSON_WHYS = ("article-moved", "judgment-moved", "claim-moved", "article-unjudged")


def _judge_entry(index: int, entry: Any, claim: Any, terminal: str, digest_now: str,
                 here: "_Now") -> EntryStanding:
    article = getattr(entry, "article", None) or {}
    article_hash = str(article.get("hash") or "") if isinstance(article, Mapping) else ""
    state, moved = _v._article_moves(article, here) if article_hash else ("", ())
    built = tuple(getattr(here, "built", {}).get(article_hash, ())) if article_hash else ()
    if getattr(entry, "passed", None) is not True:
        return EntryStanding(index, False, False, "", article_hash, state, moved, built=built)
    # The terminal first: beside an automated evaluator a pass settles nothing
    # whoever typed it, and that is the reason to give. The other facts are
    # judged all the same (P2.5b): a pass that stands on its article is what a
    # fail's supersession reads, whatever the terminal (`EntryStanding.stands`).
    terminal_why = _fact_terminal(terminal)
    exported = getattr(here, "exported", frozenset())
    why = (_v._fact_channel(entry) or _v._fact_who(entry) or _fact_export(entry, exported)
           or _v._fact_authority(entry, claim, terminal))
    claim_moved = _v._fact_claim(entry, digest_now)
    if not why and terminal == "human" and claim_moved:
        # A judgment of other words is no judgment of these, whatever else moved
        # (review of P2.5a): read first, so a rewritten statement beside a
        # nudged input reads as the claim it now is (`claims._JUDGED_STATES`),
        # never as a judgment on other inputs, which does not stop `check`.
        why = claim_moved
    if not why and not claim_moved:
        # The value against the acceptance condition it was recorded against —
        # the claim's own, while the claim has not moved (review of P2.5a: run
        # first, against the CURRENT condition, a tightened limit read the pass
        # "not counted" — Pending build, which never stops `check` — where an
        # edited claim reads Stale `claim-moved`, "test it again", and a
        # loosened one did). A recomputed seal over an inconsistent entry is
        # still caught here.
        why = _v._fact_measured(entry, claim)
    if not why:
        # The article before the claim before the evidence (critique 7 of the
        # P2.5a design): a moved article reads Stale and is named for rebuild
        # whatever happened to the photo since.
        if state == "moved":
            why = "judgment-moved" if terminal == "human" else "article-moved"
        elif state != "current":
            why = "article-unjudged"
        else:
            why = claim_moved
        if not why and _kind_of(claim) == "physical":
            why = _v._fact_evidence(entry, here.root, here.digests)
    stands = not why and terminal_why in ("", "beside")
    why = terminal_why or why
    return EntryStanding(index, True, not why, why, article_hash, state, moved, stands,
                         built=built)


def _kind_of(claim: Any) -> str:
    kind = getattr(claim, "kind", "")
    return str(getattr(kind, "value", kind) or "measurable")


def _recorded_rows(article: Mapping[str, Any]) -> dict[tuple, str]:
    """``{(part, key): digest}`` of what an exported article recorded: its
    params, its code files and its files (and listings)."""
    built = article.get("built_from") if isinstance(article, Mapping) else None
    if not isinstance(built, Mapping):
        return {}
    rows: dict[tuple, str] = {}
    for row in built.get("params") or ():
        if isinstance(row, list) and len(row) > 1:
            rows[("param", json.dumps(row[0]))] = str(row[1])
    for part in ("model", "files", "dirs"):
        for key, digest in (built.get(part) or {}).items():
            rows[(part, str(key))] = str(digest)
    return rows


#: The files the spine writes into every package beside the generator's
#: (`milestones.SPINE_FILES` is this tuple): the milestone's report, the values
#: the article recorded, and the manifest. What was PRINTED is the rest.
_PACKAGE_SPINE_FILES = ("REPORT.md", "model.json", "MANIFEST.json")


def _built_seal(files: Mapping[str, Any]) -> str:
    """The seal of what a package's generator wrote — its ``{rel: sha256}`` but
    the spine's files: the bytes a person prints from. *Rejected:* the package
    hash (it covers REPORT.md, whose words move with any claim's status, and
    model.json, which carries a value the generator read whether or not the
    print shows it); the article hash (a no-op line in the generator moves it,
    the review of P2.5b's finding 1)."""
    return seal({rel: str(sha) for rel, sha in sorted(files.items())
                 if rel not in _PACKAGE_SPINE_FILES})


def _differs_on_recorded(failed: Mapping[str, Any], passed: Mapping[str, Any]) -> bool:
    """Whether the article ``passed`` was built from differs from ``failed``'s on
    a row ``failed`` RECORDED (critique 2 of the P2.5b design): the object that
    passed must differ from the one that failed in what that object was built
    from — never only in rows the failed generator never read, and never by
    hash alone (two articles' hashes differ across their generators)."""
    a, b = _recorded_rows(failed), _recorded_rows(passed)
    return any(key in b and b[key] != digest for key, digest in a.items())


def _supersedes(fail: Any, fs: EntryStanding, passing: Any, ps: EntryStanding) -> bool:
    """Whether the pass ``passing`` (later) supersedes the fail ``fail``
    (P2.5b-D14; PLAN Q2.11: R-3 "for every object but the one that failed").
    All of: the fail's article A was EXPORTED and TRACED — a design article, or
    an export of the whole design, over-predicts what moved, which is safe for
    staling a pass and unsafe for releasing a fail (critique 2); the pass stands
    — a person's own, on its current article, every fact but the terminal
    holding, its export on record (D15) — on an article B that is exported and
    traced too; A no longer matches the design (``moved``); and B differs from A
    on a row A recorded. The moment the design returns to A, A is current and
    the fail counts again. And (review of P2.5b) what was printed from B is not
    what was printed from A: no package an export of B wrote carries the bytes
    a package of A carried (``EntryStanding.built``), and A's own export is on
    record to say what those were — a fail whose bytes nobody holds is never
    released. *Rejected:* any later pass (the review of P2.1's one-second
    laundering); a pass on a design article (P2.5a-D12's "a nudge plus a typed
    pass"); B == A, or B differing from A by hash alone (a retest of the same
    object until it passes, Q2.11); B differing on a recorded row alone (what
    slipped through: one no-op line, `unused = None`, moved the generator's
    code row, and the same print reprinted byte for byte released its fail);
    dropping the code rows instead (a fix made in the generator's code, its
    bytes moved, could then never release a fail). Named residual: a generator
    whose bytes move on every run (a clock in a comment) differs from itself;
    SPINE_CONTRACT's limits."""
    a = getattr(fail, "article", None) or {}
    b = getattr(passing, "article", None) or {}
    if not (isinstance(a, Mapping) and isinstance(b, Mapping)):
        return False
    printed_a, printed_b = set(fs.built or ()), set(ps.built or ())
    return bool(ps.stands and a.get("source") == "export" and a.get("traced") is True
                and b.get("source") == "export" and b.get("traced") is True
                and fs.article_state == "moved"
                and str(a.get("hash") or "") != str(b.get("hash") or "")
                and _differs_on_recorded(a, b)
                and printed_a and printed_b and not printed_a & printed_b)


def judge_results(ledger: Any, here: "_Now") -> dict[str, Standing]:
    """``{claim id: Standing}`` for every claim with physical results — what each
    stands for NOW (P2.5a-D11, D13; §4.5 of its design). Per entry
    (``_judge_entry``): a pass counts when it was typed in a person's own shell
    (``_fact_channel``), recorded by someone (``_fact_who``), on a terminal a
    pass settles (``_fact_terminal``), for the claim's authority by them
    (``_fact_authority``), at a value its acceptance admits
    (``_fact_measured``), on the current article (``_article_moves``), for the
    claim as it reads now (``_fact_claim``), with its evidence's bytes as
    recorded (``_fact_evidence``, a physical claim's). The standing: the newest
    counting pass (``current``); else the newest pass a person made whose
    article, claim or model no longer holds (Stale's causes); else the newest
    pass and why it never counted (``not-counted:<why>``); else ``""``. Fails
    are judged only for their article (the rebuild prediction and the Failing
    row): every fail counts (R-3).

    In the spine, inside the one resolver, never cached: judged on every read,
    nothing written. What slipped through before it (S-50): a pass survived any
    change to the design it was tested on; and a pass typed by the agent read as
    one a person made."""
    from . import claims as _claims                # a reader's module: never at import
    out: dict[str, Standing] = {}
    for claim in getattr(ledger, "claims", None) or ():
        results = tuple(getattr(claim, "results", ()) or ())
        if not results:
            continue
        try:
            terminal = _claims.terminal_of(claim)
        except NopekitError:
            continue
        digest_now = _claims.claim_digest(claim)
        entries = tuple(_v._judge_entry(i, entry, claim, terminal, digest_now, here)
                        for i, entry in enumerate(results))
        counting = [e for e in entries if e.counts]
        person = [e for e in entries if e.passed and e.why in _PERSON_WHYS]
        passes = [e for e in entries if e.passed]
        # Supersession (P2.5b-D14): a fail a later standing pass on another
        # exported article supersedes stops counting; never a judgment's (a
        # person, not a print) or an assumption's.
        superseded: list[int] = []
        if terminal not in ("human", "none"):
            for e in entries:
                if not e.passed and any(
                        p.passed and p.index > e.index
                        and _v._supersedes(results[e.index], e, results[p.index], p)
                        for p in entries):
                    superseded.append(e.index)
        fails = [e.index for e in entries if not e.passed and e.index not in superseded]
        fail = fails[-1] if fails else None
        if counting:
            chosen = counting[-1]
            found = Standing("current", chosen.index, chosen.article, (), entries)
        elif person:
            chosen = person[-1]
            found = Standing(chosen.why, chosen.index, chosen.article, chosen.moved, entries)
        elif passes:
            chosen = passes[-1]
            found = Standing(f"not-counted:{chosen.why}", chosen.index, chosen.article,
                             chosen.moved, entries)
        else:
            found = Standing("", None, "", (), entries)
        out[claim.id] = dataclasses.replace(found, fail=fail, superseded=tuple(superseded))
    return out


class Contradiction(NamedTuple):
    """One contradiction on an evaluator's track record (P2.5a-D14): ``gate``
    at version ``code``, by a fail on ``claim`` (article ``article``) recorded
    ``when`` by ``who`` through ``channel``; the evaluator gave ``value``
    (``units``) where the fail measured ``measured``."""

    gate: str
    code: str
    claim: str
    article: str
    when: str
    who: str
    channel: str
    value: Any
    measured: Any
    units: str
    removed: bool = False
    """The claim's file is gone and its results file is not (``Ledger.removed``):
    the contradiction stays, under the id the fail is sealed to."""


def track_record(ledger: Any) -> dict[str, tuple]:
    """``{gate id: (Contradiction, ...)}`` from every fail's sealed
    ``contradicts`` with ``inside: true`` — derived from ``results/`` on every
    read, never a file of its own (``rm -rf .nopekit/verdicts`` must not erase
    it). A pass outside its operating context (``inside: false``) is in no
    count. It changes no status and no qualification (P2.5a-D14: one print
    defect would otherwise Gap every claim the evaluator settles).

    EVERY results file, keyed by the claim id its fail is sealed to — the
    claims' and ``Ledger.removed``'s. What slipped through (review of P2.5a):
    it read ``ledger.claims`` alone, so deleting or renaming a claim's file —
    "dropping a requirement" — erased the evaluator's contradiction while the
    sealed fail stayed in ``results/``, and ``gate show`` read 0."""
    out: dict[str, list] = {}
    removed = {id(claim) for claim in getattr(ledger, "removed", None) or ()}
    for claim in [*(getattr(ledger, "claims", None) or ()),
                  *(getattr(ledger, "removed", None) or ())]:
        for entry in getattr(claim, "results", ()) or ():
            if getattr(entry, "passed", None) is True:
                continue
            article = getattr(entry, "article", None) or {}
            for item in getattr(entry, "contradicts", None) or ():
                if not isinstance(item, Mapping) or item.get("inside") is not True:
                    continue
                out.setdefault(str(item.get("gate") or ""), []).append(Contradiction(
                    str(item.get("gate") or ""), str(item.get("code") or ""), claim.id,
                    str(article.get("hash") or "") if isinstance(article, Mapping) else "",
                    str(entry.when or ""), str(entry.who or ""),
                    str(getattr(entry, "channel", "") or ""), item.get("value"),
                    getattr(entry, "measured", None), str(item.get("units") or ""),
                    id(claim) in removed))
    return {gate: tuple(found) for gate, found in sorted(out.items())}


def view(ledger: Any, resolution: Resolution) -> Ledger:
    """THE view builder (P2.5a-D13): ``ledger`` with the resolution's verdicts
    and each claim's ``standing`` — what every reader composes. ``cli._resolved``,
    ``site.state`` and ``write_last_check`` call it; a new
    ``dataclasses.replace(..., verdicts=...)`` under ``src/nopekit`` is red in
    ``test_physical.RenderersAgreeOnPhysicalClaims`` until it is named there
    with its reason. What slipped through the design's first draft: three view
    builders, each its own ``replace``; a standing added to one would have left
    the other two reading every pass Pending build — the page saying one thing
    and the report another."""
    standings = getattr(resolution, "standings", None)
    if not isinstance(standings, Mapping):
        # A resolution that carries none (a test's stand-in, a caller's own):
        # no claim is judged, so every pass reads Pending build (R-2).
        standings = {}
    # A results file holding a fail that no claim file holds (`Ledger.removed`,
    # review of P2.5a): composed beside the claims, so its fail reads Failing on
    # every channel and stops `check` — never judged (a pass there settles
    # nothing), its standing `removed` for the words that say what to restore.
    # Once, whatever a caller hands in: a view built over a view adds none twice.
    held = {claim.id for claim in ledger.claims}
    removed = [dataclasses.replace(claim, standing=Standing(REMOVED))
               for claim in getattr(ledger, "removed", None) or ()
               if claim.id not in held and any(
                   getattr(entry, "passed", None) is not True
                   for entry in getattr(claim, "results", ()) or ())]
    return dataclasses.replace(
        ledger, verdicts=list(resolution.verdicts),
        claims=[*(_v._judged(claim, standings.get(claim.id)) for claim in ledger.claims),
                *removed])


def _judged(claim: Any, standing: Any) -> Any:
    """``claim`` with its standing — and, where a fail was superseded (P2.5b-D14),
    ``physical_result`` the result that counts now: the fail that still counts,
    else the newest pass that stands, so rung 1 is unchanged and reads it. A
    claim with nothing superseded keeps the store's choice (the newest fail, R-3)
    exactly; a raw ``store.load`` reader, with no standing, reads the newest
    fail whatever was recorded after it (R-2)."""
    if standing is None or not getattr(standing, "superseded", ()):
        return dataclasses.replace(claim, standing=standing)
    results = tuple(getattr(claim, "results", ()) or ())
    chosen = None
    if standing.fail is not None and 0 <= standing.fail < len(results):
        chosen = results[standing.fail]
    else:
        stands = [e.index for e in standing.entries if e.passed and e.stands]
        if stands:
            chosen = results[stands[-1]]
    return dataclasses.replace(claim, standing=standing,
                               physical_result=chosen if chosen is not None
                               else claim.physical_result)


#: ``Standing.state`` of a claim whose file is gone and whose results file holds
#: a fail (``view``, ``Ledger.removed``).
REMOVED = "removed"


# --------------------------------------------------------------------------- #
# the one resolver
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Row:
    """How ``resolve`` reached one gate's effective verdict.

    ``state`` — the gate's cache state (``"fresh"``, ``"stale"``,
    ``"unknown"``, ``"never"``), or ``"legacy"`` for a ledger verdict recorded
    before 1.2, ``"orphan"`` for a gate this project does not register.
    ``cached`` — the verdict is a cache entry's, as recorded; ``fresh`` — and it
    is current and counts (Fresh, admitted or pending, not superseded);
    ``stale_reason`` — why it is in ``stale_gates`` (``""`` when it is not);
    ``entry`` — the verdict entry it stands on, if any; ``admission`` — the
    ``Admission`` a Fresh entry was judged under (``None`` elsewhere); ``when``
    — the obs run, commit time or remembered time it dates from (``""`` when
    nothing says; a reader renders that as unknown, never 0); ``notes``.
    """

    gate: str
    state: str
    cached: bool = False
    fresh: bool = False
    stale_reason: str = ""
    entry: Any = None
    admission: Any = None
    when: str = ""
    notes: tuple = ()


@dataclass
class Resolution:
    """What every reader renders: ``verdicts`` — one effective verdict per gate
    that has one, registered gates in registration order, then orphans by id;
    ``stale_gates`` — Stale, Unknown, undemonstrated, legacy and orphan rows
    (what ``claims.resolve_status`` reads as not current); ``rows`` —
    ``{gate: Row}``; ``notes`` — instrument mismatches, opaque channels,
    ignored (hand-edited) entries, two outcomes, pending admissions,
    defining-file digests, one line each; ``read_sets`` — ``last_read_sets``:
    which params each gate read when it last executed (``Param.gates``,
    ``why``); ``anchors`` — the ones every entry was judged against, so a
    reader can find a ``<pack:NAME>/...`` path the entries name (``watched_paths``)."""

    verdicts: list = field(default_factory=list)
    stale_gates: frozenset = frozenset()
    rows: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    read_sets: dict = field(default_factory=dict)
    anchors: Any = None
    standings: dict = field(default_factory=dict)
    """``{claim id: models.Standing}`` — what each claim's physical results
    stand for now (``judge_results``, P2.5a-D13); it reaches ``compose`` only
    through ``view``. Never cached."""
    track: dict = field(default_factory=dict)
    """``{gate id: (Contradiction, ...)}`` — each evaluator's track record
    (``track_record``, P2.5a-D14), derived from the results files on every
    read."""


def _as_spec(verdict: Verdict, spec: Any) -> Verdict:
    """``verdict`` under ``spec``'s identity — the spec is the only authority on
    a gate's claims, tier and pack (``run_gate``'s rule), so a stale verdict
    binds to the claims the gate covers NOW."""
    return dataclasses.replace(verdict, gate=spec.id, claims=list(spec.claims or ()),
                               tier=Tier(int(spec.tier)), pack=spec.pack or "",
                               settles=str(getattr(spec, "settles", "") or ""))


def _synthesized(spec: Any, **fields: Any) -> Verdict:
    return Verdict(gate=spec.id, claims=list(spec.claims or ()), tier=Tier(int(spec.tier)),
                   pack=spec.pack or "", passed=False,
                   settles=str(getattr(spec, "settles", "") or ""), **fields)


def _unqualified(spec: Any, token: str, *, rho: str = "") -> Verdict:
    """The verdict of an evaluator unqualified at its version: ``unqualified``
    set to the judge's TOKEN (``_qualification``; ``parse_token`` reads it,
    ``report.HUMAN["qualification"]`` words it), beside ``error="unqualified:
    <token>"`` — R-2's fallback, which an older reader shows as the crash it
    falls back to, never as a pass. Every refusal is minted here — ``resolve``
    (a Fresh entry, a stale one, none) and the sweep (``_sweep_one``,
    ``_outranked``) — so ``Verdict.unqualified``, the one mark
    ``claims.compose`` reads as Gap, has one producer (P2.1-D4). What P2.3
    replaced: ``error="not admitted: <the spine's own prose>"``, which minted a
    human channel's words in the spine and froze them inside a verdict that
    travels (P2.3-D13). *Rejected:* the text as the mark (a second predicate;
    a gate could word its own crash into it)."""
    return _synthesized(spec, error=f"unqualified: {token}", unqualified=str(token or ""),
                        rho=rho)


def _crash_applies(record: Mapping[str, Any] | None, state: Any) -> bool:
    """Does a remembered crash or self-skip stand at ``state``'s inputs (§3.9)?
    Over a Fresh entry, at a rho current now on the served entry's path
    (``Fresh.path``: the entry's, and every other read signature's recomputed
    that read its tier or none); otherwise at any rho current now, or anywhere
    when nothing better exists (S-68: with no entry at all, "never run" would be
    false). ONE predicate for ``resolve``'s step 2 and the sweep's step 3. They
    were two copies, and the sweep's answered only for Fresh — enough while
    Fresh was all the sweep served. Once it serves a two-outcomes conflict too,
    a copy without the Stale rule would serve the conflict where ``status``
    shows the crash that superseded it.

    Why the path over a Fresh entry and not its rho alone: a crash is
    remembered under the latest entry's signature, which need not be the Fresh
    entry's — a crash at those same inputs, read through another signature,
    stood behind a PASS it had superseded. And a run at the served entry's
    tier clears exactly this set when it measures (``_superseded``: ``here`` is
    ``path`` there), so a crash matched here is one no run at these inputs has
    answered since. Why not every signature's (``current``, the rule until the
    review of remembered outcomes by tier): a crash on the cheap path is not at
    the costlier answer's inputs, and a tier-0 ``check`` serves that answer —
    matched there it stood for ``status``, whose ``current`` holds the tier-0
    signature, and not for ``check --tier 2``, whose raised one is another rho.
    *Rejected:* the entry's rho alone (the first rule) — it needs ``forget`` to
    clear the whole gate to stay loop-free, and that was the hole (remembered
    outcomes, round 1)."""
    if record is None or record["kind"] not in _v._SUPERSEDING_KINDS:
        return False
    if isinstance(state, Fresh):
        return record["input_rho"] in state.path
    return isinstance(state, Never) or record["input_rho"] == "" \
        or record["input_rho"] in state.current


def _standing(records: Mapping[str, Any] | None, state: Any) -> Mapping[str, Any] | None:
    """The remembered crash or self-skip that stands at ``state``'s inputs, of
    one key's records (``remembered``'s ``{input_rho: record}``), or ``None``.
    Several can stand — a Stale gate's ``""`` and its current rho — and the one
    shown is the newest (``when``), then the one at ``state.rho``, then by rho:
    never by dict order."""
    standing = [record for record in (records or {}).values()
                if _crash_applies(record, state)]
    if not standing:
        return None
    return max(standing, key=lambda r: (r["when"], r["input_rho"] == state.rho,
                                        r["input_rho"]))


def _latest_shown(records: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """An unregistered gate's newest crash or self-skip (``when``, then rho), or
    ``None``: with no registration there are no inputs to match, and an
    availability skip is not shown for a gate that never ran."""
    shown = [record for record in (records or {}).values()
             if record["kind"] in _v._SUPERSEDING_KINDS]
    return max(shown, key=lambda r: (r["when"], r["input_rho"])) if shown else None


def _superseded(state: Any, rho_: str) -> set[str]:
    """The remembered rhos a pass or fail measured at ``rho_`` answers, the gate
    having stood at ``state`` just before the run: its own rho, ``""`` (a
    crash from before the gate had any entry — it has one now), and every rho
    current then at the tier the run took (``state.here``: a signature read
    at the sweep's tier, or raised to it, or one that never read the tier) —
    the run was made at those inputs. Nothing else: a crash at inputs this run
    was not made at is still the last word there (remembered outcomes, round
    1), and neither is a crash on another tier's path (review, remembered
    outcomes by tier: ``state.rho`` and ``state.current`` were cleared here,
    and a tier-0 PASS took the tier-2 crash with them — ``check --tier 2``
    served the PASS that crash had superseded)."""
    return {"", rho_, *(state.here or ())}


def _contradicted(root: str, entry: Entry) -> str:
    """The error a run's ``entry`` resolves to once it is on disk, or ``""``:
    another outcome already recorded at its rho under the same instruments is
    §3.7's two outcomes, ``resolve``'s error (``TWO_OUTCOMES_IS_ERROR``), in
    ``resolve``'s words — every entry at that rho named, sorted, as
    ``_fresh_or_conflict`` names them. Asked of the files the writer asks
    (``_siblings``), so the error and the writer's warning cannot disagree, and
    asked whether or not the run is recorded: ``--no-record`` writes nothing,
    and still must not present one of two answers as the answer. What slipped
    through: ``check --force`` re-ran a gate that reads the environment, wrote
    a FAIL beside its PASS at one rho, and the next plain ``check`` re-ran it
    again and showed whichever answer that run gave; ``status`` FAILed the
    claim, ``check`` said ready and exited 0 (the review).

    An entry with an opaque channel is never a contradiction, as ``_judge``
    never counts one a match: its rho does not name what the channel read (a
    subprocess's own files), so another outcome there is an input that moved
    unseen, not two answers to one question. Without this the first draft
    turned ``t.sub``'s honest FAIL, after the file its child reads changed,
    into an error (``StaleIsNotCurrent``)."""
    if not _v.TWO_OUTCOMES_IS_ERROR or (entry.reads or {}).get("opaque"):
        return ""
    others = _v._siblings(_v._gate_dir(root, entry.gate), entry.name, entry.rho, control=False)
    if not any(other.instruments == entry.instruments for other in others):
        return ""
    names = ", ".join(sorted({entry.name, *(other.name for other in others)}))
    return f"{_v._TWO_OUTCOMES} ({names})"


def _orphan_entries(root: str, registered: set, notes: list) -> dict[str, list[Entry]]:
    base = os.path.join(root, _v._STATE_DIR, _v._VERDICTS_DIR)
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return {}
    found: dict[str, list[_v.Entry]] = {}
    for name in names:
        if name in registered or not os.path.isdir(os.path.join(base, name)):
            continue
        entries = _gate_entries(root, name, notes)
        if entries:
            found[name] = entries
    return found


def _read_paths(reads: Any) -> set:
    """The param paths a verdict's run read, from an entry's ``reads`` block, a
    ``Reads``, or a ``GateTrace`` — ``set()`` for none (``None``: a verdict with
    no recorded reads, which then read no context key)."""
    if reads is None:
        return set()
    params = getattr(reads, "params", None)
    if params is None and isinstance(reads, Mapping):
        params = reads.get("params")
    if isinstance(params, Mapping):                          # a trace: {path: digest}
        found = {tuple(path) for path in params}
        return found | {tuple(path) for path in getattr(reads, "whole", ()) or ()}
    return {tuple(row[0]) for row in params or () if isinstance(row, (list, tuple)) and row}


def _contexted(flat: Any, spec: Any, verdict: Verdict | None, reads: Any = None
               ) -> Verdict | None:
    """``verdict`` marked when it is a pass outside ``spec``'s operating context
    (P2.4-D15) — ``unqualified`` set to ``gates.context_token``, beside R-2's
    ``error`` — else ``verdict`` itself. Judged by the spine, on the CURRENT
    values (``flat``, the projection now) of the spellings the verdict's run
    read (``reads``: critique 4 of the design), over passes only: a fail, a
    skip, a crash or a verdict already marked comes back as it went in
    (idempotent: a marked verdict is not a pass). ``flat`` ``None`` — the model
    does not load — judges nothing: such a pass read params (the context keys
    are part of its read set, ``gates._held_to_context``), so it is not current
    either way, and its stale reason stands. Applied where a verdict becomes a
    reading — ``_resolve_gate``'s return (``resolve``, ``_pruned_row``) and the
    sweep's ``before_hook`` — so every reader inherits it: never a pass, never
    a crash, Gap's tone, the prerequisite rule's ``unqualified`` root.
    *Rejected:* judging the recorded values (a stale pass outside would read
    Stale, "rerun", when a rerun's pass will not count); a set handed to
    ``compose`` like ``stale_gates`` (a reader keyed on ``ok`` would count the
    pass, and the prerequisite rule would read the guard established)."""
    if verdict is None or flat is None or not getattr(spec, "operating_context", None):
        return verdict
    if not verdict.ok:
        return verdict
    from . import gates as _gates                  # gates imports this module
    breach = _gates.context_breach(spec, flat, read=_read_paths(reads))
    if breach is None:
        return verdict
    token = _gates.context_token(breach)
    return dataclasses.replace(verdict, unqualified=token, error=f"unqualified: {token}")


def _resolve_gate(here: _Now, spec: Any, fn: Any, state: Any, **kw: Any
                  ) -> tuple[Verdict | None, Row | None]:
    """``_judged_gate``'s reading, with the operating context judged over it
    (``_contexted``, on the reads of the entry it stands on) — the ONE place a
    reader's verdict meets the context, so ``resolve`` and the sweep's pruned
    rows inherit it together."""
    verdict, row = _judged_gate(here, spec, fn, state, **kw)
    if verdict is not None:
        entry = getattr(row, "entry", None) if row is not None else None
        verdict = _v._contexted(here.flat, spec, verdict,
                             getattr(entry, "reads", None) if entry is not None else None)
    return verdict, row


def _judged_gate(here: _Now, spec: Any, fn: Any, state: Any, *, held: Mapping[str, Any],
                 verified: Mapping[str, Any], notes: list,
                 order: Callable[[Entry], tuple], legacy: Mapping[str, Verdict],
                 availability: Callable[[Any], tuple], model_error: str = "",
                 row_notes: tuple = ()) -> tuple[Verdict | None, Row | None]:
    """``resolve``'s rungs 1-6 for ONE registered gate: ``(verdict, row)``, or
    ``(None, None)`` when nothing applies and the claim reads Open. Extracted
    from ``resolve``'s loop unchanged (P2.2-D8), so the sweep can ask what
    ``resolve`` reads of a gate it does not run — a dependent pruned under its
    prerequisite (``_pruned_row``) — through the same code, rather than a copy
    that drifts (the sweep and the resolver drifted at every place they were
    copied in P1 and P2.0: ``_crash_applies``, ``_outranked``, S-68). The
    caller supplies the gate's state (``_judge``) and the records it was read
    with; this writes nothing (``notes`` is the caller's list)."""
    gid = spec.id
    entry = state.entry

    def when_of(found: Any) -> str:
        return order(found)[0] if found is not None else ""

    # 1. availability
    ok, why = availability(spec)
    if not ok:
        why = why or "its tooling is not available"
        if isinstance(state, Fresh) and state.entry.verdict.get("passed") is False:
            return (_as_spec(entry.to_verdict(), spec),
                    Row(gid, state.state, cached=True, fresh=True, entry=entry,
                        when=when_of(entry), notes=row_notes))
        reason = f"cached pass exists; {why} here" if isinstance(state, Fresh) else why
        return (_synthesized(spec, skipped=True, skip_reason=reason),
                Row(gid, state.state, entry=entry, notes=row_notes))

    # 2. a remembered crash or self-skip
    record = _standing(held.get(gid), state)
    if record is not None:
        extra = (f"supersedes the cached {entry.name}",) if isinstance(state, Fresh) else ()
        return (_as_spec(record["verdict"], spec),
                Row(gid, state.state, entry=entry, when=record["when"],
                    notes=row_notes + (f"remembered {record['kind']}",) + extra))

    # 3. a Fresh entry, under admission
    if isinstance(state, Fresh):
        verdict = _as_spec(entry.to_verdict(), spec)
        at = _v._read_tier(entry.reads)
        admission = _counted_with(_admission(here, spec, fn, held, notes, verified, at=at),
                                  entry.reads)
        when = when_of(entry)
        if admission.state == "not-admitted":
            return (_unqualified(spec, admission.reason, rho=entry.rho),
                    Row(gid, state.state, entry=entry, admission=admission, when=when,
                        notes=row_notes))
        if admission.state == "undemonstrated":
            return (verdict, Row(gid, state.state, cached=True,
                                 stale_reason=_v._undemonstrated(at), entry=entry,
                                 admission=admission, when=when, notes=row_notes))
        pending = ((_v._pending_note(admission.moved),) if admission.state == "pending" else ())
        notes.extend(f"{gid} — {note}" for note in pending)
        return (verdict, Row(gid, state.state, cached=True, fresh=True, entry=entry,
                             admission=admission, when=when, notes=row_notes + pending))

    # 4. the latest entry, stale — unless the evaluator is refused at its
    # version, which no rerun of the gate answers: its claim reads Gap, not
    # "run check" (P2.1-D5). Asked at the entry's own tier, as step 3 asks.
    if isinstance(state, (Stale, Unknown)):
        when = when_of(entry)
        if isinstance(state, Stale) and state.conflict and _v.TWO_OUTCOMES_IS_ERROR:
            return (_synthesized(spec, error=state.reasons[0], rho=entry.rho),
                    Row(gid, state.state, entry=entry, when=when, notes=row_notes))
        admission = _counted_with(_admission(here, spec, fn, held, notes, verified,
                                             at=_v._read_tier(entry.reads)), entry.reads)
        if admission.state == "not-admitted":
            return (_unqualified(spec, admission.reason, rho=entry.rho),
                    Row(gid, state.state, entry=entry, admission=admission, when=when,
                        notes=row_notes))
        if isinstance(state, Stale):
            reason = _stale_text(state.reasons)
        elif state.reason == _v._NO_MODEL and model_error:
            reason = f"{_v._NO_MODEL}: {model_error}"
        else:
            reason = state.reason
        return (_as_spec(entry.to_verdict(), spec),
                Row(gid, state.state, cached=True, stale_reason=reason, entry=entry,
                    when=when, notes=row_notes))

    # 5. a ledger verdict from before per-gate tracing
    if gid in legacy:
        return _as_spec(legacy[gid], spec), Row(gid, "legacy", stale_reason=_v._LEGACY)
    # 6. nothing — unless the evaluator is refused at its version, which is
    # on disk (its control entry PASSED its known-bad input, or its control
    # crashed, remembered under control:<gate>). What slipped through (P2.0
    # review): admission was asked only over a Fresh entry, a refused gate is
    # never cached, so every reader after the `check` that refused it read
    # "never run" — and "pass beside an unrun gate" read pass: `status --json`
    # ready, the claim under PROVEN. Asked at no tier, as `admission_state`.
    admission = _admission(here, spec, fn, held, notes, verified, at=None)
    if admission.state == "not-admitted":
        return (_unqualified(spec, admission.reason),
                Row(gid, state.state, admission=admission, notes=row_notes))
    # undemonstrated, pending or admitted with no entry: no row, the claim reads Open
    return None, None


def resolve(root: str, registry: Any, projection: Any, ledger: Any, *,
            model_error: str = "", availability: Callable[[Any], tuple] | None = None,
            digests: FileDigests | None = None, anchors: Anchors | None = None,
            now: str = "", model: Any = None) -> Resolution:
    """Every gate's effective verdict — the ONE producer every reader uses (R-5).

    It never runs a gate or a fixture. Per registered gate, in registration
    order, the first rule that applies:

    1. **Availability** (``availability(spec) -> (ok, reason)``, default
       ``gates.availability``) fails: a skipped verdict with the reason —
       ``cached pass exists; <reason> here`` when a Fresh PASS exists, because a
       PASS committed from a machine with trimesh must never read PASS on one
       without (invariant 1). A Fresh FAIL is still served (R-3: a refutation
       keeps its power everywhere).
    2. A **remembered** crash or self-skip (``last_outcomes.json``) that
       supersedes — its ``input_rho`` is a rho recomputable now
       (``Fresh.current``) — or, with no Fresh entry, is displayed — its
       ``input_rho`` is ``""`` or a rho recomputable now, or the gate has no
       entry at all (``_standing``: the newest when several do). Invariant 2: a
       crash proves nothing, and neither does the PASS it followed.
    3. A **Fresh** entry, then admission (PD-08, X14): a PASS counts when its
       evaluator is qualified (admitted) or due to re-qualify (pending);
       undemonstrated — qualified at an earlier version — it reads stale
       (``not yet qualified at this version — the next check run qualifies
       it``, naming ``nopekit check --tier <t>`` for an entry that took a
       costlier tier's path: ``_undemonstrated``); not admitted — unqualified,
       or never qualified at any version (P2.3-D27) — the refusal
       (``_unqualified``: ``Verdict.unqualified`` the judge's token, ``error``
       ``unqualified: <token>``). A FAIL stays FAIL unless not admitted (then
       that refusal; it blocks either way).
    4. Otherwise the **latest entry**, stale with its reasons (Unknown with its
       reason; ``model_error`` joins the "model does not load" one) — unless its
       evaluator is not admitted at the entry's tier, then the refusal (P2.1-D5:
       a refusal that read Gap must not read "run check" after a model edit).
       Two outcomes at the current rho: stale, or an error once
       ``TWO_OUTCOMES_IS_ERROR`` is True, before the refusal is asked.
    5. A **legacy** ``ledger.verdicts`` row with no rho: stale, ``recorded
       before per-gate tracing`` (Q1.4). ``store.load`` and the migration drop
       every legacy verdict (D-09), so only a ``Ledger`` a caller built in memory
       still carries one; the rung stays so that one can never read current.
    6. Nothing: the refusal, a ``never`` row, when the evaluator is not admitted
       (admission at no tier — a control entry that does not qualify, a
       remembered control crash, or no qualification at any version: not yet
       qualified, its claim Gap, P2.3-D27); otherwise no row, and the claim
       reads Open. What slipped through (P2.0 review): only rung 3 asked, a gate
       refused at its first check has no entry, and every reader after that
       check read it never run and the pass beside it as pass.

    Then **orphans** — entries, remembered outcomes or legacy rows of gates this
    project does not register — sorted by id, stale ``gate not registered in
    this project`` (tests:H2: an unregistered gate's verdict still reaches the
    page; it never counts).

    7. Last, **prerequisites** (``apply_prerequisites``, P2.2): a gate whose
       prerequisite is not established reads the prerequisite skip — or its own
       crash, which stands, and its own refusal or skip (a missing tool, a
       self-skip), which stand unless the root crashed (``_under_rule``); one
       whose prerequisite is invalidated or unrun keeps its verdict, marked
       stale. Rungs 1-6 are ``_resolve_gate``, one gate at a time, which the
       sweep asks too.

    ``ledger`` is read, never written: the resolution is a VIEW a caller lays
    over it (``dataclasses.replace(ledger, verdicts=resolution.verdicts)``) and
    never saves. ``now`` is the caller's single clock stamp, accepted so every
    reader passes the same one; nothing here compares times. ``model`` as for
    ``freshness``.
    """
    if availability is None:
        from . import gates as _gates                  # gates imports this module
        availability = _gates.availability
    here = _now_for(root, registry, projection, ledger, anchors=anchors, digests=digests,
                    model=model)
    root_abs = here.root
    notes: list[str] = []
    pairs = list(registry.pairs()) if registry is not None else []
    registered = {spec.id for spec, _fn in pairs}
    held = _v.remembered(root_abs)
    verified = _v._read_verified(root_abs)
    entries = {spec.id: _gate_entries(root_abs, spec.id, notes) for spec, _fn in pairs}
    orphans = _orphan_entries(root_abs, registered, notes)
    obs = _obs_names(root_abs, list(entries) + list(orphans))
    times = _commit_times(root_abs, [e for es in (*entries.values(), *orphans.values())
                                     for e in es], lambda e: (e.gate, e.name) in obs)
    legacy: dict[str, Verdict] = {}
    for verdict in getattr(ledger, "verdicts", None) or ():
        if not verdict.rho:
            legacy[verdict.gate] = verdict

    verdicts_out: list[Verdict] = []
    rows: dict[str, Row] = {}
    stale: set[str] = set()

    def when_of(entry: Any, order: Callable[[_v.Entry], tuple]) -> str:
        return order(entry)[0] if entry is not None else ""

    def emit(verdict: Verdict, row: Row) -> None:
        verdicts_out.append(verdict)
        rows[row.gate] = row
        if row.stale_reason:
            stale.add(row.gate)

    for spec, fn in pairs:
        gid = spec.id
        code = _v.code_digest(spec, fn, anchors=here.anchors)
        if code.fallback == "defining-file":
            notes.append(f"{gid} — code digested as its defining file "
                         f"({', '.join(code.files)}): a value it closes over is not seen")
        order = _entry_order(root_abs, gid, times)
        state = _v._judge(spec, code, entries[gid], here, order)
        row_notes = tuple(getattr(state, "notes", ()) or ())
        notes.extend(f"{gid} — {note}" for note in row_notes)
        if isinstance(state, Unknown) and state.reason.startswith("opaque inputs: "):
            notes.append(f"{gid} — {state.reason}")
        # (two outcomes need no line of their own: read_entries already wrote one)
        verdict, row = _resolve_gate(here, spec, fn, state, held=held, verified=verified,
                                     notes=notes, order=order, legacy=legacy,
                                     availability=availability, model_error=model_error,
                                     row_notes=row_notes)
        if verdict is not None:
            emit(verdict, row)

    # orphans: what this project's cache and memory hold for gates it does not register
    shown = {key: _latest_shown(records) for key, records in held.items()
             if not key.startswith("control:") and key not in registered}
    orphan_ids = set(orphans) | {key for key, record in shown.items() if record is not None}
    orphan_ids |= {gid for gid in legacy if gid not in registered}
    for gid in sorted(orphan_ids):
        if gid in orphans:
            order = _entry_order(root_abs, gid, times)
            latest = max(orphans[gid], key=order)
            emit(latest.to_verdict(), Row(gid, "orphan", cached=True, stale_reason=_v._ORPHAN,
                                          entry=latest, when=when_of(latest, order)))
        elif shown.get(gid) is not None:
            record = shown[gid]
            emit(record["verdict"], Row(gid, "orphan", stale_reason=_v._ORPHAN,
                                        when=record["when"],
                                        notes=(f"remembered {record['kind']}",)))
        else:
            emit(legacy[gid], Row(gid, "legacy", stale_reason=_v._LEGACY))

    # 7. prerequisites, over the whole resolution, in plan order (P2.2-D8)
    resolution = _v.apply_prerequisites(
        Resolution(verdicts=verdicts_out, stale_gates=frozenset(stale), rows=rows,
                   notes=list(dict.fromkeys(notes)), read_sets=_v.last_read_sets(root_abs),
                   anchors=here.anchors),
        registry)
    # 8. physical results (P2.5a-D13): what each stands for now, and the track
    # record the fails carry — judged here, inside the one resolver, so every
    # reader that renders this resolution renders the same standings.
    return dataclasses.replace(resolution, standings=judge_results(ledger, here),
                               track=track_record(ledger))


def _under_rule(spec: Any, own: Verdict | None, unmet: Any) -> Verdict:
    """``own`` — a gate's reading of its own — under a NEGATIVE prerequisite
    root (P2.2-D6): the prerequisite skip (``gates.blocked``), or ``own`` itself
    where it stands. The one copy of the rule: ``apply_prerequisites``, the
    sweep's ``_pruned_row`` and ``gates.run_all``'s default all ask it.

    **A reading of the dependent's own stands only where it is at least as loud
    as the prerequisite skip, and no run of the prerequisite changes it:**

    * its own crash (or two outcomes) — always: invariant 2, a crash is never
      made quieter;
    * its own skip — its tool missing here, or a self-skip at its inputs — and
      its own refusal (unqualified, which reads Gap): only while the root did
      NOT crash. Under a crashed root they give way to the errored
      prerequisite skip, because invariant 10's claim is "as loud as a crash
      when the root crashed";
    * a prerequisite skip this rule already made, saying what the rule says
      now — kept as it is, so a second application moves nothing (``cli
      ._swept`` applies the rule over a view ``resolve`` already ruled on).

    Everything else is replaced: a pass or a fail, current or not — a Fresh
    FAIL served where the tool is missing (R-3, ``_resolve_gate``'s rung 1)
    included — or no verdict at all.

    What slipped through the first rule (review of P2.2): (1) it let any skip
    or refusal of the dependent's own stand, so a crashed guard went quiet
    behind it — the claim read `skipped: <dep> : requires <tool>`, a JUnit
    ``<failure>``, absent from ``last_check.json``'s ``errored``, and after
    the tool was installed the same records read errored; (2) it returned
    ``own`` whenever the gate's tool was missing, whatever ``own`` was, so a
    Fresh FAIL behind a failed guard read Failing on a machine without the tool
    and Skipped on one with it — the number D6 says settles nothing; (3) it
    rebuilt a prerequisite skip it had already made, so every second
    application appended its ``not run:`` note again.

    *Rejected:* replacing every reading (a standing crash would read as the
    prerequisite skip for as long as the root is down); letting the dependent's
    FAIL stand (a number a model the guard says does not apply computed
    settles nothing: D-03, D-04); letting a skip of its own give way under every
    negative root (it is as loud as the prerequisite skip it would become, and
    a missing tool on this machine is as true a reason as a failed guard — the
    claim's composition ranks the prerequisite skip first among Skipped
    readings instead, ``claims.compose``); carrying the root's mark on the
    standing skip (a verdict marked ``blocked_by`` that the rule did not
    produce, against D9's "spine-only, ``gates.blocked``")."""
    from . import gates as _gates
    from .models import PrerequisiteKind
    ruled = _gates.blocked(spec, unmet)
    if own is None:
        return ruled
    if own.blocked_by:
        same = ((own.skip_reason, list(own.blocked_by), str(own.blocked_kind))
                == (ruled.skip_reason, list(ruled.blocked_by), str(ruled.blocked_kind)))
        return own if same else ruled
    refused = bool(getattr(own, "unqualified", ""))
    if refused and not_yet(own):
        # Not a refusal of its own: an evaluator never qualified because the
        # rule never let its qualification run. Read standing, it promised "the
        # next check run qualifies it" while the next check run, under the same
        # root, would prune it again (P2.3).
        return ruled
    if own.outcome == "error" and not refused:
        return own
    if str(unmet.kind) == PrerequisiteKind.ERRORED:
        return ruled
    if own.outcome == "skipped" or refused:
        return own
    return ruled


def _marked(row: Row, reason: str) -> Row:
    """A row marked not current under a prerequisite that is not (P2.2-D7):
    ``fresh`` False — no longer "current and counts" — and ``reason`` as its
    stale reason unless it is already stale for one of its own. What slipped
    through the design (critique): it set only the reason, and every JSON
    channel then served ``fresh: true`` beside ``stale_reason: prerequisite …
    invalidated``, and ``status`` counted the gate in "N verdicts current" on
    the line that listed it invalidated."""
    return dataclasses.replace(row, fresh=False, stale_reason=row.stale_reason or reason)


#: The note a row pruned under the rule carries — ``not run: <its skip
#: reason>`` — one per row, the current one (``apply_prerequisites``).
_PRUNED_NOTE = "not run: "


def apply_prerequisites(resolution: Resolution, registry: Any) -> Resolution:
    """``resolution`` under the prerequisite rule — ``resolve``'s rung 7, and
    ``check``'s again over the view it merges with its sweep (``cli._swept``).

    Walks :func:`gates.plan`'s order over every registered gate, reading each
    prerequisite as the resolution has it (``gates.Reading``: its verdict, and
    current unless in ``stale_gates``), and asks ``gates.prerequisite_root``,
    the one decision the sweep asks too:

    * a **negative** root (failed, errored, skipped, unqualified, not
      registered): the gate's own reading becomes the prerequisite skip unless it
      stands (``_under_rule``) — its row ``cached`` and ``fresh`` False, its
      ``entry`` kept (D-04: the entry stays Fresh on disk, and is served again
      the moment the root recovers), a note naming the root, and out of
      ``stale_gates`` (its verdict is the skip, not an invalidated pass);
    * a **not-current** root (invalidated, unrun): a pass or a fail is kept and
      marked (``_marked``: ``prerequisite <root> invalidated: <what moved>`` /
      ``prerequisite <root> unrun``, ``fresh`` False) and joins ``stale_gates``,
      so its claim reads Stale, or what ranks above it. **This amends D-03's
      "neither run nor fresh -> unknown"** (P2.2-D7): every model edit between
      check runs invalidates a guard and its dependents together, and D-03 read
      literally turns every guarded claim Skipped — "no usable verdict" — when
      the true and actionable fact is "inputs moved; run check". In a sweep the
      closure expansion leaves no not-current root but a costlier tier's entry
      served stale. *Rejected:* dropping the dependent's verdict so the claim
      reads Open (a second mechanism, and the reason would lose the root's
      name); leaving the dependent alone (Checked downstream of a prerequisite
      not established on the current inputs: invariant 10).

    **Monotone**: it only ever moves a reading toward not-pass, so applying it
    to a view another producer already ruled on (``_swept``) can only
    downgrade. **Idempotent**: a second application finds every replaced gate's
    skip (``_under_rule`` keeps a prerequisite skip that says what the rule
    says now) and every mark in place, and a row carries one ``not run:`` note,
    the current one. What slipped through the first version (review of P2.2):
    the second application rebuilt every pruned gate's skip and appended its
    note again — ``check``'s view row read ``not run: prerequisite failed:
    t.guard`` twice — while this docstring promised it moved nothing. With no
    ``needs`` registered the resolution is returned as it came, byte for byte
    (C3). A cycle or an inversion planted past the registry raises
    (``gates.plan``). It reads no availability: whether a gate's tool is
    missing here is in its reading already (``_resolve_gate``'s rung 1, the
    sweep's step 1), and the rule decides by the reading (``_under_rule``).
    """
    from . import gates as _gates
    if registry is None:
        return resolution
    order = _gates.plan(registry, registry.specs())
    if not any(spec.needs for spec in order):
        return resolution
    by_gate = {v.gate: v for v in resolution.verdicts}
    rows = dict(resolution.rows)
    stale = set(resolution.stale_gates)
    readings: dict[str, Any] = {}
    changed = False
    for spec in order:
        gid = spec.id
        own = by_gate.get(gid)
        row = rows.get(gid)
        unmet = _gates.prerequisite_root(spec, readings, registry) if spec.needs else None
        if unmet is not None and unmet.negative:
            ruled = _v._under_rule(spec, own, unmet)
            if ruled is not own:
                base = row if row is not None else Row(gid, "never")
                by_gate[gid] = ruled
                kept = tuple(n for n in base.notes if not str(n).startswith(_PRUNED_NOTE))
                rows[gid] = dataclasses.replace(
                    base, cached=False, fresh=False, stale_reason="",
                    notes=kept + (f"{_PRUNED_NOTE}{ruled.skip_reason}",))
                stale.discard(gid)
                own = ruled
                changed = True
            readings[gid] = _gates.Reading(own, False)
            continue
        if unmet is not None:
            why = unmet.why
            if not why and str(unmet.kind) == "invalidated" and unmet.root in rows:
                why = rows[unmet.root].stale_reason
            if own is not None and own.outcome in ("pass", "fail"):
                marked = _v._marked(row if row is not None else Row(gid, "fresh"),
                                 _gates.mark_reason(unmet._replace(why=why)))
                if marked != row or gid not in stale:      # a second application: in place
                    rows[gid] = marked
                    stale.add(gid)
                    changed = True
            readings[gid] = _gates.Reading(own, False, unmet.root, str(unmet.kind), why)
            continue
        readings[gid] = _gates.Reading(own, own is not None and gid not in stale,
                                       why=row.stale_reason if row is not None else "")
    if not changed:
        return resolution
    registered = set(registry.ids())
    verdicts_out = [by_gate[gid] for gid in registry.ids() if gid in by_gate]
    verdicts_out += [v for v in resolution.verdicts if v.gate not in registered]
    return dataclasses.replace(resolution, verdicts=verdicts_out, rows=rows,
                               stale_gates=frozenset(stale))


# =========================================================================== #
# part four: admission at its current version, the sweep, last_check
# =========================================================================== #
#: Where a sweep remembers the controls it re-verified by their values:
#: ``{gate: {control entry name: {"digest", "files": {path: sha}}}}`` — the
#: fixture closure as it was when the values last matched — and, for a
#: live-host control that read the ledger, ``"ledger": {key: digest}``: the
#: live ledger that run or re-verification was made under (``_ledger_moved``;
#: admission review, round 1, A: a fixture may hand its gate a ledger of its
#: own, whose recorded digests no live ledger ever equals). Untracked (it names
#: this checkout's fixture bytes), and a HINT only: an unreadable file reads as
#: empty and costs one fixture run per control, never a wrong admission. Why a
#: file of its own: a re-verification that found the control's values unmoved
#: must write nothing tracked, and the entry's own ``fixture`` hint cannot be
#: updated in place (O_EXCL). *Rejected:* a new tracked control entry per
#: re-verification — six new files for every model edit, and the transcript's
#: "nothing new" breaks; re-running the fixture on every check — the one cost
#: the early cutoff exists to avoid.
CONTROLS_CACHE = ".nopekit/cache/controls.json"

#: What ``last_check.json``'s fingerprint watches, relative to the project root.
#: The record directories (1.3's layout; empty until then), the verdict cache,
#: the model, the project's gates and selftest, the project marker, project-local
#: packs and the objectives file (P3). ``watched_paths`` adds, per entry the
#: resolution used, the files and listings it read and its code files, plus each
#: loaded pack's ``gates/`` and ``pack.json``; ``fingerprint`` adds the spine
#: digest. It is the one export P3's Stop hook imports to ask "did anything a
#: verdict stands on move since the last check?" without importing a project's
#: code. ``.nopekit/ledger.json`` is deliberately absent: from 1.3 it is the
#: generated index every command rewrites, and watching it would make every
#: command look like a change.
WATCHED = (
    "claims/**", "params/**", "decisions/**", "needs/**", "inputs/**", "results/**",
    "views/**", ".nopekit/verdicts/**", "model/**", "gates/**", "selftest/**",
    ".nopekit/project.json", ".nopekit/packs/**", "objectives.json",
    # P2.5b-D22: a milestone, its export records, and the generators an export
    # runs — each a fact a reader's *ready* or an article stands on.
    "milestones/**", "exports/**", "generators/**",
)

_LAST_CHECK = "last_check.json"
_DIGESTS_NAME = "digests.json"
_KNOWN_GOOD = "known_good.py"
_ABOVE_CEILING = "above the tier ceiling"
_EXCLUDED = "excluded by --only"

#: Never watched: scratch the spine or Python writes beside what is.
_UNWATCHED_SUFFIXES = (".tmp", ".lock") + _v._BYTECODE

