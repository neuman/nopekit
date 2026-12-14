# SPDX-License-Identifier: Apache-2.0
"""nopekit.scores — empirical falsifier scoring, priors, and check weighing.

A falsifier's score (0..100) starts in the middle based strictly on how it was
sourced — mechanically verified, never self-typed — and moves ONLY from
post-manufacture physical interviews with the human about real built objects:

* **Starting priors (0 physical builds):**
  - ``solver-pack``    (55) — bundled or pinned pack declaring an external
    tool/solver (``requires_tools`` / ``requires_python`` / ``requires_one_of``)
    that is available/observed.
  - ``solver-project`` (50) — project-local gate declaring and running an
    external domain solver/tool.
  - ``sourced-pack``   (45) — bundled or pinned pack with sealed controls and
    analytic/sourced logic (no external solver).
  - ``from-scratch``   (20) — project-local ``gates/*.py`` with no external
    solver/tool.

* **Empirical updates (post-manufacture reality only):**
  - ``confirmed``    — real object matched the falsifier (passed & worked, or
    failed & caught): climbs smoothly toward 100.
  - ``contradicted`` — falsifier passed, real object failed due to the
    falsifier (not an unconfirmed assumption or manufacturing defect): drops
    sharply toward 0.
  - ``false_alarm``  — falsifier failed, real object succeeded: gentle drop.

Scores live in ``scores.json`` inside a pack's repository (or
``.nopekit/scores.json`` for project-local gates), are validated against their
receipts so no repo can hand-edit an inflated integer, and are **baked into
verdict entries** (outside ``out8``, so score updates never trigger N04
non-determinism errors), ``round.json``, ``site/data/``, and Eddy.

Stdlib only, pure apart from reading/writing ``scores.json``; no wall clock,
no git, no subprocesses.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .util import NopekitError, atomic_write_json

__all__ = [
    "SCHEMA",
    "SCORES_FILE",
    "SCORE_MIN",
    "SCORE_MAX",
    "DEFAULT_SCORE_BAR",
    "PRIOR_FROM_SCRATCH",
    "PRIOR_SOURCED_PACK",
    "PRIOR_SOLVER_PROJECT",
    "PRIOR_SOLVER_PACK",
    "SOURCE_TIERS",
    "RECEIPT_KINDS",
    "FAILURE_CAUSES",
    "CAUSE_FALSIFIER",
    "CAUSE_ASSUMPTION",
    "CAUSE_MANUFACTURING",
    "ScoreSnapshot",
    "ClaimScore",
    "source_tier",
    "compute_score",
    "read_scores",
    "write_scores",
    "record_receipt",
    "validate_scores",
    "for_gate",
    "for_registry",
    "claim_score",
    "score_line",
    "is_model_arithmetic_only",
]

SCHEMA = 1
SCORES_FILE = "scores.json"
SCORE_MIN = 0
SCORE_MAX = 100

#: Default minimum falsifier score for a passing automated claim to read full
#: ``Checked`` when score weighing is enabled (new projects from ``nopekit init``
#: and ``Nope-Schema: 2`` candidates). Below this bar a pass reads Gap
#: (``low-score``) or Assumed (``provisional``) when explicitly signed off by a
#: person, blocking ``ready``.
DEFAULT_SCORE_BAR = 40

#: Cold-start priors at 0 physical builds (mechanical, never self-typed).
PRIOR_FROM_SCRATCH = 20
PRIOR_SOURCED_PACK = 45
PRIOR_SOLVER_PROJECT = 50
PRIOR_SOLVER_PACK = 55

SOURCE_TIERS: tuple[str, ...] = (
    "solver-pack",
    "solver-project",
    "sourced-pack",
    "from-scratch",
)

RECEIPT_KINDS: tuple[str, ...] = ("confirmed", "contradicted", "false_alarm")

CAUSE_FALSIFIER = "falsifier"
CAUSE_ASSUMPTION = "assumption"
CAUSE_MANUFACTURING = "manufacturing"
FAILURE_CAUSES: tuple[str, ...] = (
    CAUSE_FALSIFIER,
    CAUSE_ASSUMPTION,
    CAUSE_MANUFACTURING,
)

#: Smooth diminishing-return confirmation step toward 100.
#: 20 -> 38 -> 52 -> 63 -> 71 ... (2 real physical builds promote from-scratch past 40).
CONFIRM_STEP = 0.22
#: Sharp drop on a missed failure (contradiction): drops 55 -> 30 (below 40 bar).
CONTRADICT_DROP_FRAC = 0.45
CONTRADICT_DROP_MIN = 25
#: Gentle nudge on a false alarm (conservative gate failed, real part worked).
FALSE_ALARM_DROP = 5
FALSE_ALARM_FLOOR = 10


@dataclass(frozen=True)
class ScoreSnapshot:
    """One falsifier's current score snapshot, baked at runtime."""

    score: int
    prior: int
    source: str
    builds: int = 0
    confirmations: int = 0
    contradictions: int = 0
    false_alarms: int = 0
    prior_builds: int = 0
    prior_contradictions: int = 0
    code_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": int(self.score),
            "prior": int(self.prior),
            "source": str(self.source),
            "builds": int(self.builds),
            "confirmations": int(self.confirmations),
            "contradictions": int(self.contradictions),
            "false_alarms": int(self.false_alarms),
            "prior_builds": int(self.prior_builds),
            "prior_contradictions": int(self.prior_contradictions),
            "code_digest": str(self.code_digest or ""),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ScoreSnapshot":
        return cls(
            score=int(data.get("score", PRIOR_FROM_SCRATCH)),
            prior=int(data.get("prior", PRIOR_FROM_SCRATCH)),
            source=str(data.get("source") or "from-scratch"),
            builds=int(data.get("builds", 0)),
            confirmations=int(data.get("confirmations", 0)),
            contradictions=int(data.get("contradictions", 0)),
            false_alarms=int(data.get("false_alarms", 0)),
            prior_builds=int(data.get("prior_builds", 0)),
            prior_contradictions=int(data.get("prior_contradictions", 0)),
            code_digest=str(data.get("code_digest") or ""),
        )


