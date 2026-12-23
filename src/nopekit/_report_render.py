# SPDX-License-Identifier: Apache-2.0
"""Report markdown sections, public report builders, and JUnit XML renderer."""
from __future__ import annotations

import dataclasses
import math
import os
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Callable, Collection, Iterable, NamedTuple, Sequence
from . import __version__
from . import claims as claim_logic
from . import modelio
from . import store
from . import verdicts as verdict_logic
from .artifacts import unextracted
from .claims import ClaimCause
from .models import (
    _RENDER_TAG,
    BLOCKING_STATUSES,
    Claim,
    ClaimKind,
    ClaimStatus,
    Ledger,
    Need,
    NeedStatus,
    Tier,
    Verdict,
)
from .util import atomic_write_text, ensure_dir, printable
from . import report as _r


# --------------------------------------------------------------------------- #
# markdown sections
# --------------------------------------------------------------------------- #
def _section_proven(ledger: Ledger, composed: Mapping[str, Any],
                    cover: dict[str, list[str]], *, stale: bool,
                    registry: Any = None) -> list[str]:
    """The checked table. Every row cites a gate that ran and the file it wrote.

    The heading starts with `SECTION_PROVEN`, never a literal: invariant 4's tests
    find the section by that constant, and fail when it is missing. Only a claim
    that reads Checked (`pass`) on its evidence is here: one whose evaluators
    contradict the status is listed loudly in the failing section instead
    (`_disagreement`, D18).

    The *Value* column (GLOSSARY §9; P2.4-D11) holds the values compared with
    the claim's acceptance condition (`claims.cross_check`), and the detail of
    a pass with no value; a value of another quantity or units is listed under
    the table as not compared (`claims.not_compared`), and a guard's — a
    prerequisite of another of the claim's evaluators — leaves the cell (its
    evaluator is still named). What slipped through (S-46): the column read
    `Measured`, and C2's cell held the guard's `8.57 L/h` and C4's
    `min_wall`'s 7 mm beside its bed fit — values never compared with the
    claim, printed as if they had been.
    """
    out = [f"{_r.SECTION_PROVEN} {_r._proven_qualifier()}", ""]
    rows: list[str] = []
    notes: list[str] = []
    checked = _r.word(ClaimStatus.PASS)
    said = _r.HUMAN["acceptance"]
    needs = {s.id: list(getattr(s, "needs", None) or ()) for s in _r._specs(registry)}
    bases = _r._bases(registry)

    for claim in ledger.claims:
        if composed[claim.id].status is not ClaimStatus.PASS:
            continue
        if _r._disagreement(ledger, claim, composed[claim.id], cover):
            continue
        verdicts = _r._ok_verdicts(ledger, claim)
        # SPEC 38: each evaluator's basis beside it — shown, never a status.
        gates = ", ".join(_r._code(v.gate) + (f" (basis: {bases[v.gate]})" if v.gate in bases
                                           else "") for v in verdicts)
        unlisted = dict(claim_logic.not_compared(claim, verdicts, needs))
        measured_bits = []
        evidence: list[str] = []
        for v in verdicts:
            compared = claim_logic.cross_check(claim, v).state in ("holds", "fails")
            if compared:
                measured_bits.append(f"{_r._num(v.measured)} {v.units}".strip())
            elif v.measured is None and v.detail:
                # A boolean gate ("watertight: yes") has no number, and an
                # empty value cell reads as missing evidence rather than as
                # a pass with no scalar. Show the gate's one-line detail.
                measured_bits.append(_r._trunc(v.detail, 56))
            if v.gate in unlisted:
                value = f"{_r._num(v.measured)} {v.units}".strip()
                if unlisted[v.gate] == "units":
                    notes.append(said["not_compared_units"].format(
                        claim=_r._cell(claim.id), gate=v.gate, value=value,
                        units=v.units or "no units",
                        wanted=claim.acceptance.units or "no units"))
                else:
                    notes.append(said["not_compared_row"].format(
                        claim=_r._cell(claim.id), gate=v.gate, value=value,
                        settles=getattr(v, "settles", "") or "another quantity",
                        quantity=claim.acceptance.quantity or "its quantity"))
            evidence.extend(v.evidence or [])
        measured = "; ".join(measured_bits) or said["no_value"]

        if evidence:
            shown = evidence[:3]
            ev = ", ".join(_r._code(p) for p in shown)
            if len(evidence) > 3:
                ev += f" (+{len(evidence) - 3} more)"
        else:
            ev = "*none written*"

        rows.append("| " + " | ".join([
            f"**{_r._cell(claim.id)}** {_r._cell(_r._claim_text(claim))}",
            _r._cell(claim.acceptance.render()) or "—",
            _r._cell(measured),
            gates,
            ev,
        ]) + " |")

    physical = _r._proven_physical(ledger, composed, cover)
    if rows or physical:
        if rows:
            columns = said["columns"]
            out.append("| " + " | ".join(columns) + " |")
            out.append("|" + "---|" * len(columns))
            out.extend(rows)
            out.append("")
        out.extend(physical)
        if notes:
            out.append(said["not_compared_head"])
            out.extend(notes)
            out.append("")
        lead = _r.HUMAN["lead"]
        out.append(f"Every row above is {checked}: each of its evaluators ran and passed "
                   f"against the inputs, code and controls it has now, "
                   f"{said['closing_counts']}. A "
                   f"{lead[ClaimCause.SKIPPED]}, {lead[ClaimCause.ERRORED]}, "
                   f"{lead[ClaimCause.UNQUALIFIED]}, {lead[ClaimCause.INVALIDATED]} or "
                   f"{lead[ClaimCause.UNRUN]} evaluator — {said['closing_more']} — puts its "
                   f"claim in another section with the reason, never here. And {checked} "
                   f"does not mean true.")
    elif not ledger.claims:
        out.append("Nothing — there are no claims.")
    elif stale:
        out.append(f"**Nothing.** Every verdict is marked invalidated, so no claim reads "
                   f"{_r.words(ClaimStatus.PASS).term} now. Passing yesterday is not "
                   f"{checked} today. Re-run `nopekit check`.")
    elif not [v for v in ledger.verdicts if not verdict_logic.never_run(v)]:
        out.append("**Nothing.** No evaluator has ever run in this project.")
    else:
        out.append(f"**Nothing.** No claim reads {_r.words(ClaimStatus.PASS).term} now. "
                   f"The sections below say why for each one.")
    out.append("")
    return out


def _proven_physical(ledger: Ledger, composed: Mapping[str, Any],
                     cover: dict[str, list[str]]) -> list[str]:
    """The checked section's physical rows (P2.5a; invariant 4): "Checked on an
    article" — the article, who recorded it, the evidence — and "Checked by
    expert judgment" — the authority and when. Only a VERIFIED claim whose
    standing counts (``_disagreement`` empty); a moved, uncounted or
    claim-moved pass is in its own section, never here. What slipped through
    the code before P2.5a (V-9): ``_section_proven`` listed ``pass`` only, so
    the first VERIFIED would have appeared in no section at all."""
    said = _r.HUMAN["physical"]
    article_rows: list[str] = []
    judged_rows: list[str] = []
    for claim in ledger.claims:
        found = composed[claim.id]
        if found.status is not ClaimStatus.VERIFIED:
            continue
        if _r._disagreement(ledger, claim, found, cover):
            continue
        standing = getattr(claim, "standing", None)
        entry = _r._entry(claim, getattr(standing, "counted", None))
        if found.cause is ClaimCause.JUDGED:
            judged_rows.append(f"- **{_r._cell(claim.id)}** {_r._cell(_r._claim_text(claim))} — "
                               f"{_r.HUMAN['lead'][ClaimCause.JUDGED].format(authority=_r._one(claim.authority))}, "
                               f"{_r._one(getattr(entry, 'when', ''))} "
                               f"({_r.recorded_words(entry)})")
            continue
        evidence = list(getattr(entry, "evidence", None) or ())
        shown = ", ".join(_r._code(p) for p in evidence[:3]) or "*none written*"
        article_rows.append(f"- **{_r._cell(claim.id)}** {_r._cell(_r._claim_text(claim))} — "
                            f"article `{_r.article12(getattr(standing, 'article', ''))}`, "
                            f"{_r.recorded_words(entry)}, {_r._one(getattr(entry, 'when', ''))}; "
                            f"evidence {shown}")
    out: list[str] = []
    if article_rows:
        out += [f"{said['checked_article']}:", ""] + article_rows + [""]
    if judged_rows:
        out += [f"{said['checked_judgment']}:", ""] + judged_rows + [""]
    return out


def _record_line(claim_id: str, article: str = "") -> str:
    """The command that records a result: on ``article`` when the report is a
    package's (`--article`, so the result binds to what was built and a fail
    on it can be answered by a reprint), else on the design."""
    if article:
        return _r.HUMAN["physical"]["record_article"].format(id=claim_id,
                                                          article=_r.article12(article))
    return _r.HUMAN["physical"]["record"].format(id=claim_id)


def _section_pending_build(ledger: Ledger, composed: Mapping[str, Any], *,
                           article: str = "") -> list[str]:
    """Physical claims that wait on an article: how to settle each, and those a
    physical pass was recorded for that no article binds to the current inputs
    (Pending build too, until article binding — the pass is listed, never
    counted as Checked). ``article``: the package's (`_record_line`)."""
    out = [_r.HUMAN["heading"]["pending_build"], ""]
    status_of = {cid: c.status for cid, c in composed.items()}
    waiting = [c for c in ledger.claims if status_of.get(c.id) is ClaimStatus.UNVERIFIED]
    verified = [c for c in waiting if composed[c.id].cause is ClaimCause.PHYSICAL_PASS]
    pending = [c for c in waiting if composed[c.id].cause is not ClaimCause.PHYSICAL_PASS]
    # `==` rather than `is` — see the note in `_needs`. A PHYSICAL claim whose
    # kind is still a plain string would otherwise vanish from the
    # "physical claims with no written test" nag, which is the one line that
    # says a claim can never be settled by anything in this pipeline.
    physical = [c for c in ledger.claims if c.kind == ClaimKind.PHYSICAL]

    if pending:
        out.append("These need an article. No evaluator in any pack can settle them, and "
                   "no number of passing evaluators above changes that.")
        out.append("")
        for claim in pending:
            crit = "" if claim.critical else " *(not required)*"
            out.append(f"- **{claim.id}** {_r._claim_text(claim)}{crit}")
            out.append(f"  - **Test that would settle it:** {_physical_test(claim)}")
            if claim.rationale:
                out.append(f"  - **Why it matters:** {_r._trunc(claim.rationale, 200)}")
            out.append(f"  - **Record the result:** " + _record_line(claim.id, article))
        out.append("")

    if verified:
        out.append("These have a pass recorded that does not count, so they are not "
                   "checked — each says why, and the person who tested it records it in "
                   "their own shell:")
        out.append("")
        for claim in verified:
            res = claim.physical_result
            standing = getattr(claim, "standing", None)
            entry = _r._entry(claim, getattr(standing, "counted", None)) if standing else res
            when = _r._one(getattr(entry, "when", "") or "date not recorded")
            detail = (f" — {_r._trunc(entry.detail, 160)}"
                      if entry is not None and entry.detail else "")
            ev = ""
            if entry is not None and entry.evidence:
                ev = " [" + ", ".join(_r._code(p) for p in entry.evidence[:3]) + "]"
            crit = "" if claim.critical else " *(not required)*"
            why = _r.reason(composed[claim.id], ledger, claim, full=True)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)}{crit} — {why}, "
                       f"{when}{detail}{ev}")
            out.append(f"  - **Record the result:** " + _record_line(claim.id, article))
        out.append("")

    if not physical:
        # An honest absence. Almost every physical project has at least one claim
        # a tool cannot settle; a ledger with none usually means nobody asked the
        # question, not that the question has no answer.
        out.append("No claim in this project is marked `physical`. Either nothing "
                   "here depends on a property only an article can show — or "
                   "nobody has asked which properties those are. The second is far "
                   "more common.")
        out.append("")
    elif not waiting:
        out.append("No physical claim waits on an article: each reads under its own "
                   "status in another section.")
        out.append("")
    return out


