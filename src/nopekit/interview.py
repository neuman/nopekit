# SPDX-License-Identifier: Apache-2.0
"""nopekit.interview — Phase 5 post-manufacture interview & empirical score sealing.

Empirical falsifier scores move ONLY from physical post-manufacture interviews
with a person — never from digital reckoning. The agent conducts the interview
with the human after a physical part is built, drafts a structured interview
file under ``.nopekit/out/`` (`nopekit interview draft`), and hands the person
one command (`nopekit interview confirm <file>`) that checks the human channel,
seals the physical outcomes into ``results/<claim>.json``, and updates
falsifier scores in ``.nopekit/scores.json`` (plus portable receipt bundles for
pack repos).

Pure logic + local file I/O; reads no clock and invokes no git.
"""
from __future__ import annotations

import os
import re
from typing import Any, Iterable, Mapping

from . import claims as claim_logic
from . import scores as score_logic
from . import store, verdicts as verdict_logic
from .models import Ledger
from .util import NopekitError, atomic_write_json, ensure_dir, read_json

__all__ = [
    "INTERVIEW_SCHEMA",
    "OBSERVED_VALUES",
    "draft_path",
    "build_draft",
    "write_draft",
    "read_draft",
    "validate_draft",
    "receipts_from_interview",
    "apply_interview",
]

INTERVIEW_SCHEMA = 1
OBSERVED_VALUES = ("pass", "fail", "skipped")
_SAFE_SLUG = re.compile(r"[^a-zA-Z0-9._-]+")


def draft_path(root: str, slug: str = "latest") -> str:
    """Default location for an interview draft: ``.nopekit/out/interview-<slug>.json``."""
    clean = _SAFE_SLUG.sub("-", (slug or "latest").strip()).strip("-") or "latest"
    return os.path.join(os.path.abspath(root), store.NOPEKIT_DIR, "out", f"interview-{clean}.json")


def _predicted_for_claim(claim: Any, view: Ledger) -> str:
    """What automated evaluators predicted for ``claim``: pass, fail, or unrun."""
    mine = claim_logic.covering_verdicts(claim, view.verdicts)
    if not mine:
        return "unrun"
    outcomes = {getattr(v, "outcome", "") for v in mine}
    if "fail" in outcomes:
        return "fail"
    if any(getattr(v, "outcome", "") == "pass" and not getattr(v, "unqualified", "") for v in mine):
        return "pass"
    return "unrun"


