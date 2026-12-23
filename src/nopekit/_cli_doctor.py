# SPDX-License-Identifier: Apache-2.0
"""CLI commands: doctor and rho/memo/coverage diagnostics."""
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
# doctor
# --------------------------------------------------------------------------- #
def _first_sentence(text: str | None, limit: int = 100) -> str:
    """The first sentence of a pack's own note about a key, for a doctor row.

    A doctor row is one line and the whole point of this one is the CONTRAST
    between two definitions, which is carried by their first sentences. Cutting at
    a fixed character count instead put "Measured of" at the end of a line and made
    a reader distrust the rest of it.
    """
    flat = " ".join(str(text or "").split())
    if not flat:
        return "(the pack wrote no note for this key)"
    head = flat.split(". ", 1)[0].rstrip(".")
    return head if len(head) <= limit else head[:limit - 3].rstrip() + "..."


def _tagged_row(name: str, status: str, detail: str) -> dict:
    """One doctor row, not yet placed (`_check` appends it)."""
    return {"check": name, "status": status, "detail": detail}


def _check(results: list[dict], name: str, status: str, detail: str) -> None:
    """Append one doctor row. `status` is one of ok / warn / FAIL."""
    results.append({"check": name, "status": status, "detail": detail})


def _ledger_problems(root: str, ledger: Ledger,
                     registry: gates.Registry) -> tuple[list[str], list[str]]:
    """`(problems, warnings)`: everything structurally wrong with this ledger,
    and what is only out of place, as sentences.

    Integrity here means "the records still refer to things that exist". Every
    problem is a way the project can look fine and be wrong: a duplicate claim
    id means one of two claims is invisible to every lookup; a missing artifact
    file is provenance that no longer resolves.

    `ledger` is `_resolved`'s view: its verdicts are the resolver's, so a gate
    that is not registered here shows up by its cache entries or its remembered
    outcome, not only by a row the ledger file happened to keep. Those orphans
    are a WARNING, not a problem: the resolver reads them stale and they never
    count (tests:H2), and nothing is corrupt — a pack was uninstalled, or a gate
    renamed. As a FAIL they made `doctor` exit 1 on a project whose only fault
    was a removed pack's evidence. (The run history this also read, and the
    `#selftest` rows it skipped, are gone: S-31.)
    """
    problems: list[str] = []
    warnings: list[str] = []

    def duplicates(values: Iterable[str], what: str) -> None:
        seen: set[str] = set()
        for value in values:
            if value in seen:
                problems.append(f"duplicate {what} {value!r} — one of them is unreachable")
            seen.add(value)

    duplicates([c.id for c in ledger.claims], "claim id")
    duplicates([p.name for p in ledger.params], "param name")
    duplicates([a.id for a in ledger.inputs], "artifact id")
    duplicates([n.id for n in ledger.needs], "need id")
    duplicates([d.id for d in ledger.decisions], "decision id")

    known_gates = set(registry.ids())
    orphaned = sorted({v.gate for v in ledger.verdicts if v.gate not in known_gates})
    if orphaned and known_gates:
        # They still reach the page and the report as rows nothing here can
        # re-run: a readiness fact worth a line, not an integrity failure.
        warnings.append(
            f"{len(orphaned)} verdict(s) from gates that are not registered here "
            f"({', '.join(orphaned[:4])}{'...' if len(orphaned) > 4 else ''}) — they read "
            f"stale and never count, and nothing here can re-run them; reinstall the "
            f"pack or remove their entries")
    for claim in ledger.claims:
        for gate_id in claim.gates or ():
            if known_gates and gate_id not in known_gates:
                problems.append(f"claim {claim.id} names gate {gate_id!r}, not registered here")
    for artifact in ledger.inputs:
        if artifact.path and not os.path.exists(os.path.join(root, artifact.path)):
            problems.append(f"artifact {artifact.id}: {artifact.path} is gone from disk")
    claim_ids = {c.id for c in ledger.claims}
    for need in ledger.needs:
        for cid in need.claim_ids or ():
            if cid not in claim_ids:
                problems.append(f"need {need.id} refers to claim {cid!r}, which does not exist")
    return problems, warnings


# --------------------------------------------------------------------------- #
# doctor: what rho cannot see
# --------------------------------------------------------------------------- #
#: How many items one doctor row names before `(+n more)`. Why 4: the
#: ledger-integrity row's budget, so every row reads the same way — enough to
#: tell one planted problem from a pattern. Rejected: every item (one row per
#: omc gate in an openmodelica project would bury the rest of the screen); one
#: (cannot say whether a problem is local or everywhere).
_DOCTOR_SHOWN = 4

#: The resolver's notes, by the doctor row that owns each (`verdicts.resolve`
#: words them; `read_entries`/`read_controls` word the per-file ones). First match
#: wins; a note no pattern claims lands in `cache-entries`, so nothing the
#: resolver said is dropped on the way to the screen.
_NOTE_ROWS = (
    ("two-outcomes", re.compile(r"^\S+: two outcomes recorded for identical inputs \(.+\)$")),
    ("two-controls", re.compile(
        r"^\S+: two control outcomes recorded for identical inputs \(.+\)$")),
    ("instruments", re.compile(r"^\S+ — recorded under \S+ \S+; here \S+$"
                               r"|outcome differs across instruments")),
    ("opaque-inputs", re.compile(r"^\S+ — opaque inputs: ")),
    ("code-digest", re.compile(r"^\S+ — code digested as its defining file")),
    ("pending", re.compile(r"^\S+ — control inputs moved \(")),
)

#: The names through which gate code reaches the process environment. What
#: slipped through, as a residual the spec names (§3.17, §8): an environment
#: read fires no audit event, so no trace recorded it and no entry keyed on
#: it — a gate whose limit comes from `os.environ` stayed Fresh when the
#: variable changed (review round 1, `probe.env`). A read inside a window is now
#: named opaque (`env:<NAME>`, `verdicts._RecordingEnviron`), so such a gate
#: re-runs on every check; this row still names each one, because that is a
#: cost, and because a module-level `LIMIT = os.getenv(...)` is read once, at
#: import, before any window — the likeliest spelling, and seen by nothing
#: else. `putenv` writes, and is here because a gate that sets a variable is
#: handing a later gate an input the same way. Rejected: a proxy OBJECT put in
#: place of `os.environ` during a gate (it changes the environment a gate's
#: subprocess inherits — the omc gates depend on it; the recorder changes the
#: class of the same object instead); scanning only the gate function's own
#: body (the import-time read above).
_ENV_NAMES = frozenset({"environ", "environb", "getenv", "getenvb", "putenv"})


def _listed(items: list[str], sep: str = "; ") -> str:
    """The first `_DOCTOR_SHOWN` of `items`, then how many more."""
    shown = sep.join(items[:_DOCTOR_SHOWN])
    return shown + (f" (+{len(items) - _DOCTOR_SHOWN} more)" if len(items) > _DOCTOR_SHOWN else "")


def _source_files(fn: Any) -> list[str]:
    """The Python files a gate's code is: its recorded closure (`modelio`), or —
    for a gate registered from Python, with none — the file it was defined in."""
    closure = modelio.code_closure(fn)
    if closure is not None:
        return [path for path, _sha in closure.files]
    code = getattr(getattr(fn, "__func__", fn), "__code__", None)
    name = getattr(code, "co_filename", "") or ""
    if name and not (name.startswith("<") and name.endswith(">")) and os.path.isfile(name):
        return [os.path.abspath(name)]
    return []


def _parse(path: str, cache: dict[str, Any]) -> Any:
    """`ast.parse` of `path`, once per command; None when it cannot be read."""
    if path not in cache:
        try:
            with open(path, "rb") as fh:
                cache[path] = ast.parse(fh.read(), path)
        except (OSError, SyntaxError, ValueError):
            cache[path] = None
    return cache[path]


def _top_names(nodes: Iterable[Any]) -> set[str]:
    """The top-level module names the `Import`/`ImportFrom` nodes among `nodes`
    bring in. A relative import names a file beside it, never a third party."""
    names: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names.add(node.module.partition(".")[0])
    return names


def _outside_functions(node: Any) -> Iterable[Any]:
    """Every node under `node` that runs when its module is imported: function
    and lambda bodies are skipped, class bodies are not."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from _outside_functions(child)


def _reached_imports(tree: Any, name: str) -> set[str] | None:
    """The imports inside module-level function `name` and every module-level
    function or class it names, transitively; None when `name` is not a
    module-level definition of `tree` (the caller then counts the whole file)."""
    defs = {node.name: node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    if name not in defs:
        return None
    seen: set[str] = set()
    queue = [name]
    found: set[str] = set()
    while queue:
        current = queue.pop()
        if current in seen:
            continue
        seen.add(current)
        for node in ast.walk(defs[current]):
            if isinstance(node, ast.Name) and node.id in defs and node.id not in seen:
                queue.append(node.id)
        found |= _top_names(ast.walk(defs[current]))
    return found


def _gate_imports(fn: Any, cache: dict[str, Any]) -> set[str]:
    """The top-level names a gate's code imports on its way to a verdict.

    In the file that defines the gate: what the module runs on import, plus what
    the gate function — and every module-level function or class it names,
    transitively — imports inside its body. In every other file of its closure:
    all of it (a helper's lazy import is a dependency of whoever calls the
    helper, and a static walk cannot say who does). Measured on the bundled
    corpus, which is why the defining file is read by reach and not whole:
    `cad.bounding` is the one tier-0 gate of a module whose other gates import
    trimesh inside their own bodies, and a whole-file rule named it — a warning
    nobody could act on (declaring trimesh would make the one gate that runs
    without a mesh library skip where it is missing).
    """
    target = getattr(fn, "__func__", fn)
    code = getattr(target, "__code__", None)
    home = os.path.abspath(code.co_filename) if code is not None else ""
    names: set[str] = set()
    for path in _source_files(fn):
        tree = _parse(path, cache)
        if tree is None:
            continue
        if os.path.abspath(path) == home:
            reached = _reached_imports(tree, getattr(code, "co_name", ""))
            if reached is not None:
                names |= _top_names(_outside_functions(tree)) | reached
                continue
        names |= _top_names(ast.walk(tree))
    return names


def _undeclared_imports(registry: gates.Registry) -> list[str]:
    """`<gate> imports <module, ...>` for every gate whose code imports a
    third-party module its spec does not declare (`requires_python`, or a
    `python:` entry of `requires_one_of`).

    What slipped through without it: availability reads only what a gate
    DECLARES, so an undeclared import is run where the module is missing and
    raises — an error (a FAIL, and CI red for a tooling gap, spec §5 risk 5)
    where a declared one reads SKIPPED, BLOCKED, with its reason. Third party
    means what the recorded closure says it is (`CodeRef.third_party`: not the
    standard library, not nopekit, not code — a file under the gate's own
    roots, or beside them and not installed, is code). Measured on every
    bundled gate: zero (`test_doctor`).
    """
    cache: dict[str, Any] = {}
    found: list[str] = []
    for spec, fn in registry.pairs():
        third = set(verdicts.code_digest(spec, fn).third_party)
        if not third:
            continue
        declared = {str(name).strip().partition(".")[0]
                    for name in (spec.requires_python or ())}
        for entry in spec.requires_one_of or ():
            kind, _, module = str(entry).partition(":")
            if kind.strip() == "python":
                declared.add(module.strip().partition(".")[0])
        missing = sorted((_gate_imports(fn, cache) & third) - declared)
        if missing:
            found.append(f"{spec.id} imports {', '.join(missing)}")
    return found


def _hits_by_file(scan: Callable[[Any], Any]) -> Callable[[str], list]:
    """`scan` over each file's parsed tree once, however many gates share it:
    `hits(path)` is `scan(tree)` the first time and the same list after, `[]`
    for a file that does not parse. What slipped through (holdout, general
    packs): the static rows scanned a module once per gate defined in it, so a
    pack of eighteen gates in one module walked its tree eighteen times per
    row, and the scans were most of what `doctor` cost once its seal row ran
    tier 0 only. The rows say the same: each gate still names every hit of
    every file it is made of."""
    trees: dict[str, Any] = {}
    found: dict[str, list] = {}

    def hits(path: str) -> list:
        if path not in found:
            tree = _parse(path, trees)
            found[path] = list(scan(tree)) if tree is not None else []
        return found[path]
    return hits


def _env_hits(tree: Any) -> list[tuple[int, str]]:
    """`(line, "os.<name>")` for every reach into the environment in `tree`:
    `os.environ`, `os.getenv`, `os.putenv` (and the bytes twins) through any
    alias of `os`, and a `from os import <name>` of one of them."""
    aliases = {"os"}
    hits: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(alias.asname or "os" for alias in node.names if alias.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and not node.level:
            hits.update((node.lineno, f"os.{alias.name}") for alias in node.names
                        if alias.name in _ENV_NAMES)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _ENV_NAMES \
                and isinstance(node.value, ast.Name) and node.value.id in aliases:
            hits.add((node.lineno, f"os.{node.attr}"))
    return sorted(hits)


def _env_reads(registry: gates.Registry, root: str) -> list[str]:
    """`<file>:<line> os.<name> (<gates>)` for every environment read in the code
    of every registered gate — its module and its closure (spec §3.17). Static,
    because nothing dynamic sees it: see `_ENV_NAMES`. Zero bundled hits."""
    owners: dict[tuple[str, int, str], list[str]] = {}
    hits = _hits_by_file(_env_hits)
    for spec, fn in registry.pairs():
        for path in _source_files(fn):
            for line, name in hits(path):
                owners.setdefault((path, line, name), []).append(spec.id)
    base = os.path.abspath(root)
    lines = []
    for (path, line, name), gate_ids in sorted(owners.items()):
        shown = os.path.relpath(path, base).replace(os.sep, "/") \
            if path.startswith(base + os.sep) else path
        lines.append(f"{shown}:{line} {name} ({', '.join(sorted(set(gate_ids)))})")
    return lines


#: The constructors a module-level memo is spelled with, by the name called
#: (`dict()`, `collections.OrderedDict()`, `defaultdict(list)` alike). A display
#: or comprehension counts too. Rejected: every module-level assignment (the
#: bundled packs keep dozens of constant tables, and a warning on each would be
#: noise nobody reads); only `{}` (the likeliest spelling, and `defaultdict` is
#: the next).
_MEMO_CONTAINERS = frozenset({"dict", "list", "set", "bytearray", "defaultdict", "OrderedDict",
                              "Counter", "deque", "ChainMap", "WeakValueDictionary",
                              "WeakKeyDictionary", "WeakSet"})

#: The calls that WRITE into a container. A memo is a container filled from a
#: function body; one that is only read there is a constant table. `pop`,
#: `clear` and `remove` are left out: they evict, and a module that only evicts
#: has nothing to serve.
_MEMO_WRITES = frozenset({"setdefault", "update", "append", "extend", "insert", "add",
                          "appendleft", "extendleft", "__setitem__", "__ior__"})


def _is_container(node: Any) -> bool:
    if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else \
            func.attr if isinstance(func, ast.Attribute) else ""
        return name in _MEMO_CONTAINERS
    return False


def _module_level(body: list) -> Iterable[Any]:
    """The statements that run at import in module scope: the module body and
    the bodies of its `if`/`try`/`with`/`for`/`while`, never a def or a class."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield node
        for name in ("body", "orelse", "finalbody"):
            yield from _module_level(getattr(node, name, None) or [])
        for handler in getattr(node, "handlers", None) or ():
            yield from _module_level(handler.body)


