# SPDX-License-Identifier: Apache-2.0
"""nopekit.coverage — 4-step falsifier escalation ladder records (`coverage/<claim>.json`).

Before writing a custom falsifier from scratch, an agent must walk the 4-step
falsifier escalation ladder in strict order and record what it checked for each
claim:

1. ``bundled`` — existing nopekit packs (bundled in nopekit).
2. ``github`` — unofficial packs on GitHub (topic ``nopekit-pack``,
   ``pack.json`` at root, pinned by ``{repo, commit}`` in ``spec/packs.json``).
3. ``oss`` — trusted open-source projects with appropriate validation to base a
   new pack on.
4. ``solver`` — trusted domain solver (KiCad / OpenFOAM / gmsh / Elmer
   equivalent) to build a pack around.

Only if steps 1–4 yield no match may the project fall back to ``from-scratch``
(tier ``"from-scratch"``), with a non-empty justification.

Pure validation + local file I/O; reads no clock and invokes no git.
"""
from __future__ import annotations

import os
from typing import Any, Iterable, Mapping

from . import claims as claim_logic
from . import scores as score_logic
from .models import ClaimKind, Ledger
from .util import NopekitError, atomic_write_json, ensure_dir, read_json

__all__ = [
    "COVERAGE_DIR",
    "COVERAGE_SCHEMA",
    "TIERS",
    "record_path",
    "read_record",
    "write_record",
    "load_all",
    "validate_record",
    "validate_project",
    "search_command_for",
]

COVERAGE_DIR = "coverage"
COVERAGE_SCHEMA = 1
TIERS: tuple[str, ...] = ("pack", "oss-pack", "solver-pack", "from-scratch")


def record_path(root: str, claim_id: str) -> str:
    """``<root>/coverage/<claim_id>.json``."""
    return os.path.join(os.path.abspath(root), COVERAGE_DIR, f"{claim_id}.json")


def read_record(path: str) -> dict[str, Any]:
    """Read one ``coverage/<claim>.json`` file."""
    data = read_json(path)
    if not isinstance(data, dict):
        raise NopekitError(f"{path}: coverage record must be a JSON object")
    return data


def write_record(root: str, claim_id: str, record: Mapping[str, Any]) -> str:
    """Validate and atomically write ``coverage/<claim_id>.json``."""
    clean = dict(record)
    clean.setdefault("schema", COVERAGE_SCHEMA)
    clean["claim"] = claim_id
    problems = validate_record(clean, claim_id=claim_id)
    if problems:
        raise NopekitError("; ".join(problems))
    path = record_path(root, claim_id)
    ensure_dir(os.path.dirname(path))
    atomic_write_json(path, clean)
    return path


def load_all(root: str) -> dict[str, dict[str, Any]]:
    """Read every ``coverage/*.json`` in ``root`` (keyed by filename stem)."""
    directory = os.path.join(os.path.abspath(root), COVERAGE_DIR)
    if not os.path.isdir(directory):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        stem = name[:-5]
        out[stem] = read_record(os.path.join(directory, name))
    return out


def _check_step_object(data: Mapping[str, Any], key: str, label: str) -> list[str]:
    val = data.get(key)
    if not isinstance(val, Mapping):
        return [f"{label}: '{key}' must be an object recording that ladder step"]
    return []