def build_draft(
    ledger: Ledger,
    registry: Any,
    *,
    article: str = "",
    summary: str = "",
    now: str = "",
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble a structured post-manufacture interview draft for ``ledger``."""
    cover = claim_logic.effective_gates(ledger, registry)
    over = overrides or {}
    items: list[dict[str, Any]] = []
    for claim in ledger.claims:
        ov = dict(over.get(claim.id) or {})
        observed = str(ov.get("observed") or "").strip().lower()
        cause = str(ov.get("cause") or score_logic.CAUSE_FALSIFIER).strip().lower()
        detail = str(ov.get("detail") or "").strip()
        measured = ov.get("measured")
        evidence = list(ov.get("evidence") or [])
        items.append({
            "claim": claim.id,
            "statement": claim.statement,
            "gates": sorted(cover.get(claim.id) or ()),
            "predicted": _predicted_for_claim(claim, ledger),
            "observed": observed,
            "cause": cause,
            "detail": detail,
            "measured": measured,
            "evidence": evidence,
        })
    return {
        "schema": INTERVIEW_SCHEMA,
        "project": ledger.meta.name or "",
        "revision": ledger.meta.revision or "",
        "article": str(article or "").strip(),
        "drafted": str(now or ""),
        "summary": str(summary or "").strip(),
        "items": items,
    }


def write_draft(path: str, draft: Mapping[str, Any]) -> str:
    """Write ``draft`` atomically to ``path`` and return ``path``."""
    ensure_dir(os.path.dirname(os.path.abspath(path)))
    atomic_write_json(path, dict(draft))
    return path


def read_draft(path: str) -> dict[str, Any]:
    """Read an interview draft JSON file."""
    data = read_json(path)
    if not isinstance(data, dict):
        raise NopekitError(f"{path}: interview draft must be a JSON object")
    return data


def validate_draft(data: Mapping[str, Any], ledger: Ledger) -> list[str]:
    """Return every structural problem with an interview draft before sealing."""
    problems: list[str] = []
    if data.get("schema") != INTERVIEW_SCHEMA:
        problems.append(
            f"interview draft schema must be {INTERVIEW_SCHEMA}, got {data.get('schema')!r}"
        )
    items = data.get("items")
    if not isinstance(items, list) or not items:
        problems.append("interview draft has no items")
        return problems
    known = {c.id for c in ledger.claims}
    answered = 0
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            problems.append(f"items[{idx}] must be an object")
            continue
        cid = str(item.get("claim") or "").strip()
        if not cid:
            problems.append(f"items[{idx}].claim is empty")
            continue
        if cid in seen:
            problems.append(f"duplicate claim {cid!r} in interview draft")
            continue
        seen.add(cid)
        if cid not in known:
            problems.append(f"items[{idx}]: unknown claim {cid!r}")
        obs = str(item.get("observed") or "").strip().lower()
        if not obs:
            continue
        if obs not in OBSERVED_VALUES:
            problems.append(
                f"items[{idx}] ({cid}): observed {obs!r} is not one of "
                f"{', '.join(OBSERVED_VALUES)}"
            )
            continue
        if obs in ("pass", "fail"):
            answered += 1
        cause = str(item.get("cause") or score_logic.CAUSE_FALSIFIER).strip().lower()
        if cause not in score_logic.FAILURE_CAUSES:
            problems.append(
                f"items[{idx}] ({cid}): cause {cause!r} is not one of "
                f"{', '.join(score_logic.FAILURE_CAUSES)}"
            )
        measured = item.get("measured")
        if measured is not None and (isinstance(measured, bool)
                                     or not isinstance(measured, (int, float))):
            problems.append(f"items[{idx}] ({cid}): measured must be a number or null")
    if answered == 0:
        problems.append(
            "interview draft has no answered items (set observed to 'pass' or 'fail' "
            "on at least one claim)"
        )
    return problems


def _receipt_kind(predicted: str, observed: str) -> str | None:
    """Map (predicted, physical observed) to a falsifier receipt kind."""
    if observed not in ("pass", "fail") or predicted not in ("pass", "fail"):
        return None
    if predicted == "pass" and observed == "pass":
        return "confirmed"
    if predicted == "pass" and observed == "fail":
        return "contradicted"
    if predicted == "fail" and observed == "pass":
        return "false_alarm"
    if predicted == "fail" and observed == "fail":
        return "confirmed"
    return None


def receipts_from_interview(
    data: Mapping[str, Any],
    ledger: Ledger,
    registry: Any,
    resolution: Any,
    *,
    who: str,
    when: str,
) -> list[dict[str, Any]]:
    """Derive falsifier score receipts from an interview draft."""
    cover = claim_logic.effective_gates(ledger, registry)
    anchors = getattr(resolution, "anchors", None)
    article = str(data.get("article") or "").strip()
    project = str(data.get("project") or ledger.meta.name or "").strip()
    out: list[dict[str, Any]] = []
    for item in data.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        cid = str(item.get("claim") or "").strip()
        observed = str(item.get("observed") or "").strip().lower()
        if observed not in ("pass", "fail"):
            continue
        claim = ledger.claim(cid)
        if claim is None:
            continue
        predicted = str(item.get("predicted") or _predicted_for_claim(claim, ledger)).strip().lower()
        kind = _receipt_kind(predicted, observed)
        if kind is None:
            continue
        cause = (
            score_logic.CAUSE_FALSIFIER
            if kind == "confirmed"
            else str(item.get("cause") or score_logic.CAUSE_FALSIFIER).strip().lower()
        )
        detail = str(item.get("detail") or "").strip()
        gate_ids = list(item.get("gates") or sorted(cover.get(cid) or ()))
        for gid in gate_ids:
            entry = registry.get(gid) if registry is not None else None
            if entry is None:
                continue
            spec, fn = entry
            code = ""
            try:
                code = verdict_logic.code_digest(spec, fn, anchors=anchors).digest
            except Exception:
                code = ""
            out.append({
                "gate": gid,
                "pack": str(getattr(spec, "pack", "") or ""),
                "spec": spec,
                "code_digest": code,
                "receipt": {
                    "kind": kind,
                    "cause": cause,
                    "code_digest": code,
                    "claim": cid,
                    "article": article,
                    "project": project,
                    "who": who,
                    "when": when,
                    "detail": detail,
                },
            })
    return out


def apply_interview(
    root: str,
    data: Mapping[str, Any],
    ledger: Ledger,
    registry: Any,
    resolution: Any,
    *,
    who: str,
    when: str,
    channel: str,
) -> dict[str, Any]:
    """Seal physical outcomes into ``results/<claim>.json`` and update falsifier
    scores in ``.nopekit/scores.json`` (plus portable pack receipt exports)."""
    root = os.path.abspath(root)
    problems = validate_draft(data, ledger)
    if problems:
        raise NopekitError("; ".join(problems))

    article = str(data.get("article") or "").strip()
    recorded_claims: list[dict[str, Any]] = []
    for item in data.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        cid = str(item.get("claim") or "").strip()
        observed = str(item.get("observed") or "").strip().lower()
        if observed not in ("pass", "fail"):
            continue
        passed = observed == "pass"
        cause = str(item.get("cause") or score_logic.CAUSE_FALSIFIER).strip().lower()
        detail = str(item.get("detail") or "").strip()
        if not detail:
            detail = f"post-manufacture interview ({observed})"
        if cause != score_logic.CAUSE_FALSIFIER and f"[cause: {cause}]" not in detail:
            detail = f"{detail} [cause: {cause}]"
        entry: dict[str, Any] = {
            "passed": passed,
            "who": who,
            "when": when,
            "detail": detail,
            "evidence": list(item.get("evidence") or []),
            "channel": channel,
        }
        if item.get("measured") is not None:
            entry["measured"] = float(item["measured"])
        if article:
            entry["article"] = {"hash": article}
        store.append_signed(root, cid, "results", entry)
        recorded_claims.append({
            "claim": cid,
            "observed": observed,
            "cause": cause,
        })

    derived = receipts_from_interview(
        data, ledger, registry, resolution, who=who, when=when,
    )
    updated_scores: dict[str, dict[str, Any]] = {}
    pack_receipts: dict[str, list[dict[str, Any]]] = {}
    state_dir = os.path.join(root, store.NOPEKIT_DIR)

    for row in derived:
        gid = row["gate"]
        spec = row["spec"]
        pack_name = row["pack"]
        source, prior = score_logic.source_tier(spec)
        snap = score_logic.record_receipt(
            state_dir,
            gid,
            row["receipt"],
            prior=prior,
            source=source,
            current_code=row["code_digest"],
        )
        updated_scores[gid] = snap.to_dict()
        if pack_name:
            pack_receipts.setdefault(pack_name, []).append({
                "gate": gid,
                "receipt": row["receipt"],
            })

    patch_files: list[str] = []
    if pack_receipts:
        out_dir = os.path.join(root, store.NOPEKIT_DIR, "out")
        ensure_dir(out_dir)
        for pack_name, recs in sorted(pack_receipts.items()):
            patch_path = os.path.join(out_dir, f"pack-receipts-{_SAFE_SLUG.sub('-', pack_name)}.json")
            atomic_write_json(patch_path, {
                "schema": INTERVIEW_SCHEMA,
                "pack": pack_name,
                "project": ledger.meta.name or "",
                "when": when,
                "who": who,
                "receipts": recs,
            })
            patch_files.append(patch_path)

    return {
        "recorded_claims": recorded_claims,
        "updated_scores": updated_scores,
        "pack_patches": patch_files,
        "who": who,
        "when": when,
        "channel": channel,
    }