def _written_into(func: Any, name: str) -> int | None:
    """The line of the first write into container `name` inside `func` — an item
    assigned, augmented or deleted, or a `_MEMO_WRITES` call — else None."""
    for node in ast.walk(func):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)) \
                and isinstance(node.value, ast.Name) and node.value.id == name:
            return node.lineno
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in _MEMO_WRITES and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == name:
            return node.lineno
    return None


def _memo_hits(tree: Any) -> list[tuple[int, str]]:
    """`(line, name)` for every module-global memo in `tree` that the spine
    cannot empty (`modelio.clear_caches` reaches functools' memos only): a
    module-level container written into from a function body that does not
    make the name its own; a module global a function rebinds under `global`;
    a mutable default argument its function writes into. Each lives as long as
    the process, so the first gate to fill it reads the file and every later
    one does not."""
    containers = set()
    for node in _module_level(tree.body):
        if isinstance(node, ast.Assign) and _is_container(node.value):
            containers.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and node.value is not None \
                and _is_container(node.value) and isinstance(node.target, ast.Name):
            containers.add(node.target.id)
    hits: set[tuple[int, str]] = set()
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        args = func.args
        params = [a.arg for a in args.posonlyargs + args.args + args.kwonlyargs]
        params += [a.arg for a in (args.vararg, args.kwarg) if a is not None]
        declared = {n for node in ast.walk(func) if isinstance(node, ast.Global)
                    for n in node.names}
        bound = {node.id for node in ast.walk(func)
                 if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))}
        for name in declared & bound:
            line = next(node.lineno for node in ast.walk(func)
                        if isinstance(node, ast.Name) and node.id == name
                        and isinstance(node.ctx, (ast.Store, ast.Del)))
            hits.add((line, name))
        for name in containers:
            if name in params or (name in bound and name not in declared):
                continue
            line = _written_into(func, name)
            if line is not None:
                hits.add((line, name))
        positional = args.posonlyargs + args.args
        defaults = list(zip(positional[len(positional) - len(args.defaults):], args.defaults))
        defaults += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        for arg, default in defaults:
            if _is_container(default):
                line = _written_into(func, arg.arg)
                if line is not None:
                    hits.add((line, arg.arg))
    return sorted(hits)


def _memo_reads(registry: gates.Registry, root: str) -> list[str]:
    """`<file>:<line> <name> (<gates>)` for every module-global memo the spine
    cannot empty, in the code of every registered gate — its module and its
    closure. Static, like `_env_reads`, and for the same reason: a memo hit
    opens nothing, so no trace sees what it served. Zero bundled hits."""
    owners: dict[tuple[str, int, str], list[str]] = {}
    hits = _hits_by_file(_memo_hits)
    for spec, fn in registry.pairs():
        for path in _source_files(fn):
            for line, name in hits(path):
                owners.setdefault((path, line, name), []).append(spec.id)
    base = os.path.abspath(root)
    lines = []
    for (path, line, name), gate_ids in sorted(owners.items()):
        shown = os.path.relpath(path, base).replace(os.sep, "/") \
            if path.startswith(base + os.sep) else path
        lines.append(f"{shown}:{line} {name} ({', '.join(sorted(set(gate_ids)))})")
    return lines


def _selftest_sources(owner: str) -> list[str]:
    """Every `*.py` under `owner/selftest/` — the fixtures and the known-good
    module a gate's control runs — without `__pycache__` or dot-directories."""
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(owner, "selftest")):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" and not d.startswith("."))
        found.extend(os.path.join(dirpath, name) for name in sorted(filenames)
                     if name.endswith(".py"))
    return found


def _dynamic_imports(registry: gates.Registry, root: str) -> list[str]:
    """`<file>:<line> <call> (<gates>)` for every import whose module a VALUE
    names (`modelio.dynamic_imports`: `importlib.import_module(name)`,
    `__import__(f"...")`) in the code of every registered gate — its module and
    its closure — and in the `selftest/` of its owner (the fixtures and the
    known-good module its control runs). Static, like `_env_reads`, and for the
    same reason: which module such a call loads, only the run knows. The first
    run of a process that loads it keys its source; a later one is served it
    from `sys.modules` and keys nothing (admission review, round 2, c: a limit
    behind `importlib.import_module` moved and the PASS was served cached). A
    literal name is keyed with the gate's code; `load_path` keys a helper on
    every run. Zero bundled hits."""
    owners: dict[tuple[str, int, str], list[str]] = {}
    walked: dict[str, list[str]] = {}
    hits = _hits_by_file(modelio.dynamic_imports)
    for spec, fn in registry.pairs():
        owner = verdicts._owner_dir(fn, root)
        if owner not in walked:
            walked[owner] = _selftest_sources(owner)
        for path in dict.fromkeys(_source_files(fn) + walked[owner]):
            for line, call in hits(path):
                owners.setdefault((path, line, call), []).append(spec.id)
    base = os.path.abspath(root)
    lines = []
    for (path, line, call), gate_ids in sorted(owners.items()):
        shown = os.path.relpath(path, base).replace(os.sep, "/") \
            if path.startswith(base + os.sep) else path
        lines.append(f"{shown}:{line} {call} ({', '.join(sorted(set(gate_ids)))})")
    return lines


def _cache_notes(root: str, resolution: verdicts.Resolution) -> dict[str, list[str]]:
    """The resolver's notes, sorted into the doctor rows that own them — plus a
    strict read of every control entry on disk, because the resolver reads a
    gate's controls only while its verdict is Fresh, and a disagreeing or
    hand-edited control must not wait for that to be seen."""
    notes = list(resolution.notes)
    base = os.path.join(store.nopekit_dir(root), verdicts._VERDICTS_DIR)
    try:
        gate_dirs = sorted(name for name in os.listdir(base)
                           if os.path.isdir(os.path.join(base, name)))
    except OSError:
        gate_dirs = []
    for gate_id in gate_dirs:
        try:
            verdicts.read_controls(root, gate_id, problems=notes)
        except NopekitError as exc:
            notes.append(f"{gate_id}: {exc}")
    sorted_notes: dict[str, list[str]] = {}
    for note in dict.fromkeys(notes):
        row = next((name for name, pattern in _NOTE_ROWS if pattern.search(note)),
                   "cache-entries")
        sorted_notes.setdefault(row, []).append(note)
    return sorted_notes


#: `verdicts.read_controls`' note for two control entries at one rho_control:
#: the gate and the entries' names, read back to judge the pair
#: (`_two_control_notes`). *Rejected:* a second read of every gate's controls
#: grouped by rho here — two copies of the grouping rule, and a note the
#: resolver wrote that this row then never classified.
_TWO_CONTROLS = re.compile(r"^(\S+): two control outcomes recorded for identical inputs "
                           r"\((.+)\)$")


def _seen_reads_moved(control: Any, now: Any, *, have_model: bool) -> str:
    """Why a run now could not read what ``control`` recorded, or ``""``:
    `verdicts._control_moved` — the files and listings either half read, and
    the host params a live-host fixture read — over what nopekit can see. An
    opaque channel is dropped first: the admission never calls an opaque
    control current, but what nopekit cannot see it cannot call moved, so it
    is no reason to call a pair history. Host reads are dropped too when the
    model did not load: then nothing here can say they moved."""
    reads = {k: v for k, v in (control.reads or {}).items() if k != "opaque"}
    if not have_model:
        reads["host"] = []
    good = control.good
    if isinstance(good, Mapping) and isinstance(good.get("reads"), Mapping):
        good = {**good, "reads": {k: v for k, v in good["reads"].items() if k != "opaque"}}
    return verdicts._control_moved(dataclasses.replace(control, reads=reads, good=good), now)


def _two_control_notes(found: list[str], root: str, registry: gates.Registry,
                       resolution: verdicts.Resolution, projection: Any
                       ) -> tuple[list[str], list[str]]:
    """``(live, history)``: the two-controls notes split by whether a run at
    the gate's current version and inputs could land on their rho_control.
    rho_control keys the static part (`verdicts.control_static`: the spine, the
    gate's code, its owner's `selftest/` walk, the control's fields) and what
    both halves read, so a pair at another static part, or on a file, listing
    or host param that reads otherwise now (`_seen_reads_moved`), is history: no
    current run can serve it or write beside it, and entries are never
    rewritten. Each history item says which. Everything else stays live, the
    row's FAIL: a note this cannot read back, a pair whose entries it cannot
    find, a static part it cannot compute, and a pair at the current version
    whose only reads it cannot check (an opaque channel; a ledger key, which
    the next check run settles by running the fixture). An evaluator not
    registered here is history: nothing here runs it.

    What slipped through (holdout, general packs, round 2): `check` wrote two
    control outcomes for a pack's gate at one rho; the pack's fix moved its
    code, and `check` qualified it "paired" at the new version — and `doctor`
    stayed red, "the gate is not deterministic, and neither answer counts", on
    the two old entries, for good: no command removes a cache entry. *Rejected:*
    the admission's own pool (`verdicts._admission` keeps it to itself, and it
    leaves out an opaque control, which would call a real conflict history);
    the static part alone (a pair on a moved data file would stay red for good,
    as the code fix did); warning on history (a row that is always there and
    never actionable: git keeps the entries, and no admission at the current
    version stands on them)."""
    live: list[str] = []
    history: list[str] = []
    entries: dict[str, dict] = {}
    statics: dict[str, str | None] = {}
    now: list[Any] = []
    for note in found:
        match = _TWO_CONTROLS.match(note)
        if match is None:
            live.append(note)
            continue
        gate_id, names = match.group(1), match.group(2).split(", ")
        shown = f"{gate_id}: two control outcomes ({', '.join(names)})"
        pair = registry.get(gate_id)
        if pair is None:
            history.append(f"{shown} of an evaluator not registered here")
            continue
        if gate_id not in entries:
            try:
                entries[gate_id] = {c.name: c for c in verdicts.read_controls(root, gate_id)}
            except NopekitError:
                entries[gate_id] = {}
        group = [entries[gate_id][n] for n in names if n in entries[gate_id]]
        if gate_id not in statics:
            try:
                statics[gate_id] = verdicts.control_static(pair[0], pair[1], root,
                                                           anchors=resolution.anchors)[0]
            except (NopekitError, OSError):
                statics[gate_id] = None
        static = statics[gate_id]
        if not group or static is None:
            live.append(note)
            continue
        at_version = [c for c in group if c.static == static]
        if not at_version:
            history.append(f"{shown} at another version of the evaluator")
            continue
        if not now:
            now.append(verdicts._Now(root, projection, None, anchors=resolution.anchors,
                                     digests=FileDigests()))
        moved = [_seen_reads_moved(c, now[0], have_model=projection is not None)
                 for c in at_version]
        if all(moved):
            history.append(f"{shown} on inputs that moved since ({moved[0]})")
        else:
            live.append(note)
    return live, history