@dataclass(frozen=True)
class ClaimScore:
    """Score weighing summary for one claim's passing evaluators."""

    score: int | None
    prior: int | None
    source: str
    builds: int
    confirmations: int
    contradictions: int
    governing_gate: str
    below_bar: bool
    bar: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "prior": self.prior,
            "source": self.source,
            "builds": self.builds,
            "confirmations": self.confirmations,
            "contradictions": self.contradictions,
            "governing_gate": self.governing_gate,
            "below_bar": self.below_bar,
            "bar": self.bar,
        }


#: General-purpose math, geometry, mesh I/O, or plotting Python libraries.
#: Importing these inside a session-written project gate does NOT mean the gate
#: wraps a trusted domain solver — the check logic is still from scratch
#: (surfaced by owl-bench-v2 where trimesh/numpy promoted custom checks to 50).
_GENERIC_PYTHON_LIBS: frozenset[str] = frozenset({
    "numpy", "scipy", "trimesh", "manifold3d", "matplotlib", "shapely",
    "pillow", "pil", "pyyaml", "yaml", "toml", "tomli", "pandas",
    "networkx", "rtree", "pyglet", "svgpathtools", "ezdxf", "stl",
    "numpy-stl", "meshio", "pyvista", "sympy", "mpmath",
})


def _norm_pkg(name: Any) -> str:
    """Normalize a ``requires_python`` entry (e.g. ``'numpy>=1.24'`` -> ``'numpy'``)."""
    raw = str(name or "").strip().lower()
    for sep in ("==", ">=", "<=", "~=", "!=", ">", "<", "[", ";", " "):
        if sep in raw:
            raw = raw.split(sep, 1)[0]
    return raw.split(".", 1)[0].strip()


def _has_domain_solver_python(packages: Iterable[Any] | None) -> bool:
    """True when ``packages`` includes at least one non-generic domain solver
    library (e.g. ``openwind``, ``cadquery``, ``cantera``, ``python-fcl``)."""
    for item in packages or ():
        if isinstance(item, (list, tuple, set)):
            if _has_domain_solver_python(item):
                return True
            continue
        pkg = _norm_pkg(item)
        if pkg and pkg not in _GENERIC_PYTHON_LIBS:
            return True
    return False