def _physical_test(claim: Claim) -> str:
    """What experiment settles this claim — the claim's own note, or a derived one.

    A physical claim with no written procedure does not get settled; it gets
    remembered as "we should check that" until the build is finished and nobody
    can be bothered. When the note is empty the acceptance at least names the
    quantity and threshold, which is enough for somebody to design the test. When
    even that is missing, say so: the claim is currently unfalsifiable.
    """
    if claim.note:
        return _r._trunc(claim.note, 240)
    rendered = claim.acceptance.render()
    if rendered:
        return (f"measure {rendered} on the article and compare against the "
                f"acceptance")
    return ("**no test has been written down.** As stated, this claim cannot be "
            "settled by any observation — give it an acceptance condition, or say what "
            "would settle it in its mechanism (\"how\"), or it will stay on this list "
            "forever")


def _section_gaps(ledger: Ledger, composed: Mapping[str, Any], registry: Any, *,
                  stale_reasons: Mapping[str, str] | None = None) -> list[str]:
    """Every claim that reads Gap, by the fact that made it one (P2.1-D19), each
    wanting a different person to act: no evaluator — its gap records and tool
    options; an unqualified evaluator — which one, and why; an assumption with
    no attributed owner or no reason.

    What slipped through the design (P2.1): this section read only
    `find_gaps`, the automated claims no evaluator covers, so a Gap from an
    unqualified evaluator or an unowned assumption appeared in no section at
    all, and the C6 it did catch was told to run `gap --propose`.
    """
    out = [_r.HUMAN["heading"]["gaps"], ""]
    needs = _r._needs(ledger, registry)
    gap = ClaimStatus.UNCLAIMED
    gaps = [c for c in ledger.claims if composed[c.id].status is gap]
    by_cause = {cause: [c for c in gaps if composed[c.id].cause is cause]
                for cause in ClaimCause}
    unqualified = by_cause[ClaimCause.UNQUALIFIED]
    unowned = (by_cause[ClaimCause.NO_OWNER] + by_cause[ClaimCause.OWNER_UNATTRIBUTED]
               + by_cause[ClaimCause.NO_REASON])
    no_evaluator = by_cause[ClaimCause.NO_EVALUATOR]
    outside = by_cause[ClaimCause.OUTSIDE_CONTEXT]
    low_score = by_cause[ClaimCause.LOW_SCORE]
    unjudged = (by_cause[ClaimCause.NO_AUTHORITY]
                + by_cause[ClaimCause.AUTHORITY_UNATTRIBUTED])

    if not gaps and not needs:
        if not ledger.claims:
            out.append("No claims, so nothing to gap. This is not good news.")
        else:
            out.append(f"None. Every automated claim has at least one evaluator, and no "
                       f"claim reads {_r.words(gap).term}.")
        out.append("")
        return out

    if needs or no_evaluator:
        out.append(f"A claim with no evaluator is a {_r.word(gap)}, not a defect. Its mechanism "
                   f"says what would settle it; the cheapest evaluator that runs it comes "
                   f"first, and a tool is installed or written only with its cost said out "
                   f"loud before anyone agrees to it.")
        out.append("")
    recorded = {cid for need in needs for cid in (need.claim_ids or ())}
    for need in needs:
        quantity = need.quantity or "(quantity not named)"
        out.append(f"### {need.id} — {quantity}  *({_r.need_word(need.status)})*")
        for cid in need.claim_ids or []:
            claim = ledger.claim(cid)
            text = _r._claim_text(claim) if claim else "*(claim not in ledger)*"
            found = composed.get(cid)
            tag = _r.word(found.status, errored=found.errored) if found is not None else "?"
            out.append(f"- **Claim:** {cid} — {text}  `{tag}`")
            if claim and claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
            if claim and claim.gates and found is not None and found.status in (
                    ClaimStatus.PENDING, ClaimStatus.BLOCKED):
                # Not a contradiction, and worth one line so nobody reads it as
                # one: the claim remembers a gate id from a pack that is not
                # installed *here*. "Unrun" and "no evaluator covers it" are both
                # true, and they want different fixes - install the pack, or run
                # the check.
                out.append(f"  - The claim names {', '.join(_r._code(g) for g in claim.gates)}"
                           f", which is not registered in this environment —"
                           f" install the pack that provides it, or write one.")
        if not need.claim_ids:
            out.append("- **Claim:** *(none linked — an unattached gap will never "
                       "be prioritised)*")
        if need.claim_class:
            out.append(f"- **Class:** {need.claim_class}")
        if need.note:
            out.append(f"- **Note:** {_r._trunc(need.note, 220)}")

        if need.candidates:
            out.append("- **Tool options:**")
            for cand in need.candidates:
                bits = [f"**{cand.name}**"]
                if cand.kind:
                    bits.append(f"({cand.kind})")
                head = " ".join(bits)
                cost = cand.cost or ("**cost not stated** — an unstated cost is how "
                                     "a 20-minute install becomes a surprise")
                line = f"  - {head} — {cand.why or 'no rationale recorded'}"
                out.append(line)
                out.append(f"    - Cost: {cost}")
                if cand.licence:
                    out.append(f"    - Licence: {cand.licence}")
                if cand.install:
                    out.append(f"    - Install: {_r._code(cand.install)}")
            if need.chosen:
                out.append(f"  - **Chosen:** {need.chosen}")
        else:
            out.append("- **Tool options:** none proposed yet — "
                       "`nopekit gap --propose`")
        out.append("")
    loose = [c for c in no_evaluator if c.id not in recorded]
    if loose:
        out.append(f"{len(loose)} {_r._plural(len(loose), 'claim')} "
                   f"{_r._plural(len(loose), 'reads', 'read')} {_r.words(gap).term} with no "
                   f"evaluator and no gap record names "
                   f"{_r._plural(len(loose), 'it', 'them')}: "
                   f"{_r._ids(loose, limit=12)}. Run `nopekit gap --propose`.")
        out.append("")

    if unqualified:
        out.append("### Unqualified evaluators")
        out.append("")
        out.append("An evaluator that has not shown it can fail settles nothing: its claim "
                   f"is a {_r.word(gap)} until it qualifies, whatever passed beside it.")
        out.append("")
        for claim in unqualified:
            why = _r.reason(composed[claim.id], ledger, claim, full=True,
                         stale_reasons=stale_reasons)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)} — {why}")
            if claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
        out.append("")

    if low_score:
        out.append("### Below falsifier score bar")
        out.append("")
        out.append(f"A passing evaluator below the project's score bar reads {_r.word(gap)} until a "
                   "higher-score solver covers it, physical testing confirms it, or a person "
                   "carries it provisionally.")
        out.append("")
        for claim in low_score:
            why = _r.reason(composed[claim.id], ledger, claim, full=True,
                         stale_reasons=stale_reasons)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)} — {why}")
            if claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
        out.append("")

    if outside:
        # P2.4 (P2.1-D19: every unresolved claim in exactly one section): a pass
        # outside its evaluator's operating context counts nowhere.
        out.append(_r.HUMAN["heading"]["gaps_context"])
        out.append("")
        out.append(_r.HUMAN["context"]["gaps_intro"].format(
            pass_=_r.HUMAN["outcome"]["pass"], fail=_r.HUMAN["outcome"]["fail"], gap=_r.word(gap)))
        out.append("")
        for claim in outside:
            why = _r.reason(composed[claim.id], ledger, claim, full=True,
                         stale_reasons=stale_reasons)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)} — {why}")
            if claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
        out.append("")

    if unjudged:
        # P2.5a (P2.1-D19: every unresolved claim in exactly one section).
        out.append("### Expert judgments their authority has not recorded")
        out.append("")
        out.append(f"A claim that ends in expert judgment reads "
                   f"{_r.words(ClaimStatus.ASSERTED).term} under its authority's name only "
                   f"once they record it in their own shell; a name in the claim file "
                   f"records nothing, so until then it is a {_r.word(gap)}.")
        out.append("")
        for claim in unjudged:
            why = _r.reason(composed[claim.id], ledger, claim, full=True,
                         stale_reasons=stale_reasons)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)} — {why}")
            if claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
        out.append("")

    if unowned:
        out.append("### Assumptions nobody owns")
        out.append("")
        out.append(f"An assumption reads {_r.words(ClaimStatus.ASSERTED).term} only with a "
                   f"reason and an owner who recorded it; until then it is a {_r.word(gap)}.")
        out.append("")
        for claim in unowned:
            why = _r.reason(composed[claim.id], ledger, claim, full=True,
                         stale_reasons=stale_reasons)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)} — {why}")
            if claim.note:
                out.append(f"  - **Mechanism:** {_r._trunc(_r.mechanism_body(claim), 220)}")
        out.append("")
    return out


#: What the standing constraints say when the parameters' rationales cannot be
#: judged, completed by the reason (`_rationale_unknown`). *Rejected:* saying
#: nothing — the section's all-clear sentence then reads "every parameter carries
#: a rationale" about a model nobody read; and listing the records' own lack of a
#: rationale, which is what it did (review, checkpoint 1.3: a record holding only
#: `"source"` was printed as undefended at value `None`).
RATIONALE_UNKNOWN = "Parameter rationales are not known"