#: `verdicts.read_entries`' note for two verdict entries at one rho under equal
#: instruments: the gate and the entries' names, read back to judge the pair
#: (`_two_outcome_notes`), as `_TWO_CONTROLS` is for the controls'.
_TWO_OUTCOMES = re.compile(r"^(\S+): two outcomes recorded for identical inputs \((.+)\)$")


def _two_outcome_notes(found: list[str], root: str, registry: gates.Registry,
                       resolution: verdicts.Resolution, projection: Any, ledger: Any,
                       model: Any) -> tuple[list[str], list[str]]:
    """``(live, history)``: the two-outcomes notes of verdict entries, split as
    `_two_control_notes` splits the controls' — by whether a run at the gate's
    current version and inputs could land on their rho. rho keys the spine, the
    gate's code digest and what the gate read (`verdicts.rho`), so a pair under
    another spine or code digest, or one whose seen reads digest otherwise now
    (`verdicts._reads_now`, the resolver's own re-read, worded by
    `verdicts._reasons`), is history: no current run can serve it or write
    beside it, and entries are never rewritten. Each history item says which.
    Everything else stays live, the row's FAIL: a note this cannot read back, a
    pair whose entries it cannot find, a gate whose code or spine cannot be
    keyed, a read that cannot be re-read here (the model does not load, a
    ledger key this spine does not know) — what nopekit cannot see it never
    calls moved — and a pair whose seen reads are current, opaque channel or
    not. An evaluator not registered here is history: nothing here runs it.

    What slipped through (review of J5): only the control half had the split,
    so a verdict pair at an old rho — a gate that gave two answers for one
    input, fixed by an edit that moved its code — kept the row at FAIL and
    `doctor` at exit 1 for good, beside one clean entry at the new rho.
    *Rejected:* ``entry.rho in state.current`` from `verdicts.freshness` (a
    read signature it cannot re-read adds no rho there, so a pair beside a
    model that does not load would read history); the static part alone (a
    pair on a moved data file would stay red for good, as the code fix did)."""
    live: list[str] = []
    history: list[str] = []
    entries: dict[str, dict] = {}
    codes: dict[str, Any] = {}
    now: list[Any] = []
    for note in found:
        match = _TWO_OUTCOMES.match(note)
        if match is None:
            live.append(note)
            continue
        gate_id, names = match.group(1), match.group(2).split(", ")
        shown = f"{gate_id}: two outcomes ({', '.join(names)})"
        pair = registry.get(gate_id) if registry is not None else None
        if pair is None:
            history.append(f"{shown} of an evaluator not registered here")
            continue
        if gate_id not in entries:
            try:
                entries[gate_id] = {e.name: e for e in verdicts.read_entries(root, gate_id)}
            except NopekitError:
                entries[gate_id] = {}
        group = [entries[gate_id][n] for n in names if n in entries[gate_id]]
        if not now:
            now.append(verdicts._now_for(root, registry, projection, ledger,
                                         anchors=resolution.anchors, digests=FileDigests(),
                                         model=model))
        if gate_id not in codes:
            try:
                codes[gate_id] = verdicts.code_digest(pair[0], pair[1], anchors=now[0].anchors)
            except (NopekitError, OSError):
                codes[gate_id] = None
        code = codes[gate_id]
        if not group or code is None or code.opaque or not now[0].spine:
            live.append(note)
            continue
        # One rho keys one spine, code digest and read set: the first entry
        # speaks for the pair.
        entry = group[0]
        if entry.spine != now[0].spine or (entry.code or {}).get("digest") != code.digest:
            history.append(f"{shown} at another version of the evaluator")
            continue
        reads_now, why = verdicts._reads_now(entry.reads or {}, now[0])
        if why or reads_now is None \
                or verdicts.rho(gate_id, now[0].spine, code, reads_now) == entry.rho:
            live.append(note)
            continue
        moved = verdicts._stale_text(verdicts._reasons(entry, reads_now, code, now[0]))
        history.append(f"{shown} on inputs that moved since ({moved})")
    return live, history


def _doctor_cache_rows(results: list[dict], root: str, registry: gates.Registry,
                       resolution: verdicts.Resolution, projection: Any = None, *,
                       ledger: Any = None, model: Any = None) -> None:
    """The rows for what the verdict cache knows and rho cannot key: one row each,
    `ok` when there is nothing to say, so a clean project shows it looked."""
    notes = _cache_notes(root, resolution)

    found = notes.get("instruments", [])
    _check(results, "instruments", "warn" if found else "ok",
           _listed(found) + " — provenance, never staleness: the entry stays current"
           if found else "every cached verdict was recorded under the library versions "
                         "installed here")

    found = notes.get("opaque-inputs", [])
    # The full channel list lives here and nowhere else (issue #15, D1):
    # `status`, `site build` and the page print a count and one example.
    n_opaque = len(found)
    _check(results, "opaque-inputs", "warn" if found else "ok",
           report.HUMAN["unseen"]["doctor"].format(
               n=n_opaque, evaluators=report._plural(n_opaque, "evaluator"),
               read=report._plural(n_opaque, "reads", "read"),
               their=report._plural(n_opaque, "its", "their"),
               results=report._plural(n_opaque, "result"),
               are=report._plural(n_opaque, "is", "are"), rows=_listed(found))
           if found else "no cached verdict read through a channel the tracer cannot see")

    found = notes.get("cache-entries", [])
    _check(results, "cache-entries", "warn" if found else "ok",
           _listed(found) + " — an ignored entry never counts; its gate re-runs"
           if found else "every cache entry reads back strictly")

    # Two answers for identical inputs. A gate's was a warning while
    # `TWO_OUTCOMES_IS_ERROR` was staged, and is a failure since U25 flipped it
    # (spec §3.7, R-4: an error only once EntriesAreDeterministic had proven the
    # bundled corpus deterministic); read at call time, so the flip was one
    # constant. A control's always was a failure: its gate is not admitted.
    # Each only while a current run could land on it; a pair no current run can
    # reach is history, named after the failures and never one
    # (`_two_outcome_notes`, `_two_control_notes`).
    outcomes, past = _two_outcome_notes(notes.get("two-outcomes", []), root, registry,
                                        resolution, projection, ledger, model)
    controls, history = _two_control_notes(notes.get("two-controls", []), root, registry,
                                           resolution, projection)
    history = past + history
    failing = bool(controls) or (bool(outcomes) and verdicts.TWO_OUTCOMES_IS_ERROR)
    if controls or outcomes:
        detail = (_listed(controls + outcomes) + " — the same inputs gave two answers: the "
                  "gate is not deterministic, and neither answer counts")
    elif history:
        detail = ("no gate recorded two outcomes for identical inputs at its current version "
                  "and inputs")
    else:
        detail = "no gate recorded two outcomes for identical inputs"
    if history:
        detail += ("; history, not a failure: " + _listed(history)
                   + " — no run at the evaluator's current version and inputs can reach "
                     "these entries")
    _check(results, "two-outcomes", "FAIL" if failing else "warn" if outcomes else "ok",
           detail)

    found = notes.get("code-digest", [])
    _check(results, "code-digest", "warn" if found else "ok",
           _listed(found) if found else "every gate's code was recorded as it loaded")

    pending, moved = _cli._pending(resolution)
    _check(results, "pending-controls", "warn" if pending else "ok",
           f"{_cli._pending_sentence(len(pending), moved)}: {_listed(pending, ', ')}" if pending
           else "no evaluator is waiting to re-qualify")

    found = _undeclared_imports(registry)
    _check(results, "imports", "warn" if found else "ok",
           _listed(found) + " — undeclared, so where it is missing the gate errors "
                            "instead of reading SKIPPED; add it to requires_python"
           if found else "every third-party module a gate imports is declared")

    found = _env_reads(registry, root)
    _check(results, "env-reads", "warn" if found else "ok",
           _listed(found) + " — an environment variable is never a cache key: a read "
                            "while the gate runs makes its entry opaque (re-run on every "
                            "check), one at import is seen by nothing; pass the value "
                            "through the model"
           if found else "no gate's code reads the environment")

    found = _memo_reads(registry, root)
    _check(results, "memos", "warn" if found else "ok",
           _listed(found) + " — a module-level memo outlives the gate that filled it: a "
                            "file read behind it is opened by the first gate to ask and by "
                            "no later one, so no cache entry keys it; share a file through "
                            "ctx.load_file, which records it for every caller"
           if found else "no gate's code keeps a module-level memo the spine cannot empty")

    found = _dynamic_imports(registry, root)
    _check(results, "dynamic-imports", "warn" if found else "ok",
           _listed(found) + " — a module a value names is keyed only by the run that "
                            "first loads it in a process; a later one is served it and "
                            "keys nothing: name it with a string literal, or load it with "
                            "nopekit.modelio.load_path"
           if found else "every module a gate or its control imports is named where it "
                         "is imported")


def _doctor_qualification_rows(results: list[dict], root: str, registry: gates.Registry,
                               resolution: verdicts.Resolution, *, projection: Any = None,
                               ledger: Any = None) -> None:
    """The two rows qualification adds (P2.3, GLOSSARY §2's words).

    `qualification`: every evaluator unqualified at its version, named with the
    first fact that does not hold — a problem; else every evaluator not yet
    qualified at its version — never qualified (`not-yet`), or qualified at an
    earlier version only (undemonstrated: a code edit moved its static part) —
    a warning, worded apart, never under the unqualified template (GLOSSARY §6
    keeps *unqualified* for a qualification that does not hold), with how it
    qualifies: the next check run, or — for a dependent its prerequisite
    prunes, whose qualification no check run reaches — once that prerequisite
    is established. A pending re-qualification is the pending-controls row's.
    What slipped through (review of P2.3, ``b3``): the row read only
    `not-admitted`, so after a code edit every evaluator was undemonstrated
    while this said "every evaluator qualified at its version"; and a pruned
    dependent was promised "the next check run qualifies it" by a check run
    that would prune it again.

    `known-good`: once per project, the project evaluators with no known-good
    control — no `selftest/known_good.py` AND no `good=` fixture of their own
    (D4's resolution order: a declared `good=` comes first) — each reads
    `known-good not run`, and its claim Gap. What slipped through (review of
    P2.3, ``p3``): it counted every project gate whenever `known_good.py` was
    missing, so a project whose one gate declared `good=` — `check` ready,
    every claim Checked — failed doctor, exit 1, "every project evaluator reads
    known-good not run". The tag column stays `doctor`'s until GLOSSARY §9's
    word pass (`[problem]`/`[ok]`, on the check-in list)."""
    q = report.HUMAN["qualification"]["doctor"]
    unqualified: list[str] = []
    waiting: list[str] = []
    unseen: list[str] = []
    pruned = {v.gate: (list(v.blocked_by or ()) or [""])[0] for v in resolution.verdicts
              if getattr(v, "blocked_by", None)}
    for gate_id in registry.ids():
        row = resolution.rows.get(gate_id)
        admission = row.admission if row is not None else None
        if admission is None:
            # A stale entry's row and a gate with no entry carry none: asked of
            # the records, as `gate show` asks (it runs nothing).
            spec, fn = registry.get(gate_id)
            admission = verdicts.admission_state(root, spec, fn, projection=projection,
                                                 ledger=ledger, anchors=resolution.anchors)
        kind = verdicts.parse_token(admission.reason)[0]
        if report.unseen_qualification(admission):
            # Issue #15, review of D1: qualified by the check run that ran its
            # controls, which read inputs nopekit cannot see — never "the next
            # check run qualifies it", which every check run since had.
            unseen.append(gate_id)
        elif admission.state == "undemonstrated" or (admission.state == "not-admitted"
                                                     and kind == verdicts.NOT_YET):
            spec_, _fn = registry.get(gate_id)
            token = admission.reason if kind == verdicts.NOT_YET else _cli._not_yet_token(spec_)
            how = report.qualification_reason(token, pruned_by=pruned.get(gate_id, ""))
            waiting.append(f"{gate_id} ({how})")
        elif admission.state == "not-admitted":
            unqualified.append(f"{gate_id} ({report.qualification_reason(admission.reason)})")
    if unqualified:
        text = q["unqualified"].format(n=len(unqualified), list=_listed(unqualified, ", "))
        if waiting:
            text += q["also_waiting"].format(n=len(waiting))
        _check(results, "qualification", "FAIL", text)
    elif waiting or unseen:
        said = ([q["not_yet"].format(n=len(waiting), list=_listed(waiting, ", "))]
                if waiting else [])
        if unseen:
            n = len(unseen)
            said.append(report.HUMAN["unseen"]["doctor_q"].format(
                n=n, evaluators="evaluator" if n == 1 else "evaluators",
                their="its" if n == 1 else "their", rows=_listed(unseen, ", ")))
        _check(results, "qualification", "warn", "; ".join(said))
    else:
        _check(results, "qualification", "ok", q["ok"])
    missing = [] if os.path.isfile(os.path.join(root, "selftest", "known_good.py")) else [
        spec.id for spec in registry.specs()
        if not (spec.pack or "").strip()
        and not (getattr(spec.negative_control, "good", "") or "").strip()]
    # The row's name is the table's word too (D-16): `known-good` is
    # qualification's, and a channel that typed it would be a second copy.
    _check(results, report.HUMAN["qualification"]["known_good"], "FAIL" if missing else "ok",
           q["known_good"].format(n=len(missing), list=_listed(missing, ", "))
           if missing else q["known_good_ok"])