def _has_external_tool(spec: Any) -> bool:
    """True when ``spec`` declares an external solver executable or a
    non-generic domain solver Python library."""
    if spec is None:
        return False
    if getattr(spec, "requires_tools", None):
        return True
    if _has_domain_solver_python(getattr(spec, "requires_python", None)):
        return True
    if _has_domain_solver_python(getattr(spec, "requires_one_of", None)):
        return True
    return False


def source_tier(
    spec: Any,
    *,
    in_pack: bool | None = None,
    tool_observed: bool | None = None,
) -> tuple[str, int]:
    """Mechanically derive ``(source, starting_prior)`` from ``spec``.

    Never trusts a self-declared ``basis="established"`` string when no
    external tool is declared (closes the owl benchmark's F7 failure where a
    session-written Python solver labelled itself ``established``).
    """
    pack_flag = bool(getattr(spec, "pack", "")) if in_pack is None else bool(in_pack)
    has_tool = _has_external_tool(spec) and (tool_observed is not False)
    if pack_flag:
        if has_tool:
            return "solver-pack", PRIOR_SOLVER_PACK
        return "sourced-pack", PRIOR_SOURCED_PACK
    if has_tool:
        return "solver-project", PRIOR_SOLVER_PROJECT
    return "from-scratch", PRIOR_FROM_SCRATCH


def compute_score(
    prior: int,
    source: str,
    receipts: Iterable[Mapping[str, Any]] = (),
    *,
    current_code: str = "",
) -> ScoreSnapshot:
    """Pure empirical score replay from ``prior`` and post-manufacture receipts.

    Only receipts attributed to the falsifier (``cause`` absent or
    ``"falsifier"``) move the score; ``assumption`` and ``manufacturing``
    failures are ignored for falsifier scoring so a bad printer or unconfirmed
    assumption does not poison a sound evaluator.

    Receipts from earlier code versions (non-empty ``code_digest`` differing
    from ``current_code``) are kept in ``prior_builds`` / ``prior_contradictions``
    so version drift is visible without silently carrying old trust onto edited
    code.
    """
    score = max(SCORE_MIN, min(SCORE_MAX, int(prior)))
    builds = confirmations = contradictions = false_alarms = 0
    prior_builds = prior_contradictions = 0

    for item in receipts or ():
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in RECEIPT_KINDS:
            continue
        cause = str(item.get("cause") or CAUSE_FALSIFIER).strip().lower()
        if cause not in ("", CAUSE_FALSIFIER):
            continue
        rec_code = str(item.get("code_digest") or "").strip()
        if current_code and rec_code and rec_code != current_code:
            prior_builds += 1
            if kind == "contradicted":
                prior_contradictions += 1
            continue
        builds += 1
        if kind == "confirmed":
            confirmations += 1
            step = max(1, round((SCORE_MAX - score) * CONFIRM_STEP))
            score = min(SCORE_MAX, score + step)
        elif kind == "contradicted":
            contradictions += 1
            drop = max(CONTRADICT_DROP_MIN, round(score * CONTRADICT_DROP_FRAC))
            score = max(SCORE_MIN, score - drop)
        elif kind == "false_alarm":
            false_alarms += 1
            if score > FALSE_ALARM_FLOOR:
                score = max(FALSE_ALARM_FLOOR, score - FALSE_ALARM_DROP)

    return ScoreSnapshot(
        score=score,
        prior=int(prior),
        source=source,
        builds=builds,
        confirmations=confirmations,
        contradictions=contradictions,
        false_alarms=false_alarms,
        prior_builds=prior_builds,
        prior_contradictions=prior_contradictions,
        code_digest=str(current_code or ""),
    )


def scores_path(directory: str) -> str:
    return os.path.join(directory, SCORES_FILE)


def read_scores(directory: str) -> dict[str, dict[str, Any]]:
    """Read ``<directory>/scores.json`` -> ``{gate_id: entry_dict}``; ``{}`` if absent."""
    path = scores_path(directory)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise NopekitError(f"{path} does not parse: {exc}") from None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise NopekitError(f"{path}: expected schema {SCHEMA} object")
    gates = doc.get("gates")
    if not isinstance(gates, dict):
        raise NopekitError(f"{path}: 'gates' must be a JSON object")
    return {str(k): dict(v) for k, v in gates.items() if isinstance(v, Mapping)}


