# SPDX-License-Identifier: Apache-2.0
"""Records as files (checkpoint 1.3): the strict reader, the writer, the
generated index, and the one-time migration of a legacy ledger.

What slipped through before this existed:

* **S-40.** A typo'd key in a hand-edited ledger (`rejectd`) was dropped on load
  by the lenient `from_dict`, and the next `check` wrote the ledger back without
  it: the rejected alternatives — the highest-value field there is — were erased
  from disk by a command that reads like a query. The reader of a record FILE is
  strict now, and so is the migration, which refuses before it writes anything.
* **S-45 (the index).** Ingested evidence was hashed once, at ingest, and never
  again; after the bytes were tampered with, `doctor` still said nothing had
  changed. The index recomputes every input's digest from its bytes and says
  `drift` when they no longer match the pin.
* **S-76 (the block).** `init` wrote an ignore file that ALLOWED `ledger.json`
  (`!ledger.json`), so once the ledger became a generated index, the next
  `git add -A` would track an output. The deny-list now lives in a marked block
  the migration rewrites idempotently, keeping every user line.

Invariant 8 is two classes, and neither ever skips:

* `IndexNeverDisagreesWithRecords` — the library half (a hand-edited index loses
  to the records; every record change reaches it; the build reads no clock and
  no listing order) and the CLI half: every command, run after a record was
  edited by hand, leaves `agree()` empty; a legacy project's index arrives with
  its migration and agrees from its first byte.
* `NoCommandWritesARecord` — every record's bytes, mtime and inode survive every
  command that is not a shim, on a migrated project and on a legacy one (where
  nothing migrates); and the property: every path `check` writes is ignored by
  git at the instant it is written or is a new verdict entry, except the marked
  blocks the ensure step writes once and the migration's own files. The instant
  comes from an audit hook in the child (`_WRITES_DRIVER`), the verdict on
  "ignored" from `git check-ignore` in a scratch repository.

The params rule is tested with a FAKE `model_prose`: the migration is a pure
function of the legacy file and what the model states, and the real reader of
what the model states (`modelio.static_param_prose`) is another unit's; a fake
states exactly what each test needs and records that it was asked.

Run:  PYTHONPATH=src python3 -m unittest tests.test_records -v
"""
from __future__ import annotations

import ast
import contextlib
import copy
import fnmatch
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import textwrap
import time
import unittest
from typing import Any, NamedTuple
from unittest import mock

import _env
import _projects
import _transcript
from nopekit import claims as claims_mod
from nopekit import cli, derivation, modelio, models, rounds, store, util
from nopekit.models import (
    Acceptance,
    Claim,
    ClaimStatus,
    GateSpec,
    InputArtifact,
    Ledger,
    NegativeControl,
    Param,
    PhysicalResult,
    ProjectMeta,
    Rejected,
    Verdict,
)
from nopekit.util import NopekitError

#: Phase 1's canonical `claims/C1.json`, as its plan wrote it (docs/plan/phase-1.md,
#: retired at a00d0e5 when docs/SPEC.md replaced the plan). What slipped through the
#: retirement: this test read the plan file itself, so deleting the plan turned the
#: full suite red at the commit that deleted it. The bytes now live here, where the
#: test that holds them can see them.
PHASE_1_C1 = """{"statement": "Tip sags no more than 0.5 mm at rated load", "kind": "measurable",
 "acceptance": {"quantity": "tip deflection", "comparator": "<=", "limit": 0.5, "units": "mm"},
 "rationale": "past ~0.5 mm the droop is visible against a level shelf edge; this is a product decision, not a physics one",
 "tags": ["stiffness"]}"""

#: The bytes of the one evidence file the rich legacy ledger ingested.
NAPKIN = b"\x89PNG not really a png\n"


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
def _write(path: str, text: str | bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(text, bytes) else "w"
    kw = {} if isinstance(text, bytes) else {"encoding": "utf-8", "newline": "\n"}
    with open(path, mode, **kw) as fh:
        fh.write(text)
    return path


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _tree(root: str) -> dict[str, bytes]:
    """Every file under ``root`` by its root-relative posix path, with its bytes."""
    out: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            out[os.path.relpath(path, root).replace(os.sep, "/")] = _read_bytes(path)
    return out


def _pairs(text: str):
    """JSON with every object as its ordered list of ``(key, value)`` pairs, so
    two documents compare equal only when their key ORDER is equal too."""
    return json.loads(text, object_pairs_hook=lambda pairs: pairs)


def _keys_anywhere(value) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            found |= _keys_anywhere(item)
    elif isinstance(value, list):
        for item in value:
            found |= _keys_anywhere(item)
    return found


def _rich_legacy() -> dict:
    """A legacy ledger holding one of everything the migration must carry, in the
    shape the 1e09113 spine wrote (every field, keys sorted)."""
    return {
        "meta": {"name": "rich", "summary": "every record kind", "created": "2026-09-01T00:00:00Z",
                 "revision": "v0.3", "model_entry": "model/m.py", "packs": ["cad-solid"],
                 "spine_version": "0.1.0"},
        "claims": [
            {"id": "C1", "statement": "Tip sags no more than 0.5 mm", "kind": "measurable",
             "acceptance": {"quantity": "tip deflection", "comparator": "<=", "limit": 0.5,
                            "limit_hi": None, "units": "mm"},
             "rationale": "visible droop", "source": "intake", "grounded_by": ["napkin-png"],
             "gates": ["g.one"], "tags": ["stiffness"], "critical": True,
             "physical_result": None, "note": ""},
            {"id": "C2", "statement": "The seam holds water", "kind": "physical",
             "acceptance": {"quantity": "", "comparator": "<=", "limit": None, "limit_hi": None,
                            "units": ""},
             "rationale": "", "source": "", "grounded_by": [], "gates": [], "tags": [],
             "critical": True,
             "physical_result": {"passed": True, "when": "2026-09-02", "who": "a tester",
                                 "detail": "dunked 10 min, dry", "evidence": ["inputs/data/dunk.jpg"]},
             "note": "fill, invert, wait ten minutes"},
            {"id": "C3", "statement": "Users mount it at chest height", "kind": "assumption",
             "acceptance": {"quantity": "", "comparator": "<=", "limit": None, "limit_hi": None,
                            "units": ""},
             "rationale": "", "source": "", "grounded_by": [], "gates": [], "tags": [],
             "critical": False, "physical_result": None, "note": "asked two people"},
            {"id": "C4", "statement": "First mode clear of the pump", "kind": "measurable",
             "acceptance": {"quantity": "first natural frequency", "comparator": ">=",
                            "limit": 60.0, "limit_hi": None, "units": "Hz"},
             "rationale": "", "source": "", "grounded_by": [], "gates": [], "tags": ["modal"],
             "critical": True, "physical_result": None, "note": ""},
            {"id": "C5", "statement": "Bolts carry the load", "kind": "measurable",
             "acceptance": {"quantity": "bearing stress", "comparator": "<=", "limit": 20.0,
                            "limit_hi": None, "units": "MPa"},
             "rationale": "", "source": "", "grounded_by": [], "gates": [], "tags": [],
             "critical": True, "physical_result": None, "note": ""},
        ],
        "params": [
            {"name": "thickness", "value": 7.0, "units": "mm", "rationale": "hand-written why",
             "rejected": [{"value": "4.0 mm", "why": "3.75 mm deflection, 7.5x the limit",
                           "evidence": ""}],
             "source": "datasheet p3", "grounded_by": ["napkin-png"], "gates": ["g.one"],
             "derived_from": [], "changed_in": "thicker-arm", "tags": ["structural"]},
            {"name": "width", "value": 30.0, "units": "", "rationale": "the docstring's prose",
             "rejected": [], "source": "", "grounded_by": [], "gates": ["g.one"],
             "derived_from": [], "changed_in": "", "tags": []},
            {"name": "span", "value": 90.0, "units": "", "rationale": "", "rejected": [],
             "source": "", "grounded_by": [], "gates": [], "derived_from": ["width"],
             "changed_in": "", "tags": []},
        ],
        "inputs": [
            {"id": "napkin-png", "path": "inputs/sketches/napkin.png", "url": "",
             "kind": "sketch", "description": "midship section",
             "sha256": hashlib.sha256(NAPKIN).hexdigest(), "bytes": len(NAPKIN),
             "added": "2026-09-01", "licence": "", "note": "",
             "extractions": [{"what": "thickness reads 7 mm", "grounds": ["thickness"],
                              "confidence": "measured", "note": "calipers on the print"}]},
        ],
        "needs": [
            {"id": "N-C4", "claim_ids": ["C4"], "quantity": "first natural frequency",
             "claim_class": "structural-dynamics", "status": "proposed",
             "candidates": [{"name": "modal-fea", "kind": "solver", "why": "beam theory is off",
                             "cost": "~20 min", "install": "pip install x==1.0",
                             "licence": "MIT", "pack_would_be": "modal"}],
             "chosen": "modal-fea", "note": "asked on 09-03"},
            {"id": "N-C5", "claim_ids": ["C5"], "quantity": "bearing stress", "claim_class": "",
             "status": "open", "candidates": [], "chosen": "", "note": ""},
        ],
        "decisions": [
            {"id": "thicker-arm", "title": "Thicker arm", "when": "2026-09-03T10:00:00Z",
             "summary": "7 mm, not 4", "rejected": [{"value": "4.0 mm", "why": "sagged",
                                                      "evidence": "runs/0002"}],
             "params_changed": ["thickness"], "claims_changed": ["C1"], "evidence": [],
             "body": "### Why\n\nIt sagged."},
            {"id": "older", "title": "Older", "when": "2026-09-01T09:00:00Z", "summary": "",
             "rejected": [], "params_changed": [], "claims_changed": [], "evidence": [],
             "body": ""},
        ],
        "verdicts": [
            {"gate": "g.one", "passed": True, "claims": ["C1", "C5"], "measured": 0.1,
             "limit": 0.5, "units": "mm", "detail": "forged", "evidence": [],
             "duration_s": 0.0, "tier": 0, "skipped": False, "skip_reason": "", "error": "",
             "pack": "", "locators": []},
        ],
        "views": [
            {"id": "curve", "kind": "chart", "title": "Deflection", "src": "", "description": "",
             "gates": ["g.one"], "data": {"series": [[1, 2]]}, "meta": {}, "pack": "",
             "order": 10},
        ],
        "last_run": {"when": "2026-09-03T10:00:00Z", "tier": 0, "model_hash": "abc",
                     "inputs_hash": "def", "spine_version": "0.1.0", "duration_s": 0.1},
    }


def _plant_legacy(root: str, data: dict, *, gitignore: str | None = None) -> str:
    """``root`` as the 1e09113 spine left it: the ledger, its ignore file, and
    the one evidence file the rich ledger ingested."""
    dot = os.path.join(root, ".nopekit")
    _write(os.path.join(dot, ".gitignore"),
           _projects.LEGACY_GITIGNORE if gitignore is None else gitignore)
    _write(os.path.join(dot, "ledger.json"),
           json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    _write(os.path.join(root, "inputs", "sketches", "napkin.png"), NAPKIN)
    return root


class _Prose:
    """A fake `model_prose`: states exactly what it is given, records each call.

    The real one (`modelio.static_param_prose`) parses the model entry; this one
    stands in for "what the model states" so each test decides it."""

    def __init__(self, stated: dict[str, dict[str, str]]) -> None:
        self.stated = stated
        self.calls: list[tuple[str, str]] = []

    def __call__(self, root: str, entry: str) -> dict[str, dict[str, str]]:
        self.calls.append((root, entry))
        return copy.deepcopy(self.stated)


def _migrated(test: _env.EnvCase, data: dict | None = None, *, prose=None) -> str:
    root = _plant_legacy(test.tmp(), _rich_legacy() if data is None else data)
    store.migrate_legacy(root, apply=True, when="2026-09-28T00:00:00Z", model_prose=prose)
    return root


def _bracket(test: _env.EnvCase) -> str:
    return _projects.bracket_copy(os.path.join(test.tmp(), "bracket"))


def _registry_covering(*pairs: tuple[str, str]):
    """A fresh registry: one always-passing gate per id, covering the claims
    paired with it in ``(gate id, claim id)`` pairs."""
    from nopekit import gates as gates_mod
    covers: dict[str, list[str]] = {}
    for gid, cid in pairs:
        covers.setdefault(gid, []).append(cid)
    registry = gates_mod.Registry()
    for gid, cids in covers.items():
        registry.register(
            GateSpec(id=gid, claims=cids,
                     negative_control=NegativeControl(fixture="selftest/bad.py")),
            lambda ctx: Verdict(gate="x", passed=True))
    return registry


# --------------------------------------------------------------------------- #
# the strict reader
# --------------------------------------------------------------------------- #
class StrictReader(_env.EnvCase):
    """Q1.9: every refusal names the file, the key and — where there is one —
    the suggestion. The in-memory `from_dict` stays lenient."""

    def setUp(self) -> None:
        self.root = self.tmp()

    def _plant(self, rel: str, text: str) -> str:
        return _write(os.path.join(self.root, *rel.split("/")), text)

    def _refusal(self, rel: str, text: str, kind: str, **kw) -> str:
        path = self._plant(rel, text)
        with self.assertRaises(NopekitError) as caught:
            store.read_record(path, kind, **kw)
        return str(caught.exception)

    def _names(self, message: str, *needles: str) -> None:
        for needle in needles:
            self.assertIn(needle, message, f"the refusal does not name {needle!r}: {message}")

    def test_a_clean_record_reads_in_any_key_order(self):
        path = self._plant("claims/C1.json", json.dumps({
            "tags": ["stiffness"], "acceptance": {"limit": 0.5, "comparator": "<="},
            "statement": "sags no more than 0.5 mm"}))
        claim = store.read_record(path, "claims")
        self.assertIsInstance(claim, Claim)
        self.assertEqual((claim.id, claim.statement, claim.acceptance.limit, claim.critical),
                         ("C1", "sags no more than 0.5 mm", 0.5, True))
        self.assertEqual(claim.kind, models.ClaimKind.MEASURABLE, "an absent field reads as its default")

    def test_an_unknown_key_is_refused_with_a_suggestion(self):
        message = self._refusal("claims/C1.json", '{"statment": "s"}', "claims")
        self._names(message, "claims/C1.json", '"statment"', '"statement"')

    def test_an_unknown_nested_key_is_refused_with_its_path(self):
        message = self._refusal(
            "claims/C1.json", '{"statement": "s", "acceptance": {"limt": 0.5}}', "claims")
        self._names(message, "claims/C1.json", "acceptance.limt", '"limit"')
        message = self._refusal(
            "params/thickness.json", '{"rejected": [{"value": "4 mm", "whu": "sags"}]}', "params")
        self._names(message, "params/thickness.json", "rejected[0].whu", '"why"')

    def test_a_duplicate_key_is_refused(self):
        message = self._refusal(
            "claims/C1.json", '{"statement": "a", "statement": "b"}', "claims")
        self._names(message, "claims/C1.json", '"statement"', "twice")

    def test_nan_and_infinity_are_refused(self):
        for token in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.subTest(token=token):
                message = self._refusal(
                    "claims/C1.json",
                    '{"statement": "s", "acceptance": {"limit": %s}}' % token, "claims")
                self._names(message, "claims/C1.json", "acceptance.limit")

    def test_an_empty_file_is_refused(self):
        for text in ("", "  \n"):
            with self.subTest(text=text):
                self._names(self._refusal("claims/C1.json", text, "claims"),
                            "claims/C1.json", "empty")

    def test_a_non_object_is_refused(self):
        for text in ("[1, 2]", '"C1"', "7"):
            with self.subTest(text=text):
                self._names(self._refusal("claims/C1.json", text, "claims"),
                            "claims/C1.json", "object")

    def test_the_stem_must_agree_with_an_internal_id(self):
        message = self._refusal("claims/C1.json", '{"id": "C2", "statement": "s"}', "claims")
        self._names(message, "claims/C1.json", '"id"', "C2", "C1")
        message = self._refusal("params/thickness.json", '{"name": "width"}', "params")
        self._names(message, "params/thickness.json", '"name"', "width")
        path = self._plant("claims/C3.json", '{"id": "C3", "statement": "s"}')
        self.assertEqual(store.read_record(path, "claims").id, "C3",
                         "an internal id that agrees with the stem is harmless")

    def test_ids_differing_only_in_case_are_refused(self):
        root = self.tmp()
        store.init(root, ProjectMeta(name="case", created="2026-09-28T00:00:00Z"))
        directory = os.path.join(root, "claims")
        _write(os.path.join(directory, "C1.json"), '{"statement": "upper"}\n')
        _write(os.path.join(directory, "c1.json"), '{"statement": "lower"}\n')
        listing = sorted(os.listdir(directory))
        context = contextlib.nullcontext()
        if len(listing) < 2:
            # A case-insensitive filesystem merged the two files: plant the two
            # names the way a case-sensitive clone would list them.
            real = os.listdir
            context = mock.patch("os.listdir", lambda p=".": (
                ["C1.json", "c1.json"] if os.path.abspath(p) == directory else real(p)))
        with context, self.assertRaises(NopekitError) as caught:
            store.load(root)
        self._names(str(caught.exception), "claims/C1.json", "claims/c1.json", "case")

    def test_each_forbidden_key_names_its_owner(self):
        cases = [
            ("claims/C1.json", '{"statement": "s", "gates": ["g.one"]}', "claims",
             ('"gates"', "derived from gate coverage")),
            ("claims/C1.json", '{"statement": "s", "physical_result": {"passed": true}}',
             "claims", ('"physical_result"', "results/")),
            ("params/thickness.json", '{"value": 7.0}', "params",
             ('"value"', "model/bracket.py")),
            ("params/thickness.json", '{"derived_from": ["width"]}', "params",
             ('"derived_from"', "model/bracket.py")),
            ("params/thickness.json", '{"gates": ["g.one"]}', "params", ('"gates"', "derived")),
            ("params/thickness.json", '{"changed_in": "d"}', "params",
             ('"changed_in"', "derived")),
            ("inputs/napkin-png.json", '{"path": "inputs/sketches/n.png", "bytes": 5}', "inputs",
             ('"bytes"', "computed from the file")),
        ]
        for rel, text, kind, needles in cases:
            with self.subTest(rel=rel, text=text):
                message = self._refusal(rel, text, kind, model_entry="model/bracket.py")
                self._names(message, rel, *needles)

    def test_independence_is_refused_anywhere(self):
        cases = [
            ("claims/C1.json", '{"statement": "s", "independence": "high"}', "claims",
             "independence"),
            ("claims/C1.json", '{"statement": "s", "acceptance": {"independence": 1}}', "claims",
             "acceptance.independence"),
            ("params/thickness.json",
             '{"rejected": [{"value": "4", "why": "w", "independence": "x"}]}', "params",
             "rejected[0].independence"),
            ("views/curve.json", '{"kind": "chart", "data": {"rows": [{"independence": 1}]}}',
             "views", "independence"),
            ("results/C2.json", '{"results": [{"passed": true, "independence": "me"}]}',
             "results", "independence"),
        ]
        for rel, text, kind, where in cases:
            with self.subTest(rel=rel):
                message = self._refusal(rel, text, kind)
                self._names(message, rel, where, "derived from origin")

    def test_a_stray_evidence_json_in_inputs_is_refused(self):
        message = self._refusal("inputs/loads.json", '{"load_n": 15, "unit": "N"}', "inputs")
        self._names(message, "inputs/loads.json", '"load_n"', "nopekit ingest",
                    "inputs/data/", "inputs/measurements/")

    def test_results_are_an_object_holding_a_list(self):
        path = self._plant("results/C2.json",
                           '{"results": [{"passed": true, "who": "a tester"}, {"passed": false}]}')
        results = store.read_record(path, "results")
        self.assertEqual([r.passed for r in results], [True, False])
        self.assertIsInstance(results[0], PhysicalResult)
        for text, needle in (('[{"passed": true}]', "object"),
                             ('{"results": {"passed": true}}', "list"),
                             ('{"result": []}', '"results"'),
                             ('{"results": [{"pased": true}]}', '"passed"')):
            with self.subTest(text=text):
                self._names(self._refusal("results/C2.json", text, "results"),
                            "results/C2.json", needle)

    def test_project_json_is_strict(self):
        root = self.tmp()
        store.init(root, ProjectMeta(name="strict", created="2026-09-28T00:00:00Z"))
        path = os.path.join(root, ".nopekit", "project.json")
        good = json.loads(_read_bytes(path))
        for mutate, needles in (
                (lambda d: d.update(modle_entry="m.py"), ('"modle_entry"', '"model_entry"')),
                (lambda d: d.update(schema=99), ("schema", "99")),
                (lambda d: d.pop("schema"), ("schema",)),
                (lambda d: d.update(independence="x"), ("independence",))):
            with self.subTest(needles=needles):
                data = dict(good)
                mutate(data)
                _write(path, json.dumps(data))
                with self.assertRaises(NopekitError) as caught:
                    store.read_project(root)
                self._names(str(caught.exception), "project.json", *needles)

    def test_the_in_memory_reader_stays_lenient(self):
        claim = Claim.from_dict({"id": "C1", "statement": "s", "statment": "typo"})
        self.assertEqual(claim.statement, "s")
        self.assertEqual(Ledger.from_dict({"claims": [], "last_run": {}}).claims, [])

    def test_record_dirs_are_the_record_kinds(self):
        self.assertEqual(store.RECORD_DIRS, tuple(models.RECORD_KINDS))


# --------------------------------------------------------------------------- #
# the writer
# --------------------------------------------------------------------------- #
def _phase_1_c1() -> str:
    """Phase 1's `claims/C1.json` example (``PHASE_1_C1``)."""
    return PHASE_1_C1


class RecordWriter(_env.EnvCase):
    def setUp(self) -> None:
        self.root = self.tmp()

    def _written(self, kind: str, record, **kw) -> dict:
        path = store.write_record(self.root, kind, record, **kw)
        self.assertIsNotNone(path)
        return json.loads(_read_bytes(path))

    def test_c1_from_the_bracket_equals_the_phase_1_example(self):
        project = _bracket(self)
        plan = store.migrate_legacy(project, apply=False, when="")
        written = plan.files["claims/C1.json"].decode("utf-8")
        self.assertEqual(_pairs(written), _pairs(_phase_1_c1()),
                         "C1 as migrated is not phase-1's example key for key:\n" + written)
        store.migrate_legacy(project, apply=True, when="2026-09-28T00:00:00Z")
        self.assertEqual(_read_bytes(os.path.join(project, "claims", "C1.json")),
                         plan.files["claims/C1.json"])

    def test_a_second_write_changes_no_byte(self):
        claim = Claim(id="C1", statement="s", acceptance=Acceptance(quantity="q", limit=1.0))
        path = store.write_record(self.root, "claims", claim)
        before = (_read_bytes(path), os.stat(path).st_mtime_ns, os.stat(path).st_ino)
        self.assertIsNone(store.write_record(self.root, "claims", claim))
        self.assertEqual((_read_bytes(path), os.stat(path).st_mtime_ns, os.stat(path).st_ino),
                         before)

    def test_kind_and_comparator_are_always_written(self):
        data = self._written("claims", Claim(id="C1", statement="s",
                                             acceptance=Acceptance(quantity="q", limit=1.0)))
        self.assertEqual(data["kind"], "measurable")
        self.assertEqual(data["acceptance"]["comparator"], "<=")
        for key in ("critical", "note", "source", "grounded_by", "tags", "rationale"):
            self.assertNotIn(key, data, f"{key} at its default was written")
        self.assertNotIn("limit_hi", data["acceptance"])
        bare = self._written("claims", Claim(id="C2", statement="s"))
        self.assertEqual(list(bare), ["statement", "kind"],
                         "an acceptance equal to its whole default is omitted entirely")

    def test_forbidden_keys_are_never_written(self):
        claim = self._written("claims", Claim(
            id="C1", statement="s", gates=["g.one"],
            physical_result=PhysicalResult(passed=True, who="me")))
        param = self._written("params", Param(
            name="thickness", value=7.0, units="mm", gates=["g.one"], derived_from=["w"],
            changed_in="d", source="datasheet"))
        artifact = self._written("inputs", InputArtifact(
            id="napkin-png", path="inputs/sketches/napkin.png", bytes=5, sha256="ab"))
        self.assertFalse({"gates", "physical_result", "id"} & set(claim), claim)
        self.assertEqual(param, {"units": "mm", "source": "datasheet"})
        self.assertFalse({"bytes", "id"} & set(artifact), artifact)
        self.assertEqual(artifact["sha256"], "ab", "the pinned digest is the record's")

    def test_the_bytes_are_indent_two_utf8_and_a_newline(self):
        claim = Claim(id="C1", statement="Ø 5 mm bore — held", tags=["fit"])
        path = store.write_record(self.root, "claims", claim)
        raw = _read_bytes(path)
        self.assertTrue(raw.endswith(b"}\n"))
        self.assertIn("Ø 5 mm bore — held".encode("utf-8"), raw, "non-ASCII must stay literal")
        self.assertIn(b'\n  "tags": [\n    "fit"\n  ]', raw)
        with self.assertRaises(NopekitError) as caught:
            store.write_record(self.root, "claims", Claim(
                id="C9", statement="s", acceptance=Acceptance(limit=float("nan"))))
        self.assertIn("claims/C9.json", str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, "claims", "C9.json")))

    def test_results_are_written_as_an_object(self):
        data = self._written("results", [PhysicalResult(passed=True, who="me"),
                                         PhysicalResult(passed=False)], record_id="C2")
        self.assertEqual(data, {"results": [{"passed": True, "who": "me"}, {"passed": False}]})

    def test_unsafe_ids_are_refused(self):
        for rid in ("", "../escape", "a/b", "a\\b", ".hidden", "C1:x", "  "):
            with self.subTest(rid=rid):
                with self.assertRaises(NopekitError):
                    store.write_record(self.root, "claims", Claim(id=rid, statement="s"))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.root), "escape.json")))

    def test_a_case_variant_of_an_existing_record_is_refused(self):
        store.write_record(self.root, "claims", Claim(id="C1", statement="s"))
        with self.assertRaises(NopekitError) as caught:
            store.write_record(self.root, "claims", Claim(id="c1", statement="t"))
        self.assertIn("C1", str(caught.exception))

    def test_what_is_written_reads_back(self):
        records = [
            ("claims", Claim(id="C1", statement="s", kind=models.ClaimKind.PHYSICAL,
                             acceptance=Acceptance(quantity="q", comparator=models.Comparator.BETWEEN,
                                                   limit=1.0, limit_hi=2.0, units="mm"),
                             critical=False, note="n", tags=["t"])),
            ("params", Param(name="thickness", value=None, units="mm", rationale="r",
                             rejected=[Rejected(value="4 mm", why="sags", evidence="e")])),
            ("inputs", InputArtifact(id="napkin-png", path="inputs/sketches/n.png",
                                     kind=models.ArtifactKind.SKETCH, sha256="ab",
                                     extractions=[models.Extraction(what="w", grounds=["g"])])),
        ]
        for kind, record in records:
            with self.subTest(kind=kind):
                path = store.write_record(self.root, kind, record)
                self.assertEqual(store.read_record(path, kind), record)