#: The costliest tier of pack control `doctor` runs by default (`--tier`). Why
#: 0: tier 0 is "< ~2 s, analytic" (`models.Tier`), so the seal row costs
#: seconds however many packs a project installs, and the first command to run
#: when confused answers at once. What slipped through (holdout, general packs,
#: three projects): the row ran every pack control at every tier, firmware-ci's
#: container replays included, so `doctor` took nine to twelve minutes and said
#: nothing while it waited on another project's replay lock. Above the tier, a
#: control on record at its version is read, not run: `check` ran it against
#: this project's params, and its entry keeps what it read of them.
#: *Rejected:* every tier (the cost above); tier 1 (a geometry build or a
#: netlist per control is still minutes on a multi-pack project); a time box
#: (a row that says sealed or not depending on the machine's load); leaving a
#: control above the tier unnamed (a row that says "none reads them" over
#: controls it never saw).
DOCTOR_SEAL_TIER = int(Tier.INSTANT)


def _recorded_seal(root: str, registry: gates.Registry, spec: Any,
                   resolution: verdicts.Resolution, projection: Any,
                   ledger: Any) -> tuple[str, Any]:
    """What a pack control's entries at its current version say it read of this
    project's params, without running it (``host`` "live": recorded against this
    project). One of:

    ``("finding", SealFinding)`` — the entry at the gate's current static part
    that its admission stands on (else, with none, any on record at it) read the
    host's params, whatever that admission is now;
    ``("sealed", None)`` — admitted or pending, and none read any;
    ``("stale", None)`` — an entry at its version is on record and read none,
    but its inputs moved since (undemonstrated, or never qualified at them);
    ``("refused", None)`` — the same, but not admitted at inputs that are
    current, or a crash remembered at its version (the qualification row says
    why);
    ``("none", None)`` — no entry at its version.

    The admission is the one the qualification row reads (`resolution`, else
    `verdicts.admission_state`, which runs nothing). Admitted or pending means
    its static part and the host params it read are current, so a ``reads.host``
    with nothing in it is what the control reads of this project now. A host
    read needs no such currency: the static part holds the gate's code, its
    owner's ``selftest/`` (where a pack's fixtures live) and the control's
    declaration, so a fixture that read the host at it reads the host whatever
    value it found. What slipped through (review of H6): only an
    admitted or pending entry was read, and an unsealed control's entry keys
    the host params it read, so the first edit of the design left it
    undemonstrated and the row said "ok ... no control entry at its version"
    over an entry that named the host read. A control the host defuses (its
    known-bad input inside the limit, not admitted) was passed over the same
    way. *Rejected:* every entry at the version, unioned (entries are never
    rewritten, so a fixture fixed in a helper outside the static part would
    read unsealed after `check` re-ran it, for good)."""
    row = resolution.rows.get(spec.id)
    admission = row.admission if row is not None else None
    found = registry.get(spec.id)
    if admission is None:
        if found is None:                           # pragma: no cover - defensive
            return "none", None
        admission = verdicts.admission_state(root, found[0], found[1], projection=projection,
                                             ledger=ledger, anchors=resolution.anchors)
    entry = admission.entry
    if entry is not None:
        # `_admission` chooses an entry only at the current static part: the
        # latest there, current or not, as the qualification row reads it.
        at_version = [entry] if getattr(entry, "host", "") == "live" else []
    else:
        # None chosen: no entry at the version, or a control failure remembered
        # at it (a crash), which may sit beside entries written before it.
        live = [c for c in verdicts.read_controls(root, spec.id)
                if getattr(c, "host", "") == "live"]
        if not live or found is None:
            return "none", None
        static = verdicts.control_static(found[0], found[1], root,
                                         anchors=resolution.anchors)[0]
        at_version = [c for c in live if c.static == static]
    if not at_version:
        return "none", None
    paths = tuple(sorted({packs._host_path(tuple(r[0]))
                          for c in at_version
                          for r in ((getattr(c, "reads", None) or {}).get("host") or ())
                          if isinstance(r, (list, tuple)) and r
                          and isinstance(r[0], (list, tuple))}))
    if paths:
        nc = spec.negative_control
        return "finding", packs.SealFinding(gate=spec.id,
                                            fixture=(nc.fixture if nc else "") or "",
                                            host_paths=paths)
    if admission.state in ("admitted", "pending"):
        return "sealed", None
    if admission.state == "not-admitted" \
            and verdicts.parse_token(admission.reason)[0] != verdicts.NOT_YET:
        return "refused", None
    return "stale", None


#: How `_doctor_seal_row` says a control above the tier that it neither ran nor
#: read: the kind `_recorded_seal` returned, and the clause after "not run:
#: above tier N, and". What slipped through (review of H6): every kind but
#: "sealed" read "no control entry at its version", false over an entry on
#: record at it.
_SEAL_LEFT_OUT = (
    ("none", "no control entry at its version"),
    ("stale", "its control entry at its version is on record but not current"),
    ("refused", "its control entry at its version is on record but not admitted"),
)


def _tag_carriers(collision: Any) -> str:
    """``carried by C3, C4`` or ``no claim carries it yet``."""
    if not collision.carried:
        return "no claim carries it yet"
    return f"carried by {_listed(list(collision.carried), ', ')}"


def _doctor_tags_row(results: list[dict], registry: gates.Registry, ledger: Any) -> None:
    """`pack-tags`: each claim tag that gates of two or more installed packs bind
    (`packs.tag_collisions`), naming the gates of each pack and the claims that
    carry it. A warning, never a FAIL: a gate lists every tag it bears on by
    design, and the fix is the claim's — the narrowest tag (docs/PACK_FORMAT.md).
    Always a row, so a clean project shows it looked. What slipped through
    (holdout, general packs): `doctor` diffed the packs' param keys and not
    their tags, so a claim tagged `connectivity` to mean "every net is routed"
    read a CAD assembly check's fail, and nothing had named the binding."""
    found = packs.tag_collisions(registry, getattr(ledger, "claims", None) or ())
    if not found:
        _check(results, "pack-tags", "ok",
               "no claim tag binds gates of more than one installed pack")
        return
    rows = [f"{c.tag!r} binds {c.binds()} ({_tag_carriers(c)})" for c in found]
    _check(results, "pack-tags", "warn",
           f"{len(found)} claim tag(s) bind gates of more than one installed pack: "
           + _listed(rows) + " — a claim that carries one is covered by every one of "
                             "those gates: give it a tag only the pack you mean binds "
                             "(each pack's PACK.md lists its tags)")


def _tag_lines(view: Ledger, registry: Any) -> list[str]:
    """`check`'s `note:` line for each claim tag a claim carries that gates of
    two or more installed packs bind (`packs.tag_collisions`). Never a status
    and never the exit code; `doctor`'s `pack-tags` row names the tags no claim
    carries yet too."""
    lines = []
    for c in packs.tag_collisions(registry, view.claims):
        if not c.carried:
            continue
        one = len(c.carried) == 1
        lines.append(f"note: {_listed(list(c.carried), ', ')} carr{'ies' if one else 'y'} "
                     f"the tag {c.tag!r}, which gates of {len(c.gates)} installed packs "
                     f"bind: {c.binds()} — give {'it' if one else 'each'} a tag only the "
                     f"pack you mean binds")
    return lines


def _doctor_tier(args: argparse.Namespace) -> int:
    """`doctor --tier`, else `DOCTOR_SEAL_TIER`."""
    tier = getattr(args, "tier", None)
    return DOCTOR_SEAL_TIER if tier is None else int(tier)


def _doctor_seal_row(results: list[dict], registry: gates.Registry,
                     host: gates.GateContext, *, root: str,
                     resolution: verdicts.Resolution, projection: Any = None,
                     ledger: Any = None, tier: int = DOCTOR_SEAL_TIER) -> None:
    """Invariant 5 at runtime: the pack controls up to `tier` run against THIS
    project's params, traced (`packs.seal_findings`), and each one above it read
    from its control entry at its version (`_recorded_seal`), which `check`
    recorded against these params. `pack validate` refuses an unsealed fixture
    before a pack ships; this is where a project finds out that one it
    installed — from before the detector, or from someone else — reads its host,
    so that its control fires here and may not fire in the next project. A
    temp `out_dir`, nothing written to the project. A control neither run nor
    read is named, with why (`_SEAL_LEFT_OUT`) and the command that runs it
    (`DOCTOR_SEAL_TIER`); one at or below the tier whose tool is missing here is
    read the same way, and counted apart from the ones above it."""
    pack_gates = [spec for spec in registry.specs() if (spec.pack or "").strip()]
    if not pack_gates:
        _check(results, "sealed-fixtures", "ok", "no pack gates installed")
        return
    try:
        findings = packs.seal_findings(registry, host, tier=tier)
    except NopekitError as exc:
        _check(results, "sealed-fixtures", "FAIL", f"the seal probe did not run: {exc}")
        return
    ran = missing = read_above = read_here = 0
    left_out: dict[str, dict[str, int]] = {}
    for spec in pack_gates:
        available = gates.availability(spec)[0]
        above = int(spec.tier) > tier
        if not above and available:
            ran += 1
            continue
        kind, finding = _recorded_seal(root, registry, spec, resolution, projection, ledger)
        if kind == "finding":
            findings.append(finding)
        elif kind == "sealed" and above:
            read_above += 1
        elif kind == "sealed":
            # At or below the tier, its tool missing here: read, and never
            # counted "above it" (review of H6: a tier-0 gate whose python
            # module is missing read as one above the tier).
            read_here += 1
        elif not available:
            missing += 1
        else:
            left_out.setdefault(kind, {})[spec.id] = int(spec.tier)
    said = [f"{ran} pack control(s) up to tier {tier} run against this project's params"]
    if read_above:
        said.append(f"{read_above} above it read from their control entries at their version")
    if read_here:
        said.append(f"{read_here} up to it not run here (tools missing), read from their "
                    f"control entries at their version")
    tail = ""
    for kind, clause in _SEAL_LEFT_OUT:
        ids = left_out.get(kind)
        if ids:
            tail += (f"; {len(ids)} not run: above tier {tier}, and {clause} "
                     f"({_listed(sorted(ids), ', ')})")
    if left_out:
        top = max(t for ids in left_out.values() for t in ids.values())
        tail += f" — `nopekit doctor --tier {top}` runs them"
    if missing:
        tail += f"; {missing} not run: tools missing here"
    if findings:
        shown = [f"{f.gate}: {f.fixture} reads the host's "
                 f"{', '.join(f.host_paths[:3])}"
                 + (f" (+{len(f.host_paths) - 3} more)" if len(f.host_paths) > 3 else "")
                 for f in findings]
        _check(results, "sealed-fixtures", "FAIL",
               _listed(shown) + " — a pack control must build its known-bad input from its "
                                "own selftest/baseline.json (SEALED, invariant 5)" + tail)
        return
    _check(results, "sealed-fixtures", "ok", ", ".join(said) + "; none reads them" + tail)


#: The legacy run history's directory, `.nopekit/runs/`. Nothing reads it
#: since checkpoint 1.2 (git and the verdict cache are the history, S-89); the
#: migration leaves it where it was, and `doctor` names it until it is removed.
_LEFTOVER_RUNS = "runs"


def _record_problems(root: str) -> list[str]:
    """Every record file the strict reader refuses, one sentence each — the
    project file first, then each kind's files in order. `[]` on a legacy
    project, whose one file is the ledger (its refusal is the load's own)."""
    if store.is_legacy(root):
        return []
    try:
        meta = store.read_project(root)
    except NopekitError as exc:
        return [str(exc)]
    problems: list[str] = []
    for kind in store.RECORD_DIRS:
        try:
            files = store._record_files(root, kind)
        except NopekitError as exc:
            problems.append(str(exc))
            continue
        for _stem, path in files:
            try:
                store.read_record(path, kind, model_entry=meta.model_entry)
            except NopekitError as exc:
                problems.append(str(exc))
    return problems