def write_scores(directory: str, gates: Mapping[str, Mapping[str, Any]]) -> str:
    """Atomically write ``<directory>/scores.json`` in canonical sorted order."""
    path = scores_path(directory)
    doc = {
        "schema": SCHEMA,
        "gates": {gid: dict(gates[gid]) for gid in sorted(gates)},
    }
    atomic_write_json(path, doc)
    return path


def record_receipt(
    directory: str,
    gate_id: str,
    receipt: Mapping[str, Any],
    *,
    prior: int,
    source: str,
    current_code: str = "",
) -> ScoreSnapshot:
    """Append one post-manufacture receipt to ``<directory>/scores.json`` and
    recompute the stored score in place."""
    kind = str(receipt.get("kind") or "").strip().lower()
    if kind not in RECEIPT_KINDS:
        raise NopekitError(
            f"receipt for {gate_id!r}: kind {kind!r} is not one of {', '.join(RECEIPT_KINDS)}"
        )
    cause = str(receipt.get("cause") or CAUSE_FALSIFIER).strip().lower()
    if cause not in FAILURE_CAUSES:
        raise NopekitError(
            f"receipt for {gate_id!r}: cause {cause!r} is not one of {', '.join(FAILURE_CAUSES)}"
        )
    existing = read_scores(directory)
    entry = dict(existing.get(gate_id) or {})
    receipts = list(entry.get("receipts") or [])
    clean = {
        "kind": kind,
        "cause": cause,
        "code_digest": str(receipt.get("code_digest") or current_code or ""),
        "claim": str(receipt.get("claim") or ""),
        "article": str(receipt.get("article") or ""),
        "project": str(receipt.get("project") or ""),
        "who": str(receipt.get("who") or ""),
        "when": str(receipt.get("when") or ""),
        "detail": str(receipt.get("detail") or ""),
    }
    # Deduplicate exact same (kind, claim, article, who, when) receipt.
    dedup_key = (clean["kind"], clean["claim"], clean["article"], clean["who"], clean["when"])
    if not any(
        (r.get("kind"), r.get("claim"), r.get("article"), r.get("who"), r.get("when")) == dedup_key
        for r in receipts
        if isinstance(r, Mapping)
    ):
        receipts.append(clean)
    snap = compute_score(prior, source, receipts, current_code=current_code)
    existing[gate_id] = {
        "score": snap.score,
        "prior": snap.prior,
        "source": snap.source,
        "builds": snap.builds,
        "confirmations": snap.confirmations,
        "contradictions": snap.contradictions,
        "false_alarms": snap.false_alarms,
        "code_digest": snap.code_digest,
        "receipts": receipts,
    }
    write_scores(directory, existing)
    return snap


def validate_scores(pack_dir: str, specs: Iterable[Any]) -> list[str]:
    """Validate ``<pack_dir>/scores.json`` when present: refuses hand-inflated
    scores that disagree with mechanical prior + receipts."""
    path = scores_path(pack_dir)
    if not os.path.isfile(path):
        return []
    try:
        entries = read_scores(pack_dir)
    except NopekitError as exc:
        return [str(exc)]
    by_id = {s.id: s for s in specs or ()}
    problems: list[str] = []
    for gid, entry in sorted(entries.items()):
        spec = by_id.get(gid)
        if spec is None:
            problems.append(f"{SCORES_FILE}: names unknown evaluator {gid!r}")
            continue
        source, prior = source_tier(spec, in_pack=True)
        receipts = entry.get("receipts")
        if receipts is None:
            receipts = []
        if not isinstance(receipts, list):
            problems.append(f"{SCORES_FILE}: {gid}.receipts must be a list")
            continue
        for idx, rec in enumerate(receipts):
            if not isinstance(rec, Mapping):
                problems.append(f"{SCORES_FILE}: {gid}.receipts[{idx}] must be an object")
                continue
            rk = str(rec.get("kind") or "")
            if rk not in RECEIPT_KINDS:
                problems.append(
                    f"{SCORES_FILE}: {gid}.receipts[{idx}].kind {rk!r} is not one of "
                    f"{', '.join(RECEIPT_KINDS)}"
                )
            rc = str(rec.get("cause") or CAUSE_FALSIFIER)
            if rc not in FAILURE_CAUSES:
                problems.append(
                    f"{SCORES_FILE}: {gid}.receipts[{idx}].cause {rc!r} is not one of "
                    f"{', '.join(FAILURE_CAUSES)}"
                )
        code = str(entry.get("code_digest") or "")
        recomputed = compute_score(prior, source, receipts, current_code=code)
        declared = entry.get("score")
        if not isinstance(declared, int) or isinstance(declared, bool) or declared != recomputed.score:
            problems.append(
                f"{SCORES_FILE}: {gid} declares score {declared!r}, expected {recomputed.score} "
                f"(prior {prior} from {source} + {len(receipts)} receipt(s)) — scores move only "
                f"from post-manufacture receipts"
            )
    return problems