def _rationale_unknown(params: Sequence[Any] | None, model_error: str) -> str:
    """Why no parameter can be called defended or undefended here, or `""`.

    `params` is the caller's `modelio.param_view` (None: the caller gave none);
    a view with a `model_error` is one the model did not answer for, and its
    error's first line is the reason ("no model was loaded" for a project that
    names none) — said as it is, so a project with no model is not told that
    its model does not load."""
    if model_error:
        return "the model does not load"
    errors = [str(getattr(view, "model_error", "") or "") for view in params or ()]
    first = next((error for error in errors if error.strip()), "")
    if first:
        return _r._trunc(first.strip().splitlines()[0], 160)
    if params is None:
        return "no parameter view was given to this report"
    return ""


def _section_assumed(ledger: Ledger, composed: Mapping[str, Any],
                     params: Sequence[Any] | None = None,
                     model_error: str = "") -> list[str]:
    """Assumed claims, undefended numbers, and evidence nobody read.

    None of these is a failing gate, and that is exactly why they get their own
    section: they are the things that sink a build without ever turning a check
    red. An assumption nobody owns (that one is a Gap, above), a constant nobody
    can defend, and a datasheet nobody opened all behave identically at the
    moment they bite.

    The numbers are `params`, `modelio.param_view`'s views — the model's value,
    its rationale or the record's — judged by `modelio.undefended_params`, the
    rule `doctor` and `status` print. What slipped through (review, checkpoint
    1.3): this read `ledger.params`, the records, which from 1.3 hold only what
    the model cannot (a source, a grounding), so a field nobody explained never
    reached this section, and a record holding only `"source"` was listed as
    undefended at value `None` while `doctor` said every parameter carried a
    rationale.
    """
    out = [_r.HUMAN["heading"]["assumed"], ""]
    assumed = [c for c in ledger.claims if composed[c.id].status is ClaimStatus.ASSERTED]
    unknown = _rationale_unknown(params, model_error)
    names = set(modelio.undefended_params(params or ()))
    undefended = [view for view in params or () if view.name in names]
    unread = unextracted(ledger)
    term = _r.words(ClaimStatus.ASSERTED).term

    if not (assumed or undefended or unread):
        if unknown:
            out.append(f"None recorded: no claim reads {term}, and every ingested "
                       f"artifact has been read. {RATIONALE_UNKNOWN}: {unknown}.")
        else:
            out.append(f"None recorded: no claim reads {term}, every parameter carries "
                       f"a rationale, and every ingested artifact has been read.")
        out.append("")
        return out

    out.append(f"Carried on the record and not {_r.word(ClaimStatus.PASS)}: all of it is "
               f"visible, which is the whole trade.")
    out.append("")

    if assumed:
        out.append(f"### {term} claims")
        out.append("")
        for claim in assumed:
            src = f" *(source: {_r._trunc(claim.source, 80)})*" if claim.source else ""
            why = _r.reason(composed[claim.id], ledger, claim, full=True)
            out.append(f"- **{claim.id}** {_r._claim_text(claim)}{src} — {why}")
        out.append("")

    if unknown:
        out.append(f"{RATIONALE_UNKNOWN}: {unknown}, so no number here is called "
                   f"defended or undefended.")
        out.append("")

    if undefended:
        out.append("### Parameters with no recorded rationale")
        out.append("")
        out.append("A number nobody can defend is a number the next agent will "
                   "change — and then re-litigate, and then change back. "
                   "`nopekit why <param>` is empty for each of these.")
        out.append("")
        out.append("| Param | Value | Source | Protected by |")
        out.append("|---|---|---|---|")
        for param in undefended:
            value = f"{_r._num(param.value)} {param.units}".strip()
            gates = ", ".join(_r._code(g) for g in param.gates) if param.gates else "—"
            out.append("| " + " | ".join([
                _r._code(param.name), _r._cell(value),
                _r._cell(param.source) or "*unsourced*", gates,
            ]) + " |")
        out.append("")

    if unread:
        out.append("### Ingested evidence nobody read")
        out.append("")
        out.append("An artifact with no extraction is decoration: it is in the "
                   "repo, it looks like evidence, and it grounds nothing. "
                   "`nopekit extract <id> --what ... --grounds ...` fixes it.")
        out.append("")
        out.append("| Artifact | Kind | Path | Added |")
        out.append("|---|---|---|---|")
        for art in unread:
            where = art.path or art.url or "—"
            out.append("| " + " | ".join([
                _r._code(art.id), _r._cell(str(art.kind)),
                _r._code(where) if where != "—" else "—",
                _r._cell(art.added) or "—",
            ]) + " |")
        out.append("")
    return out


def _stale_suffix(claim: Claim, cover: dict[str, list[str]],
                  stale_gates: Collection[str], *, unseen: bool = False) -> str:
    """`: `g.one` is invalidated` — which covering gates made a claim Stale, when
    the caller said (``stale_gates``); ``""`` under the all-gates alias. The
    reason each gate moved is the resolver's and lives in `nopekit status`; the
    report names the gate so the reader knows which result to re-check. With
    ``unseen`` (the claim's cause is `unseen`, issue #15 D1): `: `g.one` reads
    inputs that nopekit cannot see` — never "invalidated" of a gate whose
    inputs, as far as nopekit sees, did not move."""
    stale = [gid for gid in (cover.get(claim.id) or list(claim.gates or []))
             if gid in set(stale_gates)]
    if not stale:
        return ""
    if unseen:
        return (": " + ", ".join(_r._code(g) for g in stale)
                + f" {_r._plural(len(stale), 'reads', 'read')} inputs that nopekit cannot see")
    return (": " + ", ".join(_r._code(g) for g in stale)
            + f" {_r._plural(len(stale), 'is', 'are')} "
            + _r.HUMAN["lead"][ClaimCause.INVALIDATED])


def _tier_flag(registry: Any, gates_: Iterable[str]) -> str:
    """`` --tier N`` for the costliest of ``gates_`` above `nopekit check`'s
    default tier (0), else ``""`` — the flag a suggested check run needs to
    reach them (`page.settle` keeps the same rule for a claim's evaluators).
    What slipped through (review of P2, and again in issue #15's D1): a reader
    advised a plain `nopekit check` for a tier-2 solver it cannot run."""
    wanted = set(gates_ or ())
    tier = max((int(spec.tier) for spec in _r._specs(registry) if spec.id in wanted), default=0)
    return f" --tier {tier}" if tier > 0 else ""


#: The head of `verdicts._admission`'s reason for an evaluator whose control
#: entries at this version are not current only because they read through a
#: channel nopekit cannot see (``_not_yet(... f"control inputs moved: {why}")``
#: over ``_control_moved``'s ``"opaque control inputs: "``). Spelled here, as
#: `claims.OPAQUE_REASON` is, because no reader may edit `verdicts` for a word;
#: `test_unseen.TheCfdReadersSayIt` holds it to a real admission.
OPAQUE_CONTROL_REASON = "control inputs moved: opaque control inputs: "


def unseen_qualification(admission: Any) -> bool:
    """Is ``admission`` (`verdicts.admission_state`'s) an evaluator qualified at
    this version — its newest control entry here is paired — whose controls are
    not current only because they read inputs nopekit cannot see? Then `gate
    show` and `doctor` say ``HUMAN["unseen"]["qualification"]``, never "the
    next check run qualifies it": every check run since had (review of issue
    #15's D1)."""
    entry = getattr(admission, "entry", None)
    return (getattr(admission, "state", "") == "undemonstrated"
            and str(getattr(admission, "reason", "") or "").startswith(OPAQUE_CONTROL_REASON)
            and getattr(entry, "admitted", "") == "paired")


#: Programs a gate runs only to start another (`bash -c`, `sh -c`): a poor
#: example of what nopekit cannot see, so `unseen_words` names another first.
_LAUNCHERS = frozenset({"subprocess:bash", "subprocess:sh", "subprocess:env"})


def unseen_words(key: str, resolution: Any, unseen: Iterable[str], *,
                 registry: Any = None, rows: str = "", spend: bool = False) -> str:
    """``HUMAN["unseen"][key]`` for the gates in ``unseen`` (`claims.unseen_gates`),
    in the resolution's order: how many, the first by name, how many channels
    their entries recorded and one of them — a program first, never a launcher
    shell (`_LAUNCHERS`) — and the tier flag that reaches them; ``""`` when
    there are none. ``rows`` is `doctor`'s per-gate list; ``spend`` (the project
    has a milestone) adds the boundary that runs them again. One producer for
    `status`, `site build`, `check` and `doctor` (issue #15, D1)."""
    wanted = set(unseen or ())
    order = [g for g in (getattr(resolution, "rows", None) or {}) if g in wanted]
    order += sorted(wanted - set(order))
    if not order:
        return ""
    channels: list[str] = []
    for gid in order:
        row = (getattr(resolution, "rows", None) or {}).get(gid)
        reads = getattr(getattr(row, "entry", None), "reads", None)
        for name in (reads.get("opaque") or () if isinstance(reads, Mapping) else ()):
            if name not in channels:
                channels.append(str(name))
    programs = [c for c in channels if c.startswith("subprocess:") and c not in _LAUNCHERS]
    example = (programs or channels or ["?"])[0]
    n = len(order)
    shown = order[0] + (f", +{n - 1}" if n > 1 else "")
    their = _r._plural(n, "its", "their")
    return _r.HUMAN["unseen"][key].format(
        shown=shown, n=n, evaluators=_r._plural(n, "evaluator"), read=_r._plural(n, "reads", "read"),
        their=their, Their=their.capitalize(), they=_r._plural(n, "it", "they"),
        results=_r._plural(n, "result"), are=_r._plural(n, "is", "are"), k=len(channels),
        example=example, tier_flag=_tier_flag(registry, order), rows=rows,
        spend=_r.HUMAN["unseen"]["spend"] if spend else "")


#: The statuses listed one by one under the failing section: GLOSSARY §9's
#: "Failing, stale, skipped or open". A Gap is a missing evaluator, not a defect,
#: and has its own section; Pending build and Assumed theirs.
_FAILING_SECTION: tuple[ClaimStatus, ...] = (
    ClaimStatus.FAIL, ClaimStatus.REFUTED, ClaimStatus.STALE,
    ClaimStatus.BLOCKED, ClaimStatus.PENDING,
)

def _bullet_rank(verdict: Verdict) -> int:
    """A claim's evaluator bullets in `claims.OUTCOME_ORDER` (P2.1-D16): what
    failed, what crashed, what skipped, what is refused, then what passed. What
    slipped through (P2.0 F-3): the bullets were in gate-id order, a skip above
    the crash; then (review of P2.1) the order was a third copy of the table
    `explaining_verdict` and `why` each kept."""
    return claim_logic.outcome_rank(verdict)