def validate_record(data: Mapping[str, Any], *, claim_id: str = "") -> list[str]:
    """Strictly validate one coverage record against the 4-step escalation ladder."""
    label = f"coverage/{claim_id}.json" if claim_id else "coverage record"
    problems: list[str] = []
    if not isinstance(data, Mapping):
        return [f"{label}: must be a JSON object"]
    if data.get("schema") != COVERAGE_SCHEMA:
        problems.append(f"{label}: schema must be {COVERAGE_SCHEMA}, got {data.get('schema')!r}")
    cid = str(data.get("claim") or "").strip()
    if not cid:
        problems.append(f"{label}: 'claim' is required")
    elif claim_id and cid != claim_id:
        problems.append(f"{label}: claim {cid!r} does not match filename stem {claim_id!r}")
    tier = str(data.get("tier") or "").strip()
    if tier not in TIERS:
        problems.append(f"{label}: tier {tier!r} must be one of {', '.join(TIERS)}")

    # Step 1: bundled packs checked
    bundled = data.get("bundled")
    if not isinstance(bundled, list):
        problems.append(f"{label}: 'bundled' (step 1) must be a list of checked packs")
    else:
        for idx, item in enumerate(bundled):
            if not isinstance(item, Mapping) or not str(item.get("pack") or "").strip():
                problems.append(f"{label}: bundled[{idx}] must be an object with 'pack'")

    # Step 2: GitHub nopekit-pack search
    problems.extend(_check_step_object(data, "github", label))
    gh = data.get("github")
    if isinstance(gh, Mapping):
        if not gh.get("offline") and not str(gh.get("query") or "").strip():
            problems.append(
                f"{label}: github (step 2) must record 'query' (or 'offline': true when no network)"
            )

    # Step 3 & 4: required whenever falling past packs (oss-pack, solver-pack, from-scratch)
    if tier in ("oss-pack", "solver-pack", "from-scratch"):
        problems.extend(_check_step_object(data, "oss", label))
        oss = data.get("oss")
        if isinstance(oss, Mapping) and not str(oss.get("reason") or oss.get("query") or "").strip():
            problems.append(f"{label}: oss (step 3) must record 'query' or 'reason'")

    if tier in ("solver-pack", "from-scratch"):
        problems.extend(_check_step_object(data, "solver", label))
        sol = data.get("solver")
        if isinstance(sol, Mapping) and not str(sol.get("reason") or sol.get("domain") or "").strip():
            problems.append(f"{label}: solver (step 4) must record 'domain' or 'reason'")

    if tier == "from-scratch":
        just = str(data.get("justification") or "").strip()
        if len(just) < 12:
            problems.append(
                f"{label}: tier 'from-scratch' requires a non-empty 'justification' explaining "
                f"why steps 1-4 had no match"
            )

    gates_list = data.get("gates")
    if gates_list is not None and (
        not isinstance(gates_list, list) or not all(isinstance(g, str) and g.strip() for g in gates_list)
    ):
        problems.append(f"{label}: 'gates' must be a list of gate ids")

    return problems


def search_command_for(keywords: Iterable[str]) -> str:
    """Concrete GitHub search command for unofficial ``nopekit-pack`` repos."""
    terms = [t.strip() for t in keywords if t and t.strip()]
    query = " ".join(terms[:5])
    if query:
        return f"gh search repos --topic nopekit-pack {query}"
    return "gh search repos --topic nopekit-pack"


def validate_project(
    root: str,
    ledger: Ledger,
    registry: Any,
    *,
    resolution: Any = None,
) -> list[str]:
    """Validate that every measurable claim covered by a project-local
    (``from-scratch``) evaluator has a valid ``coverage/<claim>.json`` record."""
    root = os.path.abspath(root)
    problems: list[str] = []
    directory = os.path.join(root, COVERAGE_DIR)
    records: dict[str, dict[str, Any]] = {}
    if os.path.isdir(directory):
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                problems.append(f"{COVERAGE_DIR}/{name}: only <claim-id>.json files belong here")
                continue
            stem = name[:-5]
            try:
                rec = read_record(os.path.join(directory, name))
            except NopekitError as exc:
                problems.append(str(exc))
                continue
            rec_problems = validate_record(rec, claim_id=stem)
            problems.extend(rec_problems)
            if not rec_problems:
                records[stem] = rec

    cover = claim_logic.effective_gates(ledger, registry)
    for claim in ledger.claims:
        if getattr(claim, "kind", None) != ClaimKind.MEASURABLE:
            continue
        gate_ids = sorted(cover.get(claim.id) or ())
        if not gate_ids:
            continue
        has_pack_gate = False
        has_local_gate = False
        for gid in gate_ids:
            entry = registry.get(gid) if registry is not None else None
            spec = entry[0] if entry is not None else None
            if spec is None:
                continue
            source, _prior = score_logic.source_tier(spec)
            if source in ("solver-pack", "sourced-pack"):
                has_pack_gate = True
            else:
                has_local_gate = True
        if has_local_gate and not has_pack_gate and claim.id not in records:
            problems.append(
                f"{claim.id}: covered only by project-local evaluator(s) "
                f"({', '.join(gate_ids)}) with no {COVERAGE_DIR}/{claim.id}.json — "
                f"walk the 4-step falsifier ladder and run "
                f"`nopekit coverage record {claim.id} ...`"
            )
    return problems