def _receipts_from_track(gate_id: str, track_items: Iterable[Any]) -> list[dict[str, Any]]:
    """Convert local sealed physical contradictions (``verdicts.track_record``)
    into empirical contradiction receipts."""
    out: list[dict[str, Any]] = []
    for item in track_items or ():
        out.append({
            "kind": "contradicted",
            "cause": CAUSE_FALSIFIER,
            "code_digest": str(getattr(item, "code", "") or ""),
            "claim": str(getattr(item, "claim", "") or ""),
            "article": str(getattr(item, "article", "") or ""),
            "who": str(getattr(item, "who", "") or ""),
            "when": str(getattr(item, "when", "") or ""),
        })
    return out


def for_gate(
    spec: Any,
    *,
    root: str | None = None,
    pack_dir: str | None = None,
    current_code: str = "",
    ledger_track: Mapping[str, Iterable[Any]] | None = None,
    tool_observed: bool | None = None,
) -> ScoreSnapshot:
    """Compute the live :class:`ScoreSnapshot` for one gate at runtime."""
    in_pack = bool(getattr(spec, "pack", "")) or bool(pack_dir)
    source, prior = source_tier(spec, in_pack=in_pack, tool_observed=tool_observed)
    receipts: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def _add(items: Iterable[Mapping[str, Any]]) -> None:
        for item in items:
            if not isinstance(item, Mapping):
                continue
            key = (
                str(item.get("kind") or ""),
                str(item.get("claim") or ""),
                str(item.get("article") or ""),
                str(item.get("who") or ""),
                str(item.get("when") or ""),
            )
            if key in seen and any(key[1:]):
                continue
            seen.add(key)
            receipts.append(dict(item))

    # 1. Pack repo's own scores.json (when in a pack)
    if pack_dir:
        try:
            pack_entries = read_scores(pack_dir)
            entry = pack_entries.get(spec.id) or {}
            _add(entry.get("receipts") or ())
        except NopekitError:
            pass

    # 2. Project's .nopekit/scores.json (project-local gates + local build feedback)
    if root:
        nopekit_dir = os.path.join(root, ".nopekit")
        try:
            proj_entries = read_scores(nopekit_dir)
            entry = proj_entries.get(spec.id) or {}
            _add(entry.get("receipts") or ())
        except NopekitError:
            pass

    # 3. Sealed physical contradictions from results/ (always live, cannot be erased)
    if isinstance(ledger_track, Mapping) and spec.id in ledger_track:
        _add(_receipts_from_track(spec.id, ledger_track[spec.id]))

    return compute_score(prior, source, receipts, current_code=current_code)