def _section_failing(ledger: Ledger, composed: Mapping[str, Any],
                     cover: dict[str, list[str]], registry: Any, *,
                     stale_gates: Collection[str] = (),
                     stale_reasons: Mapping[str, str] | None = None,
                     required_word: str = "critical") -> list[str]:
    """Everything that is red, with the verdict line that made it red — and any
    claim the resolver calls Checked that its evidence contradicts, first and
    loudly (D18)."""
    out = [_r.HUMAN["heading"]["failing"], ""]
    disagreeing = {c.id: why for c in ledger.claims
                    if (why := _r._disagreement(ledger, c, composed[c.id], cover))}
    bad = _r.in_severity(ledger, composed,
                      [c for c in ledger.claims
                       if composed[c.id].status in _FAILING_SECTION])
    bad = [c for c in ledger.claims if c.id in disagreeing] + bad

    cited: set[str] = set()

    if bad:
        for claim in bad:
            found = composed[claim.id]
            flag = required_word if claim.critical else "not required"
            if claim.id in disagreeing:
                out.append(f"### {_r.status_tag(found.status)} {claim.id} — "
                           f"{_r._claim_text(claim)}  *(status and evidence disagree, {flag})*")
                out.append(f"- **status and evidence disagree — "
                           f"{disagreeing[claim.id]}**")
            else:
                label = _r.word(found.status) + (", errored" if found.errored else "")
                out.append(f"### {_r.status_tag(found.status, errored=found.errored)} "
                           f"{claim.id} — {_r._claim_text(claim)}  *({label}, {flag})*")
                out.append(f"- **Why:** {_r.reason(found, ledger, claim, full=True, stale_reasons=stale_reasons)}")
            rendered = claim.acceptance.render()
            if rendered:
                out.append(f"- **Acceptance:** {rendered}")
            verdicts = sorted(_r._claim_verdicts(ledger, claim), key=_bullet_rank)
            for v in verdicts:
                cited.add(v.gate)
                # An unqualified evaluator in its qualification's words, never
                # a crash's tag (P2.3-D17, invariant 2 read the other way).
                out.append(f"- `{_r.verdict_line(v)}`")
                if v.evidence:
                    out.append("  - evidence: "
                               + ", ".join(_r._code(p) for p in v.evidence[:3]))
            ran = {v.gate for v in verdicts}
            unrun = [g for g in (cover.get(claim.id) or list(claim.gates or []))
                     if g not in ran]
            if unrun:
                out.append(f"- {_r.HUMAN['lead'][ClaimCause.UNRUN]}: "
                           + ", ".join(_r._code(g) for g in unrun))
            if not verdicts and not unrun:
                out.append("- No verdict and no covering gate recorded.")
            if found.status is ClaimStatus.STALE:
                advice = _r.HUMAN["physical"]["stale_advice"].get(
                    found.cause.value, _r.HUMAN["physical"]["stale_advice"]["invalidated"])
                key = found.cause.value
                if key == "article-unjudged" and _r._judgment(claim):
                    key = "judgment-unjudged"
                advice = _r.HUMAN["physical"]["stale_advice"].get(key, advice)
                # Two sentences, never a clause run into a capitalised one
                # (review of P2.5a: "… *now* — A new article is needed — …").
                # The command carries the tier that reaches the gates it names:
                # what slipped through (review of P2), a plain `nopekit check`
                # is tier 0, which runs no solver.
                head = ("- Passed, but nopekit cannot see if the result is current"
                        if found.cause is ClaimCause.UNSEEN
                        else "- Passed, but not against the current inputs")
                out.append(head
                           + _stale_suffix(claim, cover, stale_gates,
                                           unseen=found.cause is ClaimCause.UNSEEN)
                           + f". Nothing here is {_r.word(ClaimStatus.PASS)} *now*. "
                           + advice.format(authority=_r._one(getattr(claim, "authority", "")),
                                           check="nopekit check"
                                           + _tier_flag(registry, found.cites)))
            if claim.physical_result and claim.physical_result.passed is not True:
                res = claim.physical_result
                article = _r.article12(getattr(res, "article", None) or {})
                on = f" on article `{article}`" if article else ""
                row = "judgment_failed_row" if _r._judgment(claim) else "failed_row"
                out.append(_r.HUMAN["physical"][row].format(
                    when=_r._one(res.when), on=on, recorded=_r.recorded_words(res),
                    detail=_r._trunc(res.detail, 200)))
                if found.cause is ClaimCause.CONTRADICTION:
                    for item in getattr(res, "contradicts", None) or ():
                        if not (isinstance(item, Mapping) and item.get("inside") is True):
                            continue
                        unit = f" {item.get('units')}" if item.get("units") else ""
                        measured = (f"measured {_r._num(res.measured)}{unit}"
                                    if res.measured is not None else "failed")
                        out.append(_r.HUMAN["physical"]["contradiction_row"].format(
                            gate=_r._code(str(item.get("gate"))),
                            code=_r.article12(item.get("code")),
                            value=f"{_r._num(item.get('value'))}{unit}", measured=measured))
            out.append("")
    else:
        out.append("No claim is failing, stale, skipped or open.")
        out.append("")

    predicted = claim_logic.rebuild(ledger)
    if predicted:
        said = _r.HUMAN["physical"]
        out.append(said["rebuild_heading"])
        out.append("")
        out.append(said["rebuild_intro"])
        out.append("")
        for found in predicted:
            out.append(said["rebuild_row"].format(
                article=_r.article12(found.article), claims=", ".join(found.claims),
                moves=verdict_logic._stale_text(found.moved) if found.moved
                else "the design moved"))
        out.append("")

    # Gate-level problems that no claim surfaced. A gate that skipped while
    # covering nothing, or one that crashed, still showed nothing — and a crash
    # is not a failure, it is an absence of information wearing a failure's
    # clothes.
    loose = [v for v in ledger.verdicts if not v.ok and v.gate not in cited]
    unrun_specs = _r._unrun_specs(ledger, registry)
    if loose or unrun_specs:
        out.append("### Gates with no verdict that counts")
        out.append("")
        for v in sorted(loose, key=_bullet_rank):
            token = getattr(v, "unqualified", "") or ""
            why = ((_r.HUMAN["context"]["tally"] if _r.is_outside(token)
                    else _r.HUMAN["lead"][ClaimCause.UNQUALIFIED]) if token
                   else _r.HUMAN["outcome"].get(v.outcome, v.outcome))
            out.append(f"- `{_r.verdict_line(v)}`  *({why}; claims: "
                       f"{', '.join(v.claims) or 'none linked'})*")
        for spec in unrun_specs:
            covers = ", ".join(spec.claims) if spec.claims else "nothing recorded"
            out.append(f"- `{spec.id}` — registered ({_r._tier_label(spec.tier)}"
                       f"{', pack ' + spec.pack if spec.pack else ''}) but "
                       f"{_r.HUMAN['lead'][ClaimCause.UNRUN]}. Would cover: {covers}.")
        out.append("")
        out.append("A gate with no verdict that counts is not a gate that passed: each "
                   "claim it covers reads under its own status in this report, never "
                   f"{_r.words(ClaimStatus.PASS).term}.")
        out.append("")
    return out


def _code_files(registry: Any, root: str) -> dict[str, list[str]]:
    """gate id -> the files its code is, spelled as the verdict cache spells
    them (``gates/structural.py``, ``<pack:cad-solid>/gates/solid.py``) — the
    files whose bytes key its verdict, so an edit to any of them re-runs that
    gate and no other.

    Only with a ``root`` to spell them against, and a registry that hands out
    its gate functions: without the root a project's gate would be spelled by
    this machine's absolute path, and a tracked report that changes per
    checkout is the churn S-89 names. A registry that is only a list of specs
    (a test's, or a machine without the packs) lists no files."""
    pairs = getattr(registry, "pairs", None) if registry is not None else None
    if not root or not callable(pairs):
        return {}
    anchors = verdict_logic.anchors_for(root, registry, out_dir=store.out_dir(root))
    files: dict[str, list[str]] = {}
    for spec, fn in pairs():
        code = verdict_logic.code_digest(spec, fn, anchors=anchors)
        files[spec.id] = list(code.files)
    return files


#: The column the Reproduce block's comments start at: `nopekit check --tier 0`
#: and ten spaces, where the block's first commands put theirs. A command as long
#: or longer keeps two spaces before its `#` (`_commented`). What slipped through
#: (review of P2.5b, findings 13, 21): `.ljust(33)` pads nothing past 33
#: characters, so the bracket's own `nopekit export print-v1 --dry-run` was
#: glued to its comment — `--dry-run#` is one word to a shell, and the pasted
#: line failed. *Rejected:* a column computed from the longest command (one
#: long milestone name would push every comment in the block across the page).
_REPRODUCE_COLUMN = 33


def _commented(command: str, comment: str) -> str:
    """``command``, then ``# comment`` at ``_REPRODUCE_COLUMN`` — or two spaces
    after a command that reaches it: a `#` is never glued to a word."""
    return command.ljust(max(_REPRODUCE_COLUMN, len(command) + 2)) + "# " + comment