# --------------------------------------------------------------------------- #
# invariant 8, library half
# --------------------------------------------------------------------------- #
class IndexNeverDisagreesWithRecords(_env.EnvCase):
    """The index is an OUTPUT of the records: a hand edit to it loses, every
    record change reaches it, and its build reads no clock and no listing order."""

    def setUp(self) -> None:
        self.root = _migrated(self)
        self.index = os.path.join(self.root, ".nopekit", "ledger.json")
        self.assertTrue(store.write_index(self.root))

    def _index(self) -> dict:
        with open(self.index, encoding="utf-8") as fh:
            return json.load(fh)

    def _by_id(self, section: str) -> dict:
        key = "name" if section == "params" else "id"
        return {row[key]: row for row in self._index()[section]}

    def test_a_hand_edited_index_loses_to_the_records(self):
        index = self._index()
        next(c for c in index["claims"] if c["id"] == "C1")["acceptance"]["limit"] = 5.0
        index["claims"].append({"id": "C99", "statement": "injected", "kind": "measurable"})
        index["results"]["C5"] = [{"passed": True, "who": "a forger"}]
        _write(self.index, json.dumps(index, indent=2))

        ledger = store.load(self.root)
        self.assertEqual(ledger.claim("C1").acceptance.limit, 0.5)
        self.assertIsNone(ledger.claim("C99"))
        self.assertIsNone(ledger.claim("C5").physical_result)
        problems = store.agree(self.root)
        for needle in ("C1", "acceptance.limit", "C99", "C5"):
            self.assertTrue(any(needle in p for p in problems), (needle, problems))

        self.assertTrue(store.write_index(self.root))
        self.assertEqual(store.agree(self.root), [])
        self.assertEqual(self._by_id("claims")["C1"]["acceptance"]["limit"], 0.5)
        self.assertNotIn("C99", self._by_id("claims"))
        self.assertNotIn("C5", self._index()["results"])

    def test_every_record_change_reaches_the_index(self):
        claims = os.path.join(self.root, "claims")

        def delete():
            os.remove(os.path.join(claims, "C3.json"))

        def add():
            store.write_record(self.root, "claims", Claim(id="C6", statement="added"))

        def rename():
            os.replace(os.path.join(claims, "C4.json"), os.path.join(claims, "C40.json"))

        def edit_in_place():
            path = os.path.join(claims, "C1.json")
            data = json.loads(_read_bytes(path))
            data["acceptance"]["limit"] = 0.4
            _write(path, json.dumps(data, indent=2) + "\n")

        for label, change, check in (
                ("delete", delete, lambda c: "C3" not in c),
                ("add", add, lambda c: c["C6"]["statement"] == "added"),
                ("rename", rename, lambda c: "C4" not in c and "C40" in c),
                ("edit in place", edit_in_place,
                 lambda c: c["C1"]["acceptance"]["limit"] == 0.4)):
            with self.subTest(change=label):
                change()
                self.assertNotEqual(store.agree(self.root), [],
                                    f"the index still agrees after a {label}")
                self.assertTrue(check({r["id"]: r for r in store.build_index(self.root)["claims"]}))
                self.assertTrue(store.write_index(self.root))
                self.assertEqual(store.agree(self.root), [])
                self.assertTrue(check(self._by_id("claims")))

    def test_the_build_is_deterministic(self):
        first = store.build_index(self.root)
        real_listdir = os.listdir

        def reversed_listdir(path="."):
            return list(reversed(sorted(real_listdir(path))))

        def clock(*_a, **_k):
            raise AssertionError("the index build read the clock")

        with mock.patch("os.listdir", reversed_listdir), \
                mock.patch.object(util, "utcnow_iso", clock), \
                mock.patch.object(time, "time", clock), \
                mock.patch.object(time, "time_ns", clock), \
                mock.patch.object(time, "localtime", clock), \
                mock.patch.object(time, "gmtime", clock):
            second = store.build_index(self.root)
        self.assertEqual(json.dumps(first, indent=2), json.dumps(second, indent=2))
        self.assertEqual(json.dumps(first), json.dumps(store.build_index(self.root)))

    def test_the_index_is_ignored_through_fnmatch(self):
        with open(os.path.join(self.root, ".nopekit", ".gitignore"), encoding="utf-8") as fh:
            patterns = [line.strip() for line in fh
                        if line.strip() and not line.lstrip().startswith("#")]

        def ignored(name: str) -> bool:
            return any(fnmatch.fnmatch(name, pat.rstrip("/")) for pat in patterns
                       if not pat.startswith("!"))

        for name in ("ledger.json", "ledger.legacy.json", "cache", "obs", "out", "a.tmp",
                     "build.lock"):
            self.assertTrue(ignored(name), f"{name} is not ignored: {patterns}")
        for name in ("project.json", "verdicts", "packs", "model.json", ".gitignore"):
            self.assertFalse(ignored(name), f"{name} is ignored: {patterns}")
        self.assertFalse([p for p in patterns if p.startswith("!")],
                         "an allow line would re-add an output")

    def test_an_input_rewritten_in_place_drifts(self):
        """S-45: the pin is the record's; the digest is the bytes'."""
        row = self._by_id("inputs")["napkin-png"]
        self.assertEqual((row["sha256"], row["drift"], row["exists"]),
                         (row["pinned"], False, True))
        path = os.path.join(self.root, "inputs", "sketches", "napkin.png")
        st = os.stat(path)
        with open(path, "r+b") as fh:           # same size, same mtime: only the bytes moved
            fh.write(b"\x00")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        built = {r["id"]: r for r in store.build_index(self.root)["inputs"]}["napkin-png"]
        self.assertNotEqual(built["sha256"], built["pinned"])
        self.assertTrue(built["drift"])
        self.assertTrue(any("napkin" in p and "changed" in p
                            for p in store.build_index(self.root)["problems"]))
        os.remove(path)
        built = {r["id"]: r for r in store.build_index(self.root)["inputs"]}["napkin-png"]
        self.assertEqual((built["exists"], built["sha256"]), (False, None))
        self.assertTrue(any("missing" in p for p in store.build_index(self.root)["problems"]))

    def test_unregistered_inputs_are_hand_dropped_evidence(self):
        _write(os.path.join(self.root, "inputs", "references", "teardown.jpg"), b"jpg")
        _write(os.path.join(self.root, "inputs", "sketches", ".napkin.png.swp"), b"swap")
        _write(os.path.join(self.root, "inputs", "README.md"), "# inputs\n")
        index = store.build_index(self.root)
        self.assertEqual(index["unregistered_inputs"], ["inputs/references/teardown.jpg"])

    def test_the_index_is_written_only_when_it_changes(self):
        before = (_read_bytes(self.index), os.stat(self.index).st_mtime_ns)
        self.assertFalse(store.write_index(self.root))
        self.assertEqual((_read_bytes(self.index), os.stat(self.index).st_mtime_ns), before)

    def test_the_index_holds_no_verdict_status_or_coverage(self):
        """Statuses, coverage and verdicts live in `last_check.json` and the
        verdict cache; an index that carried them could disagree with them."""
        index = self._index()
        self.assertEqual(list(index), [
            "generated", "schema", "records_digest", "meta", "claims", "params", "decisions",
            "needs", "inputs", "results", "attributions", "views", "milestones", "exports",
            "requirements", "preferences", "groups", "unregistered_inputs", "problems"])
        # P2.5b: a milestone's export entries are records as stored — their
        # `counted` is what the export saw, sealed, not a status now.
        self.assertEqual(index["generated"], store.INDEX_BANNER)
        self.assertEqual(index["schema"], store.PROJECT_SCHEMA)
        self.assertEqual(index["records_digest"], store.records_digest(self.root))
        for row in index["claims"]:
            self.assertFalse({"gates", "status", "physical_result"} & set(row), row)
        for row in index["params"]:
            self.assertFalse({"value", "gates", "derived_from", "changed_in"} & set(row), row)
        # A Need's own `status` (open, proposed, …) is a record field, not a verdict.
        self.assertFalse(_keys_anywhere(index) & {"verdicts", "statuses", "last_run"})

    def test_the_records_digest_moves_with_a_record_and_not_with_the_index(self):
        digest = store.records_digest(self.root)
        _write(self.index, "{}\n")
        self.assertEqual(store.records_digest(self.root), digest)
        store.write_record(self.root, "claims", Claim(id="C7", statement="new"))
        self.assertNotEqual(store.records_digest(self.root), digest)

    def test_a_legacy_project_gets_no_index(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        ledger = os.path.join(root, ".nopekit", "ledger.json")
        before = _read_bytes(ledger)
        self.assertTrue(store.is_legacy(root))
        self.assertFalse(store.write_index(root))
        self.assertEqual(store.agree(root), [])
        self.assertEqual(_read_bytes(ledger), before, "the index overwrote a legacy ledger")

    # -- the CLI half: what a person or an agent sees after any command ----- #
    # The library half above proves the index CAN be rebuilt from the records;
    # this half proves every command DOES leave it so, including after a record
    # was edited by hand since the last command — the index is the one file an
    # agent reads first, and a hand edit is how records change (D-06). Each
    # command runs in a fresh process on the enriched bracket (`_migrated_bracket`).
    def test_round_leaves_the_index_agreeing(self):
        """(architecture phase 3a) `round` after a hand edit leaves the index
        agreeing with the records, as every writing command does."""
        project = _migrated_bracket(os.path.join(self.tmp(), "bracket"))
        _env.nopekit(["status"], cwd=project)
        _hand_edit(project, 0)
        self.assertNotEqual(store.agree(project), [])
        proc = _env.nopekit(["round"], cwd=project, identity=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(store.agree(project), [])

    def test_every_command_leaves_the_index_agreeing(self):
        """Before each command a record is edited by hand, so the index is behind;
        after it, the index exists and agrees with the records. `doctor`, `init`
        and the dry runs repair nothing by design — a doctor that rebuilt the index
        would hide the disagreement it is there to name — so they run on an index
        that agrees, and must leave it agreeing and unwritten."""
        commands = ([argv for argv, _output in _NON_SHIM] + [("check",), ("check", "--force")]
                    + [argv for argv, _named in _shims(self.tmp())])
        self._leaves_the_index_agreeing(commands)

    def test_the_site_text_commands_leave_the_index_agreeing(self):
        """The same, over `site stamp --all` and `site badge` (architecture
        phase 5's rows, `_NON_SHIM_SITE_TEXT`)."""
        self._leaves_the_index_agreeing([argv for argv, _output in _NON_SHIM_SITE_TEXT])

    def test_packs_skills_and_the_rounds_commit_leave_the_index_agreeing(self):
        """The same, over `packs skills` and `round --commit` (architecture
        phase 6's rows)."""
        self._leaves_the_index_agreeing([argv for argv, _output in _NON_SHIM_PACK_SKILLS]
                                        + [("round", "--commit")])

    def test_the_stop_hook_leaves_the_index_agreeing(self):
        """The Stop hook sets `_index_done`, so `main`'s rebuild is skipped and
        the hook's own `_touch_index` is the only one: what slipped through the
        phase, no row ran it, and deleting that line left every test green
        while the hook — at every turn's end — left the index behind a hand
        edit. Its stdout stays one JSON object."""
        project = _migrated_bracket(os.path.join(self.tmp(), "bracket"))
        _env.nopekit(["status"], cwd=project)
        # A model that does not load: the round's check is refused, so the
        # check's own rebuild (`_check_run`'s) never runs and only the hook's
        # can bring the index level. Then a model that loads, as usual.
        model = os.path.join(project, "model", "bracket.py")
        source = _read_bytes(model)
        for n, broken in enumerate((True, False)):
            with self.subTest(model_loads=not broken):
                _write(model, b"this is not python(\n" if broken else source)
                _hand_edit(project, n)
                self.assertNotEqual(store.agree(project), [])
                proc = _env.nopekit(["round", "--hook"], cwd=project, identity=True,
                                    input=json.dumps({"cwd": project}))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(len(proc.stdout.splitlines()), 1, proc.stdout)
                self.assertIsInstance(json.loads(proc.stdout), dict)
                self.assertEqual(store.agree(project), [])

    def _leaves_the_index_agreeing(self, commands: list) -> None:
        project = _migrated_bracket(os.path.join(self.tmp(), "bracket"))
        index = os.path.join(project, ".nopekit", "ledger.json")
        for n, argv in enumerate(commands):
            with self.subTest(argv=argv):
                repairs = argv[0] not in ("doctor", "init") and "--no-record" not in argv
                if repairs:
                    _hand_edit(project, n)
                    if os.path.isfile(index):
                        self.assertNotEqual(store.agree(project), [],
                                            "the hand edit left the index agreeing: this "
                                            "row would pass without a rebuild")
                else:
                    self.assertEqual(store.agree(project), [])
                    unwritten = _read_bytes(index) if os.path.isfile(index) else None
                proc = _env.nopekit(list(argv), cwd=project, identity=True)
                self.assertIn(proc.returncode, _codes(argv), proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                if repairs:
                    self.assertTrue(os.path.isfile(index),
                                    f"`nopekit {' '.join(argv)}` left no index")
                else:
                    self.assertEqual(_read_bytes(index) if os.path.isfile(index) else None,
                                     unwritten, f"`nopekit {' '.join(argv)}` wrote the index")
                self.assertEqual(store.agree(project), [],
                                 f"the index disagrees with the records after "
                                 f"`nopekit {' '.join(argv)}`")

    def test_a_migration_leaves_the_index_agreeing(self):
        """On a legacy project the index arrives with the one-time migration —
        `check` or a shim — and agrees from its first byte. Every other command
        leaves a legacy `ledger.json`, which IS the records, as it was
        (`NoCommandWritesARecord`)."""
        for argv in [("check",)] + [argv for argv, _named in _shims(self.tmp())]:
            with self.subTest(argv=argv[0]):
                project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
                proc = _env.nopekit(list(argv), cwd=project, identity=True)
                self.assertIn(proc.returncode, _WORKED, proc.stdout + proc.stderr)
                self.assertFalse(store.is_legacy(project), "the trigger did not migrate")
                with open(os.path.join(project, ".nopekit", "ledger.json"),
                          encoding="utf-8") as fh:
                    self.assertEqual(json.load(fh)["generated"], store.INDEX_BANNER,
                                     "ledger.json is not the index after the migration")
                self.assertEqual(store.agree(project), [])


# --------------------------------------------------------------------------- #
# the migration
# --------------------------------------------------------------------------- #
class LegacyLedgerMigrates(_env.EnvCase):
    """phase-1.md's migration table, row by row, plus the params rule."""

    WHEN = "2026-09-28T00:00:00Z"

    def _migrate(self, root: str, **kw):
        kw.setdefault("apply", True)
        kw.setdefault("when", self.WHEN)
        return store.migrate_legacy(root, **kw)

    # -- field-for-field ---------------------------------------------------- #
    def test_every_field_survives(self):
        legacy = _rich_legacy()
        root = _plant_legacy(self.tmp(), legacy)
        self._migrate(root)
        ledger = store.load(root)

        c1 = ledger.claim("C1")
        self.assertEqual((c1.statement, c1.rationale, c1.source, c1.grounded_by, c1.tags),
                         ("Tip sags no more than 0.5 mm", "visible droop", "intake",
                          ["napkin-png"], ["stiffness"]))
        self.assertEqual(c1.acceptance, Acceptance(quantity="tip deflection", limit=0.5,
                                                   units="mm"))
        c2 = ledger.claim("C2")
        self.assertEqual(c2.physical_result, PhysicalResult(
            passed=True, when="2026-09-02", who="a tester", detail="dunked 10 min, dry",
            evidence=["inputs/data/dunk.jpg"]))
        self.assertEqual(c2.note, "fill, invert, wait ten minutes")
        self.assertEqual((ledger.claim("C3").critical, ledger.claim("C3").note),
                         (False, "asked two people"))

        thickness = ledger.param("thickness")
        self.assertEqual(thickness.rejected, [Rejected(value="4.0 mm",
                                                       why="3.75 mm deflection, 7.5x the limit")])
        self.assertEqual((thickness.source, thickness.grounded_by, thickness.tags,
                          thickness.units, thickness.rationale),
                         ("datasheet p3", ["napkin-png"], ["structural"], "mm",
                          "hand-written why"))

        napkin = ledger.artifact("napkin-png")
        self.assertEqual(napkin.extractions, [models.Extraction(
            what="thickness reads 7 mm", grounds=["thickness"], confidence="measured",
            note="calipers on the print")])
        self.assertEqual((napkin.sha256, napkin.bytes),
                         (hashlib.sha256(NAPKIN).hexdigest(), len(NAPKIN)),
                         "bytes is computed from the file, the pin kept")

        need = ledger.need("N-C4")
        self.assertEqual((need.claim_class, need.chosen, need.note, str(need.status)),
                         ("structural-dynamics", "modal-fea", "asked on 09-03", "proposed"))
        self.assertEqual(need.candidates[0].install, "pip install x==1.0")
        self.assertIsNone(ledger.need("N-C5"), "a need `gap` derives by itself is not a record")

        self.assertEqual([d.id for d in ledger.decisions], ["thicker-arm", "older"],
                         "decisions read newest first")
        self.assertEqual([models.Rejected(r.value, r.why, r.evidence)
                          for r in ledger.decisions[0].rejected],
                         [Rejected(value="4.0 mm", why="sagged", evidence="runs/0002")])
        self.assertEqual(ledger.decisions[0].rejected[0].type, "", "a legacy loser reads untyped")
        self.assertEqual(ledger.decisions[0].body, "### Why\n\nIt sagged.")
        self.assertEqual(ledger.views[0].data, {"series": [[1, 2]]})
        self.assertEqual(ledger.meta, ProjectMeta.from_dict(legacy["meta"]))
        self.assertEqual(ledger.verdicts, [])

        with open(os.path.join(root, "results", "C2.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"results": [legacy["claims"][1]["physical_result"]]})

    def test_derived_fields_reach_no_record(self):
        """`gates`, `value`, verdicts and `last_run` appear in no record: each
        kind's forbidden keys, its id, and the two things migration drops."""
        root = _migrated(self)
        top_level_never = {
            "claims": {"gates", "physical_result", "id"},
            "params": {"value", "gates", "derived_from", "changed_in", "name"},
            "inputs": {"bytes", "id"},
            "decisions": {"id"}, "needs": {"id"}, "views": {"id"}, "results": set(),
        }
        written = {rel: json.loads(data) for rel, data in _tree(root).items()
                   if rel.split("/")[0] in store.RECORD_DIRS and rel.count("/") == 1
                   and rel.endswith(".json")}
        self.assertEqual({rel.split("/")[0] for rel in written},
                         {"claims", "params", "inputs", "decisions", "needs", "views",
                          "results"})
        for rel, data in written.items():
            with self.subTest(rel=rel):
                leaked = set(data) & top_level_never[rel.split("/")[0]]
                self.assertFalse(leaked, f"{rel} carries {sorted(leaked)}")
                self.assertFalse(_keys_anywhere(data) & {"verdicts", "last_run", "independence"})

    # -- the params rule ---------------------------------------------------- #
    def test_the_model_stating_a_rationale_drops_the_copy(self):
        prose = _Prose({"width": {"rationale": "the docstring's prose", "units": ""},
                        "thickness": {"rationale": "the model's why", "units": "mm"}})
        root = _migrated(self, prose=prose)
        self.assertEqual(prose.calls, [(root, "model/m.py")])
        self.assertFalse(os.path.exists(os.path.join(root, "params", "width.json")),
                         "width's rationale is the model's; its record had nothing else")
        with open(os.path.join(root, "params", "thickness.json"), encoding="utf-8") as fh:
            thickness = json.load(fh)
        self.assertNotIn("rationale", thickness, "the model states one: the copy goes")
        self.assertNotIn("units", thickness, "the model states the units: the copy goes")
        self.assertEqual(thickness["source"], "datasheet p3", "provenance the model cannot hold stays")

    def test_the_model_silent_keeps_the_copy(self):
        prose = _Prose({"thickness": {"rationale": "", "units": ""}})
        root = _migrated(self, prose=prose)
        with open(os.path.join(root, "params", "thickness.json"), encoding="utf-8") as fh:
            thickness = json.load(fh)
        self.assertEqual((thickness["rationale"], thickness["units"]), ("hand-written why", "mm"))
        with open(os.path.join(root, "params", "width.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"rationale": "the docstring's prose"},
                             "a param the model says nothing about keeps its rationale")

    def test_no_model_prose_is_lossless(self):
        root = _migrated(self, prose=None)
        ledger = store.load(root)
        self.assertEqual(ledger.param("width").rationale, "the docstring's prose")
        self.assertEqual(ledger.param("thickness").units, "mm")
        legacy = _rich_legacy()
        legacy["meta"]["model_entry"] = ""
        prose = _Prose({"width": {"rationale": "stated", "units": ""}})
        root = _migrated(self, legacy, prose=prose)
        self.assertEqual(prose.calls, [], "no model entry: nothing to ask the model")
        self.assertTrue(os.path.exists(os.path.join(root, "params", "width.json")))

    def test_a_param_left_with_nothing_writes_no_file(self):
        root = _migrated(self)
        self.assertFalse(os.path.exists(os.path.join(root, "params", "span.json")),
                         "span held only its value and derived_from, both the model's")
        self.assertIsNone(store.load(root).param("span"))

    def test_the_bracket_writes_no_params_by_rule(self):
        project = _bracket(self)
        with open(os.path.join(project, ".nopekit", "ledger.json"), encoding="utf-8") as fh:
            legacy = json.load(fh)
        prose = _Prose({p["name"]: {"rationale": p["rationale"], "units": ""}
                        for p in legacy["params"]})
        plan = self._migrate(project, model_prose=prose)
        claims = sorted(os.listdir(os.path.join(project, "claims")))
        self.assertEqual(claims, [f"C{n}.json" for n in range(1, 8)])
        self.assertEqual(os.listdir(os.path.join(project, "params")), [])
        self.assertFalse([rel for rel in plan.files if rel.startswith("params/")])
        dot = os.path.join(project, ".nopekit")
        self.assertTrue(os.path.isfile(os.path.join(dot, "project.json")))
        self.assertTrue(os.path.isfile(os.path.join(dot, "ledger.legacy.json")))
        self.assertFalse(os.path.exists(os.path.join(dot, "ledger.json")))
        self.assertIn("git rm --cached .nopekit/ledger.json", plan.notice)

    # -- the ignore blocks -------------------------------------------------- #
    def _ignore(self, root: str) -> str:
        with open(os.path.join(root, ".nopekit", ".gitignore"), encoding="utf-8") as fh:
            return fh.read()

    def test_a_recognised_template_is_replaced_by_the_block(self):
        for label, template in zip(("1e09113", "1.2"), store.LEGACY_GITIGNORE_TEMPLATES):
            with self.subTest(template=label):
                root = self.tmp()
                _write(os.path.join(root, ".nopekit", ".gitignore"), template)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    changed = store.ensure_ignore_blocks(root)
                self.assertIn(".nopekit/.gitignore", changed)
                text = self._ignore(root)
                self.assertTrue(text.startswith("# nopekit:begin\n"), text)
                self.assertTrue(text.endswith("# nopekit:end\n"), text)
                self.assertEqual(err.getvalue(), "", "a template is not a user's line")

    def test_allow_lines_go_with_a_notice_and_user_lines_stay(self):
        root = self.tmp()
        _write(os.path.join(root, ".nopekit", ".gitignore"),
               "# mine\nscratch/\n!ledger.json\n\n!runs/\ncache/\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            store.ensure_ignore_blocks(root)
        text = self._ignore(root)
        lines = text.splitlines()
        self.assertNotIn("!ledger.json", lines)
        self.assertNotIn("!runs/", lines)
        self.assertEqual(lines.count("cache/"), 1, "a user line duplicating the block goes")
        self.assertIn("# mine", lines)
        self.assertIn("scratch/", lines)
        self.assertLess(lines.index("# nopekit:end"), lines.index("scratch/"))
        for removed in ("!ledger.json", "!runs/"):
            self.assertIn(removed, err.getvalue())

    def test_the_rewrite_is_idempotent(self):
        root = _migrated(self)
        _write(os.path.join(root, ".gitignore"), "node_modules/\n")
        _write(os.path.join(root, ".gitattributes"), "*.pdf binary\n")
        store.ensure_ignore_blocks(root)
        before = _tree(root)
        self.assertEqual(store.ensure_ignore_blocks(root), [])
        self.assertEqual(_tree(root), before)
        with open(os.path.join(root, ".gitignore"), encoding="utf-8") as fh:
            ignore = fh.read().splitlines()
        with open(os.path.join(root, ".gitattributes"), encoding="utf-8") as fh:
            attributes = fh.read().splitlines()
        for needed in ("__pycache__/", "*.py[cod]", "node_modules/"):
            self.assertIn(needed, ignore)
        for needed in ("* text=auto eol=lf", "*.stl -text", "*.pdf binary"):
            self.assertIn(needed, attributes)

    def test_the_bracket_file_becomes_the_block(self):
        """The bracket's tracked file is the 1e09113 template plus two appended
        lines and the comment that explains them (U23). The template goes, the
        two lines are the block's own, and a comment that explained only lines
        the block now owns goes with them."""
        project = _bracket(self)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            store.ensure_ignore_blocks(project)
        text = self._ignore(project)
        self.assertTrue(text.startswith("# nopekit:begin\n") and text.endswith("# nopekit:end\n"),
                        text)
        self.assertNotIn("cli:H2", text)

    # -- resume, refuse ----------------------------------------------------- #
    def test_a_migration_killed_halfway_completes_on_the_next_run(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        plan = self._migrate(root, apply=False)
        records = [rel for rel in plan.files if not rel.startswith(".nopekit/")]
        real = store.atomic_write_text
        written: list[str] = []

        def dies_halfway(path, text, **kw):
            if len(written) >= len(records) // 2:
                raise KeyboardInterrupt("killed")
            written.append(path)
            return real(path, text, **kw)

        with mock.patch.object(store, "atomic_write_text", dies_halfway), \
                self.assertRaises(KeyboardInterrupt):
            self._migrate(root)
        self.assertTrue(written)
        self.assertTrue(store.is_legacy(root), "no project.json: the migration did not commit")
        self.assertEqual(store.load(root), plan.ledger, "a half-migrated project reads as its plan")

        self._migrate(root)
        self.assertFalse(store.is_legacy(root))
        for rel, data in plan.files.items():
            self.assertEqual(_read_bytes(os.path.join(root, *rel.split("/"))), data, rel)
        self.assertEqual(store.load(root), plan.ledger)

    def test_a_hand_edited_half_migrated_record_is_refused(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        plan = self._migrate(root, apply=False)
        path = os.path.join(root, "claims", "C1.json")
        _write(path, plan.files["claims/C1.json"].decode().replace("0.5", "0.6"))
        before = _tree(root)
        for apply in (True, False):
            with self.subTest(apply=apply), self.assertRaises(NopekitError) as caught:
                self._migrate(root, apply=apply)
            self.assertIn("claims/C1.json", str(caught.exception))
            self.assertIn("ledger.json", str(caught.exception))
        with self.assertRaises(NopekitError):
            store.load(root)
        self.assertEqual(_tree(root), before, "a refused migration wrote something")

    def test_an_old_shape_ledger_holding_a_forged_pass_changes_no_status(self):
        root = _migrated(self)
        registry = _registry_covering(("g.one", "C1"), ("g.one", "C5"))
        before = claims_mod.statuses(store.load(root), registry=registry)
        forged = _rich_legacy()
        forged["verdicts"][0]["detail"] = "written by an older spine"
        _write(os.path.join(root, ".nopekit", "ledger.json"), json.dumps(forged, indent=2))
        after = store.load(root)
        self.assertEqual(after.verdicts, [])
        self.assertEqual(claims_mod.statuses(after, registry=registry), before)
        self.assertNotEqual(before["C1"], ClaimStatus.PASS)

    def test_no_migrated_legacy_verdict_can_make_pass(self):
        registry = _registry_covering(("g.one", "C1"), ("g.one", "C5"))
        for apply in (False, True):
            with self.subTest(apply=apply):
                root = _plant_legacy(self.tmp(), _rich_legacy())
                plan = self._migrate(root, apply=apply)
                for ledger in (plan.ledger, store.load(root)):
                    self.assertEqual(ledger.verdicts, [])
                    statuses = claims_mod.statuses(ledger, registry=registry)
                    self.assertEqual((statuses["C1"], statuses["C5"]),
                                     (ClaimStatus.PENDING, ClaimStatus.PENDING))

    def test_rejectd_is_refused_and_nothing_is_written(self):
        """S-40: the typo is refused, never dropped and erased."""
        legacy = _rich_legacy()
        thickness = legacy["params"][0]
        thickness["rejectd"] = thickness.pop("rejected")
        root = _plant_legacy(self.tmp(), legacy)
        before = _tree(root)
        with self.assertRaises(NopekitError) as caught:
            store.load(root)
        message = str(caught.exception)
        for needle in (".nopekit/ledger.json", "thickness", '"rejectd"', '"rejected"'):
            self.assertIn(needle, message)
        with self.assertRaises(NopekitError):
            self._migrate(root)
        self.assertEqual(_tree(root), before, "a refused migration wrote something")

    def test_unknown_keys_are_refused_at_every_level(self):
        for label, plant in (
                ("top level", lambda d: d.update(claimz=[])),
                ("meta", lambda d: d["meta"].update(modle_entry="x")),
                ("acceptance", lambda d: d["claims"][0]["acceptance"].update(limt=1)),
                ("a result", lambda d: d["claims"][1]["physical_result"].update(whom="x")),
                ("an extraction", lambda d: d["inputs"][0]["extractions"][0].update(grnds=[])),
                ("a candidate", lambda d: d["needs"][0]["candidates"][0].update(cst="x")),
                ("independence", lambda d: d["claims"][0].update(independence="high"))):
            with self.subTest(where=label):
                legacy = _rich_legacy()
                plant(legacy)
                root = _plant_legacy(self.tmp(), legacy)
                before = _tree(root)
                with self.assertRaises(NopekitError):
                    self._migrate(root)
                self.assertEqual(_tree(root), before)

    def test_a_newer_schema_is_refused(self):
        root = _migrated(self)
        path = os.path.join(root, ".nopekit", "project.json")
        data = json.loads(_read_bytes(path))
        data["schema"] = 99
        _write(path, json.dumps(data, indent=2) + "\n")
        for call in (lambda: store.load(root), lambda: self._migrate(root),
                     lambda: store.build_index(root)):
            with self.assertRaises(NopekitError) as caught:
                call()
            self.assertIn("99", str(caught.exception))

    def test_an_index_with_no_project_json_is_refused(self):
        root = _migrated(self)
        store.write_index(root)
        os.remove(os.path.join(root, ".nopekit", "project.json"))
        with self.assertRaises(NopekitError) as caught:
            self._migrate(root)
        self.assertIn("project.json", str(caught.exception))

    # -- idempotence and order --------------------------------------------- #
    def test_a_second_migration_changes_no_byte(self):
        root = _migrated(self)
        before = {rel: (data, os.stat(os.path.join(root, *rel.split("/"))).st_mtime_ns)
                  for rel, data in _tree(root).items()}
        plan = self._migrate(root)
        self.assertEqual(plan.files, {})
        self.assertEqual(plan.notice, "")
        after = {rel: (data, os.stat(os.path.join(root, *rel.split("/"))).st_mtime_ns)
                 for rel, data in _tree(root).items()}
        self.assertEqual(after, before)

    def test_project_json_is_written_last(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        real = store.atomic_write_text
        order: list[tuple[str, bool, bool]] = []
        dot = os.path.join(root, ".nopekit")

        def recording(path, text, **kw):
            order.append((os.path.relpath(path, root).replace(os.sep, "/"),
                          os.path.exists(os.path.join(dot, "ledger.json")),
                          os.path.exists(os.path.join(dot, "ledger.legacy.json"))))
            return real(path, text, **kw)

        with mock.patch.object(store, "atomic_write_text", recording):
            self._migrate(root)
        paths = [rel for rel, _l, _g in order]
        self.assertEqual(paths[-1], ".nopekit/project.json", paths)
        self.assertLess(paths.index(".nopekit/.gitignore"), len(paths) - 1)
        self.assertLess(max(paths.index(rel) for rel in paths if rel.startswith("claims/")),
                        len(paths) - 1)
        self.assertEqual(order[-1][1:], (True, False),
                         "the legacy ledger is renamed only after the commit marker")
        self.assertTrue(os.path.isfile(os.path.join(dot, "ledger.legacy.json")))

    def test_in_memory_migration_writes_nothing_and_matches_the_applied_one(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        before = _tree(root)
        plan = self._migrate(root, apply=False)
        self.assertEqual(_tree(root), before)
        self.assertIn("will migrate", plan.notice)
        self.assertEqual(store.load(root), plan.ledger)
        self.assertIn("claims/C1.json", plan.files)
        self.assertIn(".nopekit/project.json", plan.files)
        self._migrate(root)
        self.assertEqual(store.load(root), plan.ledger,
                         "a command answers the same before and after the migration")

    def test_every_wrapped_pack_baseline_migrates(self):
        """R-4: the strict reader, measured on every bundled pack's wrapped
        baseline before it can refuse one — the R-8 oracle migrates these."""
        names = sorted(d for d in os.listdir(_projects.PACKS)
                       if os.path.isfile(os.path.join(_projects.PACKS, d, "pack.json")))
        self.assertGreaterEqual(len(names), 7, names)
        for name in names:
            with self.subTest(pack=name):
                root = _projects.wrap_pack_baseline(name, os.path.join(self.tmp(), name))
                with open(os.path.join(root, ".nopekit", "ledger.json"), encoding="utf-8") as fh:
                    legacy = json.load(fh)
                plan = self._migrate(root)
                ledger = store.load(root)
                self.assertEqual([c.id for c in ledger.claims],
                                 [c["id"] for c in legacy["claims"]])
                self.assertEqual(ledger, plan.ledger)
                self.assertEqual(ledger.meta.packs, [name])


# --------------------------------------------------------------------------- #
# the store's own writers on the new layout
# --------------------------------------------------------------------------- #
class PeopleAreRead(_env.EnvCase):
    """Architecture phase 6 (SPEC §0.3): `.nopekit/project.json`'s `people`, each
    `{name, email}` as git prints them — read strictly, absent as `[]`, and
    written last, so a project.json an earlier phase wrote keeps its key order."""

    def _project(self) -> tuple[str, str, dict]:
        root = self.tmp()
        store.init(root, ProjectMeta(name="people", created="2026-10-15T00:00:00Z"))
        path = os.path.join(root, ".nopekit", "project.json")
        return root, path, json.loads(_read_bytes(path))

    def test_absent_reads_empty_and_a_round_trip_writes_it_last(self):
        root, path, good = self._project()
        good.pop("people")
        _write(path, json.dumps(good))
        self.assertEqual(store.read_project(root).people, [])
        meta = store.read_project(root)
        meta.people = [models.Person(name="Robin Okafor", email="robin@example.invalid")]
        store.write_project(root, meta)
        written = json.loads(_read_bytes(path))
        self.assertEqual(list(written)[-1], "people")
        self.assertEqual(written["people"], [{"name": "Robin Okafor",
                                              "email": "robin@example.invalid"}])
        self.assertEqual(store.read_project(root), meta)

    def test_each_refusal_names_the_file_and_the_fix(self):
        root, path, good = self._project()
        rows = (
            ("a string", "Robin <r@x>", "must be a list of objects"),
            ("an entry not an object", ["Robin <r@x>"], "people[0] must be an object"),
            ("a typo", [{"name": "Robin", "emial": "r@x"}],
             'unknown key "emial" at people[0].emial (did you mean "email"?)'),
            ("no email", [{"name": "Robin"}], 'people[0] has no "email"'),
            ("no name", [{"email": "r@x"}], 'people[0] has no "name"'),
            ("an empty name", [{"name": " ", "email": "r@x"}], "people[0].name must be"),
            ("a name with an address", [{"name": "Robin <r@x>", "email": "r@x"}],
             "people[0].name must be"),
            ("a number for a name", [{"name": 7, "email": "r@x"}], "people[0].name must be"),
            ("an email with a space", [{"name": "Robin", "email": "r @x"}],
             "people[0].email must be"),
            ("an email in brackets", [{"name": "Robin", "email": "<r@x>"}],
             "people[0].email must be"),
            ("the same email twice", [{"name": "Robin", "email": "r@x"},
                                      {"name": "R. Okafor", "email": "R@X"}],
             "people[1] repeats R@X (people[0])"),
        )
        for label, value, needle in rows:
            with self.subTest(label):
                data = dict(good, people=value)
                _write(path, json.dumps(data))
                with self.assertRaises(NopekitError) as caught:
                    store.read_project(root)
                self._names(str(caught.exception), "project.json", needle)

    def test_the_pure_check_reads_what_the_reader_would(self):
        self.assertIsNone(store.people_problem(None, "p"))
        self.assertIsNone(store.people_problem([], "p"))
        self.assertIsNone(store.people_problem([{"name": "A", "email": "a@x"}], "p"))
        self.assertIn('"people" must be a list', store.people_problem("A <a@x>", "p"))

    _names = StrictReader._names


class InitIsTheNewLayout(_env.EnvCase):
    def test_init_writes_the_layout_and_never_a_ledger(self):
        root = self.tmp()
        real = store.atomic_write_text
        order: list[str] = []

        def recording(path, text, **kw):
            order.append(os.path.relpath(path, root).replace(os.sep, "/"))
            return real(path, text, **kw)

        meta = ProjectMeta(name="fresh", created="2026-09-28T00:00:00Z", model_entry="model/m.py")
        with mock.patch.object(store, "atomic_write_text", recording):
            ledger = store.init(root, meta)
        self.assertEqual(ledger, Ledger(meta=meta))
        self.assertEqual(order[-1], ".nopekit/project.json", order)
        dot = os.path.join(root, ".nopekit")
        self.assertFalse(os.path.exists(os.path.join(dot, "ledger.json")))
        self.assertFalse(store.is_legacy(root))
        for name in store.RECORD_DIRS:
            self.assertTrue(os.path.isdir(os.path.join(root, name)), name)
        for rel in (".nopekit/.gitignore", ".gitignore", ".gitattributes", "inputs/README.md"):
            self.assertTrue(os.path.isfile(os.path.join(root, *rel.split("/"))), rel)
        self.assertEqual(store.read_project(root), meta)
        self.assertEqual(store.load(root), Ledger(meta=meta))
        self.assertEqual(store.find_root(os.path.join(root, "claims")), root)

    def test_the_inputs_readme_says_where_bytes_and_records_live(self):
        root = self.tmp()
        store.init(root, ProjectMeta(name="fresh"))
        with open(os.path.join(root, "inputs", "README.md"), encoding="utf-8") as fh:
            text = fh.read()
        for needle in ("inputs/<id>.json", "record", "bucket"):
            self.assertIn(needle, text)


class SaveWritesTheLayoutItFinds(_env.EnvCase):
    """§3.17: `save` stays for tests and the migration. On a migrated project it
    writes records (and keeps the index agreeing); on a legacy one, the legacy
    file without verdicts."""

    def test_on_a_migrated_project_save_writes_records(self):
        root = self.tmp()
        store.init(root, ProjectMeta(name="saved"))
        ledger = store.load(root)
        ledger.claims = [Claim(id="C1", statement="one", gates=["g.one"]),
                         Claim(id="C2", statement="two")]
        store.save(root, ledger)
        self.assertEqual(sorted(os.listdir(os.path.join(root, "claims"))), ["C1.json", "C2.json"])
        self.assertEqual([c.id for c in store.load(root).claims], ["C1", "C2"])
        self.assertEqual(store.agree(root), [])
        self.assertTrue(os.path.isfile(os.path.join(root, ".nopekit", "ledger.json")))

        ledger.claims = [Claim(id="C2", statement="two, edited")]
        store.save(root, ledger)
        self.assertEqual(os.listdir(os.path.join(root, "claims")), ["C2.json"])
        self.assertEqual(store.load(root).claim("C2").statement, "two, edited")
        self.assertEqual(store.agree(root), [])

    def test_results_are_appended_never_truncated(self):
        root = self.tmp()
        store.init(root, ProjectMeta(name="results"))
        ledger = store.load(root)
        first = PhysicalResult(passed=False, who="a", when="2026-09-01")
        second = PhysicalResult(passed=True, who="b", when="2026-09-02")
        ledger.claims = [Claim(id="C1", statement="s", kind=models.ClaimKind.PHYSICAL,
                               physical_result=first)]
        store.save(root, ledger)
        ledger.claims[0].physical_result = second
        store.save(root, ledger)
        store.save(root, ledger)
        path = os.path.join(root, "results", "C1.json")
        self.assertEqual(store.read_record(path, "results"), [first, second])
        # The result that COUNTS is the earlier fail, not the later pass (R-3;
        # R-6, toward unresolved — this read `second`, the latest, until P2.1's
        # review found a pass typed after a fail reading the project ready).
        self.assertEqual(store.load(root).claim("C1").physical_result, first)
        store.save(root, store.load(root))
        self.assertEqual(store.read_record(path, "results"), [first, second],
                         "saving what load assembled appends the counting fail again")
        ledger.claims[0].physical_result = None
        store.save(root, ledger)
        self.assertEqual(store.read_record(path, "results"), [first, second],
                         "a result is never deleted by a save")

    def test_on_a_legacy_project_save_keeps_the_legacy_file_without_verdicts(self):
        root = _plant_legacy(self.tmp(), _rich_legacy())
        ledger = store.load(root)
        ledger.verdicts = [Verdict(gate="g.one", passed=True)]
        store.save(root, ledger)
        with open(os.path.join(root, ".nopekit", "ledger.json"), encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["verdicts"], [])
        self.assertNotIn("last_run", saved)
        self.assertTrue(store.is_legacy(root), "save does not migrate")
        self.assertFalse(os.path.exists(os.path.join(root, "claims")))


# --------------------------------------------------------------------------- #
# invariant 8, CLI half: the projects every command runs on
# --------------------------------------------------------------------------- #
#: The stamp of the in-process migration that builds the migrated fixture. It
#: appears only in the migration's notice, never in a record.
_WHEN = "2026-09-28T00:00:00Z"

#: The evidence bytes the enriched bracket ingested before checkpoint 1.3.
_CALIPER = b"arm measured at 60.2 mm with calipers\n"

#: The one ingested artifact of the enriched bracket, as its legacy ledger names it.
_CALIPER_ID = "caliper-txt"

#: The migration's rename: the legacy ledger goes, kept under its new name.
_LEGACY_REL = f"{store.NOPEKIT_DIR}/{store.LEDGER_NAME}"
_KEPT_REL = f"{store.NOPEKIT_DIR}/{store.LEGACY_LEDGER_NAME}"
#: The migration's commit marker, written last.
_PROJECT_REL = f"{store.NOPEKIT_DIR}/{store.PROJECT_NAME}"

#: A claim the migrated fixture carries formatted as a person formats it (indent
#: 4, keys in their own order, no trailing newline) rather than as `write_record`
#: would: a command that loads a record it was only reading and saves it back
#: "normalised" changes its bytes, and that is a write nobody asked for.
_HAND_FORMATTED = "claims/C6.json"


def _enrich(project: str) -> str:
    """The bracket's legacy ledger with one record of every kind the bracket
    lacks: an ingested measurement with an extraction, a decision that names what
    lost, an enriched need, a physical result, a parameter's provenance and a view.

    Written in the legacy file's own shape (keys sorted, indent 2), by hand —
    never through the spine's writers, for `_projects`' reason: a fixture written
    by the code under test changes shape with it. What it buys: a command that
    rewrites a decision, a result or an input record can only be caught on a
    project that HAS one, and the bracket has none."""
    path = os.path.join(project, ".nopekit", "ledger.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    _write(os.path.join(project, "inputs", "data", "caliper.txt"), _CALIPER)
    data["inputs"].append({
        "id": _CALIPER_ID, "path": "inputs/data/caliper.txt", "url": "",
        "kind": "measurement", "description": "caliper reading of the printed arm",
        "sha256": hashlib.sha256(_CALIPER).hexdigest(), "bytes": len(_CALIPER),
        "added": "2026-09-20", "licence": "", "note": "",
        "extractions": [{"what": "arm is 60.2 mm", "grounds": ["arm_length"],
                         "confidence": "measured", "note": "calipers on the print"}]})
    data["decisions"].append({
        "id": "thickness-stays-7-mm", "title": "Thickness stays 7 mm",
        "when": "2026-09-20T10:00:00Z", "summary": "4 mm sagged",
        "rejected": [{"value": "4.0 mm", "why": "3.75 mm deflection, 7.5x the limit",
                      "evidence": ""}],
        "params_changed": ["thickness"], "claims_changed": ["C1"], "evidence": [],
        "body": "### Why\n\nIt sagged."})
    data["needs"].append({
        "id": "N-C7", "claim_ids": ["C7"], "quantity": "first mode",
        "claim_class": "structural-dynamics", "status": "proposed",
        "candidates": [{"name": "modal-fea", "kind": "solver", "why": "beam theory is off",
                        "cost": "~20 min", "install": "pip install x==1.0",
                        "licence": "MIT", "pack_would_be": "modal"}],
        "chosen": "modal-fea", "note": "asked on 09-20"})
    data["views"].append({
        "id": "deflection-curve", "kind": "chart", "title": "Tip deflection",
        "src": "", "description": "", "gates": ["bracket.deflection"],
        "data": {"series": [[4.0, 3.75], [7.0, 0.73]]}, "meta": {}, "pack": "",
        "order": 10})
    c5 = next(c for c in data["claims"] if c["id"] == "C5")
    c5["physical_result"] = {"passed": True, "when": "2026-09-21", "who": "a tester",
                             "detail": "one winter on the north wall, no chalking",
                             "evidence": []}
    thickness = next(p for p in data["params"] if p["name"] == "thickness")
    thickness["source"] = "the 4 mm print, loaded on the bench"
    _write(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return project


def _legacy_bracket(dest: str, *, template: bool = False) -> str:
    """The enriched bracket, legacy: its ledger, and — with ``template`` — the
    ignore file every project `init` made before checkpoint 1.2 carries, byte for
    byte (`_projects.LEGACY_GITIGNORE`), instead of the bracket's own, to which
    U23 appended `cache/` and `obs/`. Under the bare template nothing ignores
    `cache/` or `obs/` until the migration's block lands, which is what makes
    "ignored at the time of writing" bite."""
    project = _enrich(_projects.bracket_copy(dest))
    if template:
        _write(os.path.join(project, ".nopekit", ".gitignore"), _projects.LEGACY_GITIGNORE)
    return project


def _migrated_bracket(dest: str) -> str:
    """The enriched bracket, migrated in-process the way its first `check` would
    (the real `static_param_prose`), with `_HAND_FORMATTED` rewritten by hand —
    and, from P2.5b, an export record of `print-v1` (`_EXPORT`), so a command
    that rewrites one can be caught: every record kind is here."""
    project = _legacy_bracket(dest)
    store.migrate_legacy(project, apply=True, when=_WHEN,
                         model_prose=modelio.static_param_prose)
    path = os.path.join(project, *_HAND_FORMATTED.split("/"))
    data = json.loads(_read_bytes(path))
    _write(path, json.dumps(dict(reversed(list(data.items()))), indent=4, ensure_ascii=False))
    _write(os.path.join(project, "exports", "print-v1.json"),
           json.dumps({"exports": [_sealed_export(_EXPORT, "print-v1", "")]}, indent=2,
                      ensure_ascii=False) + "\n")
    # Architecture phase 1 (SPEC decisions 12, 13): a requirement, and C1 holding a
    # mechanism and a pointer to it — by hand, so a command that normalised a
    # mechanism (or wrote the older keys back) is caught too.
    _write(os.path.join(project, "requirements", "R1.json"),
           json.dumps({"statement": "It holds the pump without a sag anyone can see",
                       "source": "interview"}, indent=2) + "\n")
    path = os.path.join(project, "claims", "C1.json")
    data = json.loads(_read_bytes(path))
    data["mechanism"] = {"evaluators": ["bracket.deflection"], "by": "closed_form",
                         "how": "the tip deflection, closed form"}
    data["requirements"] = ["R1"]
    _write(path, json.dumps(data, indent=3))
    # Architecture phase 2 (SPEC 14): a typed rejection written by hand, and a
    # preference sealed by this file's own copy of the seal form — so a command
    # that rewrote a decision's typed rejection, or the sealed file, is caught.
    path = os.path.join(project, "decisions", "thickness-stays-7-mm.json")
    data = json.loads(_read_bytes(path))
    data["rejected"].append({"value": "an aluminium arm", "why": "Dana prints her own parts",
                             "by": "Dana", "type": "preferred_against",
                             "returns_if": {"value": 0.05, "claim": "C1", "comparator": "<",
                                            "quantity": "margin"}})
    _write(path, json.dumps(data, indent=3))
    _write(os.path.join(project, "preferences", "thickness-stays-7-mm.json"),
           json.dumps({"preferences": [_sealed_preference(_PREFERENCE, "thickness-stays-7-mm",
                                                          "")]}, indent=2) + "\n")
    # Architecture phase 3a: the bracket's committed round record, so a command
    # that rewrote it — every command but `round` — is caught (it reads behind
    # here, which is the point: nothing but `round` may bring it current).
    _write(os.path.join(project, *rounds.ROUND_REL.split("/")),
           _read_bytes(os.path.join(_projects.BRACKET, *rounds.ROUND_REL.split("/"))))
    # Architecture phase 5 (SPEC 17): a board, written by hand with its keys in
    # another order, so a command that rewrote a group is caught.
    _write(os.path.join(project, "groups", "strength.json"),
           json.dumps({"members": ["C1", "C2"], "title": "Holds the pump", "order": 1,
                       "kind": "board"}, indent=3) + "\n")
    return project


#: One preference, as `prefer` records it (SPEC 14) — written by hand and sealed
#: by `_sealed_preference`, its digest not the live rejection's (a fixture of
#: the code under test changes shape with it).
_PREFERENCE = {"decision": "thickness-stays-7-mm", "value": "an aluminium arm", "name": "Dana",
               "rejection_digest": "e" * 64, "who": "Dana <dana@example.invalid>",
               "when": "2026-10-14T10:00:00Z", "channel": "interactive"}


def _sealed_preference(entry: dict, stem: str, prev: str) -> dict:
    """``entry`` sealed and chained as a preference entry: the seal over the
    entry with the seal's schema, the record kind, the decision and the list."""
    body = {k: v for k, v in entry.items() if k not in ("prev", "digest")}
    body["prev"] = prev
    form = {"schema": 1, "kind": "preferences", "file": stem, "list": "preferences", **body}
    return {**body, "digest": util.seal(form)}


#: One export of `print-v1`, as `export` records it (P2.5b-D9) — written by hand
#: and sealed by this file's own copy of the export seal form (`_sealed_export`):
#: a fixture written by the code under test changes shape with it.
_EXPORT = {
    "milestone": "print-v1", "when": "2026-10-04T10:00:00Z",
    "who": "Dana <dana@example.invalid>", "channel": "interactive", "revision": "",
    "dirty": False, "requires": ["C1", "C2", "C3", "C4"],
    "claims": {"C1": {"status": "pass", "cause": "checked", "reran": True}},
    "reran": [], "counted": {},
    "article": {"source": "export", "hash": "a" * 64, "traced": True,
                "milestone": "print-v1", "when": "2026-10-04T10:00:00Z", "revision": "",
                "dirty": False, "built_from": {"params": [], "model": {}, "files": {}}},
    "package": {"hash": "b" * 64, "files": {"REPORT.md": "c" * 64}, "manifest": "d" * 64},
    "proceed": None,
}


def _sealed_export(entry: dict, milestone: str, prev: str) -> dict:
    """``entry`` sealed and chained as an export record entry: the seal over the
    entry with the record kind, the milestone and the list (P2.5b-D9)."""
    body = {k: v for k, v in entry.items() if k not in ("prev", "digest")}
    body["prev"] = prev
    form = {"schema": 1, "kind": "exports", "file": milestone, "list": "exports", **body}
    return {**body, "digest": util.seal(form)}


def _hand_edit(project: str, n: int) -> None:
    """A record edited by hand between two commands, as a person (or an agent's
    Edit) makes it — each ``n`` one of three kinds in turn: a claim changed in
    place, a decision added, a parameter's provenance changed."""
    if n % 3 == 0:
        path = os.path.join(project, *_HAND_FORMATTED.split("/"))
        data = json.loads(_read_bytes(path))
        data["note"] = f"edited by hand before command {n}"
        _write(path, json.dumps(data, indent=4, ensure_ascii=False))
    elif n % 3 == 1:
        _write(os.path.join(project, "decisions", f"hand-{n}.json"),
               json.dumps({"title": f"By hand {n}", "summary": "written by a person"}) + "\n")
    else:
        path = os.path.join(project, "params", "thickness.json")
        data = json.loads(_read_bytes(path))
        data["source"] = f"the bench test, revisited before command {n}"
        _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _records(root: str) -> dict[str, tuple[bytes, int, int]]:
    """``{path: (bytes, mtime_ns, inode)}`` of every record: each file under the
    record directories (evidence bytes and viewgens included; bytecode not —
    importing a viewgen writes `__pycache__` beside it, which is Python's, cli:H15),
    the project marker, the kept legacy ledger, and, while the project is legacy,
    its `ledger.json`, which IS its records.

    mtime and inode as well as bytes: a command that loads a record and saves it
    back unchanged has still written it, and the day a person edits that file
    between the command's load and its save, the edit is gone — the whole-ledger
    writer's shape (S-37). Equal bytes cannot see that; a new mtime or inode can."""
    found: list[str] = []
    for kind in store.RECORD_DIRS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, kind)):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            found += [os.path.join(dirpath, name) for name in filenames]
    dot = os.path.join(root, store.NOPEKIT_DIR)
    found += [os.path.join(dot, name) for name in (store.PROJECT_NAME, store.LEGACY_LEDGER_NAME)]
    if store.is_legacy(root):
        found.append(os.path.join(dot, store.LEDGER_NAME))
    out: dict[str, tuple[bytes, int, int]] = {}
    for path in found:
        if os.path.isfile(path):
            st = os.stat(path)
            out[os.path.relpath(path, root).replace(os.sep, "/")] = (
                _read_bytes(path), st.st_mtime_ns, st.st_ino)
    return out


def _touched_records(before: dict, after: dict) -> list[str]:
    """Every record added, removed or written between two `_records` snapshots."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


#: Every command that is neither `check` nor a shim, as a person types it, in
#: the order the tests run them (`site init` before the site commands that need
#: a site), with ``True`` where the command was ASKED to write an output that is
#: not a record — `report --write`'s `REPORT.md` (P2.5b; `docs/readiness.md`
#: before it), `model --write`'s
#: `.nopekit/model.json`, the site's scaffold and `data/`. `init` refuses on a
#: project before it writes anything; it is here so "every command" means every
#: command. `check --no-record` and `gate selftest --no-record` are the dry runs.
#: Not here: `site serve` (a server that does not return; `--detach`, which starts
#: one that outlives the command, and `--stop` are swept for records by
#: test_serve), `site vendor` (the network) and `validate` (Eddy milestone 0:
#: it takes a repository, bare or not, never a project root, so a sweep that
#: runs in one does not fit it; that it writes nothing in the repository it
#: reads — only a scratch directory outside it, gone afterwards — is
#: test_receive.TheValidatorWritesNothing); P3.1's `ask --next` joins when it
#: exists — a strengthening, never an edit of what is here (PLAN §4.6).
_NON_SHIM: tuple[tuple[tuple[str, ...], bool], ...] = (
    (("status",), False), (("status", "--json"), False),
    (("why", "thickness"), False), (("why", "C1"), False),
    # Architecture phase 2: a decision's `why`. (`propose`'s listing reads
    # pack.json files only; what `propose` writes is held by
    # `test_the_phase_2_writers_write_their_one_record` and
    # test_proposers.ProposeWritesOnlyItsInputs — the fast tier's pay-back.)
    (("why", "thickness-stays-7-mm"), False),
    (("why", "arm_length", "--json"), False),
    (("gap",), False), (("gap", "--json"), False), (("gap", "--propose"), False),
    (("report",), False), (("report", "--json"), False),
    (("gate", "list"), False), (("gate", "list", "--json"), False),
    (("gate", "show", "bracket.deflection"), False),
    (("gate", "selftest"), False), (("gate", "selftest", "--json"), False),
    (("gate", "selftest", "--no-record"), False),
    (("claim", "list"), False), (("claim", "list", "--json"), False),
    (("claim", "show", "C1"), False), (("claim", "show", "C5", "--json"), False),
    (("inputs",), False), (("inputs", "--json"), False),
    (("ask",), False), (("ask", "--json"), False),
    (("packs", "list"), False), (("packs", "list", "--json"), False),
    (("packs", "show", "beam-analytic"), False),
    (("packs", "validate", "beam-analytic"), False),
    (("model",), False), (("model", "--json"), False),
    (("doctor",), False), (("doctor", "--json"), False),
    (("check", "--no-record"), False),
    (("init",), False),
    (("report", "--write"), True), (("model", "--write"), True),
    (("site", "init"), True), (("site", "build"), True), (("site", "status"), False),
    (("site", "reel", "--dry-run"), False),
    # P2.5b (rows added, never removed): the milestone list, the boundary's dry
    # run — which re-runs the evaluators and writes only ignored scratch — and
    # the milestone's report.
    (("export",), False), (("export", "--json"), False),
    (("export", "print-v1", "--dry-run"), False),
    (("report", "--milestone", "print-v1"), False),
)

#: Architecture phase 5's rows of the same sweeps: `site stamp` writes only the
#: `as_of` line of the prose it names (none here), `site badge` only the
#: README's block. Swept by their own tests in each class
#: (`test_the_site_text_commands_*`), which the fast tier leaves to the gate
#: (the review of phase 5's pay-back, ~1.8 s): what each writes is held, one
#: line and one block, by test_site_truth's and test_groups' rows of their own.
_NON_SHIM_SITE_TEXT: tuple[tuple[tuple[str, ...], bool], ...] = (
    (("site", "stamp", "--all"), True), (("site", "badge"), True),
)

#: Architecture phase 6's reader, `packs skills` (it prints PACK.md, lenses and
#: skill files, and writes nothing), swept by tests of its own in each class, as
#: phase 5's rows are; the round's `--commit` and `--hook`, which write what
#: `round` writes, have rows of their own beside `round`'s. What slipped through
#: the phase: the command shipped with no row, so a `packs skills` that wrote
#: under the project would have left every "every command" sweep green.
_NON_SHIM_PACK_SKILLS: tuple[tuple[tuple[str, ...], bool], ...] = (
    (("packs", "skills"), False), (("packs", "skills", "--json"), False),
)

#: The exit codes each command may end with while doing its work: 1 is a
#: verdict (`check`, `doctor`, `packs validate` reporting a problem), 2 is a
#: refusal — the right answer only for `init` on a project. A command that
#: crashed or was refused writes nothing and would pass vacuously.
_WORKED = (0, 1)
_REFUSED = (2,)


def _codes(argv: tuple[str, ...]) -> tuple[int, ...]:
    return _REFUSED if argv[0] == "init" else _WORKED


def _shims(outside: str) -> list[tuple[tuple[str, ...], set[str] | None]]:
    """Each shim with the record(s) it is asked to write; ``None`` for `ingest`,
    whose record and bytes are named by its own `--json` answer."""
    evidence = _write(os.path.join(outside, "notes.txt"), "the wall anchor is M5\n")
    return [
        (("decide", "--title", "Keep PETG", "--summary", "heat is fine"),
         {"decisions/keep-petg.json"}),
        (("extract", _CALIPER_ID, "--what", "arm is 60.2 mm", "--grounds", "arm_length",
          "--confidence", "measured"), {f"inputs/{_CALIPER_ID}.json"}),
        (("packs", "add", "beam-analytic"), {".nopekit/project.json"}),
        # P2.5a: `--who` is refused, and who is the git identity (the runs give
        # every shim the test identity; R-6: the property — one record — kept).
        (("claim", "physical", "C5", "--fail",
          "--detail", "chalked after the second winter"), {"results/C5.json"}),
        (("ingest", evidence, "--desc", "the anchor's datasheet line", "--json"), None),
    ]


def _asked(named: set[str] | None, proc) -> set[str]:
    """What a shim was asked to write: ``named``, or what `ingest --json` says it
    landed — its record and its bytes."""
    if named is not None:
        return named
    (artifact,) = json.loads(proc.stdout)["ingested"]
    return {f"inputs/{artifact['id']}.json", artifact["path"]}


# --------------------------------------------------------------------------- #
# invariant 8, CLI half: what a command writes, and when
# --------------------------------------------------------------------------- #
#: The child every watched command runs in: ONE command, under an audit hook
#: that records, in order, every path the process writes, renames or removes
#: inside the project — opens for writing (`open()` and `os.open`, so the temp of
#: every atomic write), renames and replaces, removals (a whole `rmtree` as its
#: top directory: its fd-relative unlinks name no path), links and truncations.
#: A snapshot diff alone cannot say WHEN a path was written, and "ignored at the
#: time of writing" is a statement about when; it also cannot see a temp file
#: that came and went.
#:
#: The hook opens no file and lists no directory. What slipped through while
#: designing it: a first version read every `.gitignore` at each write to learn
#: the rules in force — but the spine's own hook records what a gate reads while
#: the gate runs, so a gate that wrote a file would have had the `.gitignore`
#: files land in its rho, and the test would have changed the verdicts it
#: watched. The rules at each write are reconstructed afterwards instead, from
#: the rules before the run, after it, and the order of the writes (`_rules_at`).
#: An exception inside an audit hook aborts the audited operation, so the hook
#: never raises: it records what went wrong, and the test fails on that record.
_WRITES_DRIVER = r'''
import json, os, sys

out, root, argv = sys.argv[1], os.path.realpath(sys.argv[2]), sys.argv[3:]
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
events = []


def inside(path):
    try:
        full = os.path.realpath(os.path.abspath(os.fsdecode(path)))
    except (TypeError, ValueError):
        return None
    if not full.startswith(root + os.sep):
        return None
    return full[len(root) + 1:].replace(os.sep, "/")


def note(op, *paths):
    shown = [inside(path) for path in paths]
    if any(path is not None for path in shown):
        events.append([op, *shown])


def hook(event, args):
    try:
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int):
                return
            if mode is None and flags & WRITE_FLAGS:
                note("write", path)
            elif isinstance(mode, str) and set(mode) & set("wax+"):
                note("write", path)
        elif event == "os.rename":
            note("rename", args[0], args[1])
        elif event == "os.remove" and args[1] in (None, -1):
            note("remove", args[0])
        elif event == "shutil.rmtree":
            note("remove-tree", args[0])
        elif event in ("os.link", "os.symlink"):
            note("write", args[1])
        elif event == "os.truncate" and not isinstance(args[0], int):
            note("write", args[0])
    except Exception as exc:
        events.append(["hook-error", repr(exc)])


sys.addaudithook(hook)
code = None
try:
    from nopekit import cli
    code = cli.main(argv)
finally:
    done = list(events)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"code": code, "events": done}, fh)
sys.exit(code)
'''

#: The two files git reads rules from that the ensure step writes a marked block
#: into (`.gitignore` for what is ignored, `.gitattributes` for line endings), by
#: git's own names — the property names what the files ARE, never which ones.
_GIT_RULE_FILES = (".gitignore", ".gitattributes")
_BLOCK_BEGIN, _BLOCK_END = b"# nopekit:begin", b"# nopekit:end"


class _Run(NamedTuple):
    """One watched command: the process, the tree before and after it, and what
    it wrote, in order."""

    proc: Any
    before: dict[str, bytes]
    after: dict[str, bytes]
    events: list[list]


def _watched(test: _env.EnvCase, project: str, *argv: str) -> _Run:
    """``nopekit <argv>`` in ``project``, in a fresh process under `_WRITES_DRIVER`."""
    out = os.path.join(test.tmp(), "writes.json")
    before = _tree(project)
    proc = _env.run([sys.executable, "-c", _WRITES_DRIVER, out, project, *argv], cwd=project,
                    identity=True)
    try:
        with open(out, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise AssertionError(f"the watched `nopekit {' '.join(argv)}` left no record of "
                             f"its writes ({exc}):\n{proc.stdout}\n{proc.stderr}") from None
    errors = [e for e in data["events"] if e[0] == "hook-error"]
    test.assertEqual(errors, [], "the audit hook failed: a write may have gone unseen")
    return _Run(proc, before, _tree(project), data["events"])


def _touches(run: _Run) -> list[tuple[int, str, str]]:
    """``(instant, op, path)`` for every path ``run`` wrote (``write``), removed
    (``remove``, ``remove-tree``) or renamed away (``remove``) inside the project.

    The temp of an atomic write is folded into its destination: a rename's source
    that did not exist before the run is the destination's bytes in transit
    (`atomic_write_text` and Python's own bytecode writer both write a temp beside
    the target, then replace), so its writes are not touches of their own, and the
    rename is the write of the destination, at the instant of the rename."""
    in_flight = {e[1] for e in run.events
                 if e[0] == "rename" and e[1] is not None and e[1] not in run.before}
    out: list[tuple[int, str, str]] = []
    for i, event in enumerate(run.events):
        op, paths = event[0], event[1:]
        if op == "rename":
            src, dst = paths
            if src is not None and src not in in_flight:
                out.append((i, "remove", src))
            if dst is not None:
                out.append((i, "write", dst))
        elif paths[0] is not None and paths[0] not in in_flight:
            out.append((i, op, paths[0]))
    return out


def _rule_files(tree: dict[str, bytes]) -> dict[str, bytes]:
    return {p: b for p, b in tree.items() if p.rsplit("/", 1)[-1] == ".gitignore"}


def _rules_at(instant: int, run: _Run, first: dict[str, int]) -> dict[str, bytes]:
    """The `.gitignore` files git would read at ``instant``: each as it was before
    the run until the run's one write of it (``first``: path -> the instant of its
    first touch), as it is after the run from then on. A file written twice in one
    run is refused by `_unexplained`: its rules between the two writes cannot be
    known."""
    rules: dict[str, bytes] = {}
    for path in set(_rule_files(run.before)) | set(_rule_files(run.after)):
        text = (run.after if first.get(path, len(run.events)) < instant else run.before).get(path)
        if text is not None:
            rules[path] = text
    return rules


def _ignored(test: _env.EnvCase, rules: dict[str, bytes],
             queries: dict[str, bool]) -> set[str]:
    """Which of ``queries`` (``{path: is a directory}``) git ignores under
    ``rules``: asked of `git check-ignore` in a scratch repository holding exactly
    those rule files and the queried paths — never the project, whose rules at
    the instant of a write may be gone by the time the test asks."""
    repo = test.tmp()
    proc = _env.git(["init", "-q"], cwd=repo)
    test.assertEqual(proc.returncode, 0, proc.stderr)
    for rel, text in rules.items():
        _write(os.path.join(repo, *rel.split("/")), text)
    for rel, is_dir in queries.items():
        full = os.path.join(repo, *rel.split("/"))
        if is_dir:
            os.makedirs(full, exist_ok=True)
        elif not os.path.exists(full):
            _write(full, b"")
    # One path per line, unquoted: `-z` is refused without `--stdin`, and `_env.run`
    # closes stdin so a child that asks a question fails instead of hanging.
    proc = _env.git(["-c", "core.quotePath=false", "check-ignore", "--no-index", "--",
                     *sorted(queries)], cwd=repo)
    test.assertIn(proc.returncode, (0, 1), f"git check-ignore failed: {proc.stderr}")
    return {p for p in proc.stdout.splitlines() if p}


def round_record_after(project: str, previous: bytes | None) -> bytes:
    """The round record of ``project`` as it stands — the record `round` writes
    after its run: computed in process (`cli._round_inputs`), at the round one
    past ``previous``'s (1 when there is none or it does not read)."""
    ledger, registry = cli._load(project), None
    registry, _ = cli._registry(project, ledger)
    model, projection, error = cli._projection_safe(project, ledger)
    view, resolution = cli._resolved(project, ledger, registry, projection, error,
                                     now=_WHEN, model=model)
    body, _now = cli._round_inputs(project, ledger, registry, model, projection, view,
                                   resolution, model_error=error)
    number = 1
    if previous is not None:
        try:
            number = int(json.loads(previous)["round"]) + 1
        except (ValueError, KeyError, TypeError):
            number = 1
    return rounds.render(rounds.sealed(body, number))


#: The one problem a write of the round record outside its licence reads as.
_ROUND_WRITE = ("write {path} (event {i}): the round record, written by a command other "
                "than round, or with the bytes it already held, or not the round record of "
                "the state after the run")


#: A trace file or an amber file (architecture phase 3b), by name.
_TRACE_FILE = re.compile(r"^\.nopekit/trace/[0-9a-f]{16}(?:\.amber\.[0-9a-f]{16})?\.json$")


def _trace_licensed(run: _Run, path: str) -> bool:
    """`model trace`'s licence: a path of `_TRACE_FILE`'s shape, absent before
    the run, whose file after it reads ``ok`` (its seal verifies, its name is its
    key's) — a new, whole trace or amber file, never a rewrite."""
    if not _TRACE_FILE.fullmatch(path) or path in run.before or path not in run.after:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        target = os.path.join(tmp, path.rsplit("/", 1)[-1])
        with open(target, "wb") as fh:
            fh.write(run.after[path])
        reader = derivation.read_amber if ".amber." in path else derivation.read_trace
        return reader(target)[0] == "ok"


def _unexplained(test: _env.EnvCase, run: _Run, *, blocks: bool = False,
                 carve_out: frozenset = frozenset(),
                 round_record: bytes | None = None, trace_files: bool = False) -> list[str]:
    """Every touch in ``run`` the property does not explain. A path a run writes
    must be

    * ignored by git at the instant it is written (or removed); or
    * a NEW verdict or control entry: the entry shape, absent before the run and
      present after it — an existing entry rewritten is not new; or
    * with ``blocks``, a git rule file that now carries the marked block — the
      ensure step, which writes each such file once; or
    * one of ``carve_out``'s ``(op, path)`` touches: the one-time legacy
      migration's own files, and a shim's own record; or
    * with ``round_record`` (architecture phase 3a: `round`'s run only), ONE
      write of `.nopekit/round.json` whose bytes moved and are exactly
      ``round_record`` — the round record of the state after the run, computed
      by the test. Never a path allowance: any other write of it is named;
    * with ``trace_files`` (architecture phase 3b: `model trace`'s run only), a
      write of an absent `.nopekit/trace/<16 hex>[.amber.<16 hex>].json` whose
      file after the run reads ``ok`` (`_trace_licensed`) — a new, sealed file,
      never a rewrite.

    A rule file written twice in one run is unexplained whatever it holds."""
    touches = _touches(run)
    first: dict[str, int] = {}
    for i, _op, path in touches:
        first.setdefault(path, i)
    problems: list[str] = []
    rel = rounds.ROUND_REL
    if round_record is not None:
        mine = [(i, op) for i, op, path in touches if path == rel]
        licensed = (len(mine) == 1 and mine[0][1] == "write"
                    and run.before.get(rel) != run.after.get(rel)
                    and run.after.get(rel) == round_record)
        if not licensed:
            problems += [_ROUND_WRITE.format(path=rel, i=i) for i, _op in mine]
        touches = [t for t in touches if t[2] != rel]
    pending: dict[str, tuple[dict[str, bytes], dict[str, bool], list[tuple[int, str, str]]]] = {}
    written: dict[str, int] = {}
    for i, op, path in touches:
        name = path.rsplit("/", 1)[-1]
        if name in _GIT_RULE_FILES:
            written[path] = written.get(path, 0) + 1
        if (op, path) in carve_out:
            continue
        if trace_files and op == "write" and _trace_licensed(run, path):
            continue
        if (blocks and op == "write" and name in _GIT_RULE_FILES
                and _BLOCK_BEGIN in run.after.get(path, b"")
                and _BLOCK_END in run.after.get(path, b"")):
            continue
        if (op == "write" and path not in run.before and path in run.after
                and (_transcript.ENTRY_PATH.fullmatch(path)
                     or _transcript.CONTROL_ENTRY_PATH.fullmatch(path))):
            continue
        rules = _rules_at(i, run, first)
        key = json.dumps({k: v.decode("utf-8", "replace") for k, v in rules.items()},
                         sort_keys=True)
        entry = pending.setdefault(key, (rules, {}, []))
        entry[1][path] = entry[1].get(path, False) or op == "remove-tree"
        entry[2].append((i, op, path))
    for rules, queries, waiting in pending.values():
        ignored = _ignored(test, rules, queries)
        for i, op, path in waiting:
            if path not in ignored:
                problems.append(f"{op} {path} (event {i}): not ignored when it was written, "
                                f"and not a new verdict entry")
    for path, count in sorted(written.items()):
        if count > 1:
            problems.append(f"{path}: written {count} times in one run — the ensure step "
                            f"writes a marked block once")
    return sorted(set(problems))


def _migration(project: str) -> tuple[store.MigrationPlan, frozenset]:
    """The legacy ``project``'s migration plan (computed in memory, nothing
    written) and the touches it licenses: each of its files written, the legacy
    ledger renamed away, and its kept copy written."""
    plan = store.migrate_legacy(project, apply=False, when="",
                                model_prose=modelio.static_param_prose)
    return plan, frozenset({("write", rel) for rel in plan.files}
                           | {("remove", _LEGACY_REL), ("write", _KEPT_REL)})


def _round_stamp(project: str) -> tuple | None:
    """The round record's bytes, mtime and inode, or None when there is none."""
    path = os.path.join(project, *rounds.ROUND_REL.split("/"))
    if not os.path.isfile(path):
        return None
    st = os.stat(path)
    return _read_bytes(path), st.st_mtime_ns, st.st_ino


class NoCommandWritesARecord(_env.EnvCase):
    """Invariant 8's second half: no command writes a record it was not asked to
    write. The one carve-out is the one-time migration of a legacy ledger, which
    only `check` and the shims perform.

    What slipped through before checkpoint 1.3: `check`, a sweep, re-synced the
    parameters from the model, copied grounding and coverage into records, and
    saved the whole ledger on every run, so a claim a human edited between two
    commands was put back from the sweep's memory (S-36, S-37); `gap`, which reads
    like a query, filed every gap it found as a record nobody wrote (S-43).

    Two statements, each on a migrated project and on a legacy one:

    * every record's bytes, mtime and inode survive every command that is not a
      shim — including the ones asked for an output (`report --write`, `model
      --write`, the site) — and on a legacy project nothing migrates;
    * **the property** — every path `check` writes is ignored by git at the
      instant it is written, or is a new verdict entry, except the marked blocks
      the ensure step writes once (and, on a legacy project, the migration's own
      files). Stated as that property, never as a list of paths, so P2.5's
      `REPORT.md` and P4.3's site rebuild meet it by adding an ignore rule first,
      and never by widening this test (PLAN §4.6). It holds for every read
      command on a migrated project too.

    Every command runs in a fresh process (`_env`); the property's is watched by
    an audit hook (`_WRITES_DRIVER`) and its ignore rules are asked of `git
    check-ignore` in a scratch repository.
    """

    def _assert_worked(self, argv, proc, codes=_WORKED) -> None:
        self.assertIn(proc.returncode, codes,
                      f"`nopekit {' '.join(argv)}` did not do its work, so it proves "
                      f"nothing about what it writes:\n{proc.stdout}\n{proc.stderr}")
        self.assertNotIn("Traceback", proc.stderr)

    def _no_record_written(self, project: str, *, legacy: bool, watched: bool,
                           rows: tuple = _NON_SHIM) -> None:
        for argv, output in rows:
            with self.subTest(argv=argv):
                before = _records(project)
                round_before = _round_stamp(project)
                if watched:
                    run = _watched(self, project, *argv)
                    proc = run.proc
                else:
                    proc = _env.nopekit(list(argv), cwd=project)
                self._assert_worked(argv, proc, _codes(argv))
                self.assertEqual(_touched_records(before, _records(project)), [],
                                 f"`nopekit {' '.join(argv)}` wrote a record")
                self.assertEqual(_round_stamp(project), round_before,
                                 f"`nopekit {' '.join(argv)}` wrote the round record")
                self.assertEqual(store.is_legacy(project), legacy,
                                 f"`nopekit {' '.join(argv)}` migrated a project it was "
                                 f"only reading" if legacy else "the project went legacy")
                if watched and not output:
                    self.assertEqual(_unexplained(self, run), [],
                                     f"`nopekit {' '.join(argv)}` wrote what git would track")

    # -- the non-shim commands ---------------------------------------------- #
    def test_no_command_writes_a_record_on_a_migrated_project(self):
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        kinds = {rel.split("/", 1)[0] for rel in _records(project)}
        self.assertTrue(set(store.RECORD_DIRS) <= kinds,
                        f"the fixture lacks a record kind, so a command that rewrites one "
                        f"could not be seen: {sorted(set(store.RECORD_DIRS) - kinds)}")
        self._no_record_written(project, legacy=False, watched=True)

    def test_the_site_text_commands_write_no_record(self):
        """`site stamp --all` and `site badge` on a migrated project, watched as
        every other command is (architecture phase 5's rows)."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        self._no_record_written(project, legacy=False, watched=True, rows=_NON_SHIM_SITE_TEXT)

    def test_packs_skills_writes_no_record(self):
        """`packs skills` on a migrated project, watched as every other command
        is (architecture phase 6's rows)."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        self._no_record_written(project, legacy=False, watched=True,
                                rows=_NON_SHIM_PACK_SKILLS)

    def test_the_rounds_commit_writes_what_round_writes(self):
        """`round --commit` and the Stop hook's `round --hook`, watched in a
        repository whose identity `people` lists, so each commits: no record,
        the round record at most once, and nothing git would track beyond what
        `round` writes (invariant 8, architecture phase 6)."""
        repo = self.tmp()
        project = _migrated_bracket(os.path.join(repo, "proj"))
        path = os.path.join(project, ".nopekit", "project.json")
        data = json.loads(_read_bytes(path))
        data["people"] = [{"name": _env.IDENTITY["GIT_AUTHOR_NAME"],
                           "email": _env.IDENTITY["GIT_AUTHOR_EMAIL"]}]
        _write(path, json.dumps(data, indent=2) + "\n")
        for argv in (["-c", "init.defaultBranch=main", "init", "-q"], ["add", "-A"],
                     ["commit", "-q", "-m", "base"]):
            self.assertEqual(_env.git(argv, cwd=repo, identity=True).returncode, 0, argv)
        for n, argv in enumerate((("round", "--commit"), ("round", "--hook"))):
            with self.subTest(argv=argv):
                claim = os.path.join(project, "claims", "C1.json")
                data = json.loads(_read_bytes(claim))
                data["rationale"] = f"edited by hand before round {n}"
                _write(claim, json.dumps(data, indent=3))
                head = _env.git(["rev-parse", "HEAD"], cwd=repo).stdout
                before = _records(project)
                previous = (_round_stamp(project) or (None,))[0]
                run = _watched(self, project, *argv)
                self._assert_worked(argv, run.proc, (0,))
                self.assertIn("Committed ", run.proc.stdout)
                self.assertNotEqual(_env.git(["rev-parse", "HEAD"], cwd=repo).stdout, head,
                                    "no commit: the row would be vacuous")
                self.assertEqual(_touched_records(before, _records(project)), [],
                                 f"`nopekit {' '.join(argv)}` wrote a record")
                after = round_record_after(project, previous)
                self.assertEqual(_unexplained(self, run, round_record=after), [])

    def test_the_phase_2_writers_write_their_one_record(self):
        """(architecture phase 2) `prefer` from a pipe writes nothing; `decide`
        with typed rejections, `propose` and `ingest --proposer` each write the
        one record (and the bytes) they were asked to, and nothing else."""
        import _decisions
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        base, _name = _decisions.fixture_pack(self.tmp())
        env = {"NOPEKIT_PACK_PATH": base}
        evidence = _write(os.path.join(self.tmp(), "quote.txt"), "an anchor quote\n")

        def run(*argv):
            before = _records(project)
            proc = _env.nopekit(list(argv), cwd=project, identity=True, env=env)
            return proc, _touched_records(before, _records(project))

        proc, touched = run("prefer", "thickness-stays-7-mm")
        self.assertEqual((proc.returncode, touched), (2, []), proc.stderr)
        proc, touched = run("decide", "--title", "Keep PETG", "--summary", "s",
                            "--rejected", "PLA|creeps", "--type", "infeasible",
                            "--returns-text", "indoors")
        self.assertEqual(touched, ["decisions/keep-petg.json"], proc.stderr)
        proc, touched = run("propose", _decisions.PROPOSER_ID)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len([t for t in touched if t.startswith("inputs/")
                              and t.count("/") == 1]), 2, touched)
        self.assertFalse([t for t in touched if not t.startswith("inputs/")], touched)
        proc, touched = run("ingest", evidence, "--proposer", _decisions.PROPOSER_ID, "--json")
        (artifact,) = json.loads(proc.stdout)["ingested"]
        self.assertEqual(sorted(touched), sorted([f"inputs/{artifact['id']}.json",
                                                  artifact["path"]]))

    def test_no_command_writes_a_record_on_a_legacy_project(self):
        """A legacy `ledger.json` IS the records: every command but `check` and the
        shims reads it — migrated in memory — and leaves it, and everything around
        it, as it was."""
        project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
        self._no_record_written(project, legacy=True, watched=False,
                                rows=_NON_SHIM + _NON_SHIM_SITE_TEXT + _NON_SHIM_PACK_SKILLS)

    # -- check -------------------------------------------------------------- #
    def test_check_writes_only_ignored_paths_and_new_entries(self):
        """On a migrated project `check` writes no record and meets the property
        with no exception: the blocks are already there, so it writes none."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        self.assertIsNotNone(_round_stamp(project), "no round record: the row would be vacuous")
        for argv in (("check",), ("check",), ("check", "--force", "--junit"),
                     ("check", "--only", "bracket.deflection"), ("check", "--json")):
            with self.subTest(argv=argv):
                before = _records(project)
                round_before = _round_stamp(project)
                run = _watched(self, project, *argv)
                self._assert_worked(argv, run.proc)
                self.assertEqual(_touched_records(before, _records(project)), [],
                                 f"`nopekit {' '.join(argv)}` wrote a record")
                self.assertEqual(_round_stamp(project), round_before,
                                 f"`nopekit {' '.join(argv)}` wrote the round record")
                self.assertEqual(_unexplained(self, run), [])
        self.assertTrue(any(_transcript.ENTRY_PATH.fullmatch(p) for p in _tree(project)),
                        "no check wrote a verdict entry: the property held vacuously")

    # -- model trace (architecture phase 3b) ---------------------------------- #
    def test_model_trace_writes_only_new_whole_trace_files(self):
        """`model trace` writes no record and no round record: only new, sealed
        trace and amber files, and what git ignores (its scratch, its lock); a
        second run writes neither."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        for argv, wrote in ((("model", "trace", "--workers", "2"), True),
                            (("model", "trace", "--workers", "2"), False)):
            with self.subTest(argv=argv, wrote=wrote):
                before = _records(project)
                round_before = _round_stamp(project)
                run = _watched(self, project, *argv)
                self._assert_worked(argv, run.proc, (0,))
                self.assertEqual(_touched_records(before, _records(project)), [])
                self.assertEqual(_round_stamp(project), round_before)
                traced = [p for _i, op, p in _touches(run) if _TRACE_FILE.fullmatch(p)]
                self.assertEqual(bool(traced), wrote, traced)
                self.assertEqual(_unexplained(self, run, trace_files=True), [])
                self.assertEqual(bool(_unexplained(self, run)), wrote,
                                 "without the licence a trace write is named")

    def test_a_rewritten_or_unsealed_trace_file_is_named(self):
        """The licence's planted violators: a trace file that existed before the
        run, and one whose seal does not verify."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        path = ".nopekit/trace/0123456789abcdef.json"
        events = [["write", path]]
        for before, after in (({path: b"{}"}, {path: b"{}\n"}), ({}, {path: b'{"self": "x"}'})):
            with self.subTest(before=before):
                run = _Run(None, {**_tree(project), **before}, {**_tree(project), **after},
                           events)
                self.assertEqual(_unexplained(self, run, trace_files=True),
                                 [f"write {path} (event 0): not ignored when it was written, "
                                  f"and not a new verdict entry"])

    # -- round (architecture phase 3a) ---------------------------------------- #
    def test_round_writes_what_check_writes_and_its_round_record(self):
        """`round` writes what `check` writes and, when what it holds moved, the
        round record of the state after the run — once, those bytes exactly —
        and no record. A second round, with nothing moved, writes no round
        record at all."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        path = os.path.join(project, "claims", "C1.json")
        data = json.loads(_read_bytes(path))
        data["rationale"] = "edited by hand before the round"
        _write(path, json.dumps(data, indent=3))
        for n in (1, 2):
            with self.subTest(round_run=n):
                before = _records(project)
                previous = (_round_stamp(project) or (None,))[0]
                run = _watched(self, project, "round")
                self._assert_worked(("round",), run.proc, (0,))
                self.assertEqual(_touched_records(before, _records(project)), [],
                                 "`nopekit round` wrote a record")
                after = round_record_after(project, previous)
                if n == 1:
                    self.assertNotEqual(run.after.get(rounds.ROUND_REL),
                                        run.before.get(rounds.ROUND_REL),
                                        "the first round wrote no round record: vacuous")
                else:
                    self.assertFalse([e for e in run.events
                                      if rounds.ROUND_REL in [p for p in e[1:] if p]],
                                     "a round with nothing moved touched the round record")
                self.assertEqual(_unexplained(self, run, round_record=after), [])

    def test_round_with_a_site_writes_no_record(self):
        """With a site, `round` also writes what `site build` writes — and still
        no record (`site init` and `site build` are rows of `_NON_SHIM`)."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        self.assertEqual(_env.nopekit(["site", "init"], cwd=project).returncode, 0)
        before = _records(project)
        proc = _env.nopekit(["round"], cwd=project, identity=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Site built", proc.stdout)
        self.assertEqual(_touched_records(before, _records(project)), [])

    def test_check_on_a_legacy_project_writes_only_the_migration(self):
        """The first `check` migrates: the records it writes are exactly the plan's,
        byte for byte, the legacy ledger is kept under its new name, and every other
        path is ignored when written, a new entry, or a block written once. The
        second writes no record and no block. Under the bare legacy template too,
        where `cache/` and `obs/` are ignored only once the block lands — so a
        sweep that wrote there before the migration would be caught."""
        for label, template in (("the bracket's ignore file", False),
                                ("the legacy init template", True)):
            with self.subTest(fixture=label):
                project = _legacy_bracket(os.path.join(self.tmp(), "legacy"), template=template)
                plan, carve_out = _migration(project)
                self.assertTrue(plan.files)
                legacy = _read_bytes(os.path.join(project, *_LEGACY_REL.split("/")))
                before = _records(project)

                first = _watched(self, project, "check")
                self._assert_worked(("check",), first.proc)
                self.assertFalse(store.is_legacy(project), "the first check did not migrate")
                self.assertEqual(_unexplained(self, first, blocks=True, carve_out=carve_out), [])
                after = _records(project)
                self.assertEqual(
                    set(_touched_records(before, after)),
                    set(plan.files) | {_LEGACY_REL, _KEPT_REL},
                    "the first check wrote a record beyond the migration's own")
                for rel, data in plan.files.items():
                    self.assertEqual(after[rel][0], data, f"{rel} is not the plan's bytes")
                self.assertEqual(after[_KEPT_REL][0], legacy, "the legacy ledger was not kept")
                blocks = [p for i, op, p in _touches(first)
                          if p.rsplit("/", 1)[-1] in _GIT_RULE_FILES]
                self.assertTrue(blocks, "the migration wrote no ignore block")

                second = _watched(self, project, "check")
                self._assert_worked(("check",), second.proc)
                self.assertEqual(_touched_records(after, _records(project)), [])
                self.assertEqual(_unexplained(self, second), [],
                                 "the second check wrote what git would track — or a "
                                 "block the first one already wrote")

    def test_round_on_a_legacy_project_writes_only_the_migration(self):
        """`round` migrates a legacy project as `check` does (invariant 8's
        carve-out names it): the records it writes are exactly the plan's, byte
        for byte, the legacy ledger is kept, and every other path is ignored
        when written, a new entry, a block written once, or the round record of
        the state after the run. What slipped through (review of phase 3a):
        every round test ran on a migrated project."""
        project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
        plan, carve_out = _migration(project)
        self.assertTrue(plan.files)
        legacy = _read_bytes(os.path.join(project, *_LEGACY_REL.split("/")))
        before = _records(project)
        previous = (_round_stamp(project) or (None,))[0]
        run = _watched(self, project, "round")
        self._assert_worked(("round",), run.proc, (0,))
        self.assertFalse(store.is_legacy(project), "round did not migrate")
        after = _records(project)
        self.assertEqual(set(_touched_records(before, after)),
                         set(plan.files) | {_LEGACY_REL, _KEPT_REL},
                         "round wrote a record beyond the migration's own")
        for rel, data in plan.files.items():
            self.assertEqual(after[rel][0], data, f"{rel} is not the plan's bytes")
        self.assertEqual(after[_KEPT_REL][0], legacy, "the legacy ledger was not kept")
        self.assertEqual(_unexplained(self, run, blocks=True, carve_out=carve_out,
                                      round_record=round_record_after(project, previous)),
                         [])
        self.assertIsNotNone(_round_stamp(project), "round wrote no round record: vacuous")

    # -- the shims on a legacy project --------------------------------------- #
    def test_a_shim_on_a_legacy_project_writes_the_migration_and_its_record(self):
        """Each shim migrates first, then writes the one record it was asked for:
        nothing else it writes is a record, and nothing else would be tracked."""
        outside = self.tmp()
        for argv, named in _shims(outside):
            with self.subTest(shim=argv[0]):
                project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
                plan, carve_out = _migration(project)
                before = _records(project)
                run = _watched(self, project, *argv)
                self._assert_worked(argv, run.proc, (0,))
                asked = _asked(named, run.proc)
                touched = set(_touched_records(before, _records(project)))
                self.assertTrue(asked <= touched, f"the shim did not write {asked}")
                self.assertEqual(
                    touched - asked - set(plan.files), {_LEGACY_REL, _KEPT_REL},
                    f"`nopekit {argv[0]}` wrote a record it was not asked to")
                licensed = carve_out | {("write", rel) for rel in asked}
                self.assertEqual(_unexplained(self, run, blocks=True, carve_out=licensed), [])

    # -- the checker refuses ------------------------------------------------- #
    def test_the_property_refuses_what_it_forbids(self):
        """V: each rule of `_unexplained` and `_records`, broken on a real run.

        A shim's record, written with no licence, is the one thing named. A cache
        file moved to before the migration's block is caught; the same file after
        the block is not. An existing verdict entry rewritten is not a new one. A
        block written twice is refused. A record saved back with equal bytes is a
        write."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        run = _watched(self, project, "decide", "--title", "Keep PETG", "--summary", "s")
        self._assert_worked(("decide",), run.proc, (0,))
        found = _unexplained(self, run)
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("write decisions/keep-petg.json "), found)

        legacy = _legacy_bracket(os.path.join(self.tmp(), "legacy"), template=True)
        _plan, carve_out = _migration(legacy)
        first = _watched(self, legacy, "check")
        self.assertEqual(_unexplained(self, first, blocks=True, carve_out=carve_out), [])
        last = ".nopekit/cache/last_check.json"
        self.assertIn(last, first.after, "the legacy check wrote no last_check.json")
        moved = first._replace(events=[["write", last]] + first.events)
        self.assertEqual([p for p in _unexplained(self, moved, blocks=True, carve_out=carve_out)
                          if last in p],
                         [f"write {last} (event 0): not ignored when it was written, and not "
                          f"a new verdict entry"],
                         "a write before the block landed was read as ignored — or the same "
                         "file written after it was not")

        second = _watched(self, legacy, "check")
        entry = next(p for p in second.after if _transcript.ENTRY_PATH.fullmatch(p))
        rewritten = second._replace(events=second.events + [["write", entry]])
        self.assertTrue(any(p.startswith(f"write {entry} ") for p in _unexplained(self, rewritten)),
                        "an existing verdict entry rewritten passed as a new one")
        twice = first._replace(events=first.events + [["write", ".gitignore"]])
        self.assertTrue(any(p.startswith(".gitignore: written 2 times")
                            for p in _unexplained(self, twice, blocks=True, carve_out=carve_out)))

        # Architecture phase 3a: the round record, written by a check, rewritten
        # with the bytes it held, or written with bytes other than the state's.
        rel = rounds.ROUND_REL
        by_check = second._replace(events=second.events + [["write", rel]],
                                   after=dict(second.after, **{rel: b"{}\n"}))
        self.assertTrue(any(p.startswith(f"write {rel} ") for p in _unexplained(self, by_check)),
                        "a check that wrote the round record passed")
        held = second.after.get(rel, b"")
        same = second._replace(events=second.events + [["write", rel]],
                               before=dict(second.before, **{rel: held}),
                               after=dict(second.after, **{rel: held}))
        self.assertTrue(any(p.startswith(f"write {rel} ")
                            for p in _unexplained(self, same, round_record=held)),
                        "a round that rewrote the bytes it held passed")
        other = same._replace(after=dict(same.after, **{rel: held + b" "}))
        self.assertTrue(any(p.startswith(f"write {rel} ")
                            for p in _unexplained(self, other, round_record=held)),
                        "a round that wrote other bytes than the state's record passed")
        self.assertEqual(_unexplained(self, other, round_record=held + b" "), [],
                         "the licensed write itself was refused")

        before = _records(project)
        path = os.path.join(project, *_HAND_FORMATTED.split("/"))
        _write(path + ".saved", before[_HAND_FORMATTED][0])
        os.replace(path + ".saved", path)                  # an atomic save of the same bytes
        self.assertEqual(_read_bytes(path), before[_HAND_FORMATTED][0])
        self.assertEqual(_touched_records(before, _records(project)), [_HAND_FORMATTED],
                         "a record saved back with equal bytes was not seen")


# --------------------------------------------------------------------------- #
# every reader of a legacy project plans the migration `check` will carry out
# --------------------------------------------------------------------------- #
#: The commands a person runs on a legacy project before its first `check`. Each
#: reads the legacy ledger migrated in memory and writes nothing; `check
#: --no-record` is the same plan through `check`'s own path, `doctor` through its
#: own row. `why` is added per test with the parameter the test is about.
_LEGACY_READERS: tuple[tuple[str, ...], ...] = (
    ("status",), ("report",), ("doctor",), ("model",), ("claim", "list"),
    ("inputs",), ("ask",), ("gate", "list"), ("packs", "list"), ("site", "status"),
    ("check", "--no-record"),
)

#: The two model fields a case-only pair is made of, each with the docstring the
#: model states it with — the words the legacy parameter sync copied into the
#: legacy record's `rationale` — and the value.
_CASE_PAIR = (("D", 12.0, "mm, boss outer diameter: a washer seats on it."),
              ("d", 5.0, "mm, boss bore: an M4 clearance hole."))

#: A child that runs `nopekit <argv>` and dies the instant the command renames
#: its temp file onto `sys.argv[2]` (a root-relative path) — `os._exit`: no
#: `finally`, no lock release, no cleanup, as a SIGKILL or a power cut leaves it.
#: That file is never written; every write before it is.
_KILL_DRIVER = r"""
import os, sys

root, target, argv = os.path.realpath(sys.argv[1]), sys.argv[2], sys.argv[3:]
want = os.path.join(root, *target.split("/"))


def hook(event, args):
    if event == "os.rename":
        try:
            dst = os.path.realpath(os.path.abspath(os.fsdecode(args[1])))
        except (TypeError, ValueError):
            return
        if dst == want:
            os._exit(137)


sys.addaudithook(hook)
from nopekit import cli
sys.exit(cli.main(argv))
"""


def _case_pair_bracket(dest: str, *, stated: bool) -> str:
    """The legacy bracket with two model fields whose names differ only in case,
    `D` and `d`, and the legacy records the old parameter sync wrote for them.

    ``stated``: the model states each one's rationale (a docstring), and the
    legacy record holds that same text — what the sync copied — so the params
    rule leaves neither with anything to hold: no file, nothing to collide.
    Without it the model is silent and the legacy record's rationale is a
    person's, which the rule keeps: `params/D.json` beside `params/d.json`, one
    file on a case-insensitive filesystem, and every command must refuse it."""
    project = _projects.bracket_copy(dest)
    model = os.path.join(project, "model", "bracket.py")
    with open(model, encoding="utf-8") as fh:
        text = fh.read()
    anchor = "    thickness: float = 7.0\n"
    if anchor not in text:
        raise AssertionError(f"model/bracket.py no longer holds {anchor!r}: move the anchor")
    fields = "".join(f"    {name}: float = {value}\n"
                     + (f'    """{why}"""\n' if stated else "") + "\n"
                     for name, value, why in _CASE_PAIR)
    _write(model, text.replace(anchor, fields + anchor, 1))
    ledger = os.path.join(project, ".nopekit", "ledger.json")
    with open(ledger, encoding="utf-8") as fh:
        data = json.load(fh)
    data["params"] += [{"changed_in": "", "derived_from": [], "gates": [], "grounded_by": [],
                        "name": name, "rationale": why, "rejected": [], "source": "",
                        "tags": [], "units": "", "value": value}
                       for name, value, why in _CASE_PAIR]
    _write(ledger, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return project


def unmatched_migration_readers(source: str) -> list[str]:
    """``<function>:<line>`` for every way ``source`` reaches `store.load` or
    `store.migrate_legacy` other than a call passing `model_prose=` the reader
    `check` migrates with (`static_param_prose`, by any module path): a call
    without it, a bare reference (`f = store.load`), `getattr(store, "load")`,
    and either name imported from the store module under any name."""
    tree = ast.parse(source)
    owner: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                owner.setdefault(id(node), fn.name)
    store_names = {"store"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (None, "nopekit"):
            store_names |= {a.asname or a.name for a in node.names if a.name == "store"}
        elif isinstance(node, ast.Import):
            store_names |= {a.asname for a in node.names
                            if a.name == "nopekit.store" and a.asname}
    readers = ("load", "migrate_legacy")

    def the_reader(value: ast.AST) -> bool:
        return ((isinstance(value, ast.Attribute) and value.attr == "static_param_prose")
                or (isinstance(value, ast.Name) and value.id == "static_param_prose"))

    judged: set[int] = set()
    found: list[str] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in readers and isinstance(node.func.value, ast.Name)
                and node.func.value.id in store_names):
            judged.add(id(node.func))
            if not any(k.arg == "model_prose" and the_reader(k.value) for k in node.keywords):
                found.append(f"{owner.get(id(node), '<module>')}:{node.lineno}")
    for node in ast.walk(tree):
        where = f"{owner.get(id(node), '<module>')}:{getattr(node, 'lineno', 0)}"
        if (isinstance(node, ast.Attribute) and node.attr in readers
                and isinstance(node.value, ast.Name) and node.value.id in store_names
                and id(node) not in judged):
            found.append(where)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "getattr" and len(node.args) >= 2
              and isinstance(node.args[0], ast.Name) and node.args[0].id in store_names
              and isinstance(node.args[1], ast.Constant) and node.args[1].value in readers):
            found.append(where)
        elif (isinstance(node, ast.ImportFrom)
              and (node.module or "").split(".")[-1] == "store"
              and any(a.name in readers for a in node.names)):
            found.append(where)
    return sorted(set(found), key=lambda s: (int(s.rsplit(":", 1)[1]), s))


class EveryReaderMigratesAsCheckDoes(_env.EnvCase):
    """A legacy project is read through its migration planned in memory, and
    that plan depends on what the model states (the params rule). Every reader
    must plan it with the reader `check` migrates with, or a read command and
    `check` disagree about the same bytes.

    What slipped through: `store.load` planned the migration with no
    `model_prose` — lossless, every param keeping its rationale — while `check`
    and `doctor`'s records row planned it with `modelio.static_param_prose`. So
    on a legacy project whose model states `D` and `d`, every read command
    refused ("params/D.json and params/d.json would name ids that differ only in
    case … rename one") while `check` migrated it cleanly and wrote neither
    file; and after a migration killed half way, every read command blamed a
    `params/thickness.json` that was byte for byte what `check` would write
    ("differs from what .nopekit/ledger.json migrates to … Move those files
    aside"), while `check` completed it. Both remedies were false, and a person
    who followed the first renamed a model field for nothing."""

    def _reads(self, project: str, why: str, *, false_remedy: str) -> None:
        """Every reader works on the legacy ``project``, says nothing of
        ``false_remedy``, and leaves it legacy."""
        for argv in _LEGACY_READERS + (("why", why),):
            with self.subTest(argv=argv):
                proc = _env.nopekit(list(argv), cwd=project)
                said = proc.stdout + proc.stderr
                self.assertIn(proc.returncode, (0, 1),
                              f"`nopekit {' '.join(argv)}` refused a project `check` "
                              f"migrates:\n{said}")
                self.assertNotIn("Traceback", proc.stderr)
                self.assertNotIn(false_remedy, said,
                                 f"`nopekit {' '.join(argv)}` named a refusal `check` "
                                 f"does not make")
                self.assertNotIn("[FAIL] records", proc.stdout)
                self.assertTrue(store.is_legacy(project),
                                f"`nopekit {' '.join(argv)}` migrated a project it was reading")

    def _check_completes(self, project: str, plan: store.MigrationPlan) -> None:
        proc = _env.nopekit(["check"], cwd=project)
        self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse(store.is_legacy(project), "check did not migrate")
        for rel, data in plan.files.items():
            self.assertEqual(_read_bytes(os.path.join(project, *rel.split("/"))), data, rel)

    def test_a_case_pair_the_model_states_reads_as_check_migrates_it(self):
        """V: the review's repro (``ir2/case.py``). The model states `D` and `d`,
        so the migration writes neither: every read command must read the project
        — never refuse it with "rename one" — and `check` then migrates it."""
        project = _case_pair_bracket(os.path.join(self.tmp(), "case"), stated=True)
        plan = store.migrate_legacy(project, apply=False, when="",
                                    model_prose=modelio.static_param_prose)
        self.assertFalse([rel for rel in plan.files if rel.startswith("params/")],
                         "the fixture no longer exercises the params rule: a case pair the "
                         "model states must write no param file")
        self._reads(project, "D", false_remedy="differ only in case")
        why = _env.nopekit(["why", "D"], cwd=project)
        self.assertIn(_CASE_PAIR[0][2], why.stdout, "why D lost the rationale the model states")
        self._check_completes(project, plan)

    def test_a_case_pair_only_the_ledger_holds_is_refused_by_every_command(self):
        """V: the other direction, so the one above cannot pass by never refusing.
        The model is silent on `D` and `d`, so both records keep their rationale
        and would be one file on a case-insensitive filesystem: `check` refuses,
        and every reader refuses with the same words, and nothing is written."""
        project = _case_pair_bracket(os.path.join(self.tmp(), "case"), stated=False)
        before = _tree(project)
        for argv in _LEGACY_READERS + (("why", "D"), ("check",)):
            with self.subTest(argv=argv):
                proc = _env.nopekit(list(argv), cwd=project)
                said = proc.stdout + proc.stderr
                self.assertIn(proc.returncode, (1,) if argv == ("doctor",) else (2,), said)
                self.assertIn("params/D.json and params/d.json", said)
                self.assertIn("differ only in case", said)
                self.assertNotIn("Traceback", proc.stderr)
        self.assertTrue(store.is_legacy(project))
        self.assertEqual(
            {rel: data for rel, data in _tree(project).items()
             if not rel.startswith((".nopekit/cache/", ".nopekit/obs/", ".nopekit/out/"))},
            {rel: data for rel, data in before.items()
             if not rel.startswith((".nopekit/cache/", ".nopekit/obs/", ".nopekit/out/"))},
            "a refused migration wrote something")

    def test_a_check_killed_mid_migration_reads_as_its_plan_and_completes(self):
        """V: the review's repro (``ir2/crash.py 12``), through the CLI a person
        runs. `check` on the enriched legacy bracket — which has a
        `params/thickness.json` to write — is killed at the rename of one file:
        the first result (every claim, decision, input, need and param record on
        disk) and the commit marker (every record on disk, no `project.json`).
        Every read command must read the half-migrated project as its plan —
        never blame a record `check` itself wrote — and the next `check` must
        complete it, byte for byte."""
        for target in ("results/C5.json", _PROJECT_REL):
            with self.subTest(killed_at=target):
                project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
                plan = store.migrate_legacy(project, apply=False, when="",
                                            model_prose=modelio.static_param_prose)
                self.assertIn("params/thickness.json", plan.files,
                              "the fixture no longer writes a param record, so the plan "
                              "difference this repro turns on cannot be seen")
                self.assertIn(target, plan.files)
                killed = _env.run([sys.executable, "-c", _KILL_DRIVER, project, target,
                                   "check"], cwd=project)
                self.assertEqual(killed.returncode, 137, killed.stdout + killed.stderr)
                self.assertTrue(store.is_legacy(project), "the killed check committed")
                self.assertFalse(os.path.exists(os.path.join(project, *target.split("/"))))
                self.assertTrue(os.path.isfile(os.path.join(project, "params",
                                                            "thickness.json")),
                                "the kill came before the param record: nothing to blame")
                self._reads(project, "thickness", false_remedy="has not finished migrating")
                self._check_completes(project, plan)

    def test_every_spine_reader_passes_the_reader_check_migrates_with(self):
        """Every `store.load` and `store.migrate_legacy` in a spine module passes
        `model_prose=` `static_param_prose`: a reader added without it plans a
        different migration from `check`'s, which is this class's repro."""
        spine = os.path.join(_env.SRC, "nopekit")
        found: dict[str, list[str]] = {}
        calls = 0
        for name in sorted(os.listdir(spine)):
            if not name.endswith(".py") or name == "store.py":
                continue
            with open(os.path.join(spine, name), encoding="utf-8") as fh:
                source = fh.read()
            calls += source.count("store.load(") + source.count("store.migrate_legacy(")
            bad = unmatched_migration_readers(source)
            if bad:
                found[name] = bad
        self.assertTrue(calls, "no spine module reads a project: the rule held vacuously")
        self.assertEqual(found, {}, "a reader plans a different migration from check's")

    def test_the_rule_catches_a_planted_reader(self):
        """V: each spelling of a reader without `check`'s `model_prose` is found; a
        call passing it, by any module path, is not."""
        planted = {
            "no model_prose": ("def cmd(root):\n    return store.load(root)\n", ["cmd:2"]),
            "model_prose=None": ("def cmd(root):\n    return store.migrate_legacy(\n"
                                 "        root, apply=False, when='', model_prose=None)\n",
                                 ["cmd:2"]),
            "another reader": ("def cmd(root):\n    return store.load(root, model_prose=f)\n",
                               ["cmd:2"]),
            "a reference": ("def cmd(root):\n    read = store.load\n    return read(root)\n",
                            ["cmd:2"]),
            "getattr": ("def cmd(root):\n    return getattr(store, 'load')(root)\n", ["cmd:2"]),
            "imported": ("from .store import migrate_legacy as plan\n"
                         "def cmd(root):\n    return plan(root)\n", ["<module>:1"]),
            "an alias of the module": ("from . import store as st\n"
                                       "def cmd(root):\n    return st.load(root)\n", ["cmd:3"]),
        }
        for label, (source, want) in planted.items():
            with self.subTest(label):
                self.assertEqual(unmatched_migration_readers(textwrap.dedent(source)), want)
        clean = ("def cmd(root):\n"
                 "    a = store.load(root, model_prose=modelio.static_param_prose)\n"
                 "    b = store.migrate_legacy(root, apply=False, when='',\n"
                 "                             model_prose=static_param_prose)\n"
                 "    return json.load(root), self.load()\n")
        self.assertEqual(unmatched_migration_readers(clean), [])


# --------------------------------------------------------------------------- #
# evidence never sits where a record goes
# --------------------------------------------------------------------------- #
#: A bench log as a person drops it into `inputs/`: JSON, and not an input record.
_LOADS = b'{"load_n": [3.0, 3.1, 2.9]}\n'

#: Scratch the CLI writes under `.nopekit/` on any command; a refusal may leave it.
_SCRATCH = (".nopekit/cache/", ".nopekit/obs/", ".nopekit/out/")


def _kept(tree: dict[str, bytes]) -> dict[str, bytes]:
    return {rel: data for rel, data in tree.items() if not rel.startswith(_SCRATCH)}


def _input_records(project: str) -> list[str]:
    return sorted(name for name in os.listdir(os.path.join(project, "inputs"))
                  if name.endswith(".json"))


def _legacy_with_loose_evidence(dest: str, name: str, aid: str) -> str:
    """The legacy bracket plus one input the 1e09113 spine ingested IN PLACE at
    `inputs/<name>` — its `ingest` never copied a file already inside the
    project — so the legacy ledger names input ``aid`` with that path, and the
    bytes sit at the top of `inputs/`, where the records layout reads records.
    Written in the legacy file's own shape, by hand (`_enrich`'s reason)."""
    project = _projects.bracket_copy(dest)
    _write(os.path.join(project, "inputs", name), _LOADS)
    path = os.path.join(project, ".nopekit", "ledger.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    data["inputs"].append({
        "id": aid, "path": f"inputs/{name}", "url": "", "kind": "data",
        "description": "bench loads", "sha256": hashlib.sha256(_LOADS).hexdigest(),
        "bytes": len(_LOADS), "added": "2026-09-20T00:00:00Z", "licence": "", "note": "",
        "extractions": []})
    _write(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return project


class EvidenceNeverSitsWhereARecordGoes(_env.EnvCase):
    """Every top-level `<record dir>/*.json` is read as a record, so bytes filed
    there are never evidence — not in a legacy ledger's plan, not in a record's
    `path`, not in what `ingest` records.

    What slipped through: the 1e09113 `ingest` recorded a file already inside the
    project in place, so a bench log dropped at `inputs/loads.json` became input
    `loads` with path `inputs/loads.json` — the file its record goes in now. The
    migration refused every command with "inputs/loads.json differs from what
    .nopekit/ledger.json migrates to … Move those files aside", about a file it
    had planned itself, and its remedy made it worse: with the bytes moved aside,
    `check` wrote a record naming ITSELF as its evidence, read DRIFT forever, and
    re-ingesting it would pin the record's own bytes. The `Bench Loads.json`
    variant was refused as "not in .nopekit/ledger.json" — it is, as input
    `bench-loads`'s bytes — and its hint (into a bucket, then `nopekit ingest`)
    left a record naming bytes that are not there: `ingest` found them by digest
    and handed the record back untouched."""

    def _refused(self, project: str, *needles: str) -> None:
        """Every command refuses ``project`` naming ``needles``, never with a
        remedy that does not work, and nothing is written."""
        before = _kept(_tree(project))
        for argv in (("status",), ("inputs",), ("check",)):
            with self.subTest(argv=argv):
                proc = _env.nopekit(list(argv), cwd=project)
                said = proc.stdout + proc.stderr
                self.assertEqual(proc.returncode, 2, said)
                self.assertNotIn("Traceback", proc.stderr)
                for needle in needles + ("nothing was written",):
                    self.assertIn(needle, said)
                for false_remedy in ("differs from what", "is not in .nopekit/ledger.json",
                                     "Move those files aside"):
                    self.assertNotIn(false_remedy, said)
        self.assertTrue(store.is_legacy(project), "a refused migration committed")
        self.assertEqual(_kept(_tree(project)), before, "a refused migration wrote something")

    def test_legacy_evidence_where_a_record_goes_is_refused_with_a_remedy_that_works(self):
        """V: the review's repro (``ir2/inputs_collide.sh``) and its `Bench Loads`
        variant. Each is refused, naming the input, where its bytes sit and where
        they go; the old remedy (move the bytes aside) is refused again rather
        than migrated into a record that names itself; the named remedy migrates
        to a record whose bytes are there and match their pin."""
        cases = (("loads.json", "loads", "its own record"),
                 ("Bench Loads.json", "bench-loads", "a record"))
        for name, aid, whose in cases:
            with self.subTest(name=name):
                project = _legacy_with_loose_evidence(
                    os.path.join(self.tmp(), "legacy"), name, aid)
                loose = os.path.join(project, "inputs", name)
                home = f"inputs/data/{name}"
                needles = (f"input '{aid}'", f"inputs/{name}", home, whose, '"path"')
                self._refused(project, *needles)

                aside = os.path.join(self.tmp(), name)
                os.replace(loose, aside)
                self._refused(project, *needles)
                self.assertFalse(os.path.exists(loose),
                                 "a record was written where the evidence was")

                os.makedirs(os.path.join(project, "inputs", "data"), exist_ok=True)
                os.replace(aside, os.path.join(project, *home.split("/")))
                path = os.path.join(project, ".nopekit", "ledger.json")
                _write(path, _read_bytes(path).decode("utf-8").replace(
                    f'"inputs/{name}"', json.dumps(home)))
                proc = _env.nopekit(["check"], cwd=project)
                self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
                self.assertFalse(store.is_legacy(project), "the named remedy did not migrate")
                record = json.loads(_read_bytes(os.path.join(project, "inputs",
                                                             f"{aid}.json")))
                self.assertEqual(record["path"], home)
                shown = _env.nopekit(["inputs", "--json"], cwd=project)
                row = {r["id"]: r for r in json.loads(shown.stdout)["inputs"]}[aid]
                self.assertEqual((row["exists"], row["drift"], row["sha256"]),
                                 (True, False, hashlib.sha256(_LOADS).hexdigest()))

    def test_a_foreign_file_where_a_record_goes_is_named_as_one(self):
        """A file where the plan puts a record, or in a record directory, that does
        not read as a record is no half-finished migration: it is named as a
        foreign file — and, where the plan writes there, as what it would
        collide with — not "differs from what the ledger migrates to". A
        record-shaped file keeps the half-migration words."""
        project = _legacy_bracket(os.path.join(self.tmp(), "legacy"))
        _write(os.path.join(project, "inputs", f"{_CALIPER_ID}.json"), _LOADS)
        _write(os.path.join(project, "inputs", "loads.json"), _LOADS)
        _write(os.path.join(project, "decisions", "extra.json"),
               '{"title": "Extra", "when": "2026-09-20T10:00:00Z"}\n')
        before = _tree(project)
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaises(NopekitError) as caught:
                store.migrate_legacy(project, apply=apply, when=_WHEN,
                                     model_prose=modelio.static_param_prose)
            said = str(caught.exception)
            self.assertIn(f"inputs/{_CALIPER_ID}.json does not read as an input record", said)
            self.assertIn(f"input '{_CALIPER_ID}''s record goes there", said)
            self.assertIn("inputs/loads.json does not read as an input record", said)
            self.assertIn("nopekit ingest", said)
            self.assertIn("decisions/extra.json is not in .nopekit/ledger.json", said)
            for wrong in (f"inputs/{_CALIPER_ID}.json differs",
                          "inputs/loads.json is not in"):
                self.assertNotIn(wrong, said)
        self.assertEqual(_tree(project), before, "a refused migration wrote something")

    def test_the_reader_refuses_an_input_whose_path_is_a_record(self):
        """A record whose `path` names a record file — its own, or another's — is
        refused: its "evidence" is a file `load` reads as a record, and its pin
        can only ever read as drift."""
        root = self.tmp()
        body = {"kind": "data", "sha256": hashlib.sha256(_LOADS).hexdigest()}
        for path in ("inputs/loads.json", "claims/C1.json", "./inputs/other.json",
                     "inputs\\other.json", "inputs/./other.json", "views/curve.json"):
            with self.subTest(path=path):
                target = _write(os.path.join(root, "inputs", "loads.json"),
                                json.dumps(dict(body, path=path)))
                with self.assertRaises(NopekitError) as caught:
                    store.read_record(target, "inputs")
                said = str(caught.exception)
                self.assertIn("inputs/loads.json", said)
                self.assertIn('"path"', said)
                self.assertIn("where a record goes", said)
        for path in ("inputs/data/loads.json", "inputs/loads.csv", "docs/loads.json",
                     "inputs/data/claims/C1.json", "/abs/elsewhere/loads.json"):
            with self.subTest(path=path):
                target = _write(os.path.join(root, "inputs", "loads.json"),
                                json.dumps(dict(body, path=path)))
                self.assertEqual(store.read_record(target, "inputs").path, path)

    def test_ingest_repoints_a_record_whose_bytes_moved(self):
        """V: the `Bench Loads` hint followed on a records project. The bytes a
        record pinned are gone from its `path` and ingested again from where
        they are now: the same record comes back pointing THERE — id and
        extractions kept, filed in the bucket of the record's kind when they come
        from outside — never the stale path, and never a second record."""
        outside = self.tmp()
        for where in ("inputs/measurements/caliper.txt", "outside"):
            with self.subTest(moved_to=where):
                project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
                old = os.path.join(project, "inputs", "data", "caliper.txt")
                src = (os.path.join(outside, "caliper.txt") if where == "outside"
                       else os.path.join(project, *where.split("/")))
                os.makedirs(os.path.dirname(src), exist_ok=True)
                os.replace(old, src)
                before = _input_records(project)
                proc = _env.nopekit(["ingest", src, "--json"], cwd=project)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                (artifact,) = json.loads(proc.stdout)["ingested"]
                self.assertEqual(artifact["id"], _CALIPER_ID)
                self.assertEqual(artifact["path"], "inputs/measurements/caliper.txt")
                self.assertEqual(_input_records(project), before,
                                 "ingest wrote a second record")
                record = json.loads(_read_bytes(os.path.join(project, "inputs",
                                                             f"{_CALIPER_ID}.json")))
                self.assertEqual(record["path"], "inputs/measurements/caliper.txt")
                self.assertEqual(len(record["extractions"]), 1)
                shown = _env.nopekit(["inputs", "--json"], cwd=project)
                row = {r["id"]: r for r in json.loads(shown.stdout)["inputs"]}[_CALIPER_ID]
                self.assertEqual((row["exists"], row["drift"]), (True, False))

    def test_ingest_keeps_a_record_whose_bytes_are_there(self):
        """The other side, so the one above cannot pass by re-pointing always: a
        copy of evidence whose recorded bytes are still in place is the same
        evidence, and the record keeps its path."""
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        record = os.path.join(project, "inputs", f"{_CALIPER_ID}.json")
        before = _read_bytes(record)
        copy_at = _write(os.path.join(project, "inputs", "measurements", "again.txt"),
                         _CALIPER)
        proc = _env.nopekit(["ingest", copy_at, "--json"], cwd=project)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        (artifact,) = json.loads(proc.stdout)["ingested"]
        self.assertEqual((artifact["id"], artifact["path"]),
                         (_CALIPER_ID, "inputs/data/caliper.txt"))
        self.assertEqual(_read_bytes(record), before)

    def test_ingest_refuses_bytes_where_a_record_goes(self):
        """`ingest` records a file inside the project in place, so a file sitting
        where a record goes would be recorded as evidence there: refused, naming
        where evidence goes, before any record is returned."""
        from nopekit import artifacts
        project = _migrated_bracket(os.path.join(self.tmp(), "migrated"))
        ledger = store.load(project, model_prose=modelio.static_param_prose)
        count = len(ledger.inputs)
        for rel in ("inputs/loads.json", "claims/notes.json"):
            with self.subTest(rel=rel):
                src = _write(os.path.join(project, *rel.split("/")), _LOADS)
                with self.assertRaises(NopekitError) as caught:
                    artifacts.ingest(project, ledger, src, when=_WHEN)
                self.assertIn(rel, str(caught.exception))
                self.assertIn("where a record goes", str(caught.exception))
                self.assertEqual(len(ledger.inputs), count)
                os.remove(src)


if __name__ == "__main__":
    unittest.main()



# --------------------------------------------------------------------------- #
# P2.5b — milestones and export records; REPORT.md an ignored output
# --------------------------------------------------------------------------- #
def _export_file(root: str, name: str, entries: list[dict]) -> str:
    path = os.path.join(root, "exports", f"{name}.json")
    chained, prev = [], ""
    for entry in entries:
        sealed = _sealed_export(entry, name, prev)
        chained.append(sealed)
        prev = sealed["digest"]
    _write(path, json.dumps({"exports": chained}, indent=2, ensure_ascii=False) + "\n")
    return path


class ABrokenExportRecordNamesARestoreThatWorks(_env.EnvCase):
    """Review of P2.5b (finding 19): a broken `exports/` seal advised `git
    checkout -- <file>` — HEAD alone, the advice P2.5a-R1 rejected for sealed
    files: on a committed tamper the checkout changed nothing and every command
    stayed refused, and on a file never committed "(it is tracked; …)" was
    false. The restore is the newest commit whose version verifies, every
    entry it would drop named — as `results/` has it."""

    def project(self, *, git: bool = True) -> str:
        return _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True, git=git)

    def refusal(self, root: str) -> str:
        with self.assertRaises(NopekitError) as caught:
            store.load(root)
        return str(caught.exception)

    def commit(self, root: str, message: str) -> str:
        for argv, identity in ((["add", "-A"], False), (["commit", "-q", "-m", message], True)):
            proc = _env.git(argv, cwd=root, identity=identity)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        return _env.git(["rev-parse", "HEAD"], cwd=root).stdout.strip()

    def tamper(self, path: str, index: int = 0) -> None:
        data = json.loads(_read_bytes(path))
        data["exports"][index]["who"] = "Someone Else <x@example.invalid>"
        _write(path, json.dumps(data, indent=2))

    def test_a_committed_tamper_names_the_commit_that_verifies(self):
        root = self.project()
        path = _export_file(root, "print-v1", [_EXPORT])
        good = self.commit(root, "an export")
        self.tamper(path)
        self.commit(root, "an edit")
        said = self.refusal(root)
        self.assertNotIn("restored: git checkout -- exports/print-v1.json", said)
        self.assertIn("changes nothing", said)
        self.assertIn(f"git checkout {good[:12]} -- exports/print-v1.json", said)
        proc = _env.git(["checkout", good[:12], "--", "exports/print-v1.json"], cwd=root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([e.who for e in store.load(root).exports], [_EXPORT["who"]])

    def test_what_the_restore_drops_is_named(self):
        root = self.project()
        path = _export_file(root, "print-v1", [_EXPORT])
        self.commit(root, "an export")
        _export_file(root, "print-v1", [_EXPORT, dict(_EXPORT, when="2026-10-05T10:00:00Z")])
        self.tamper(path, 0)
        said = self.refusal(root)
        self.assertIn("git checkout -- exports/print-v1.json", said)
        self.assertIn("exports[1]", said)
        self.assertIn("2026-10-05T10:00:00Z", said)
        self.assertIn("nopekit export print-v1", said)

    def test_a_file_never_committed_is_not_called_tracked(self):
        root = self.project(git=False)
        path = _export_file(root, "print-v1", [_EXPORT])
        self.tamper(path)
        said = self.refusal(root)
        self.assertNotIn("it is tracked", said)
        self.assertNotIn("git checkout -- exports/print-v1.json", said)
        self.assertIn("exports/print-v1.json", said)


class TheExportRecordIsSealedAndChained(_env.EnvCase):
    """(V-6, invariants 8 and 12) `exports/<milestone>.json` is sealed and
    chained like a results file, its milestone and its kind inside every seal:
    a hand edit, a removed entry, an entry copied to another milestone's file or
    into a results file — each refuses the file on every command, naming it, the
    entry and the restore. The one writer is `store.append_sealed`."""

    def project(self) -> str:
        return _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)

    def refusal(self, root: str) -> str:
        with self.assertRaises(NopekitError) as caught:
            store.load(root)
        return str(caught.exception)

    def test_two_exports_read(self):
        root = self.project()
        _export_file(root, "print-v1", [_EXPORT, dict(_EXPORT, when="2026-10-05T10:00:00Z")])
        ledger = store.load(root)
        found = getattr(ledger, "exports", None)
        if found is None:
            self.fail("Ledger.exports does not exist yet")
        self.assertEqual([e.when for e in found], ["2026-10-04T10:00:00Z",
                                                   "2026-10-05T10:00:00Z"])

    def test_each_tampering_is_refused(self):
        three = [_EXPORT, dict(_EXPORT, when="2026-10-05T10:00:00Z"),
                 dict(_EXPORT, when="2026-10-06T10:00:00Z")]
        with self.subTest("a hand-edited article hash"):
            root = self.project()
            path = _export_file(root, "print-v1", three[:2])
            data = json.loads(_read_bytes(path))
            data["exports"][1]["article"]["hash"] = "f" * 64
            _write(path, json.dumps(data, indent=2))
            said = self.refusal(root)
            # (Review of P2.5b, finding 19: the needle was "git checkout --
            # exports/print-v1.json" on a project no commit holds, advice that
            # restored nothing; the restore now says what git does hold.)
            for needle in ("exports/print-v1.json", "exports[1]",
                           "no commit holds exports/print-v1.json"):
                self.assertIn(needle, said)
        with self.subTest("the middle of three removed"):
            root = self.project()
            path = _export_file(root, "print-v1", three)
            data = json.loads(_read_bytes(path))
            del data["exports"][1]
            _write(path, json.dumps(data, indent=2))
            self.assertIn("exports/print-v1.json", self.refusal(root))
        with self.subTest("an entry copied into another milestone's file"):
            root = self.project()
            path = _export_file(root, "print-v1", three[:1])
            data = json.loads(_read_bytes(path))
            _write(os.path.join(root, "exports", "fit-check.json"),
                   json.dumps(data, indent=2))
            self.assertIn("exports/fit-check.json", self.refusal(root))
        with self.subTest("an export entry pasted into a results file"):
            root = self.project()
            path = _export_file(root, "print-v1", three[:1])
            entry = json.loads(_read_bytes(path))["exports"][0]
            _write(os.path.join(root, "results", "C5.json"),
                   json.dumps({"results": [entry]}, indent=2))
            self.assertIn("results/C5.json", self.refusal(root))

    def test_the_only_writer_is_append_sealed(self):
        """An AST scan: a function under `src/nopekit` that names `exports` and
        writes a file is `store.append_sealed`."""
        self.assertEqual(export_writers(), [])
        planted = {"rogue.py": "def save_export(root, data):\n"
                               "    atomic_write_text(os.path.join(root, 'exports', 'x.json'),"
                               " data)\n"}
        self.assertEqual(export_writers(planted), ["rogue.py:save_export"])

    def test_a_seal_without_the_milestone_is_caught(self):
        """Two guards against an entry copied to another milestone's file: its
        own `milestone` field, and the seal, which names the milestone. Planted:
        the field check gone — the seal still refuses the copy; and the seal
        form without the milestone too — then the copy verifies, so the seal's
        milestone is what holds once the field check is gone."""
        real = getattr(store, "_seal_form_for", None)
        if real is None:
            self.fail("store._seal_form_for does not exist yet")

        def no_milestone(kind, stem, list_name, entry):
            form = real(kind, stem, list_name, entry)
            form.pop("file", None)
            return form

        def copied(root):
            data = json.loads(_read_bytes(os.path.join(root, "exports", "print-v1.json")))
            _write(os.path.join(root, "exports", "fit-check.json"),
                   json.dumps(data, indent=2))

        root = self.project()
        store.append_sealed(root, "exports", "print-v1", "exports", dict(_EXPORT))
        copied(root)
        with mock.patch.object(store, "_export_milestone_problem", lambda item, stem: ""):
            self.assertIn("exports/fit-check.json", self.refusal(root))
        root = self.project()
        with mock.patch.object(store, "_seal_form_for", no_milestone), \
                mock.patch.object(store, "_export_milestone_problem", lambda item, stem: ""):
            store.append_sealed(root, "exports", "print-v1", "exports", dict(_EXPORT))
            copied(root)
            store.load(root)            # both guards planted away: the copy verifies


_WRITERS = frozenset({"atomic_write_text", "atomic_write_json", "_write_if_changed",
                      "_write_once", "write_bytes", "write_text"})


def export_writers(planted: dict[str, str] | None = None) -> list[str]:
    """``module:function`` for every function that mentions ``"exports"`` and
    calls a file writer, but ``store.append_sealed``."""
    sources = dict(planted or {})
    if planted is None:
        base = os.path.join(_env.REPO, "src", "nopekit")
        for name in sorted(os.listdir(base)):
            if name.endswith(".py"):
                with open(os.path.join(base, name), encoding="utf-8") as fh:
                    sources[name] = fh.read()
    hits = []
    for name, text in sources.items():
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.FunctionDef):
                continue
            names_exports = any(isinstance(n, ast.Constant) and n.value == "exports"
                                for n in ast.walk(node))
            writes = any(isinstance(n, ast.Call) and (
                getattr(n.func, "attr", None) in _WRITERS
                or getattr(n.func, "id", None) in _WRITERS) for n in ast.walk(node))
            if names_exports and writes and (name, node.name) != ("store.py", "append_sealed"):
                hits.append(f"{name}:{node.name}")
    return hits


class ReportIsAnIgnoredOutput(_env.EnvCase):
    """(V-12, D-14, S-41) `report --write` writes `REPORT.md` at the project root,
    an output git ignores — never `docs/readiness.md`, which drifted from its
    ledger while tracked. A project migrated before P2.5b gains the ignore lines
    on its next `report --write`, inside the marked block only."""

    #: The root block a project migrated before P2.5b carries (ecaad99's).
    ECAAD99_BLOCK = ("# nopekit:begin\n"
                     "# Written by nopekit: bytecode from importing model/, gates/ and "
                     "selftest/.\n__pycache__/\n*.py[cod]\n# nopekit:end\n")

    def test_the_bracket_tracks_no_report(self):
        proc = _env.git(["ls-files", "examples/bracket"], cwd=_env.REPO)
        listed = proc.stdout.splitlines()
        self.assertFalse([p for p in listed if p.endswith(("/REPORT.md", "docs/readiness.md"))],
                         listed)

    def project(self) -> str:
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        _write(os.path.join(root, ".gitignore"), self.ECAAD99_BLOCK + "\n# mine\nscratch/\n")
        _projects._commit_all(root, "a project migrated before P2.5b")
        return root

    def porcelain(self, root: str) -> list[str]:
        return _env.git(["status", "--porcelain"], cwd=root).stdout.splitlines()

    def test_report_write_writes_an_ignored_report(self):
        root = self.project()
        proc = _env.nopekit(["report", "--write"], cwd=root)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(root, "REPORT.md")))
        self.assertFalse(os.path.exists(os.path.join(root, "docs", "readiness.md")))
        self.assertEqual(self.porcelain(root), [" M .gitignore"])
        text = _read_bytes(os.path.join(root, ".gitignore")).decode("utf-8")
        block = text.split("# nopekit:end", 1)[0]
        for line in ("/REPORT.md", "/out/"):
            self.assertIn(line, block.splitlines())
        self.assertIn("scratch/", text.split("# nopekit:end", 1)[1])
        before = _read_bytes(os.path.join(root, ".gitignore"))
        _env.nopekit(["report", "--write"], cwd=root)
        self.assertEqual(_read_bytes(os.path.join(root, ".gitignore")), before)

    def test_the_planted_writers_are_caught(self):
        """Planted: `write_report` to the old path; `report --write` that skips
        the ignore lines."""
        from nopekit import cli as cli_mod
        from nopekit import report as report_mod
        root = self.project()
        real = report_mod.write_report

        def old_path(root_, *args, **kwargs):
            path = real(root_, *args, **kwargs)
            target = os.path.join(root_, "docs", "readiness.md")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(path, target)
            return target

        with mock.patch.object(report_mod, "write_report", old_path), \
                contextlib.redirect_stdout(io.StringIO()):
            cli_mod.main(["report", "--write", "-C", root])
        self.assertTrue(os.path.exists(os.path.join(root, "docs", "readiness.md")),
                        "the planted old path wrote nothing to catch")
        self.assertFalse(os.path.isfile(os.path.join(root, "REPORT.md")))
        root = self.project()
        with mock.patch.object(store, "ensure_ignore_blocks", lambda root_: []), \
                contextlib.redirect_stdout(io.StringIO()):
            cli_mod.main(["report", "--write", "-C", root])
        self.assertIn("?? REPORT.md", self.porcelain(root))


#: What the index and doctor say for `requirements/R1.json` beside
#: `claims/R1.json` (store.build_index and cli._doctor_requirement_rows).
COLLISION = ("requirements/R1.json: R1 is also a claim id (claims/R1.json) — rename one; "
             "why R1 would be a guess")


def collision_problems(root: str) -> list[str]:
    """Every channel that does not name a requirement id that is also a claim
    id in ``root`` (which holds R1 as both): the index's problems, doctor's
    `requirements` row (a FAIL), and `why R1`, which must be the claim's.
    In process: the index and doctor's row as `doctor` builds them."""
    from nopekit import cli, decisions
    out: list[str] = []
    if COLLISION not in store.build_index(root)["problems"]:
        out.append("index: no collision problem")
    results: list[dict] = []
    cli._doctor_requirement_rows(results, store.load(root))
    if ("FAIL", COLLISION) not in [(r["status"], r["detail"]) for r in results
                                   if r["check"] == "requirements"]:
        out.append(f"doctor: {results}")
    head = decisions.why(store.load(root), "R1").splitlines()[0]
    if not head.startswith("claim  R1  "):
        out.append(f"why: R1 reads {head!r}")
    return out


class RequirementsAreRecords(_env.EnvCase):
    """(invariant 8, architecture phase 1: SPEC decision 12) `requirements/<id>.json`
    is a record — the person's words — read strictly; a claim's pointers to
    requirements are read, never refused when one has no file; the index lists
    the requirements and names a dangling pointer; `agree` sees a hand edit; a
    legacy project keeps its requirements through the migration."""

    def write(self, stem: str, record: Any, kind: str = "requirements") -> str:
        root = self.tmp()
        path = os.path.join(root, kind, stem)
        _write(path, json.dumps(record, indent=2) if not isinstance(record, str) else record)
        return path

    def test_the_strict_reader(self):
        found = store.read_record(self.write("R1.json", {"statement": "It holds the pump",
                                                         "source": "interview"}),
                                  "requirements")
        self.assertEqual((found.id, found.statement, found.source),
                         ("R1", "It holds the pump", "interview"))
        refused = {
            "a stem that is no requirement id": ("Req1.json", {"statement": "s"},
                                                 "R and a number"),
            "a leading zero": ("R01.json", {"statement": "s"}, "R and a number"),
            "no words": ("R1.json", {"source": "interview"}, "the person's words"),
            "blank words": ("R1.json", {"statement": "  "}, "the person's words"),
            "words that are not text": ("R1.json", {"statement": 3}, "the person's words"),
            "a source that is not text": ("R1.json", {"statement": "s", "source": 1},
                                          '"source" must be text'),
            "a stored status": ("R1.json", {"statement": "s", "status": "pass"},
                                "claims.requirement_statuses"),
            "a claims list": ("R1.json", {"statement": "s", "claims": ["C1"]},
                              '"requirements" in claims/<id>.json'),
            "an unknown key, with its suggestion": ("R1.json", {"statment": "s"},
                                                    'did you mean "statement"'),
        }
        for name, (stem, record, needle) in refused.items():
            with self.subTest(name):
                with self.assertRaises(NopekitError) as caught:
                    store.read_record(self.write(stem, record), "requirements")
                self.assertIn(needle, str(caught.exception))
                self.assertIn("requirements/", str(caught.exception))
        with self.assertRaises(NopekitError) as caught:
            store.read_record(self.write("R2.json", {"statment": "s"}), "requirements")
        self.assertIn("move it into inputs/specs/", str(caught.exception))

    def test_a_claims_pointers(self):
        found = store.read_record(self.write("C1.json", {"statement": "s",
                                                         "requirements": ["R1", "R9"]},
                                             kind="claims"), "claims")
        self.assertEqual(found.requirements, ["R1", "R9"], "a missing target still reads")
        for record, needle in (({"statement": "s", "requirements": "R1"}, "must be a list"),
                               ({"statement": "s", "requirements": ["C1"]},
                                '"requirements"[0] "C1" is not a requirement id'),
                               ({"statement": "s", "requirements": ["R1", "R1"]},
                                "names R1 twice")):
            with self.subTest(needle):
                with self.assertRaises(NopekitError) as caught:
                    store.read_record(self.write("C1.json", record, kind="claims"), "claims")
                self.assertIn(needle, str(caught.exception))

    def test_the_index_lists_them_and_names_the_problems(self):
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        index = store.build_index(root)
        self.assertEqual([row["id"] for row in index["requirements"]], ["R1", "R2", "R3", "R4"])
        self.assertEqual(index["problems"], [])
        _write(os.path.join(root, "requirements", "C1.json"), '{"statement": "s"}\n')
        with self.assertRaises(NopekitError):
            store.build_index(root)
        os.remove(os.path.join(root, "requirements", "C1.json"))
        os.remove(os.path.join(root, "requirements", "R2.json"))
        self.assertIn("claims/C7.json: requirements names 'R2', which has no "
                      "requirements/R2.json", store.build_index(root)["problems"])
        store.write_index(root)
        self.assertEqual(store.agree(root), [])
        path = os.path.join(root, "requirements", "R1.json")
        _write(path, json.dumps({"statement": "It holds", "source": "interview"}))
        self.assertTrue(any(p.startswith("requirements.R1.statement")
                            for p in store.agree(root)), store.agree(root))
        store.write_index(root)
        self.assertEqual(store.agree(root), [])

    def test_a_legacy_project_keeps_its_requirements(self):
        project = _bracket(self)
        path = _write(os.path.join(project, "requirements", "R1.json"),
                      '{"statement": "It holds the pump"}\n')
        before = _read_bytes(path)
        plan = store.migrate_legacy(project, apply=False, when="")
        self.assertNotIn("requirements/R1.json", plan.files)
        store.migrate_legacy(project, apply=True, when="2026-09-28T00:00:00Z")
        self.assertEqual(_read_bytes(path), before)
        self.assertEqual([r.id for r in store.load(project).requirements], ["R1"])

    def test_a_requirement_id_that_is_a_claim_id_is_named(self):
        """(review of phase 1) `requirements/R1.json` beside `claims/R1.json`:
        the index names it, doctor's `requirements` row FAILs on it, and `why
        R1` is the claim's (exact claim id before exact requirement id) — and
        a planted index and doctor that leave the collision out are caught."""
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        record = json.loads(_read_bytes(os.path.join(root, "claims", "C4.json")))
        record.pop("requirements", None)
        _write(os.path.join(root, "claims", "R1.json"), json.dumps(record, indent=2))
        self.assertEqual(collision_problems(root), [])
        real = store.build_index

        def quiet_index(root_):
            index = real(root_)
            return dict(index, problems=[p for p in index["problems"]
                                         if "also a claim id" not in p])

        from nopekit import cli
        with mock.patch.object(store, "build_index", quiet_index), \
                mock.patch.object(cli, "_doctor_requirement_rows",
                                  lambda results, ledger: None):
            found = collision_problems(root)
        self.assertEqual([p.split(":", 1)[0] for p in found], ["index", "doctor"])

    def test_doctor_fails_on_a_dangling_pointer(self):
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        os.remove(os.path.join(root, "requirements", "R2.json"))
        proc = _env.nopekit(["doctor", "--json"], cwd=root)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        rows = [r for r in json.loads(proc.stdout)["checks"] if r["check"] == "requirements"]
        self.assertEqual([(r["status"], r["detail"]) for r in rows],
                         [("FAIL", "claims/C7.json names requirement R2, which has no "
                                   "requirements/R2.json")])


class GroupsAreRecords(_env.EnvCase):
    """(invariant 8, architecture phase 5: SPEC 17) `groups/<id>.json` is a
    record — a board, a zone or a station — read strictly; a member that names
    no record is read and named by the index, never refused; `agree` sees a hand
    edit; a legacy project keeps its groups through the migration; a gate never
    reads them."""

    def write(self, stem: str, record: Any) -> str:
        root = self.tmp()
        path = os.path.join(root, "groups", stem)
        _write(path, json.dumps(record, indent=2) if not isinstance(record, str) else record)
        return path

    def test_its_place(self):
        from nopekit import models
        self.assertEqual(store.RECORD_DIRS[-1], "groups")
        self.assertEqual(list(models.RECORD_KINDS)[-1], "groups")
        self.assertIn("groups", store._BEYOND_LEGACY)
        self.assertIn("groups/", store.INDEX_BANNER)

    def test_the_strict_reader(self):
        found = store.read_record(self.write("strength.json", {
            "kind": "board", "title": "Holds the pump", "line": "It holds.",
            "members": ["C1", "C2"], "order": 2}), "groups")
        self.assertEqual((found.id, found.kind, found.title, found.members, found.order),
                         ("strength", "board", "Holds the pump", ["C1", "C2"], 2))
        board = {"kind": "board", "title": "t", "members": ["C1"]}
        refused = {
            "an upper-case stem": ("Strength.json", board, "lower-case letters"),
            "a reserved stem": ("other.json", board, '"other" is reserved'),
            "an intro stem": ("intro.json", board, "site/content/intro.md"),
            # The two pages: the marketing page's story is prose like the intro,
            # so no group, of any kind, takes its name.
            "a story stem": ("story.json", board, "site/content/story.md"),
            "a story zone": ("story.json", {"kind": "zone", "title": "t", "members": ["arm"]},
                             '"story" is reserved'),
            "no kind": ("a.json", {"title": "t"}, '"kind" must be "board", "zone" or'),
            "a wrong kind": ("a.json", {**board, "kind": "lane"}, '"kind" must be'),
            "no title": ("a.json", {"kind": "board"}, '"title" must be text'),
            "a line that is not text": ("a.json", {**board, "line": 3}, '"line" must be text'),
            "members not a list": ("a.json", {**board, "members": "C1"}, '"members" must be'),
            "a member with a space": ("a.json", {"kind": "zone", "title": "t",
                                                 "members": ["arm length"]},
                                      '"members" must be'),
            "a board member that is no id": ("a.json", {**board, "members": ["C 1"]},
                                             '"members" must be'),
            "a repeated member": ("a.json", {**board, "members": ["C1", "C1"]},
                                  "names 'C1' twice"),
            "an order that is not whole": ("a.json", {**board, "order": 1.5},
                                           '"order" must be a whole number'),
            "a bool order": ("a.json", {**board, "order": True}, '"order" must be'),
            "a stored status": ("a.json", {**board, "status": "pass"}, "derived on every build"),
            "a position": ("a.json", {**board, "x": 10}, "never a position"),
            "an unknown key, with its suggestion": ("a.json", {**board, "titel": "t"},
                                                    'did you mean "title"'),
        }
        from nopekit import page as page_mod
        self.assertEqual(sorted(set(page_mod.PROSE_SUBJECTS) - set(store.RESERVED_GROUP_IDS)),
                         [], "a prose subject a group could take")
        for name, (stem, record, needle) in refused.items():
            with self.subTest(name):
                with self.assertRaises(NopekitError) as caught:
                    store.read_record(self.write(stem, record), "groups")
                self.assertIn(needle, str(caught.exception))
                self.assertIn("groups/", str(caught.exception))

    def test_the_index_lists_them_and_names_the_problems(self):
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        index = store.build_index(root)
        self.assertEqual([row["id"] for row in index["groups"]],
                         ["allowable", "arm", "bolts", "load", "outdoors", "printer", "prints",
                          "pump", "section", "strength"])
        self.assertEqual(index["problems"], [])
        _write(os.path.join(root, "groups", "second.json"),
               json.dumps({"kind": "board", "title": "t", "members": ["C1", "C9"]}))
        _write(os.path.join(root, "groups", "twice.json"),
               json.dumps({"kind": "zone", "title": "t", "members": ["load_n"]}))
        _write(os.path.join(root, "groups", "both.json"),
               json.dumps({"kind": "station", "title": "t", "members": ["width"]}))
        problems = store.build_index(root)["problems"]
        self.assertIn("groups/second.json: members names 'C9', which has no claims/C9.json",
                      problems)
        self.assertIn("claims/C1.json: C1 sits on 2 boards (groups/second.json, "
                      "groups/strength.json): a claim sits on at most one board; the map puts "
                      "it on second", problems)
        self.assertIn("groups/twice.json: 'load_n' is also in groups/load.json: a value sits in "
                      "at most one zone", problems)
        self.assertIn("groups/arm.json and groups/both.json: 'width' is in a zone and on a "
                      "station: a zone holds choices, a station derived values", problems)
        store.write_index(root)
        self.assertEqual(store.agree(root), [])
        _write(os.path.join(root, "groups", "pump.json"),
               json.dumps({"kind": "board", "title": "Quiet", "members": ["C7"], "order": 3}))
        self.assertTrue(any(p.startswith("groups") for p in store.agree(root)),
                        store.agree(root))

    def test_a_legacy_project_keeps_its_groups(self):
        project = _bracket(self)
        path = _write(os.path.join(project, "groups", "strength.json"),
                      '{"kind": "board", "title": "Holds", "members": ["C1"]}\n')
        before = _read_bytes(path)
        plan = store.migrate_legacy(project, apply=False, when="")
        self.assertNotIn("groups/strength.json", plan.files)
        store.migrate_legacy(project, apply=True, when="2026-09-28T00:00:00Z")
        self.assertEqual(_read_bytes(path), before)
        self.assertEqual([g.id for g in store.load(project).groups], ["strength"])

    def test_a_gate_never_reads_them(self):
        from nopekit import verdicts
        ledger = store.load(_projects.bracket_copy(os.path.join(self.tmp(), "b"),
                                                   migrated=True))
        self.assertTrue(ledger.groups)
        self.assertIn("groups", verdicts._LEDGER_HIDDEN)
        self.assertEqual(verdicts.LedgerView(ledger).groups, [])


class PreferencesAreRecords(_env.EnvCase):
    """(invariant 8, architecture phase 2: SPEC 14) `preferences/<decision>.json`
    is a record kind — last, beyond the legacy ledger — the index lists each
    file's entries as stored and names a file no decision holds, a return
    condition on no claim and a rejection's input that is no record; `agree`
    sees a new entry; a whole-ledger `save` never writes the kind."""

    def test_its_place(self):
        """Last when phase 2 added it; phase 5's `groups/` comes after it."""
        from nopekit import models
        self.assertEqual(store.RECORD_DIRS[-2:], ("preferences", "groups"))
        self.assertEqual(list(models.RECORD_KINDS)[-2:], ["preferences", "groups"])
        self.assertIn("preferences", store._BEYOND_LEGACY)
        self.assertIn("preferences/", store.INDEX_BANNER)

    def test_the_index_lists_them_and_names_the_problems(self):
        import _decisions
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        self.assertEqual(store.build_index(root)["preferences"], {})
        entry = store.append_sealed(root, "preferences", "print-in-petg", "preferences",
                                    _decisions.entry_for(root))
        self.assertTrue(any("preferences" in p for p in store.agree(root))
                        or not os.path.exists(store.ledger_path(root)), store.agree(root))
        store.write_index(root)
        self.assertEqual(store.agree(root), [])
        self.assertEqual(store.build_index(root)["preferences"], {"print-in-petg": [entry]})
        store.append_sealed(root, "preferences", "print-in-petg", "preferences",
                            dict(_decisions.entry_for(root), when="2026-10-15T00:00:00Z"))
        self.assertTrue(any(p.startswith("preferences") for p in store.agree(root)),
                        store.agree(root))
        store.append_sealed(root, "preferences", "gone", "preferences",
                            dict(_decisions.entry_for(root), decision="gone"))
        _decisions.edit_rejection(root, 2, returns_if={"claim": "C42", "quantity": "margin",
                                                       "comparator": "<", "value": 0.1},
                                  input="no-such-input")
        problems = store.build_index(root)["problems"]
        for said in ("preferences/gone.json: no decisions/gone.json holds that decision",
                     "decisions/print-in-petg.json: rejected[2].returns_if names 'C42', which "
                     "has no claims/C42.json",
                     "decisions/print-in-petg.json: rejected[2].input names 'no-such-input', "
                     "which has no inputs/no-such-input.json"):
            self.assertIn(said, problems)

    def test_save_never_writes_them(self):
        import _decisions
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        store.append_sealed(root, "preferences", "print-in-petg", "preferences",
                            _decisions.entry_for(root))
        path = os.path.join(root, "preferences", "print-in-petg.json")
        before = _read_bytes(path)
        ledger = store.load(root)
        self.assertEqual(len(ledger.decisions[0].preferences), 1)
        store.save(root, ledger)
        self.assertEqual(_read_bytes(path), before)
        written = json.loads(_read_bytes(os.path.join(root, "decisions", "print-in-petg.json")))
        self.assertNotIn("preferences", written)


class MilestonesAreRecords(_env.EnvCase):
    """(V-14, invariant 8) `milestones/<name>.json` is a record, read strictly;
    the index lists milestones and export records; `export` is a kept writer
    that writes its export record, new verdict and control entries and the
    marked ignore blocks, and no other record (critiques 5 and 12 of the P2.5b
    design: it files its re-run as `check --force` does)."""

    def write(self, name: str, record: Any) -> str:
        root = self.tmp()
        _write(os.path.join(root, "milestones", name),
               json.dumps(record, indent=2) if not isinstance(record, str) else record)
        return os.path.join(root, "milestones", name)

    def test_the_strict_reader(self):
        good = self.write("print-v1.json", {"description": "the print",
                                            "requires": ["C1", "C2"],
                                            "generator": "generators/profile.py:side_profile"})
        found = store.read_record(good, "milestones")
        self.assertEqual((found.id, list(found.requires), found.generator),
                         ("print-v1", ["C1", "C2"], "generators/profile.py:side_profile"))
        refused = {
            "an unknown key, with its suggestion": ("print-v1.json", {"require": ["C1"]},
                                                    'did you mean "requires"'),
            "a stem that is no directory name": ("Print V1.json", {"requires": ["C1"]},
                                                 "milestones/Print V1.json"),
            "requires not a list": ("m.json", {"requires": "C1"}, "requires"),
            "a duplicate id": ("m.json", {"requires": ["C1", "C1"]}, "C1"),
            "an empty id": ("m.json", {"requires": ["C1", ""]}, "requires"),
            "a generator outside the project": ("m.json", {"requires": ["C1"],
                                                           "generator": "../x.py:f"},
                                                "generator"),
            "a generator naming no function": ("m.json", {"requires": ["C1"],
                                                          "generator": "x.py"}, "generator"),
        }
        for name, (stem, record, needle) in refused.items():
            with self.subTest(name):
                with self.assertRaises(NopekitError) as caught:
                    store.read_record(self.write(stem, record), "milestones")
                self.assertIn(needle, str(caught.exception))
                self.assertIn("milestones/", str(caught.exception))

    def test_the_index_lists_milestones_and_exports(self):
        root = _projects.bracket_copy(os.path.join(self.tmp(), "b"), migrated=True)
        _export_file(root, "print-v1", [_EXPORT])
        index = store.build_index(root)
        self.assertIn("milestones", index)
        self.assertIn("exports", index)
        self.assertEqual([row.get("id") for row in index["milestones"]], ["print-v1"])
        self.assertEqual(list(index["exports"]), ["print-v1"])
        store.write_index(root)
        self.assertEqual(store.agree(root), [])

    def test_export_writes_its_record_and_nothing_else(self):
        project = _migrated_bracket(os.path.join(self.tmp(), "m"))
        os.remove(os.path.join(project, "exports", "print-v1.json"))
        _projects.set_thickness(project, 8.0)
        _env.nopekit(["check"], cwd=project, identity=True)
        before = _records(project)
        run = _watched(self, project, "export", "print-v1")
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        touched = _touched_records(before, _records(project))
        self.assertEqual(touched, ["exports/print-v1.json"])
        carve = frozenset({("write", "exports/print-v1.json")})
        self.assertEqual(_unexplained(self, run, blocks=True, carve_out=carve), [])

    def test_a_refused_export_files_its_re_run_and_no_record(self):
        """On a forged copy (critique 5 of the P2.5b design): the refused export
        writes no record and no package, and what it writes beside its re-run's
        new entries is ignored when written — the property `check --force`
        meets, never a path list."""
        import test_export
        project = _migrated_bracket(os.path.join(self.tmp(), "f"))
        os.remove(os.path.join(project, "exports", "print-v1.json"))
        _env.nopekit(["check"], cwd=project, identity=True)
        test_export.forge_entry(project, "bracket.deflection", passed=True)
        before = _records(project)
        run = _watched(self, project, "export", "print-v1")
        self.assertEqual(run.proc.returncode, 1, run.proc.stdout + run.proc.stderr)
        self.assertEqual(_touched_records(before, _records(project)), [])
        self.assertEqual(_unexplained(self, run, blocks=True), [])
        self.assertTrue(any(_transcript.ENTRY_PATH.fullmatch(p) and p not in run.before
                            for p in run.after),
                        "the refused export filed no re-run: the property held vacuously")