def for_registry(
    registry: Any,
    *,
    root: str | None = None,
    ledger: Any = None,
    resolution: Any = None,
) -> dict[str, ScoreSnapshot]:
    """Compute ``{gate_id: ScoreSnapshot}`` for every gate in ``registry`` (plus
    any baked score found on resolved entries whose gate is not loaded)."""
    from . import packs as _packs
    from . import verdicts as _verdicts

    pack_dirs: dict[str, str] = {}
    if registry is not None:
        for pack_dir, manifest in _packs.discover_dirs(root):
            pack_dirs.setdefault(manifest.name, pack_dir)

    track = (
        getattr(resolution, "track", None)
        if resolution is not None
        else (_verdicts.track_record(ledger) if ledger is not None else {})
    ) or {}
    raw_rows = getattr(resolution, "rows", None)
    rows = raw_rows if isinstance(raw_rows, Mapping) else {}

    out: dict[str, ScoreSnapshot] = {}
    specs = list(registry.specs()) if registry is not None and hasattr(registry, "specs") else []
    for spec in specs:
        pdir = pack_dirs.get(spec.pack) if spec.pack else None
        row = rows.get(spec.id)
        entry = getattr(row, "entry", None) if row is not None else None
        code = ""
        if entry is not None and isinstance(getattr(entry, "code", None), Mapping):
            code = str(entry.code.get("digest") or "")
        out[spec.id] = for_gate(
            spec,
            root=root,
            pack_dir=pdir,
            current_code=code,
            ledger_track=track,
        )

    # Also surface any baked score from cached entries not currently in registry
    for gid, row in rows.items():
        if gid in out:
            continue
        entry = getattr(row, "entry", None)
        baked = getattr(entry, "score", None) if entry is not None else None
        if isinstance(baked, Mapping):
            out[gid] = ScoreSnapshot.from_dict(baked)

    return out


def claim_score(
    claim: Any,
    verdicts: Iterable[Any],
    gate_scores: Mapping[str, ScoreSnapshot] | None,
    *,
    score_bar: int = DEFAULT_SCORE_BAR,
) -> ClaimScore:
    """Weigh a claim's passing verdicts against their falsifier scores.

    * If any covering passing falsifier has an empirical contradiction at its
      current version, the worst contradicted score governs (a contradicted
      falsifier cannot hide behind an untested sibling).
    * Otherwise, the strongest passing falsifier governs (pairing a cheap
      analytic check with a solver pack rewards the stronger falsifier).
    """
    from . import claims as _claims

    scores_map = gate_scores or {}
    passing = [
        v for v in _claims.covering_verdicts(claim, verdicts)
        if getattr(v, "outcome", "") == "pass" and not getattr(v, "unqualified", "")
    ]
    found: list[tuple[str, ScoreSnapshot]] = []
    for v in passing:
        snap = scores_map.get(v.gate)
        if snap is not None:
            found.append((v.gate, snap))
    if not found:
        return ClaimScore(
            score=None,
            prior=None,
            source="",
            builds=0,
            confirmations=0,
            contradictions=0,
            governing_gate="",
            below_bar=False,
            bar=int(score_bar),
        )
    contradicted = [(g, s) for g, s in found if s.contradictions > 0]
    if contradicted:
        gov_gate, gov = min(contradicted, key=lambda item: (item[1].score, item[0]))
    else:
        gov_gate, gov = max(found, key=lambda item: (item[1].score, -len(item[0]), item[0]))
    bar = max(0, int(score_bar))
    return ClaimScore(
        score=gov.score,
        prior=gov.prior,
        source=gov.source,
        builds=gov.builds,
        confirmations=gov.confirmations,
        contradictions=gov.contradictions,
        governing_gate=gov_gate,
        below_bar=bar > 0 and gov.score < bar,
        bar=bar,
    )


def score_line(snap: ScoreSnapshot) -> str:
    """Concise human summary of one score snapshot."""
    builds = (
        f"{snap.confirmations}/{snap.builds} builds"
        if snap.builds
        else "0 builds"
    )
    contra = f", {snap.contradictions} missed" if snap.contradictions else ""
    return f"score {snap.score}/100 ({snap.source}, {builds}{contra})"


def is_model_arithmetic_only(spec: Any, reads: Mapping[str, Any] | None) -> bool:
    """True when a project-local evaluator (no pack, no external tool) only
    read ``ctx.params`` and opened zero project files (no STL, netlist, or
    independent representation) — the owl benchmark's F9 pattern."""
    if spec is None or getattr(spec, "pack", "") or _has_external_tool(spec):
        return False
    if not isinstance(reads, Mapping):
        return True
    files = reads.get("files") or {}
    subprocs = reads.get("subprocesses") or []
    return not files and not subprocs