def _section_reproduce(ledger: Ledger, registry: Any, *, root: str = "") -> list[str]:
    """The exact commands, and the code behind each row. A readiness report
    nobody can re-derive is a press release.

    No time, no rho, no hash of the run: those change on every re-run of an
    unchanged design, and this file is tracked (S-89). What it names instead is
    what a re-run would re-derive — the command per gate, and the files that
    gate's verdict is keyed on.
    """
    out = [_r.HUMAN["heading"]["reproduce"], ""]
    # Every milestone gets its line: the cap of four it replaced dropped the
    # fifth with nothing said (review of P2.5b, finding 21).
    specs = _r._specs(registry)
    max_tier = max((int(s.tier) for s in specs), default=0)

    out.append("This file is generated. Re-derive every row above with:")
    out.append("")
    out.append("```sh")
    out.append("nopekit check --tier 0"
               "          # the inner loop: analytic gates only, seconds")
    if max_tier > 0:
        out.append(f"nopekit check --tier {max_tier}"
                   f"          # everything registered"
                   f"{' — solvers included' if max_tier >= 2 else ''}")
    out.append("nopekit report --write"
               "          # renders REPORT.md, an output git ignores")
    for declared in list(getattr(ledger, "milestones", None) or ()):
        out.append(_commented(f"nopekit export {declared.id} --dry-run",
                              "re-runs what it requires, at the boundary"))
    out.append("```")
    out.append("")
    out.append("`check` re-runs only the gates whose inputs, code or control moved; "
               "every other verdict is served from `.nopekit/verdicts/` as it was "
               "recorded. `nopekit check --force` re-runs all of them.")
    out.append("")

    ran = {v.gate for v in ledger.verdicts}
    code = _code_files(registry, root)
    per_gate: list[tuple[str, str]] = []
    for v in ledger.verdicts:
        per_gate.append((v.gate, ", ".join(v.claims) or "no claim linked"))
    for spec in specs:
        if spec.id not in ran:
            per_gate.append((spec.id,
                             (", ".join(spec.claims) or "no claim linked")
                             + f"  [{_r.HUMAN['lead'][ClaimCause.UNRUN]}]"))
    if per_gate:
        out.append("One gate at a time — this is the command behind each row"
                   + (", and the code it runs:" if code else ":"))
        out.append("")
        out.append("```sh")
        width = max(len(g) for g, _ in per_gate[:_r._MAX_REPRODUCE_GATES])
        bases = _r._bases(registry)
        for gate_id, covers in per_gate[:_r._MAX_REPRODUCE_GATES]:
            files = code.get(gate_id)
            where = f" — {', '.join(files)}" if files else ""
            basis = f" — basis {bases[gate_id]}" if gate_id in bases else ""
            out.append(f"nopekit check --only {gate_id.ljust(width)}   # {covers}{basis}"
                       f"{where}")
        if len(per_gate) > _r._MAX_REPRODUCE_GATES:
            out.append(f"# ... and {len(per_gate) - _r._MAX_REPRODUCE_GATES} more;"
                       f" `nopekit gate list` prints them all")
        out.append("```")
        out.append("")

    # The comment is `gate selftest`'s own help, from the one table (P2.3-D16):
    # the lines it replaced said "negative control" and named the known-bad
    # half alone — a GLOSSARY §2 Never-say, and half of what qualifies a gate.
    out.append("And show the gates above can tell a good design from a bad one, which "
               "is the only reason their passes mean anything:")
    out.append("")
    out.append("```sh")
    words = _r.HUMAN["qualification"]["help"].split()
    lines, line = [], ""
    for word in words:
        if line and len(line) + 1 + len(word) > 60:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    lines.append(line)
    out.append(_commented("nopekit gate selftest", lines[0]))
    out.extend(" " * _REPRODUCE_COLUMN + "# " + rest for rest in lines[1:])
    out.append("```")
    out.append("")
    return out


# --------------------------------------------------------------------------- #
# public surface
# --------------------------------------------------------------------------- #
def render_markdown(ledger: Ledger, registry: Any, *, stale: bool = False,
                    stale_gates: Collection[str] = (), model_error: str = "",
                    title: str = "", root: str = "",
                    params: Sequence[Any] | None = None,
                    stale_reasons: Mapping[str, str] | None = None,
                    milestone: Any = None, boundary: bool = False,
                    article: str = "", test_card: Sequence[str] = (),
                    amber: Sequence[str] | None = None,
                    unseen_gates: Collection[str] = (),
                    gate_scores: Mapping[str, Any] | None = None) -> str:
    """The full readiness report as markdown — the project's public deliverable.

    Sections, in the order a sceptical reader needs them: the readiness
    sentence, what is checked, what is pending build, the gaps, what is
    assumed, what is failing, stale, skipped or open, and the commands to check
    all of it. The sentence leads with the worst thing that is true. Every
    unresolved claim is in exactly one section, under its own word (P2.1-D19).

    `registry` is a `gates.Registry` (or None). It is a parameter rather than the
    module global so this function can be tested against a registry built in the
    test, and so a report can be rendered on a machine where the packs that
    produced the verdicts are not installed. It is typed `Any` deliberately:
    importing `gates` merely to name the type would make the report depend on the
    gate *runtime*, and rendering a ledger must never require the ability to run
    one.

    `ledger` carries the verdicts to render — the caller's resolution laid over
    the records (`verdicts.resolve`), never a list this function re-judges.
    `stale_gates` is that resolution's: the gates whose verdict is not current
    (invalidated, unknown, or with a control not demonstrated at this version).
    Each pass they cover reads Stale and leaves the checked table, and the
    failing section names the gate; `stale_reasons` (`{gate: why}`) says what
    moved, when the caller has it. `stale=True` marks every gate stale at once.
    `model_error` — the model does not load — is said under the readiness
    sentence: every verdict that reads it is then not current, and the reader
    should know why before reading the tables.

    `root`, when given, spells each gate's code files in `## Reproduce`
    relative to the project (`write_report` passes it). Without it the files
    are left out rather than spelled by this machine's absolute paths.

    `params` is the caller's `modelio.param_view` — every parameter the model
    holds, its value from the model and its rationale from the model or its
    record — and the assumed section judges it with
    `modelio.undefended_params`, the list `doctor` prints. Never `ledger.params`:
    from 1.3 those are sparse records (review). Without it, or with a model that
    does not load, the section says the rationales are not known
    (`RATIONALE_UNKNOWN`) instead of calling any number defended or not.

    The title is the project and its revision — no time: a regenerated report
    of an unchanged design must be byte-identical (S-89).

    From P2.5b, under the sentence (its head unmoved, C-6), the limits
    paragraph (M18.1) and each milestone's line, as last evaluated
    (`milestone_line`; no `##` heading of its own: `ReportSectionOrder` pins the
    order, and a heading above `SECTION_PROVEN` for a list of one-liners would
    move it). ``milestone`` renders the report for one spend — the package's
    REPORT.md, `report --milestone`: titled for it, its sentence the milestone
    variant, every claim flagged required or not by the milestone's
    ``requires`` and never by ``critical`` (critique 7 of the P2.5b design: the
    package's body said `critical` under a head that said the milestone), and a
    line saying that the claims it does not require are shown as last evaluated
    (critique 18).

    ``boundary`` (review of P2.5b): the package's copy, rendered over the
    export's re-run — its sentence plain, its line naming the claims that were
    not re-run. Without it (`report --milestone`, the cache's) the sentence is
    "as last evaluated" and the line says nothing here was re-run: what slipped
    through was the package's words on the cache's view, a forged pass read
    "ready … checked against the current inputs". ``article`` and
    ``test_card`` (the package's alone): every "Record the result" line names
    the article the package was built as (`--article`), and the card — what
    to measure on it — is printed under the head (finding 16: a builder
    following the package's REPORT.md recorded on a design article no reprint
    could ever answer).
    """
    composed = _r._compositions(ledger, registry, stale, stale_gates, unseen_gates,
                             gate_scores=gate_scores)
    cover = _r._coverage(ledger, registry)

    name = ledger.meta.name or "(unnamed project)"
    rev = ledger.meta.revision or "unversioned"
    said = _r.HUMAN["readiness"]
    if milestone is not None:
        heading = title or said["title_for"].format(name=name, m=milestone.id, rev=rev)
    else:
        heading = title or f"{name} — readiness ({rev})"

    out: list[str] = [f"# {heading}", ""]
    out.append(_r._verdict_sentence(ledger, composed, registry, stale=stale, markdown=True,
                                 milestone=milestone, boundary=boundary))
    out.append("")
    out.append(_r.limits_line(ledger))
    out.append("")
    requires = set(getattr(milestone, "requires", None) or ())
    if milestone is not None:
        others = [c for c in ledger.claims if c.id not in requires]
        if not boundary:
            out.append(said["nothing_rerun"].format(m=milestone.id, n=len(requires)))
            out.append("")
        elif others:
            out.append(said["as_last_evaluated"].format(m=milestone.id,
                                                        n=len(requires)))
            out.append("")
        if test_card:
            out.append(_r.HUMAN["export"]["card_heading"].format(article=_r.article12(article)))
            out.append("")
            out.append("```")
            out += list(test_card)
            out.append("```")
            out.append("")
        # The sections flag a claim by the milestone's `requires`: the same
        # claims, each `critical` read as "required by this milestone".
        ledger = dataclasses.replace(ledger, claims=[
            dataclasses.replace(c, critical=c.id in requires) for c in ledger.claims])
    else:
        declared = list(getattr(ledger, "milestones", None) or ())
        if declared:
            out.append(_r.HUMAN["milestone"]["report_head"])
            out += [f"- {_r.milestone_line(ledger, composed, m)}" for m in declared]
            out.append("")
    if model_error:
        out.append(f"**The model does not load**, so no verdict that reads it is "
                   f"current: {_r._trunc(model_error, 300)}")
        out.append("")
    if ledger.meta.summary:
        out.append(f"> {_r._trunc(ledger.meta.summary, 400)}")
        out.append("")

    out += _r._section_proven(ledger, composed, cover, stale=stale, registry=registry)
    out += _section_amber(amber)
    out += _section_pending_build(ledger, composed, article=article)
    out += _r._section_gaps(ledger, composed, registry, stale_reasons=stale_reasons)
    out += _section_assumed(ledger, composed, params, model_error)
    out += _section_failing(ledger, composed, cover, registry, stale_gates=stale_gates,
                            stale_reasons=stale_reasons,
                            required_word="required" if milestone is not None else "critical")
    out += _r._section_requirements(ledger, composed, cover)
    out += _section_reproduce(ledger, registry, root=root)

    out.append("---")
    out.append("")
    out.append("*Generated by `nopekit report` from the ledger and its verdict cache. "
               "Do not hand-edit: it is an output, not a source. If a line here is "
               "wrong, the ledger is wrong.*")
    return "\n".join(out).rstrip() + "\n"


def _section_amber(amber: Sequence[str] | None) -> list[str]:
    """``## Amber`` (architecture phase 3b): after the Checked section, only
    when a Checked claim's amber flips or is not current — one line per claim
    in `why`'s words, and the sentence that amber changes no status. The
    lines are the caller's (`decisions.amber_text` over
    `derivation.amber_states`): this module computes no amber."""
    if not amber:
        return []
    said = _r.HUMAN["trace"]
    return [f"## {said['report_heading']}", "", *[f"- {line}" for line in amber], "",
            said["report_line"], ""]