def _doctor_records_rows(results: list[dict], root: str, ledger: Ledger) -> None:
    """The rows about where the project's facts live: `records` (the layout, and
    what a legacy ledger will become), `run-history` (a leftover `runs/`), and
    `index` (does `.nopekit/ledger.json` agree with the records?).

    Each one WRITES NOTHING, and that is the design, not a limitation: a doctor
    that migrated a legacy project, or rebuilt the index it is comparing, would
    hide the problem from the next run — so a legacy ledger is migrated in
    memory only (`store.migrate_legacy(apply=False)`, the plan `check` would
    carry out) and "will migrate on next command" is said, not done. An index
    behind the records is a warning: it is what a hand edit leaves until the
    next command rebuilds it, and the records are the truth either way."""
    legacy = store.is_legacy(root)
    counts = (f"{len(ledger.claims)} claims, {len(ledger.params)} "
              f"{'params' if legacy else 'param records'}, "
              f"{len(ledger.inputs)} artifacts, {len(ledger.needs)} needs, "
              f"{len(ledger.decisions)} decisions")
    if legacy:
        plan = store.migrate_legacy(root, apply=False, when="",
                                    model_prose=modelio.static_param_prose)
        kinds: dict[str, int] = {}
        for rel_path in plan.files:
            kind = rel_path.split("/", 1)[0]
            if kind in store.RECORD_DIRS:
                kinds[kind] = kinds.get(kind, 0) + 1
        into = ", ".join(f"{kinds[k]} {k}/" for k in store.RECORD_DIRS if kinds.get(k))
        _check(results, "records", "warn",
               f"legacy {store.NOPEKIT_DIR}/{store.LEDGER_NAME} ({counts}), read in "
               f"memory — it will migrate on next command that writes (check, or a shim: "
               f"ingest, extract, decide, packs add, claim physical) into "
               f"{into or 'no record files'} and {store.NOPEKIT_DIR}/{store.PROJECT_NAME}; "
               f"doctor writes nothing")
    else:
        _check(results, "records", "ok", f"{counts} — every record file reads strictly")

    # The row names the directory and never opens a file in it: a corrupt run
    # file is no command's problem (`test_status_stale.RunHistoryIsGone` holds
    # doctor to never naming one), and the directory's name is said as `runs/`
    # under `.nopekit/` for the same test, which reads any row naming
    # `.nopekit/runs` as a reader of the history.
    runs = os.path.join(store.nopekit_dir(root), _LEFTOVER_RUNS)
    if os.path.isdir(runs):
        _check(results, "run-history", "warn",
               f"`{_LEFTOVER_RUNS}/` is left in `{store.NOPEKIT_DIR}/` from the run "
               f"history, and nothing reads it any more (git and the verdict cache are "
               f"the history) — remove it with `git rm -r`, when you are ready")

    if legacy:
        _check(results, "index", "ok",
               f"none: on a legacy project {store.NOPEKIT_DIR}/{store.LEDGER_NAME} is "
               f"still the records")
        return
    if not os.path.isfile(store.ledger_path(root)):
        _check(results, "index", "ok",
               f"not written yet — the next command writes {store.NOPEKIT_DIR}/"
               f"{store.LEDGER_NAME} from the records")
        return
    try:
        behind = store.agree(root)
    except (NopekitError, OSError) as exc:
        _check(results, "index", "warn", f"could not be compared with the records: {exc}")
        return
    _check(results, "index", "warn" if behind else "ok",
           f"{store.NOPEKIT_DIR}/{store.LEDGER_NAME} is behind the records: "
           f"{_listed(behind)} — any command but doctor rebuilds it; the records are "
           f"the truth" if behind else "agrees with the records")


def _doctor_results_rows(results: list[dict], root: str, ledger: Ledger) -> None:
    """`doctor`'s `results` rows (P2.5a-D21), over EVERY results file — the
    claims' and those no claim file holds (`Ledger.removed`): physical results
    recorded before they were bound to articles — their passes count for
    nothing until recorded again in a person's own shell — evidence files
    changed or missing since they were recorded, each worded for what it does
    to its entry, and a fail no claim file holds, a problem. One ok row when
    there is nothing to say. (A results file whose seal or chain is broken is
    refused by the strict reader, and named in the records rows with its fix.)

    What slipped through (review of P2.5a): the rows looped over the claims, so
    a claim file renamed away from its sealed fail left `doctor` printing
    "every physical result is sealed" beside a fail no reader looked at; and a
    fail's changed photo was told "its pass does not count", inviting a second
    fail — a fail counts whatever happens to its photo (R-3)."""
    said = report.HUMAN["physical"]
    legacy: list[str] = []
    moved: list[str] = []
    orphaned: list[str] = []
    removed = list(getattr(ledger, "removed", ()) or ())
    for claim in [*ledger.claims, *removed]:
        for entry in getattr(claim, "results", ()) or ():
            if not entry.channel and entry.passed is True:
                legacy.append(claim.id)
            for rel_path, digest in sorted((entry.evidence_sha256 or {}).items()):
                full = os.path.join(root, *str(rel_path).split("/"))
                now = sha256_file(full) if os.path.isfile(full) else None
                if now != digest:
                    moved.append(said["doctor_evidence"].format(
                        id=claim.id, path=report._one(rel_path),
                        how="is missing" if now is None else "changed",
                        then=said["doctor_evidence_pass" if entry.passed is True
                                  else "doctor_evidence_fail"]))
    for claim in removed:
        fails = [entry for entry in claim.results if entry.passed is not True]
        if fails:
            orphaned.append(said["doctor_removed"].format(
                id=claim.id, n=len(fails), detail=report._trunc(fails[-1].detail or
                                                                "no detail recorded", 80)))
        else:
            _check(results, "results", "warn", said["doctor_removed_passes"].format(
                id=claim.id))
    if legacy:
        ids = ", ".join(dict.fromkeys(legacy))
        _check(results, "results", "warn",
               f"{len(legacy)} pass(es) recorded before results were bound to articles "
               f"({ids}): they count for nothing until the person who tested each "
               f"records it again in their own shell")
    for line in moved:
        _check(results, "results", "warn", line)
    for line in orphaned:
        _check(results, "results", "FAIL", line)
    if not legacy and not moved and not removed:
        _check(results, "results", "ok",
               "every physical result is sealed and its evidence is as recorded")


#: The compound statements whose bodies run at module level when the module does.
_BLOCKS = tuple(getattr(ast, kind) for kind in ("If", "For", "AsyncFor", "While", "With",
                                                "AsyncWith", "Try", "TryStar")
                if hasattr(ast, kind))