def render_terminal(ledger: Ledger, registry: Any, *, stale: bool = False,
                    stale_gates: Collection[str] = (),
                    params: Sequence[Any] | None = None,
                    stale_reasons: Mapping[str, str] | None = None,
                    unseen_gates: Collection[str] = (),
                    gate_scores: Mapping[str, Any] | None = None) -> str:
    """The same report compressed to something an agent can hold in context.

    Under ~40 lines for a healthy project, which is the point: this is what
    `nopekit status` prints on every loop, and a status command that costs a
    screenful stops being read. Checked claims are counted, never listed — the
    only thing worth a line each is what is *not* resolved, in severity order
    (P2.1-D16), each with its reason (`reason`).

    No ANSI colour anywhere. This output goes into transcripts, logs and pipes at
    least as often as it goes to a terminal, and an escape sequence in a diff is
    noise in all three. Status is carried by `HUMAN`'s five-wide tags instead,
    upper case for the loud ones (Failing, a crash's Skipped, Stale).

    `stale_gates`, `stale` and `stale_reasons` as for `render_markdown`. The
    head line carries no sweep time — `status` prints its own `invalidated:` and
    `last check run:` lines, each with a source.

    `params` as for `render_markdown`: the `standing:` line counts
    `modelio.undefended_params` over it, and says nothing about parameters
    without it (a model that does not load is `status`'s `model:` line).
    """
    composed = _r._compositions(ledger, registry, stale, stale_gates, unseen_gates,
                             gate_scores=gate_scores)
    lines: list[str] = []

    name = ledger.meta.name or "(unnamed)"
    rev = ledger.meta.revision or "unversioned"
    head = f"nopekit readiness — {name} {rev}"
    if not ledger.verdicts:
        head += " — never evaluated"
    if stale:
        head += f" — every verdict {_r.HUMAN['lead'][ClaimCause.INVALIDATED]}"
    lines.append(head)
    lines.append(_r._verdict_sentence(ledger, composed, registry, stale=stale, markdown=False))
    lines.append(_r.count_line(composed))

    # A claim the resolver calls Checked while its evidence says otherwise is
    # listed first, as the contradiction it is (D18) — never counted silently
    # among the Checked ones the terminal does not list.
    cover = _r._coverage(ledger, registry)
    disagreeing = {c.id: why for c in ledger.claims
                    if (why := _r._disagreement(ledger, c, composed[c.id], cover))}
    problems = [c for c in ledger.claims if c.id in disagreeing] + [
        c for c in _r.in_severity(ledger, composed)
        if composed[c.id].status not in (ClaimStatus.PASS, ClaimStatus.VERIFIED)]
    for claim in problems[:_r._MAX_TERMINAL_CLAIMS]:
        found = composed[claim.id]
        why = (f"status and evidence disagree — {_r._trunc(disagreeing[claim.id], 60)}"
               if claim.id in disagreeing
               else _r.reason(found, ledger, claim, stale_reasons=stale_reasons))
        lines.append(f"{_r.status_tag(found.status, errored=found.errored)} {claim.id} "
                     f"{_r._trunc(claim.statement, 52)} — {why}")
    if len(problems) > _r._MAX_TERMINAL_CLAIMS:
        lines.append(f"       ... and {len(problems) - _r._MAX_TERMINAL_CLAIMS} more "
                     f"unresolved claims — see `nopekit report`")
    lines.extend(_r.rebuild_line(found) for found in claim_logic.rebuild(ledger))
    # SPEC decision 12: one untagged line, so status keeps its budget and no
    # claim-row parser reads R1 as a claim; only when requirements are recorded.
    said_requirements = _r.requirement_line(ledger, composed, cover)
    if said_requirements is not None:
        lines.append(said_requirements)

    # The gap RECORDS (`find_gaps`' Needs), with their tool options. Headed
    # "gap records", never "gaps": the count line above counts the claims that
    # read Gap — an unowned assumption and an unqualified evaluator included —
    # and two numbers under one word one screen apart is the reader guessing
    # which (review of the P2.1 design: `2 gaps` over `gaps 1:`).
    needs = _r._needs(ledger, registry)
    if needs:
        lines.append(f"gap records {len(needs)}:")
        for need in needs[:_r._MAX_TERMINAL_GAPS]:
            options = ", ".join(
                f"{c.name}" + (f" ({_r._trunc(c.cost, 40)})" if c.cost else " (cost unstated)")
                for c in need.candidates[:2]
            ) or "no tool option proposed"
            lines.append(f"  {need.id} {_r._trunc(need.quantity, 44)} "
                         f"({_r.need_word(need.status)}) — {options}")
        if len(needs) > _r._MAX_TERMINAL_GAPS:
            lines.append(f"  ... and {len(needs) - _r._MAX_TERMINAL_GAPS} more")

    # One line of gate bookkeeping, keyed on `Verdict.outcome` and the spine's
    # mark — never the flags. What slipped through (P2.0 F-10): it read
    # `skipped` and `error` separately, so a verdict that said both was counted
    # as a skip AND a crash. `unrun` is the number that matters and the one
    # nothing else prints: gates that exist, cost nothing to run, and did not.
    marked = [v for v in ledger.verdicts if getattr(v, "unqualified", "")]
    refused = [v for v in marked if not _r.is_outside(v.unqualified)]
    outside = [v for v in marked if _r.is_outside(v.unqualified)]
    counted = [v for v in ledger.verdicts if not getattr(v, "unqualified", "")]
    ran = [v for v in counted if v.outcome in ("pass", "fail")]
    skipped = [v for v in counted if v.outcome == "skipped"]
    errored = [v for v in counted if v.outcome == "error"]
    unrun = _r._unrun_specs(ledger, registry)
    gate_bits = [f"{len(ran)} ran"]
    moved = sorted({v.gate for v in ledger.verdicts} & set(stale_gates))
    # Issue #15, D1: a gate not current only for a channel nopekit cannot see
    # is counted under its own words, never as "invalidated".
    unseen_moved = [g for g in moved if g in set(unseen_gates or ())]
    if len(moved) > len(unseen_moved):
        gate_bits.append(f"{len(moved) - len(unseen_moved)} "
                         f"{_r.HUMAN['lead'][ClaimCause.INVALIDATED]}")
    if unseen_moved:
        gate_bits.append(f"{len(unseen_moved)} with {_r.HUMAN['lead'][ClaimCause.UNSEEN]}")
    if skipped:
        gate_bits.append(f"{len(skipped)} {_r.HUMAN['outcome']['skipped']}")
    if errored:
        gate_bits.append(f"{len(errored)} {_r.HUMAN['outcome']['error']}")
    if refused:
        gate_bits.append(f"{len(refused)} {_r.HUMAN['lead'][ClaimCause.UNQUALIFIED]}")
    if outside:
        gate_bits.append(f"{len(outside)} {_r.HUMAN['context']['tally']}")
    if unrun:
        shown = ", ".join(s.id for s in unrun[:3])
        extra = f", +{len(unrun) - 3}" if len(unrun) > 3 else ""
        gate_bits.append(f"{len(unrun)} registered but {_r.HUMAN['lead'][ClaimCause.UNRUN]} "
                         f"({shown}{extra})")
    if ledger.verdicts or unrun:
        lines.append("gates: " + ", ".join(gate_bits))

    constraints: list[str] = []
    undefended = modelio.undefended_params(params or ())
    if undefended:
        constraints.append(f"{len(undefended)} "
                           f"{_r._plural(len(undefended), 'param')} with no rationale")
    unread = unextracted(ledger)
    if unread:
        constraints.append(f"{len(unread)} ingested "
                           f"{_r._plural(len(unread), 'artifact')} nobody read")
    if constraints:
        lines.append("standing: " + ", ".join(constraints))

    # The tier that runs every invalidated and unrun evaluator. What slipped
    # through (review of P2): the line always said `--tier 0`, so a project
    # whose stale claims rest on a tier-2 solver was told to run a check that
    # cannot reach them.
    # A gate not current only for a channel nopekit cannot see is left out:
    # no check run makes this line read otherwise (review of issue #15's D1,
    # where `next: nopekit check --tier 2` came back after every such run).
    # When nothing else needs a check run, a milestone's boundary is the step:
    # `export` runs those evaluators again where it counts.
    unseen_set = set(unseen_gates or ())
    reach = (set(moved) - unseen_set) | {s.id for s in unrun}
    tier = max((int(s.tier) for s in _r._specs(registry) if s.id in reach), default=0)
    first = [f"nopekit check --tier {tier}"]
    if not reach and unseen_set & set(moved):
        waiting = [m for m in sorted(getattr(ledger, "milestones", None) or (),
                                     key=lambda m: str(m.id))
                   if not claim_logic.unresolved(ledger, composed, m).ready]
        first = [f"nopekit export {waiting[0].id} --dry-run"] if waiting else []
    lines.append("next: " + " ; ".join(first + ["nopekit gap --propose",
                                                "nopekit report --write"]))
    return "\n".join(lines) + "\n"


def _terminal_reason(ledger: Ledger, claim: Claim, status: ClaimStatus,
                     cover: dict[str, list[str]], *, full: bool = False,
                     stale_gates: Collection[str] = (),
                     stale_reasons: Mapping[str, str] | None = None) -> str:
    """`reason` for one claim, composed here over `cover`'s gates — the wrapper
    the terminal rows and `ReasonsAgree` call (`cli._blocking_reason` is the
    other). `status` is the caller's, and must be what `compose` says: a
    reason built for another status would be the second story S-68 named."""
    known = list(cover.get(claim.id) or claim.gates or [])
    found = claim_logic.compose(_with_gates(claim, known), ledger.verdicts,
                                stale_gates=stale_gates)
    return _r.reason(found, ledger, claim, full=full, stale_reasons=stale_reasons)


def _with_gates(claim: Claim, gates: list[str]) -> Claim:
    import dataclasses
    return dataclasses.replace(claim, gates=list(gates))


def write_report(root: str, ledger: Ledger, registry: Any, *,
                 stale: bool = False, stale_gates: Collection[str] = (),
                 model_error: str = "", params: Sequence[Any] | None = None,
                 stale_reasons: Mapping[str, str] | None = None,
                 amber: Sequence[str] | None = None,
                 unseen_gates: Collection[str] = (),
                 gate_scores: Mapping[str, Any] | None = None) -> str:
    """Render the markdown report to `REPORT.md` at the project root — an output
    git ignores (P2.5b-D17, PLAN D-14) — and return its path. What slipped
    through while it was the tracked `docs/readiness.md` (S-41): it drifted from
    its ledger, and every candidate branch rewrote it. The CLI writes the root
    ignore block first (`store.ensure_ignore_blocks`), so a project migrated
    before P2.5b gains `/REPORT.md` before the file exists.

    Written atomically: a half-truncated readiness report left behind by a crash
    would be a document that claims less than is true, which is a strange way to
    fail but still a wrong one.

    The destination comes from `store.project_paths`, not from a join spelled
    here. Layout is `store`'s job alone; a second module that knows where the
    report lives is a second module to edit when it moves.

    `stale_gates`, `stale_reasons`, `model_error` and `params` as for
    `render_markdown`; `root` spells the gates' code files. The file holds no
    time and no rho, so rewriting it for an unchanged design and unchanged
    outcomes leaves the tracked bytes alone (S-89). `model_error` reaches the
    file as it reaches `report`'s stdout: without it, a broken model's
    parameters would be judged from whatever records exist.
    """
    path = store.project_paths(root)["report"]
    ensure_dir(os.path.dirname(path))
    atomic_write_text(path, render_markdown(ledger, registry, stale=stale,
                                            stale_gates=stale_gates, root=root,
                                            model_error=model_error, params=params,
                                            stale_reasons=stale_reasons, amber=amber,
                                            unseen_gates=unseen_gates,
                                            gate_scores=gate_scores))
    return path


# --------------------------------------------------------------------------- #
# JUnit: the same judgement, in the one format every CI already renders
# --------------------------------------------------------------------------- #
#: Where `check --junit` and `gate selftest --junit` write when given no path,
#: relative to the project root.
#:
#: Why this value: `.nopekit/out/` is gate scratch, ignored both by the
#: `.nopekit/.gitignore` that `init` writes and by this repository's own
#: `.gitignore`, so a `check --junit` in CI or on a laptop never dirties the tree.
#: *Rejected:* the project root — tracked, so every run would leave a modified
#: file behind and the clean-tree gate (G5) would read red for a report.
JUNIT_DEFAULT = ".nopekit/out/junit.xml"

#: The suites `render_junit` always writes, in this order, even when one is
#: empty: a CI step (and `tests/oracle/bracket_signature.py`) finds them by name.
#: The claims are split by criticality because only the critical suite is the
#: exit code's judgement — its red count IS `len(claims.blocking())`.
#: *Rejected:* writing a suite only when it has testcases — an absent suite reads
#: exactly like one that had nothing to say; one suite for every claim — a failing
#: nice-to-have would then sit in the count the exit code is held to.
_JUNIT_SUITES = ("gates", "claims.critical", "claims.not-critical")

#: The code points XML 1.0 forbids (its `Char` production): C0 controls other
#: than tab, LF and CR; the surrogates, which a Python `str` can hold alone (bytes
#: decoded with `surrogateescape`) and UTF-8 cannot encode; and U+FFFE/U+FFFF.
#: What slipped through while designing this (the slice probe behind phase-1.md
#: 1.1): ElementTree writes every one of them raw — an ANSI colour escape from a
#: solver's log (`\x1b`), a NUL from a C string, a form feed from a pager — and the
#: file then fails to parse, so the CI step that reads it shows no failures at
#: all. *Rejected:* dropping them (the text a reader needs to recognise, an escape
#: sequence, vanishes); XML 1.1 (most CI parsers refuse it).
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def junit_safe(text: Any) -> str:
    """`text` with every code point XML 1.0 forbids shown as visible `\\xNN` / `\\uNNNN`.

    `"\\x1b[31mred"` becomes the eleven visible characters `\\x1b[31mred`, so the
    escape a gate's log carried is still recognisable where CI shows it. Tab, LF,
    CR and every other character (accents, emoji, U+007F) are left alone.
    Backslashes are not escaped: a Windows path in a message must read as one.
    `None` is `""`; anything else is `str()`-ed first.
    """
    if text is None:
        return ""
    return _XML_ILLEGAL.sub(
        lambda m: (f"\\x{ord(m.group()):02x}" if ord(m.group()) < 0x100
                   else f"\\u{ord(m.group()):04x}"),
        str(text))


def _xml_sub(parent: Any, tag: str, **attrs: Any) -> Any:
    """A child element whose every attribute went through `junit_safe`.

    Built through this helper only, so no value reaches the tree unsanitised —
    a second, direct `SubElement` call is how one field would slip past.
    `makeelement` + `append` is what `SubElement` does, without an import here.
    """
    child = parent.makeelement(tag, {k: junit_safe(v) for k, v in attrs.items()})
    parent.append(child)
    return child


def _xml_text(element: Any, text: Any) -> None:
    safe = junit_safe(text)
    if safe:
        element.text = safe


def _xml_properties(parent: Any, pairs: Iterable[tuple[str, Any]]) -> None:
    props = _xml_sub(parent, "properties")
    for name, value in pairs:
        _xml_sub(props, "property", name=name, value=value)