def _bound_at_module(tree: Any, name: str) -> bool | None:
    """Whether module ``tree`` binds ``name`` at module level — a ``def`` or an
    ``async def``, a class, an assignment, an import, at the top or inside a
    top-level ``if``/``try``/``with``/``for``/``while`` — as `_load_generator`'s
    ``getattr`` would find it; ``None`` when a star import or a module
    ``__getattr__`` could bind it unseen. What slipped through (review of P2.5b,
    finding 14): only a top-level ``def`` counted, so ``print_package =
    side_profile`` read FAIL "has no function" while `export` loaded and ran
    it. *Rejected:* importing the module here (`doctor` runs no project code
    it can avoid; the generator runs at `export`)."""
    found = False
    unseen = False

    def names_of(target: Any) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            return [n for item in target.elts for n in names_of(item)]
        if isinstance(target, ast.Starred):
            return names_of(target.value)
        return []

    def visit(body: Iterable[Any]) -> None:
        nonlocal found, unseen
        for node in body:
            bound: list[str] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound = [node.name]
                if node.name == "__getattr__":
                    unseen = True
            elif isinstance(node, ast.Assign):
                bound = [n for target in node.targets for n in names_of(target)]
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                bound = names_of(node.target)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name == "*":
                        unseen = True
                    else:
                        bound.append(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                bound = names_of(node.target)
            if isinstance(node, (ast.With, ast.AsyncWith)):
                bound += [n for item in node.items if item.optional_vars is not None
                          for n in names_of(item.optional_vars)]
            if name in bound:
                found = True
            if isinstance(node, _BLOCKS):
                for field in ("body", "orelse", "finalbody"):
                    visit(getattr(node, field, None) or ())
                for handler in getattr(node, "handlers", None) or ():
                    visit(handler.body)

    visit(getattr(tree, "body", ()) or ())
    return True if found else (None if unseen else False)


def _doctor_requirement_rows(results: list[dict], ledger: Ledger) -> None:
    """`doctor`'s `requirements` row (SPEC decision 12), always present, writing
    nothing: a claim naming a requirement no file holds, or a requirement id that
    is also a claim's — problems, as a milestone requiring a missing claim is;
    else a requirement no claim serves — a warning (it reads Gap); else ok."""
    said = report.HUMAN["requirement"]
    held = {r.id for r in ledger.requirements}
    claim_ids = {c.id for c in ledger.claims}
    problems = [said["doctor_dangling"].format(claim=claim.id, id=rid)
                for claim in ledger.claims for rid in claim.requirements if rid not in held]
    problems += [f"requirements/{r.id}.json: {r.id} is also a claim id "
                 f"(claims/{r.id}.json) — rename one; why {r.id} would be a guess"
                 for r in ledger.requirements if r.id in claim_ids]
    for problem in problems:
        _check(results, "requirements", "FAIL", problem)
    if problems:
        return
    served = {rid for claim in ledger.claims for rid in claim.requirements}
    unserved = [r.id for r in ledger.requirements if r.id not in served]
    if unserved:
        _check(results, "requirements", "warn", said["doctor_unserved"].format(
            ids=_listed(unserved, ", "),
            gap=report.word(ClaimStatus.UNCLAIMED)))
    elif ledger.requirements:
        _check(results, "requirements", "ok",
               said["doctor_ok"].format(n=len(ledger.requirements)))
    else:
        _check(results, "requirements", "ok", said["doctor_none"])


def _doctor_people_row(results: list[dict], root: str, ledger: Ledger) -> None:
    """`doctor`'s `people` row (architecture phase 6, SPEC §0.3), always present,
    writing nothing, never a FAIL: whether a round here would commit — the
    people listed, and whether git's identity here is one of them. A project
    that commits nothing is not broken; it is a project whose history the
    person must keep by hand, and they should know.

    Every row's words go through ``format``, the none-listed row's too: its
    sentence spells the record's braces doubled, as every `HUMAN` template
    does. What slipped through (follow-up after phase 3b): that row alone was
    printed raw, and doctor told a person to add ``{{"name": ..., "email":
    ...}}`` to the project file."""
    said = report.HUMAN["round"]
    people = list(getattr(ledger.meta, "people", None) or [])
    names = ", ".join(f"{p.name} <{p.email}>" for p in people[:4]) \
        + (f", +{len(people) - 4} more" if len(people) > 4 else "")
    if not people:
        _check(results, "people", "warn", said["people_none"].format())
        return
    if not _cli.vcs.is_repo(root):
        _check(results, "people", "warn", said["people_no_repo"].format(n=len(people)))
        return
    who = _cli.vcs.ident(root)
    committer = _cli.vcs.committer_ident(root)
    if who is None or committer is None:
        _check(results, "people", "warn", said["people_no_identity"].format(n=len(people)))
    elif _cli.rounds.listed(people, who) is None:
        _check(results, "people", "warn", said["people_not_listed"].format(
            n=len(people), names=names, who=who))
    elif _cli.rounds.listed(people, committer) is None:
        _check(results, "people", "warn", said["people_committer_not_listed"].format(
            n=len(people), names=names, who=committer))
    else:
        _check(results, "people", "ok", said["people_ok"].format(n=len(people), names=names))


def _doctor_graph_rows(results: list[dict], root: str, ledger: Ledger, view: Ledger,
                       registry: Any, resolution: verdicts.Resolution, model: Any,
                       projection: Any, model_error: str) -> Any:
    """`doctor`'s `graph` row (architecture phase 3a, SPEC 19), always present,
    writing nothing: one FAIL per record pointer the graph cannot follow
    (`store.pointer_problems`, which the index names too) and per `PARAMS`
    grounding that names neither an input nor an assumption; else the graph's
    size and what it rests on. A pointer that is wrong makes no edge — a
    `rests on` that silently vanished would read as a pass resting on nothing."""
    problems = store.pointer_problems(ledger)
    input_ids = {a.id for a in ledger.inputs}
    kinds = {c.id: getattr(c.kind, "value", str(c.kind)) for c in ledger.claims}
    recorded = {p.name for p in ledger.params}
    views = _cli._shown_params(root, ledger, model, model_error, resolution, registry,
                          projection=projection)
    for view_ in views:
        if view_.name in recorded:
            continue                       # its record's pointers are named above
        for aid in view_.grounded_by:
            found = store.grounded_by_problem(view_.home or view_.name, view_.name, aid,
                                              input_ids, kinds)
            if found:
                problems.append(found)
    for problem in problems:
        _check(results, "graph", "FAIL", problem)
    if problems:
        return None
    traced = _cli._trace_for(root, model, projection, resolution)
    built = graph.of(root, view, resolution, registry, projection=projection, model=model,
                     views=views, bases=_cli._input_bases(root, ledger), trace=traced.trace)
    said = report.HUMAN["round"]
    detail = said["graph_ok"].format(
        n=len(built.nodes), m=len(built.edges),
        k=sum(1 for e in built.edges if e.type == "rests_on"),
        r=sum(1 for e in built.edges if e.type == "resolves"))
    if built.trace is None:
        detail += said["graph_untraced"]
    else:
        detail += said["graph_traced"].format(traced=decisions.traced_words(built.trace_round))
    _check(results, "graph", "ok", detail)
    return built


def _doctor_groups_row(results: list[dict], root: str, ledger: Ledger, view: Ledger,
                       registry: Any, resolution: verdicts.Resolution, model: Any,
                       projection: Any, model_error: str, built: Any = None) -> None:
    """`doctor`'s `groups` row (architecture phase 5, SPEC 17), always present:
    FAIL on what the index names (`store.group_problems`: a board member no
    claim holds, a claim on two boards, a value in two zones or stations) and,
    when the model loads, a zone member that is not a choice or a station
    member that is not a derived value — the judgement the index cannot make;
    else a warning for an empty group, for claims on no board beside board
    records, for more generated stations than the map reads well, and for a
    group id that is also a decision's or a milestone's (`why` shows the other
    first); else the groups' shape."""
    problems = list(store.group_problems(ledger))
    groups = list(ledger.groups or ())
    if isinstance(projection, Mapping) and not model_error:
        config = dict(projection.get("config") or {})
        derived = set(graph.derived_names(projection))
        for group in store.groups_in_order(groups, "zone"):
            for name in group.members:
                if name not in config:
                    close = difflib.get_close_matches(name, list(config), n=1, cutoff=0.6)
                    problems.append(f"zone {group.id} names {name}, which is not a choice of "
                                    f"the model"
                                    + (f" (did you mean {close[0]}?)" if close else ""))
        for group in store.groups_in_order(groups, "station"):
            for name in group.members:
                if name not in derived:
                    close = difflib.get_close_matches(name, sorted(derived), n=1, cutoff=0.6)
                    problems.append(f"station {group.id} names {name}, which is not a derived "
                                    f"value of the model"
                                    + (f" (did you mean {close[0]}?)" if close else ""))
    if problems:
        shown = "; ".join(problems[:3]) + (f"; +{len(problems) - 3} more"
                                          if len(problems) > 3 else "")
        _check(results, "groups", "FAIL", shown)
        return
    warns: list[str] = []
    for group in groups:
        if not group.members:
            warns.append(f"groups/{group.id}.json holds no members")
    boards = store.groups_in_order(groups, "board")
    if boards:
        on_board = {cid for board in boards for cid in board.members}
        loose = [c.id for c in ledger.claims if c.id not in on_board]
        if loose:
            warns.append(f"{len(loose)} claim(s) on no board ({', '.join(loose[:6])}"
                         f"{', ...' if len(loose) > 6 else ''}): the page shows them on the "
                         f"board Other")
    try:
        if built is None:                   # the graph row's, when it drew one
            built = graph.of(root, view, resolution, registry, projection=projection,
                             model=model, views=_cli._shown_params(
                                 root, ledger, model, model_error, resolution, registry,
                                 projection=projection), bases=_cli._input_bases(root, ledger),
                             trace=_cli._trace_for(root, model, projection, resolution).trace)
        lay = page.layout(view, built, projection=projection, registry=registry,
                          resolution=resolution) if groups or ledger.claims else None
    except Exception:                       # noqa: BLE001 - a row, never a crash of doctor
        lay = None
    if lay is not None:
        generated = sum(1 for s in lay.stations if s.generated)
        if generated > page.IMPLICIT_STATIONS_WARN:
            warns.append(f"{generated} shared values became stations on the map: name the ones "
                         f"that matter in groups/<id>.json (\"kind\": \"station\")")
    clash = {d.id for d in ledger.decisions} | {m.id for m in ledger.milestones}
    for group in groups:
        if group.id in clash:
            warns.append(f"group {group.id} has the id of a decision or a milestone: `why "
                         f"{group.id}` shows the other first")
    if warns:
        _check(results, "groups", "warn", "; ".join(warns[:3])
               + (f"; +{len(warns) - 3} more" if len(warns) > 3 else ""))
        return
    if not groups:
        _check(results, "groups", "ok", "no groups: every claim shows on one board")
        return
    counts = {kind: len(store.groups_in_order(groups, kind))
              for kind in ("board", "zone", "station")}
    _check(results, "groups", "ok",
           f"{counts['board']} board(s), {counts['zone']} zone(s), {counts['station']} "
           f"station(s); every claim sits on one board" if boards else
           f"{counts['zone']} zone(s), {counts['station']} station(s); no board records: "
           f"every claim shows on one board")


def _doctor_hook_row(results: list[dict], root: str) -> None:
    """`doctor`'s `lint hook` row (standalone lint): present only once the
    repository holds a ``cand/*`` line, so a project that keeps no line reads as
    it always did. ok when the hook is installed and this checkout's; a warning
    otherwise, never a FAIL — without the hook `nopekit candidate` still judges
    what it commits, and what goes unjudged is the commit made by hand."""
    lines = _cli.vcs.ref_tips(root, receive.CAND_PREFIX) if _cli.vcs.is_repo(root) else None
    if not lines:
        return
    found = _cli._hook_state(root)
    _check(results, "lint hook", "ok" if found.state == "current" else "warn",
           found.line.partition(": ")[2])


def _doctor_readme_row(results: list[dict], root: str) -> None:
    """`doctor`'s `readme` row (SPEC 36): a warning, never a FAIL, when
    `README.md` lacks the Made-with-nopekit block — a project made before
    `init` wrote it; `nopekit site badge` adds it."""
    try:
        with open(os.path.join(root, "README.md"), "r", encoding="utf-8",
                  errors="replace") as fh:
            text = fh.read()
    except OSError:
        text = None
    if text is None or not store.readme_has_badge(text):
        _check(results, "readme", "warn", "README.md has no Made-with-nopekit block: "
                                          "`nopekit site badge` adds it at the bottom")
    else:
        _check(results, "readme", "ok", "README.md carries the Made-with-nopekit block")


def _doctor_round_row(results: list[dict], root: str, ledger: Ledger, model: Any,
                      projection: Any, resolution: verdicts.Resolution, registry: Any,
                      view: Ledger, model_error: str) -> None:
    """`doctor`'s `round` row (architecture phase 3a, SPEC 18): the round
    record's state, never a FAIL — it is an output, and nothing reads it for
    truth. Warns when it is behind, edited by hand, unreadable or newer."""
    found = _cli._round_state(root, ledger, model, projection, resolution, registry, view,
                         model_error=model_error)
    _check(results, "round", "ok" if found.state in ("absent", "current") else "warn",
           _cli._round_state_line(found))


def _trace_lines(root: str, found: derivation.TraceRead) -> list[str]:
    """The sentence `status` prints, and `doctor`'s row warns with, when the
    trace is not the current design's (architecture phase 3b) — ``[]`` when
    it is current and every file of its key reads: the clean bracket's status
    is unchanged."""
    said = report.HUMAN["trace"]
    lines: list[str] = []
    for path, state, _line in found.problems:
        lines.append(said["status_edited"].format(path=path, state=state))
    if found.state == "unrecorded":
        lines.append(said["status_unrecorded"].format(why=said["unrecorded_why"]))
    elif found.state == "none":
        pid = derivation.live_holder(root)
        held = derivation.scratch_state(root, found.key)
        if pid is not None:
            lines.append(said["status_running"].format(pid=pid, log=derivation.LOG_REL))
        elif held.get("incomplete"):
            suggest = max(float(held.get("timeout") or 0.0) * 2.0,
                          derivation.BUILD_TIMEOUT_FLOOR)
            lines.append(said["status_incomplete"].format(k=len(held["incomplete"]),
                                                          s=suggest))
        elif not found.problems:
            lines.append(said["status_none"])
    return lines


def _amber_line(found: derivation.TraceRead,
                states: Mapping[str, derivation.Amber]) -> str:
    """`status`'s ``amber:`` line: each Checked claim whose amber is not
    ``holds``, capped at eight — or ``""``. An untraced claim is named only
    when the design has a trace (otherwise the ``trace:`` line says it)."""
    said = report.HUMAN["trace"]
    items = []
    for cid, amber in states.items():
        if amber.state == "holds" or (amber.state == "untraced" and found.state != "current"):
            continue
        items.append(said["status_item"].format(id=cid, words=derivation.amber_words(amber)))
    if not items:
        return ""
    shown = " · ".join(items[:8]) + (said["and_more"].format(n=len(items) - 8)
                                     if len(items) > 8 else "")
    return said["amber_head"].format(items=shown)


def _doctor_trace_row(results: list[dict], root: str, ledger: Ledger, model: Any,
                      projection: Any, resolution: verdicts.Resolution, registry: Any,
                      view: Ledger, built: Any) -> None:
    """`doctor`'s `trace` row (architecture phase 3b), never a FAIL: the trace
    is an observation the map draws, not a record. Ok when the current design
    has one; a warning with `status`'s sentence otherwise, for an edited file,
    and past twenty trace files of other designs."""
    if model is None:
        return
    found = _cli._trace_for(root, model, projection, resolution)
    said = report.HUMAN["trace"]
    warns = [line.split(": ", 1)[1] if line.startswith("trace: ") else line
             for line in _trace_lines(root, found)]
    count, size = derivation.other_designs(root, found.key)
    if count > 20:
        warns.append(said["doctor_others"].format(m=count, size=human_bytes(size)))
    if warns:
        _check(results, "trace", "warn", "; ".join(warns))
        return
    if found.trace is None:
        return
    trace = found.trace
    _check(results, "trace", "ok", said["doctor_ok"].format(
        n=len(trace.observed), k=len(trace.skipped), a=len(trace.after), t=len(trace.ties)))


def _doctor_decision_rows(results: list[dict], root: str, ledger: Ledger) -> None:
    """`doctor`'s `decisions` row (SPEC 14), always present, writing nothing and
    never a FAIL: a return condition or an input naming no record, a preference
    file no decision holds, and each preferred_against rejection its person has
    not recorded — warnings, since none moves a status."""
    said = report.HUMAN["rejection"]
    claim_ids = {c.id for c in ledger.claims}
    input_ids = {a.id for a in ledger.inputs}
    decision_ids = {d.id for d in ledger.decisions}
    warnings: list[str] = []
    unrecorded: list[str] = []
    m = 0
    for decision in ledger.decisions:
        for i, item in enumerate(decision.rejected or ()):
            m += 1
            where = f"decisions/{decision.id}.json rejected[{i}]"
            cond = getattr(item, "returns_if", None)
            cid = getattr(cond, "claim", "") if cond is not None else ""
            if cid and cid not in claim_ids:
                warnings.append(said["doctor_dangling"].format(
                    where=where + ".returns_if", what=repr(cid), home=f"claims/{cid}.json"))
            aid = getattr(item, "input", "") or ""
            if aid and aid not in input_ids:
                warnings.append(said["doctor_dangling"].format(
                    where=where + ".input", what=repr(aid), home=f"inputs/{aid}.json"))
            state = claims.preference_state(decision, item)
            if state is not None and state.state != "recorded":
                unrecorded.append(said["doctor_unrecorded_item"].format(
                    decision=decision.id, value=report._one(item.value),
                    name=report._one(state.name)))
    for stem, _path in store._record_files(root, "preferences"):
        if stem not in decision_ids:
            warnings.append(said["doctor_orphan"].format(id=stem))
    if unrecorded:
        warnings.append(said["doctor_unrecorded"].format(k=len(unrecorded),
                                                         items=_listed(unrecorded)))
    if warnings:
        _check(results, "decisions", "warn", _listed(warnings))
    elif m:
        _check(results, "decisions", "ok", said["doctor_ok"].format(
            n=len(ledger.decisions), m=m))
    else:
        _check(results, "decisions", "ok", said["doctor_none"])


def _doctor_basis_rows(results: list[dict], root: str, ledger: Ledger, registry: Any) -> None:
    """`doctor`'s `basis` row (SPEC 38), always present, never a FAIL: the
    evaluators that declare no basis (they show as undeclared), and the inputs
    naming a proposer no discoverable pack declares."""
    said = report.HUMAN["basis"]
    undeclared = gates.registry_summary(registry)["undeclared_basis"]
    found = packs.proposers(root) if any(a.proposer for a in ledger.inputs) else {}
    orphans = [a.id for a in ledger.inputs if a.proposer and a.proposer not in found]
    warnings: list[str] = []
    if undeclared:
        warnings.append(said["doctor_undeclared"].format(n=len(undeclared),
                                                         ids=_listed(undeclared, ", ")))
    if orphans:
        warnings.append(said["doctor_inputs"].format(k=len(orphans),
                                                     ids=_listed(orphans, ", ")))
    if warnings:
        _check(results, "basis", "warn", "; ".join(warnings))
    else:
        _check(results, "basis", "ok", said["doctor_ok"])


def _doctor_milestone_rows(results: list[dict], root: str, ledger: Ledger) -> None:
    """`doctor`'s P2.5b rows, each writing nothing:

    * `milestones` — a required id no claim file holds (the milestone reads
      unresolved, `missing`, and no export can write), a generator that does not
      resolve to a `.py` file and a function in it — problems;
    * `exports` — a package file in `out/<m>/` edited after its export, or one
      no export wrote (a problem: the next export refuses to replace it), a
      leftover `.tmp-`/`.old-` scratch directory (a problem), and — a note —
      the last export's package not here (`out/` is an ignored output: a fresh
      clone has none);
    * `report` — a leftover `docs/readiness.md`, which nothing writes since
      `REPORT.md` replaced it (S-41): a warning, never deleted (a command
      removing a tracked file it did not write is invariant 8's failure)."""
    claim_ids = {c.id for c in ledger.claims}
    problems = []
    warnings = []
    for milestone in ledger.milestones:
        missing = [cid for cid in milestone.requires if cid not in claim_ids]
        if missing:
            problems.append(f"milestones/{milestone.id}.json requires {', '.join(missing)}, "
                            f"which no claim file holds — {milestone.id} can never be ready")
        if milestone.generator:
            try:
                path, name = store.generator_parts(milestone.generator)
            except NopekitError as exc:
                problems.append(f"milestones/{milestone.id}.json: {exc}")
                continue
            full = os.path.join(root, *path.split("/"))
            if not os.path.isfile(full):
                problems.append(f"milestones/{milestone.id}.json: its generator {path} does "
                                f"not exist")
                continue
            try:
                with open(full, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
            except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                problems.append(f"milestones/{milestone.id}.json: its generator {path} does "
                                f"not parse ({exc})")
                continue
            bound = _bound_at_module(tree, name)
            if bound is None:
                warnings.append(f"milestones/{milestone.id}.json: {path} may bind {name} in a "
                                f"way doctor cannot see without running it — nopekit "
                                f"export {milestone.id} --dry-run loads it")
            elif not bound:
                problems.append(f"milestones/{milestone.id}.json: {path} has no function "
                                f"{name}")
    for problem in problems:
        _check(results, "milestones", "FAIL", problem)
    for warning in warnings if not problems else ():
        _check(results, "milestones", "warn", warning)
    if not problems and not warnings:
        n = len(ledger.milestones)
        _check(results, "milestones", "ok",
               f"{n} milestone(s), each requiring claims that exist" if n
               else "none declared — a milestone is milestones/<name>.json")

    base = os.path.join(root, store.PACKAGES_NAME)
    rows = []
    notes = []
    try:
        leftovers = sorted(name for name in os.listdir(base)
                           if name.startswith(".") and any(
                               mark in name for mark in (".tmp-", ".old-", ".new-", ".copy-")))
    except OSError:
        leftovers = []
    for name in leftovers:
        rows.append(f"{store.PACKAGES_NAME}/{name} is a package an export built or set "
                    f"aside and did not finish — remove it")
    for milestone in ledger.milestones:
        mine = [e for e in ledger.exports if e.milestone == milestone.id]
        here = os.path.isdir(os.path.join(base, milestone.id))
        if not mine and not here:
            continue
        if not here:
            notes.append(f"the last export of {milestone.id}'s package is not here "
                          f"({store.PACKAGES_NAME}/ is an output git ignores) — nopekit "
                          f"export {milestone.id} writes it again")
            continue
        # A package with no export record is judged too (review of P2.5b,
        # finding 9: `if not mine: continue` read "each package as it was
        # written" over one the next export refuses whole).
        for kind, rel_path in milestones.package_problems(root, milestone.id, ledger.exports):
            rows.append(f"{store.PACKAGES_NAME}/{milestone.id}/{rel_path} "
                        + ("was edited after its export" if kind == "edited"
                           else "was not written by an export")
                        + f" — the next export of {milestone.id} refuses to replace it")
    for row in rows:
        _check(results, "exports", "FAIL", row)
    if not rows:
        _check(results, "exports", "ok",
               "; ".join(notes) if notes else
               f"{len(ledger.exports)} export(s) recorded, each package as it was written")

    leftover = store.project_paths(root)["readiness"]
    if os.path.isfile(leftover):
        _check(results, "report", "warn",
               "docs/readiness.md is no longer written — REPORT.md is, and is ignored: "
               "git rm docs/readiness.md")
    else:
        _check(results, "report", "ok",
               "REPORT.md is the readiness report, an output (`nopekit report --write`)")


def cmd_doctor(args: argparse.Namespace) -> int:
    """Everything that could be wrong with this environment, in one pass.

    This is the first thing anyone runs when confused, so it is diagnostic rather
    than decorative: every row names what was checked, what was found, and — when
    it is wrong — what to do. It survives every failure it reports (a broken
    pack, a model that will not import, a corrupt cache entry), because a doctor
    that dies on the first problem cannot tell you about the second.

    Since 1.2 it is also where a human learns what the verdict cache cannot key
    on and the resolver will not say in a status line (spec §4 U23): entries
    recorded under other library versions, opaque channels, ignored entries, two
    outcomes for one input, unsealed pack controls, undeclared third-party
    imports, environment reads, module-level memos, imports of a module a value
    names, gates keyed by their defining file, controls pending
    re-verification, and verdicts of gates no longer registered. None of
    those changes a claim's status by itself, which is exactly why `check` and
    `status` are the wrong place to hear about them. No staleness row: which
    gates are current is `status`'s `stale:` block, per gate, from the resolver.
    It never writes, and it runs no project gate — only pack controls, traced,
    into a temp directory, to see whether they read their host: those up to
    `--tier` (default `DOCTOR_SEAL_TIER`, 0: seconds), and none above it. A
    control above the tier is read from its control entry at its version, which
    `check` recorded against this project's params, and one with no such entry
    is named with the command that runs it (`_doctor_seal_row`). It also names
    each claim tag that gates of two or more installed packs bind (`pack-tags`,
    `packs.tag_collisions`), from the registry alone.

    From checkpoint 1.3 it also says where the project's facts live, and still
    writes nothing (`_doctor_records_rows`): `records` — the record files, each
    one the strict reader refuses a FAIL row of its own (the load stops at the
    first, and a human needs the list), or, on a legacy project, the ledger read
    in memory and what it "will migrate on next command" into, never migrated
    here; `run-history` — a leftover `.nopekit/runs/`; `index` — whether
    `.nopekit/ledger.json` agrees with the records, never rebuilt here (it is
    the one command `_touch_index` skips). From architecture phase 3a, `graph`
    — the record pointers the typed graph cannot follow, a FAIL each — and
    `round` — the round record's state, a warning when it is behind, edited,
    unreadable or newer, never a FAIL (it is an output).

    Exit 1 on any FAIL so it is usable in CI as an environment gate. Warnings do
    not fail: a solver that is not installed here is a real fact about the
    machine, and it is already visible as BLOCKED in the readiness report.
    """
    results: list[dict] = []

    version = ".".join(str(part) for part in _cli.sys.version_info[:3])
    _check(results, "python",
           "ok" if _cli.sys.version_info >= (3, 10) else "FAIL",
           f"{version} at {_cli.sys.executable} ({platform.system()}) — needs >= 3.10")
    _check(results, "spine", "ok",
           f"nopekit {__version__} from {os.path.dirname(os.path.abspath(__file__))}")

    # `require_root`'s own message, not a second spelling of it. What slipped
    # through (S-64): this line said "no .nopekit/ in <dir> or any parent" after
    # the marker became a FILE and the walk began stopping at `.git`, so doctor
    # told a user standing beside a bare `.nopekit/`, or in a worktree whose
    # trunk is a project, that the directory it could see was not there.
    try:
        root = store.require_root(getattr(args, "dir", None))
    except NopekitError as exc:
        _check(results, "project", "FAIL", str(exc))
        return _doctor_finish(args, results)
    _check(results, "project", "ok", root)

    try:
        ledger = _cli._load(root)
    except NopekitError as exc:
        # One FAIL row per record the strict reader refuses, never an exit 2:
        # `doctor` is where a human finds out WHICH files, and the load stops at
        # the first.
        for problem in _record_problems(root) or [str(exc)]:
            # A results file refused for a broken seal is its own row (P2.5a-D21):
            # doctor never crashes on it, and it names the file and the fix.
            _check(results, "results" if problem.startswith("results/") else "records",
                   "FAIL", problem)
        return _doctor_finish(args, results)
    _doctor_records_rows(results, root, ledger)
    _doctor_results_rows(results, root, ledger)
    _doctor_milestone_rows(results, root, ledger)
    _cli._doctor_requirement_rows(results, ledger)
    _doctor_people_row(results, root, ledger)
    _doctor_hook_row(results, root)

    paths = store.project_paths(root)
    missing = [key for key in ("out", "inputs", "docs", "model")
               if not os.path.isdir(paths[key])]
    _check(results, "layout", "warn" if missing else "ok",
           f"missing: {', '.join(missing)} (recreated on demand)" if missing
           else "all well-known directories present")

    registry, pack_problems = _cli._registry(root, ledger, strict=False)
    for problem in pack_problems:
        _check(results, "gate-loading", "FAIL", problem)

    installed = packs.installed(root, ledger=ledger)
    available = packs.available(root)
    unfound = [name for name in installed if not packs.find(name, root)]
    # Say WHERE the installed packs resolved from. A stale copy is indistinguishable
    # from a current one until something prints the path: a tester pulled a pack fix,
    # the new gate did not appear, and `doctor` reported the pack as present and fine
    # because the live copy was the one inside the installed wheel.
    origins: dict[str, list[str]] = {}
    for name in installed:
        directory = packs.find(name, root)
        if directory:
            origins.setdefault(packs.origin_of(directory, root), []).append(name)
    where = "; ".join(f"{origin}: {', '.join(sorted(names))}"
                      for origin, names in sorted(origins.items()))
    _check(results, "packs", "FAIL" if unfound else "ok",
           f"{len(installed)} installed ({', '.join(installed) or 'none'}), "
           f"{len(available)} discoverable"
           + (f" — from {where}" if where else "")
           + (f" — NOT FOUND: {', '.join(unfound)}" if unfound else ""))
    if origins.get("bundled"):
        _check(results, "pack-source", "ok",
               f"bundled packs load from {packs.BUNDLED_PACKS} — a checkout edited "
               f"elsewhere does not take effect until it is reinstalled")
    if not pack_problems and not available:
        _check(results, "pack-search", "warn",
               "no packs on any search path: "
               + ", ".join(packs.search_paths(root, existing_only=False)))

    summary = gates.registry_summary(registry)
    uncontrolled = summary["without_negative_control"]
    gate_status = "FAIL" if uncontrolled else ("warn" if not summary["gates"] else "ok")
    _check(results, "gates", gate_status,
           f"{summary['gates']} registered, {summary['tier0']} at tier 0, "
           f"{summary['available']} runnable here"
           + (f" — NO NEGATIVE CONTROL: {', '.join(uncontrolled)}" if uncontrolled
              else "" if summary["gates"] else " — nothing can be checked yet"))
    # A prerequisite nothing registers reads "not registered" at every check and
    # Skips its dependent (P2.2-D14): name each, with the fix. A problem, not a
    # warning — every claim the dependent covers is unresolved until it is.
    for row in summary["unregistered_prerequisites"]:
        _check(results, "prerequisite", "FAIL",
               f"{row['gate']}: prerequisite {row['need']} is not registered — install "
               f"the pack that provides it, or remove the edge")
    # Where the crash rows go once the resolution is known (below): above every
    # row about a missing tool (invariant 2).
    crash_at = len(results)
    for row in summary["unavailable"]:
        _check(results, "gate-tool", "warn", f"{row['gate']}: {row['reason']}")
    for tool in summary["requires_tools"]:
        found = shutil.which(tool)
        _check(results, "tool", "ok" if found else "warn",
               f"{tool}: {found or 'not on PATH — gates needing it will SKIP, not fail'}")
    # The tools the views draw with (issue #15, B.7): a missing one leaves a
    # picture out and moves no status, and its row says so. What slipped
    # through before: `doctor` named only the gates' tools, so a person with
    # no ParaView read every row ok beside a CFD card with no pictures.
    view_registry, view_problems = _cli._view_registry(root, ledger, strict=False)
    for problem in view_problems:
        _check(results, "views", "warn", problem)
    for ok, words in site.view_tool_rows(view_registry, root,
                                         skip=summary["requires_tools"]):
        _check(results, "view-tool", "ok" if ok else "warn", words)

    model = None
    projection = None
    model_error = ""
    if not (ledger.meta.model_entry or "").strip():
        _check(results, "model", "warn", _cli._no_entry(root))
    else:
        try:
            model, projection = _cli._projection(root, ledger)
        except NopekitError as exc:
            model_error = str(exc)
            _check(results, "model", "FAIL", str(exc).replace("\n", " "))
        else:
            _check(results, "model", "ok",
                   f"{model.entry} loads, hash {modelio.model_hash(projection)}, "
                   f"{len(model.params)} params")

    if model is not None:
        try:
            deterministic, detail = modelio.check_determinism(model, 2)
        except NopekitError as exc:
            _check(results, "model-determinism", "FAIL", str(exc).replace("\n", " "))
        else:
            _check(results, "model-determinism", "ok" if deterministic else "FAIL", detail)
        # Over the view `status`, the report and the page judge too — never the
        # model alone, which called a field a record defends undefended while
        # `status` read the records alone and disagreed both ways (review, 1.3).
        undocumented = modelio.undefended_params(
            _cli._param_views(root, ledger, model, model_error))
        _check(results, "model-provenance", "warn" if undocumented else "ok",
               f"{len(undocumented)} param(s) with no rationale: "
               f"{', '.join(undocumented[:6])}" if undocumented
               else "every param carries a rationale")
        # Off the records (`modelio.orphan_params`): a param record whose field
        # the model no longer defines. A parameter the model owns entirely has
        # no record, and is no orphan.
        orphans = modelio.orphan_params(ledger, model)
        _check(results, "model-params", "warn" if orphans else "ok",
               f"{len(orphans)} param record(s) the model no longer defines: "
               f"{', '.join(orphans[:6])} — renamed, or removed and still grounded"
               if orphans else f"{len(model.params)} param(s); every param record "
                               f"names one the model defines")

    # Two packs, one word, two meanings. The spine knows which packs are installed
    # and what each of them reads, so a collision between their key vocabularies is
    # something it can DIFF rather than something a user discovers from a verdict
    # about the wrong object. The case this exists for: `cad-solid` reads `bbox_mm`
    # as the assembly envelope and `fdm-print` reads it as one part in print
    # orientation, so a project with both — every mechanical project — got a 480 mm
    # boat measured against a 220 mm printer bed, or an envelope claim that
    # silently went unheld. A warning, not a failure: the collision is latent until
    # the project publishes the bare key, and `live` says when it has.
    flat_keys, _conflicts = modelio.flat_params(projection)
    for collision in packs.key_collisions(installed, root, projection_keys=flat_keys):
        meanings = "; ".join(
            f"{name}: {_first_sentence(collision.meanings.get(name))}"
            for name in collision.packs)
        _check(results, "pack-keys", "warn",
               f"{collision.key!r} is read by {' and '.join(collision.packs)} with "
               f"different meanings"
               + (" AND THIS PROJECT PUBLISHES IT" if collision.live else
                  " (this project does not publish it yet)")
               + f" — {collision.fix()}. {meanings}")

    # Two packs, one TAG: a claim that carries it is covered by the gates of
    # both, so a verdict about another object reads on it. One row, always
    # there, a warning (it moves no status), with the carried tags first.
    _doctor_tags_row(results, registry, ledger)

    # No global staleness row: one hash of the projection against the last
    # sweep's said THAT something moved, never which check it touched, and a
    # model that did not load compared equal (S-21). Which gates are current is
    # `status`'s `stale:` block now, per gate, from the resolver.
    view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                 now=_cli.utcnow_iso(), model=model)
    problems, orphans = _ledger_problems(root, view, registry)
    _check(results, "ledger-integrity", "FAIL" if problems else "ok",
           _listed(problems) if problems else "records all resolve")
    _check(results, "orphan-entries", "warn" if orphans else "ok",
           _listed(orphans) if orphans
           else "every cached verdict belongs to a gate registered here")
    # Each gate whose effective verdict at its current inputs is a crash, in a
    # loud row ABOVE the missing-tool rows, from the resolution alone — no gate
    # runs here. What slipped through (P2.0 F-4): doctor had two rows for a
    # missing tool and none for a gate that crashes, so the command people run
    # when confused ranked the dull case above the broken evaluator. `ERR` is
    # not a FAIL: a crash is a fact about an evaluator, not this environment,
    # and `doctor` exits 1 only for the environment.
    registered = set(registry.ids())
    crashes = [_tagged_row("gate-error", "ERR",
                           f"{v.gate}: errored at its current inputs — "
                           f"{(str(v.error).splitlines() or [''])[0]} "
                           f"(`nopekit gate show {v.gate}`)")
               for v in resolution.verdicts
               if v.gate in registered and v.outcome == "error"
               and not getattr(v, "unqualified", "")]
    results[crash_at:crash_at] = crashes
    _doctor_cache_rows(results, root, registry, resolution, projection, ledger=ledger,
                       model=model)
    _doctor_qualification_rows(results, root, registry, resolution, projection=projection,
                               ledger=ledger)
    # P2.4-D13: an evaluator judging against a limit of its own that is not its
    # claim's — a warning, never a status (S-35) — over current verdicts only.
    # The row is always there (review of P2.4): it appeared only when it warned,
    # so a reader could not tell it had run, and the count of diagnostics moved
    # with the outcome. Each covering evaluator it compared no limit of because
    # its result is not current here is named, with why, and one not registered
    # here apart (`_limits_left_out`).
    parted = _cli._limit_lines(view, resolution.stale_gates)
    said = report.HUMAN["acceptance"]
    if parted:
        detail = said["doctor_warn"].format(
            n=len(parted), list="; ".join(line.split(": ", 1)[1] for line in parted))
    else:
        detail = said["doctor_ok"]
    left_out = _cli._limits_left_out(view, resolution, registry)
    if left_out:
        detail += "; " + left_out
    _check(results, "limits", "warn" if parted else "ok", detail)
    # SPEC decision 13: the evaluators claims' mechanisms name, against the
    # registry — always a row, never a FAIL: a cross-check is not an integrity
    # fault, and it moves no status.
    said = report.HUMAN["mechanism"]
    named = [p for p in claims.mechanism_problems(view, registry)]
    if named:
        _check(results, "mechanisms", "warn", said["doctor_warn"].format(
            n=len(named), list=_listed([report.mechanism_problem_words(p) for p in named])))
    elif any(getattr(c, "evaluators", None) for c in view.claims):
        _check(results, "mechanisms", "ok", said["doctor_ok"])
    else:
        _check(results, "mechanisms", "ok", said["doctor_none"])
    _doctor_decision_rows(results, root, view)
    _doctor_basis_rows(results, root, view, registry)
    built = _doctor_graph_rows(results, root, ledger, view, registry, resolution, model,
                               projection, model_error)
    _doctor_groups_row(results, root, ledger, view, registry, resolution, model, projection,
                       model_error, built=built)
    _doctor_round_row(results, root, ledger, model, projection, resolution, registry, view,
                      model_error)
    _doctor_trace_row(results, root, ledger, model, projection, resolution, registry, view,
                      built)
    _doctor_seal_row(results, registry,
                     _cli._context(root, ledger, model, projection, _cli.ALL_TIERS, quiet=True),
                     root=root, resolution=resolution, projection=projection, ledger=ledger,
                     tier=_doctor_tier(args))

    site_info = _cli._site_state(root, resolved=(
        view, registry, resolution,
        _cli._shown_params(root, ledger, model, model_error, resolution, registry,
                      projection=projection), model, projection))
    if site_info["present"]:
        # Only when there is a site. A doctor row about a surface the project
        # never opted into is a row that is always there and never actionable,
        # and the ones that are actionable get read less for it.
        if site_info["error"]:
            _check(results, "site", "FAIL",
                   f"{site_info['state']}: {site_info['error']} — "
                   f"`nopekit site build` rewrites it")
        elif not site_info["built"]:
            _check(results, "site", "warn",
                   "scaffolded but never built — `nopekit site build`")
        elif site_info.get("edited"):
            # Invariant 14: a baked file edited by hand is a FAIL — the page
            # would say what no producer said.
            _check(results, "site", "FAIL", f"{site_info['edited'][0]} — `nopekit site build`")
        else:
            dangling = len(site_info["locator_problems"])
            # Dangling locators are a WARNING, not a failure: the verdicts and
            # claims on the page are still true, and the overlay is the part
            # that is wrong. But never silent — a gate that believes it is
            # drawing and is not looks exactly like a gate that found nothing.
            outline = site_info.get("outline")
            old_shell = outline is None or outline < page.OUTLINE
            # The two pages: a root page from before them is a warning too, in
            # `site build`'s and `site status`'s words.
            old_layout = bool(site_info.get("old_layout"))
            # The text written before the latest results is the `site text` row's,
            # so a stale piece of prose is one warning, never two.
            status = "warn" if (site_info["stale"] or dangling or old_shell
                                or old_layout) else "ok"
            detail = (f"{len(site_info['views'])} view(s), built "
                      f"{site_info['built_at'] or '(time unknown)'}"
                      f"{' (' + site_info['age'] + ')' if site_info['age'] else ''}, "
                      f"{site_info['stale_reason']}")
            if dangling:
                detail += (f" — {dangling} locator(s) point at a view or node that does "
                           f"not exist (`nopekit site status`)")
            if old_shell:
                detail += f" — {site.outline_problem(root)}"
            if old_layout:
                detail += f" — {site.OLD_LAYOUT_WARNING}"
            # A vendor/ that lacks a file the page imports (review of SPEC 40).
            if site_info.get("vendor_missing") and not site_info["vendored"] \
                    and site_info.get("vendor_files"):
                status = "warn"
                detail += f" — three.js {_cli._vendor_words(site_info)}"
            served = _cli._serve_state(root)
            if served.state == "running":
                detail += f" — live at {served.url} (pid {served.pid})"
            _check(results, "site", status, detail)
        prose_rows = [row for row in site_info.get("prose") or ()]
        if prose_rows:
            behind = [row for row in prose_rows
                      if row.get("subject") and row.get("stamp") != "current"]
            loose = [row for row in prose_rows if not row.get("subject")]
            if behind or loose:
                bits = [f"{row['file']} is {'not stamped' if row['stamp'] == 'unstamped' else 'written before the latest results'}: read it again, then `nopekit site stamp {row['subject']}`"
                        for row in behind]
                bits += [f"{row['file']} names no board: it is not on the page" for row in loose]
                _check(results, "site text", "warn", "; ".join(bits[:3])
                       + (f"; +{len(bits) - 3} more" if len(bits) > 3 else ""))
            else:
                _check(results, "site text", "ok",
                       f"{len(prose_rows)} text(s), each stamped against the current results")

    _doctor_visual_row(results, root, view, resolution, registry, view_registry)
    _doctor_readme_row(results, root)

    lock = _cli._lock(root)
    age = lock.age()
    if age is not None:
        holder = lock.holder()
        _check(results, "lock", "warn",
               f"{_cli.LOCK_NAME} held by pid {holder.get('pid', '?')} for "
               f"{human_duration(age)} — another run is in progress, or crashed")

    return _doctor_finish(args, results)


def _doctor_visual_row(results: list[dict], root: str, view: Any, resolution: Any,
                       registry: gates.Registry, view_registry: Any) -> None:
    """Doctor check for E46: every measurable claim covered by a ran
    project-local falsifier must carry a verdict-bound visualization."""
    from .models import ClaimKind
    bound_gates = {
        str(getattr(spec, "evidence_of", "") or "")
        for spec in (view_registry.specs() if view_registry is not None else ())
        if getattr(spec, "evidence_of", "")
    }
    verdicts_by_gate = {v.gate: v for v in (getattr(resolution, "verdicts", None) or ())}
    figures_root = os.path.join(root, site.SITE_DIR, page.FIGURES_DIR)

    def _gate_has_visual(gid: str) -> bool:
        if gid in bound_gates:
            return True
        v = verdicts_by_gate.get(gid)
        if v is not None:
            for item in (getattr(v, "evidence", None) or ()):
                if isinstance(item, str) and item.lower().endswith(receive.VISUAL_EXTS):
                    return True
        gdir = os.path.join(figures_root, gid)
        if os.path.isdir(gdir):
            for _dp, _dn, fns in os.walk(gdir):
                if any(fn.endswith(".view.json") for fn in fns):
                    return True
        return False

    ran_local_any = False
    missing: list[tuple[str, list[str]]] = []
    for claim in getattr(view, "claims", None) or ():
        if getattr(claim, "kind", None) != ClaimKind.MEASURABLE:
            continue
        keys = {claim.id} | {str(t) for t in (getattr(claim, "tags", None) or ()) if t}
        covering: list[str] = []
        locals_here: list[str] = []
        for spec in registry.specs():
            v = verdicts_by_gate.get(spec.id)
            if v is None or v.outcome not in ("pass", "fail"):
                continue
            targets = set(getattr(spec, "claims", None) or ()) | set(getattr(v, "claims", None) or ())
            if not (targets & keys):
                continue
            covering.append(spec.id)
            if not getattr(spec, "pack", ""):
                locals_here.append(spec.id)
        if not locals_here:
            continue
        ran_local_any = True
        if not any(_gate_has_visual(g) for g in covering):
            missing.append((claim.id, sorted(locals_here)))

    if not ran_local_any:
        return
    if missing:
        summary = ", ".join(f"{cid} ({gates_[0]})" for cid, gates_ in missing[:4])
        more = f" +{len(missing) - 4} more" if len(missing) > 4 else ""
        _check(results, "falsifier-visuals", "warn",
               f"{len(missing)} claim(s) covered by local falsifier(s) lack a verdict-bound "
               f"visual ({summary}{more}) — Schema-2 candidates (E46) require PNG/SVG in "
               f"ctx.out_dir evidence or @viewgen(evidence_of='<gate>')")
    else:
        _check(results, "falsifier-visuals", "ok",
               "every claim covered by a local falsifier carries a verdict-bound visual")


def _doctor_finish(args: argparse.Namespace, results: list[dict]) -> int:
    """Render the doctor rows and return the exit code."""
    failures = [row for row in results if row["status"] == "FAIL"]
    if args.json:
        _cli._dump({"checks": results, "ok": not failures,
               "failures": [row["check"] for row in failures]})
        return 1 if failures else 0
    for row in results:
        _cli._say(f"{_cli._tag(row['status'])} {row['check']:<18} {row['detail']}")
    warnings = [row for row in results if row["status"] in ("warn", "ERR")]
    _cli._say(f"{len(results)} checks — {len(failures)} failing, {len(warnings)} warning(s)")
    return 1 if failures else 0