def _junit_time(seconds: Any) -> str:
    """Seconds as a plain decimal (`0.0004`, never `4e-04`): JUnit's schema types
    `time` as xs:decimal, and a parser that follows it rejects an exponent."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(value) or value <= 0:
        return "0"
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _junit_measured(verdict: Verdict) -> str:
    """`measured 0.699718 mm vs limit 0.5 mm`, then one line per evidence file."""
    units = f" {verdict.units}" if verdict.units else ""
    lines: list[str] = []
    if verdict.measured is not None:
        line = f"measured {_r._num(verdict.measured)}{units}"
        if verdict.limit is not None:
            line += f" vs limit {_r._num(verdict.limit)}{units}"
        lines.append(line)
    elif verdict.limit is not None:
        lines.append(f"limit {_r._num(verdict.limit)}{units}")
    lines += [f"evidence: {path}" for path in verdict.evidence or []]
    return "\n".join(lines)


def _junit_outcome(case: Any, verdict: Verdict) -> None:
    """The outcome child of one gate's testcase: nothing, iff `outcome == "pass"`.

    Keyed off `Verdict.outcome`, the one definition, and never off `passed`: a
    writer reading the flag renders a skip that also said `passed=True` as a
    green testcase — the generous direction phase-1.md names as this format's
    failure (R-5; `RenderersAgree.test_junit` holds all 8 flag combinations).
    A refused evaluator's error is `type="not-admitted"`, keyed on the spine's
    mark (`Verdict.unqualified`) and never on its text: "the instrument is not
    trusted" and "the instrument crashed" send a reader to different places,
    and a gate whose own crash reads "unqualified: …" is still a crash.
    """
    outcome = verdict.outcome
    if outcome == "pass":
        return
    if outcome == "fail":
        child = _xml_sub(case, "failure", type="fail",
                         message=verdict.detail or "the gate reported a failure")
        _xml_text(child, _junit_measured(verdict))
    elif outcome == "error":
        token = getattr(verdict, "unqualified", "") or ""
        kind = ("outside-context" if _r.is_outside(token) else "not-admitted") if token else "error"
        child = _xml_sub(case, "error", type=kind,
                         message=_r.unqualified_text(token) if token else str(verdict.error))
        _xml_text(child, verdict.detail)
    else:
        _xml_sub(case, "skipped", message=verdict.skip_reason or "skipped")


def _junit_gate_case(suite: Any, gate_id: str, pack: str, verdict: Verdict | None, *,
                     cached: bool = False, not_run: str = "") -> None:
    """One gate's testcase. No verdict is a skip — "not run: <why>" — never a pass.

    A cached testcase has `time="0"` (a cached row never replays a duration: the
    run took none) and carries `<properties><property name="cached"
    value="true"/></properties>`, which is metadata, not an outcome.
    """
    case = _xml_sub(suite, "testcase",
                    classname=f"pack.{pack}" if pack else "project", name=gate_id,
                    time="0" if cached or verdict is None
                    else _junit_time(verdict.duration_s))
    if verdict is None:
        # A registered gate with nothing to say is the quiet failure rule 2 in
        # this module's docstring describes; here it stays visible as a skip.
        _xml_sub(case, "skipped",
                 message=f"not run: {not_run}" if not_run
                 else "not run: no verdict in this run")
        return
    if cached:
        _xml_properties(case, [("cached", "true")])
    _junit_outcome(case, verdict)


def _junit_red(element: Any) -> int:
    """Testcases under `element` with a failure or an error: what CI paints red."""
    return sum(1 for case in element.iter("testcase")
               if case.find("failure") is not None or case.find("error") is not None)


def _junit_tally(element: Any, suites: Iterable[Any]) -> None:
    """Set `tests failures errors skipped time` on `element` from the testcases
    inside `suites` — counted, never carried: a CI summary reads these
    attributes, and a count kept beside the children drifts from them."""
    cases = [case for suite in suites for case in suite.iter("testcase")]
    element.set("tests", str(len(cases)))
    element.set("failures", str(sum(1 for c in cases if c.find("failure") is not None)))
    element.set("errors", str(sum(1 for c in cases if c.find("error") is not None)))
    element.set("skipped", str(sum(1 for c in cases if c.find("skipped") is not None)))
    element.set("time", _junit_time(sum(float(c.get("time") or 0) for c in cases)))


def _junit_serialise(root: Any, suites: list[Any]) -> str:
    import xml.etree.ElementTree as ET
    for suite in suites:
        _junit_tally(suite, [suite])
    _junit_tally(root, suites)
    ET.indent(root, space="  ")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(root, encoding="unicode") + "\n")


def _claim_case(suite: Any, ledger: Ledger, claim: Claim, composed: Any,
                cover: dict[str, list[str]], *, red: bool,
                stale_reasons: Mapping[str, str] | None = None) -> None:
    """One claim's testcase, asserting "this claim does not block the spend".

    `red` is the caller's: blocking (critical) or Failing (not critical). A claim
    Skipped by a crash is an `<error>`, critical or not — a crash reads louder
    than a missing tool (invariant 2; PLAN-v0.14 §1.5: "the claim stays a JUnit
    `<error>`"). What slipped through (P2.0 F-7): `<error>` was chosen only for
    a FAIL whose explaining verdict errored, so rung 4 moved alone would have
    made a required crash `<failure type="blocked">` and a not-required one
    `<skipped>`. A Checked status its evidence contradicts is a red
    `status-and-evidence-disagree` failure (D18). Everything else short of
    Checked is skipped with its word and reason (`pending build: needs an
    article`); childless only for a Checked claim its evidence backs.
    """
    case = _xml_sub(suite, "testcase", classname=suite.get("name"), name=claim.id,
                    time="0")
    rendered = claim.acceptance.render() if claim.acceptance else ""
    text = (claim.statement or "") + (f"\nacceptance: {rendered}" if rendered else "")
    status = composed.status
    disagreeing = _r._disagreement(ledger, claim, composed, cover)
    if disagreeing:
        child = _xml_sub(case, "failure", type="status-and-evidence-disagree",
                         message=f"status and evidence disagree — {disagreeing}")
        _xml_text(child, text)
        return
    why = _r.reason(composed, ledger, claim, full=True, stale_reasons=stale_reasons)
    if composed.errored:
        child = _xml_sub(case, "error", type="error", message=why)
        _xml_text(child, text)
        return
    if red:
        child = _xml_sub(case, "failure", type=status.value, message=why)
        _xml_text(child, text)
        return
    if status in (ClaimStatus.PASS, ClaimStatus.VERIFIED):
        return
    _xml_sub(case, "skipped", message=f"{_r.word(status)}: {why}")


def render_junit(ledger: Ledger, verdicts: Iterable[Verdict], registry: Any, *,
                 tier: Any, ready: bool, exit_code: int, when: str,
                 not_run: Any = None, cached: Iterable[str] = frozenset(),
                 stale: bool = False, spine: str = "",
                 stale_gates: Collection[str] = (),
                 stale_reasons: Mapping[str, str] | None = None,
                 unseen_gates: Collection[str] = (), ready_note: str = "",
                 gate_scores: Mapping[str, Any] | None = None) -> str:
    """This command's run as JUnit XML — never greener than its exit code.

    A CI system renders this file, not the exit code, so the file carries the
    same judgement the exit code was made from and may only ever be redder:

    * **`gates`** — one testcase per REGISTERED gate, in registry order, so the
      count is stable between runs. Its outcome is the gate's verdict in
      `verdicts` (this command's rows): childless iff `outcome == "pass"`; fail
      -> `<failure type="fail">`; error -> `<error type="error">`, or
      `type="not-admitted"` for a refused evaluator (`Verdict.unqualified`);
      skipped -> `<skipped>`. A gate with no row is `<skipped message="not run:
      <why>">`, the why from `not_run` (`(gate, reason)` pairs or a mapping,
      e.g. "above the tier ceiling", "excluded by --only"). Gates in `cached`
      get `time="0"` and a `cached` property.
    * **`claims.critical`** — one testcase per critical claim, each asserting
      "does not block the spend". Its red testcases are exactly
      `claims.blocking(ledger, registry, stale=stale)`, so failures plus errors
      equal `len(blocking())`, a claim Skipped by a crash an `<error>`; zero
      claims adds one failing `no claims recorded` (zero blocking claims out of
      zero is not readiness, and `check` exits 1).
    * **`claims.not-critical`** — Failing red, a crash an `<error>`; every other
      claim short of Checked skipped with its word and reason.

    `ledger` must be the ledger the exit code was judged from, and `stale` and
    `stale_gates` what it was judged with (the resolution's stale gates, from
    1.2): the claim suites are recomputed from them, never from `verdicts`.
    Should a caller hand over an exit code the claims do not
    explain anyway — a non-zero code with nothing blocking, as a stale project
    rendered without `stale=True` would give — `claims.critical` gains one
    failing `exit code` testcase saying so. A caller's disagreement surfaces as
    red, never as a green file beside a red job.

    Root `<properties>`: `spine_version`, `exit_code`, `tier`, `ready` (the
    caller's: nothing stops `check`), `all_required_checked` (*ready* in
    GLOSSARY §4's sense, `claims.summarise`'s — critique of the P2.1 design: a
    `ready=true` property beside a claim waiting for an article was READY on
    one more channel), `when`, and `spine` when given (the spine digest, from
    Phase 1.2); and `ready_note` when given — `check`'s note that its *ready*
    holds for this run only, its evaluators reading inputs nopekit cannot see
    (review of issue #15's D1: the file said `ready=true` beside nothing that
    joined it to the NOT ready of every reader after it). `when` is the caller's timestamp; this function reads no clock.
    Every attribute and text value goes through `junit_safe`, so the file
    parses whatever a gate wrote.
    """
    import xml.etree.ElementTree as ET        # ~6 ms; only `--junit` pays it

    code = int(exit_code)
    composed = _r._compositions(ledger, registry, stale, stale_gates, unseen_gates,
                             gate_scores=gate_scores)
    root = ET.Element("testsuites", {"name": "nopekit check"})
    props = [("spine_version", __version__), ("exit_code", str(code)),
             ("tier", str(_int_or(tier))), ("ready", "true" if ready else "false"),
             ("all_required_checked",
              "true" if _r.readiness(ledger, composed)["ready"] else "false"),
             ("when", when)]
    if spine:
        props.append(("spine", spine))
    if ready_note:
        props.append(("ready_note", ready_note.removeprefix("note: ")))
    _xml_properties(root, props)
    suites = {name: _xml_sub(root, "testsuite", name=name) for name in _JUNIT_SUITES}

    rows = list(verdicts or ())
    by_gate = {v.gate: v for v in rows}
    reasons = dict(not_run or ())
    cached = frozenset(cached or ())
    if registry is not None:
        gates = [(spec.id, spec.pack) for spec in _r._specs(registry)]
    else:
        # No registry, no list of what should have run: fall back to the rows
        # themselves, in order, rather than render an empty and green suite.
        gates = [(gate_id, "") for gate_id in dict.fromkeys(v.gate for v in rows)]
    for gate_id, pack in gates:
        verdict = by_gate.get(gate_id)
        _junit_gate_case(suites["gates"], gate_id, pack or (verdict.pack if verdict else ""),
                         verdict, cached=gate_id in cached,
                         not_run=str(reasons.get(gate_id, "")))

    cover = _r._coverage(ledger, registry)
    blocking = {c.id for c, _ in claim_logic.blocking(ledger, registry, stale=stale,
                                                      stale_gates=stale_gates,
                                                      gate_scores=gate_scores)}
    for claim in ledger.claims:
        found = composed[claim.id]
        if claim.critical:
            _r._claim_case(suites["claims.critical"], ledger, claim, found, cover,
                        red=claim.id in blocking, stale_reasons=stale_reasons)
        else:
            _r._claim_case(suites["claims.not-critical"], ledger, claim, found, cover,
                        red=found.status in (ClaimStatus.FAIL, ClaimStatus.REFUTED),
                        stale_reasons=stale_reasons)

    critical = suites["claims.critical"]
    if not ledger.claims:
        case = _xml_sub(critical, "testcase", classname="claims.critical",
                        name="no claims recorded", time="0")
        _xml_sub(case, "failure", type="no-claims",
                 message="no claims recorded, so nothing was evaluated — an empty "
                         "ledger is not ready")
    if code != 0 and _junit_red(critical) == 0:
        case = _xml_sub(critical, "testcase", classname="claims.critical",
                        name="exit code", time="0")
        _xml_sub(case, "failure", type="exit-code",
                 message=f"the command exits {code} and no claim here blocks: the "
                         f"exit code and these verdicts disagree, and the exit code "
                         f"is the one CI obeys")
    return _junit_serialise(root, list(suites.values()))


#: The suffix `gates.selftest` files a control's verdict under (`f"{spec.id}#selftest"`,
#: spelled inline there). The `controls` testcase drops it: the suite already
#: says these are controls, and the bare gate id is what a reader searches the
#: code for. A result without the suffix keeps its name as it is. *Rejected:*
#: keeping it — `bracket.deflection#selftest` beside a suite named `controls` is
#: the same fact twice, and a CI that splits `classname.name` on dots reads it oddly.
_SELFTEST_SUFFIX = "#selftest"


def render_selftest_junit(results: Iterable[Verdict], *, exit_code: int, when: str,
                          baselines: Iterable[Verdict] | None = None) -> str:
    """`gate selftest` as JUnit XML — never greener than its exit code.

    * **`controls`** — one testcase per result of `gates.selftest`, named for
      the gate (the `#selftest` suffix dropped; the suite says what it is).
      Childless iff the control fired (`outcome == "pass"`); a control that did
      not fire, or crashed, is red; a tooling skip is `<skipped>`.
    * **`baselines`** — pack mode only (`baselines` not None): each gate's
      verdict on its pack's own `selftest/baseline.json`, childless iff it passed.

    A selftest that ran nothing and exits 1 (no `--allow-empty`) gains one
    failing `no controls ran` testcase; any other non-zero exit with nothing red
    gains a failing `exit code` testcase. An empty file beside a red job is the
    "ran zero controls and reported success" failure, in XML.
    """
    import xml.etree.ElementTree as ET        # ~6 ms; only `--junit` pays it

    code = int(exit_code)
    results = list(results or ())
    root = ET.Element("testsuites", {"name": "nopekit gate selftest"})
    _xml_properties(root, [("spine_version", __version__), ("exit_code", str(code)),
                           ("when", when)])
    controls = _xml_sub(root, "testsuite", name="controls")
    suites = [controls]
    for verdict in results:
        gate_id = verdict.gate
        if gate_id.endswith(_SELFTEST_SUFFIX):
            gate_id = gate_id[: -len(_SELFTEST_SUFFIX)]
        _junit_gate_case(controls, gate_id, verdict.pack, verdict)
    if baselines is not None:
        base = _xml_sub(root, "testsuite", name="baselines")
        suites.append(base)
        for verdict in baselines:
            _junit_gate_case(base, verdict.gate, verdict.pack, verdict)

    if code != 0 and _junit_red(root) == 0:
        if not results:
            case = _xml_sub(controls, "testcase", classname="controls",
                            name="no controls ran", time="0")
            _xml_sub(case, "failure", type="empty",
                     message=f"no control ran and the command exits {code}: a "
                             f"selftest that exercised nothing has shown no gate "
                             f"can fail")
        else:
            case = _xml_sub(controls, "testcase", classname="controls",
                            name="exit code", time="0")
            _xml_sub(case, "failure", type="exit-code",
                     message=f"the command exits {code} and no control or "
                             f"baseline here failed: the exit code and these "
                             f"results disagree, and the exit code is the one CI "
                             f"obeys")
    return _junit_serialise(root, suites)


def _int_or(value: Any) -> Any:
    """`int(value)` when it has one (a `Tier` renders as `0`, not `Tier.INSTANT`)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


__all__ = [
    "HUMAN",
    "StatusWords",
    "STATUS_TAG",
    "SECTION_PROVEN",
    "RESULT_TOKENS",
    "JUNIT_DEFAULT",
    "RATIONALE_UNKNOWN",
    "words",
    "word",
    "status_tag",
    "severity",
    "in_severity",
    "count_bits",
    "count_line",
    "reason",
    "prerequisite_phrase",
    "status_view",
    "words_table",
    "outcome_words",
    "need_word",
    "page_phrases",
    "limit_words",
    "recorded_by",
    "readiness",
    "not_ready_line",
    "unseen_words",
    "unseen_qualification",
    "OPAQUE_CONTROL_REASON",
    "render_terminal",
    "render_markdown",
    "write_report",
    "render_junit",
    "render_selftest_junit",
    "junit_safe",
    "mechanism_line",
    "mechanism_body",
    "mechanism_problem_words",
    "requirement_line",
    "requirement_json",
    "requirement_statuses",
    "status_word",
    "condition_text",
    "return_words",
    "rejection_words",
    "rejection_facts",
    "rejection_suffix",
    "may_return_line",
    # architecture phase 3a: the round's summary
    "status_token_word",
    "round_paragraph",
    "round_trace_sentence",
    "round_moved",
    # architecture phase 6: the round's commit and the Stop hook
    "COMMIT_SUBJECT_MAX",
    "round_commit_sentence",
    "round_prose_sentence",
    "round_commit_message",
    "round_hook_message",
    "round_hook_crash",
    # the two pages: the marketing page's headline
    "site_headline",
]
