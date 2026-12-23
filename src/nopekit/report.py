# SPDX-License-Identifier: Apache-2.0
"""nopekit.report — the ledger rendered: what is proven, what is not, and why.

This is the deliverable. Everything else in the spine exists so that this document
can be *generated* rather than written, and its credibility comes entirely from
what it refuses to claim. The shape it aims for reads:

    "Ready to manufacture: routed, rule-check clean, package exported, firmware fixed,
     mechanicals fit-checked. It is unverified in physical hardware."

The second sentence is the only reason anyone believed the first. Both sentences
are generated here out of claim statuses, and the order is not negotiable: if
anything critical is failing, stale, blocked, unrun or ungated, the verdict says
so before it says anything good. A report that leads with the good news and
buries the gap is a marketing document.

Five rules are made mechanical here, each because the corresponding mistake is
easy and has been made:

1. **The PROVEN table is built from `Verdict.ok`, never from `Verdict.passed`.**
   A skipped gate carries `passed=False` today — but a gate function that returns
   a dict missing the key, or a pack that sets `passed=True` next to
   `skipped=True`, would walk straight into the proof table. `ok` is the one
   predicate meaning "it ran, it did not crash, and it said yes". This is the
   report-side half of "a logger is not a gate": the gate registry refuses gates
   that cannot fail, and the report refuses to print gates that did not run.

2. **A claim never reads Checked while a gate that covers it never ran.**
   Until P2.1 it could: the resolver saw only the verdicts that existed, a
   registered-but-unrun gate produced none, and the report marked the row
   PARTIAL and printed it under PROVEN anyway (S-03). GLOSSARY §3's composition
   (`claims.compose`) reads that claim Open, a pass beside a skip or a crash
   Skipped, and one beside a refused evaluator Gap — so there is nothing left to
   mark partial, and a Checked status its evidence contradicts is printed as a
   contradiction, loudly, outside the checked section (D18). The registry is
   still a parameter of every function here, so the report can see the unrun
   gate and name it.

3. **Staleness is carried all the way through to the table.** `stale_gates` —
   the gates `verdicts.resolve` found not current — turns each PASS they cover
   into STALE, and those rows leave the PROVEN table; `stale=True` does it for
   every gate at once. A missing row with a reason is the honest render; a full
   table of yesterday's numbers is a lie with a timestamp. What it replaced: one
   flag for the whole project, from one hash of the projection, so a comment
   edit in the model emptied the table and nothing said which result had moved.

4. **Absence is reported as loudly as failure.** A parameter with no rationale is
   a number nobody can defend; an ingested artifact with nothing extracted from it
   is evidence nobody read; a physical claim with no written test is one that will
   never be verified. All three get their own lines, because none of them shows up
   as a failing gate and all three sink builds.

5. **JUnit is never greener than the exit code.** CI renders the XML, not the
   exit code, and a test tab of "12 passed, 3 skipped" beside a job that exited 1
   invites somebody to fix the "flaky" exit code. So a testcase is childless only
   for `outcome == "pass"`, the critical-claims suite fails exactly where
   `claims.blocking` does, and an exit code the rendered verdicts do not explain
   is itself rendered as a failure (`render_junit`, `render_selftest_junit`).

6. **Every human word for a status comes from one table, `HUMAN`** (PLAN
   D-16), which equals GLOSSARY §3: Table 1's seven words plus Open. Every
   channel — `status`, `check`, `claim`, `why`, the report, JUnit messages,
   `state.json` and the page's labels — reads it through the helpers here
   (`word`, `status_tag`, `reason`, `count_line`, `severity`, `status_view`,
   `words_table`). What slipped through before it (S-69): three vocabularies at
   once — `[uncl]` in `check`, `[gap  ]` in `status`, NO GATE on the page —
   and words the paper's readers would misread ("machine-verified", "blocked on
   missing tooling" for a crash, "PARTIAL" for a lesser success).

Nothing in this module reads a clock or a module-level registry, and the
markdown report prints no time at all: a regenerated `REPORT.md` (P2.5b; it was the
tracked `docs/readiness.md`) changes only when the claims or the verdict outcomes
do (S-89). It used to be titled
with the last sweep's time and to end with that sweep's model and inputs hashes,
so every re-run of an unchanged design rewrote a tracked file — and once
verdicts are served from the cache, "this run" would be false on every hit. The
registry is passed in — a report that reached for `gates.REGISTRY` could only be
tested against a project it had already imported.
"""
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


from ._report_vocab import (  # noqa: E402, F401
    HUMAN,
    SECTION_PROVEN,
    StatusWords,
    _ASSUMED,
    _CHECKED,
    _FAILING,
    _GAP,
    _MAX_REPRODUCE_GATES,
    _MAX_TERMINAL_CLAIMS,
    _MAX_TERMINAL_GAPS,
    _OPEN,
    _PENDING_BUILD,
    _SITE_WORDS,
    _SKIPPED,
    _SKIPPED_ERRORED,
    _STALE,
    _status_row,
)


# --------------------------------------------------------------------------- #
def _proven_qualifier() -> str:
    """What follows `SECTION_PROVEN` on its line: what the rows under it are, in
    Checked's words. What slipped through: it read "(machine-verified this run)",
    then "(machine-verified, current)" — *machine-verified* is a GLOSSARY §3
    Never-say, and *verified* is the paper's word for something nothing here
    earns. *Rejected:* "a qualified evaluator passed" while a known-bad-shown
    evaluator still counts (P2.3) — an overclaim in words."""
    return (f"({word(ClaimStatus.PASS)}: every evaluator passed on the current inputs — "
            f"{word(ClaimStatus.PASS)} does not mean true)")


class _StatusTagView(Mapping):
    """`STATUS_TAG`: HUMAN's tags by status, read through at call time — a view of
    the one table, never a second one, so patching `HUMAN` moves it too."""

    def __getitem__(self, status: Any) -> str:
        # A status the enum does not know is a missing key, never a ValueError:
        # `Mapping.get` and `in` catch only KeyError. What slipped through
        # (review of P2.1): the dict this replaced answered `.get("bogus")` with
        # None, and the view raised out of both.
        try:
            return HUMAN["status"][_norm_status(status)].tag
        except ValueError:
            raise KeyError(status) from None

    def __iter__(self):
        return iter(HUMAN["status"])

    def __len__(self) -> int:
        return len(HUMAN["status"])


#: The five-wide tag per claim status, for every channel that prints one —
#: `HUMAN`'s, as a view (tests import the name). Deliberately NOT coloured: this
#: output is read by agents at least as often as by humans, and an ANSI escape
#: is noise in a transcript, a log file and a pipe to grep alike. An errored
#: claim's tag is `status_tag(status, errored=True)`, `[SKIP ]`.
STATUS_TAG: Mapping[ClaimStatus, str] = _StatusTagView()


# the helpers: the only readers of HUMAN
# --------------------------------------------------------------------------- #
def _norm_status(status: ClaimStatus | str) -> ClaimStatus:
    """Coerce whatever `claims.statuses` handed back into a ClaimStatus member.

    A sibling module that returns the raw string (or a value read back out of
    JSON) must not silently fall out of every `status is ClaimStatus.PASS` test
    in here — a claim that quietly matches nothing would vanish from the report
    entirely, which is the one failure mode this file cannot have.
    """
    if isinstance(status, ClaimStatus):
        return status
    return ClaimStatus(status)


def words(status: ClaimStatus | str, *, errored: bool = False) -> StatusWords:
    """`HUMAN`'s row for `status`, the errored row for a crash's Skipped."""
    st = _norm_status(status)
    if errored and st is ClaimStatus.BLOCKED:
        return HUMAN["errored"]
    return HUMAN["status"][st]


def word(status: ClaimStatus | str, *, errored: bool = False, n: int = 1) -> str:
    """The status's word ("pending build"), plural when `n` is not 1 ("gaps")."""
    row = words(status, errored=errored)
    return row.word if n == 1 else row.plural


def status_tag(status: ClaimStatus | str, *, errored: bool = False) -> str:
    """`[FAIL ]` — the bracketed, five-wide tag for one claim status; `[SKIP ]`
    for a claim Skipped by a crash (invariant 2: Failing's tone).

    Public because `status`, `check`, `claim list`, `claim show`, `claim
    physical` and this module must all spell a status the same way. Two
    renderings of the same status is exactly the duplication rule 2 exists to
    kill: the day they drift, a reader has to learn which command is telling
    the truth.
    """
    return f"[{words(status, errored=errored).tag}]"


def severity(composed: Any) -> int:
    """`claims.severity`: one `claims.Composed`'s rank, most urgent first —
    Failing · Skipped, errored · Skipped · Gap · Open · Stale · Pending build ·
    Assumed · Checked (`claims.SEVERITY_ORDER`, with why and what was
    rejected). What it replaced (`_SEVERITY`) ranked STALE above BLOCKED and a
    crash, an order no rule produced, and left `check`'s BLOCKING list in record
    order: a skip above the crash (P2.0 F-2)."""
    return claim_logic.severity(composed)


def in_severity(ledger: Ledger, composed: Mapping[str, Any],
                claims_: Iterable[Claim] | None = None) -> list[Claim]:
    """`claims_` (default: every claim) in severity order; ties critical first,
    then record order — stable, so an unchanged ledger prints the same list."""
    index = {c.id: i for i, c in enumerate(ledger.claims)}
    chosen = list(ledger.claims if claims_ is None else claims_)
    return sorted(chosen, key=lambda c: (severity(composed[c.id]), not c.critical,
                                         index.get(c.id, len(index))))


def count_bits(composed: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The count line's items, one per status word present: Checked first, then
    the severity order — each `{key, status, n, errored, label}`, `label` the
    bit as printed (`2 gaps`, `7 skipped (6 errored)`). One producer for the
    terminal's count line and the page's strip (`site.state`'s `tally`)."""
    n_errored = sum(1 for c in composed.values() if c.errored)
    found: dict[str, list[Any]] = {}
    for c in composed.values():
        row = words(c.status)
        found.setdefault(row.key, [row, c.status, 0])[2] += 1
    checked = HUMAN["status"][ClaimStatus.PASS].rank
    skipped = HUMAN["status"][ClaimStatus.BLOCKED].key
    out: list[dict[str, Any]] = []
    for row, status, n in sorted(found.values(),
                                 key=lambda item: (item[0].rank != checked, item[0].rank)):
        errored = n_errored if row.key == skipped else 0
        label = f"{n} {row.word if n == 1 else row.plural}"
        if errored:
            label += f" ({errored} {HUMAN['lead'][ClaimCause.ERRORED]})"
        out.append({"key": row.key, "status": str(_norm_status(status).value), "n": n,
                    "errored": errored, "label": label})
    return out


def count_line(composed: Mapping[str, Any]) -> str:
    """`7 claims · 3 checked · 1 failing · 2 gaps · 1 pending build` — GLOSSARY
    §9's count line: Checked first, then the severity order, zeros dropped, and
    Skipped written `N skipped (k errored)` (PLAN-v0.14 §1.5: every count splits
    a crash out). What it replaced, `claims 7 — ok 3 | FAIL 1 | phys 1 | assum
    1`, spoke the tags, two of them GLOSSARY Never-says."""
    total = len(composed)
    return " · ".join([f"{total} {_plural(total, 'claim')}",
                       *(bit["label"] for bit in count_bits(composed))])


# --------------------------------------------------------------------------- #
# qualification, in words (P2.3-D13, D14): facts in, the table's words out
# --------------------------------------------------------------------------- #
def _bad_word(facts: Any) -> str:
    q = HUMAN["qualification"]
    if facts.known_bad == "fail" and facts.expect == "error":
        # Failed as its control declares, by raising: never the bare `errored`,
        # which a crashed known-bad control prints too — the same segment ended
        # `→ qualified` on one line and `→ unqualified` on the next (review of
        # P2.3; GLOSSARY §1 keeps *errored* for a crash).
        return q["raised"]
    return q["outcome"].get(facts.known_bad, facts.known_bad)


def mutation_words(fails: int, conclusive: int, inconclusive: int, boundary: str = "") -> str:
    """The mutation segment of the line: `mutation n/m fail`, or `mutation 0
    conclusive` with none conclusive (PLAN-v0.14 §1.5) — never `0/0` — then `(k
    inconclusive)` when the walk saw any, or `(none made: <why>)` when nothing
    was walked; `mutation could not finish` when the budget ran out."""
    q = HUMAN["qualification"]
    if boundary == "budget":
        return q["could_not_finish"]
    head = (q["mutation"].format(fails=fails, conclusive=conclusive) if conclusive
            else q["none"])
    if inconclusive:
        return head + q["inconclusive"].format(k=inconclusive)
    kind, _sep, tier = boundary.partition(":")
    if kind in ("no-limit", "at-limit", "tier"):
        return head + q["none_made"].format(why=q["why"][kind].format(tier=tier))
    return head


def qualification_line(gate_id: str, facts: Any) -> str:
    """One evaluator's qualification, as one line (P2.3-D14): `<id> : known-good
    <o> · known-bad <o>[ · <channel, walk or mutation segment>][ · <control
    fact>] → qualified | unqualified`. Each control's outcome in outcome words
    (GLOSSARY §6, *reject*: the walkthrough's `ok` and `rejected` are an
    evaluator's Never-says); the mutation segment only where the walk applies
    and both controls held; the ending is the one judge's
    (``verdicts._qualification``), never this function's (invariant 12, V5).
    Rendered from the facts, never stored. *Rejected:* `→ unqualified: <reason>`
    (the claim row and `gate show` carry the reason); an outcome tag before the
    id (a qualification is not an outcome, GLOSSARY §1); ` · k inconclusive`
    (reads as a fourth control)."""
    q = HUMAN["qualification"]
    words = q["outcome"]
    parts = [f"{gate_id}{q['id_sep']}{q['known_good']} "
             f"{words.get(facts.known_good, facts.known_good)}",
             f"{q['known_bad']} {_bad_word(facts)}"]
    if facts.channels:
        parts.append(q["channels"])
    elif facts.check_channel:
        parts.append(q["check_channel"])
    elif facts.walk:
        kind = verdict_logic.parse_token(facts.walk)[0]
        parts.append(q["could_not_run"] if kind == "could-not-run" else q["walk_errored"])
    elif facts.mutation is not None:
        parts.append(mutation_words(*facts.mutation, boundary=facts.boundary))
    if getattr(facts, "ledger", ()):
        parts.append(q["ledger"])
    if getattr(facts, "goalpost", ""):
        parts.append(q["goalpost"])
    if facts.blocker:
        kind = verdict_logic.parse_token(facts.blocker)[0]
        parts.append(q["blocker"].get(kind, kind))
    token = verdict_logic._qualification(facts)
    return q["sep"].join(parts) + " " + (q["unqualified"] if token else q["qualified"])


def qualification_reason(token: Any, *, pruned_by: str = "") -> str:
    """A token's words (``verdicts.parse_token`` reads it; nothing here splits
    the string itself): what follows `unqualified: <evaluator> : ` on a claim's
    row — the first fact that does not hold (P2.3-D15). ``""`` for no token.
    ``pruned_by``: the prerequisite root that prunes the evaluator, for a
    not-yet token — then it qualifies once that root is established, never at
    "the next check run", which would prune it again."""
    kind, text = verdict_logic.parse_token(token)
    if not kind:
        return ""
    if kind == "context:outside":
        return context_words(token)
    q = HUMAN["qualification"]
    template = q["reason"].get(kind)
    if template is None:
        return f"{kind}: {text}" if text else kind
    if kind == "channels:ledger":
        keys = [k for k in text.split(",") if k]
        goal = (verdict_logic.ACCEPTANCE_KEY, verdict_logic.SHAPE_KEY)
        named = sorted({k.split(":", 1)[1] for k in keys if k.startswith(goal)})
        rest = [k for k in keys if not k.startswith(goal)]
        said = ([q["acceptance_ledger"].format(claims=", ".join(named))] if named else []) \
            + ([template.format(keys=", ".join(rest))] if rest else [])
        return "; ".join(said) or template.format(keys="")
    if kind == "goalpost:moves":
        return template.format(text=text)
    if kind.startswith("channels:"):
        bad, _sep, good = text.partition("/")
        return template.format(bad=", ".join(k for k in bad.split(",") if k),
                               good=", ".join(k for k in good.split(",") if k))
    if kind == "qualification:not-yet":
        how = (q["how"]["once"].format(root=pruned_by) if pruned_by
               else q["how"]["tier"].format(tier=text) if text and text != "0"
               else q["how"]["plain"])
        return template.format(how=how)
    return template.format(text=text)


def unqualified_text(token: Any) -> str:
    """`unqualified: <the first fact that does not hold>` — an unqualified
    evaluator's own row where the evaluator is the row (the page's verdict row,
    a JUnit message), in the table's words. What slipped through (review of
    P2.3): the page rendered `v.error` and JUnit `verdict.error`, which carry
    R-2's fallback `unqualified: <token>`, so a person read
    `unqualified: qualification:not-yet|0` — the spine's token on a human
    channel P2.3-D13 says only `HUMAN` words. A pass outside its evaluator's
    operating context leads with its own fact (P2.4-D22): it is no refusal of
    the evaluator — GLOSSARY §2: *qualified* is "at its current version", and
    outside its context the evaluator still is."""
    if is_outside(token):
        return f"{HUMAN['lead'][ClaimCause.OUTSIDE_CONTEXT]}: {context_words(token)}"
    return f"{HUMAN['lead'][ClaimCause.UNQUALIFIED]}: {qualification_reason(token)}"


def is_outside(token: Any) -> bool:
    """Whether a ``Verdict.unqualified`` token is the operating-context mark."""
    return verdict_logic.parse_token(token)[0] == "context:outside"


def _interval(lo: Any, hi: Any) -> str:
    """``[a, b]``, ``[a, ∞)`` or ``(−∞, b]`` — closed where bounded."""
    left = f"[{_num(lo)}" if lo is not None else "(−∞"
    right = f"{_num(hi)}]" if hi is not None else "∞)"
    return f"{left}, {right}"


def context_words(token: Any) -> str:
    """A ``context:outside`` token's words (``HUMAN["context"]``): `load_n = 60,
    qualified on [0, 40]` — the key, what it holds now, and the range. ``""``
    for any other token."""
    from . import gates as _gates                  # not at import: report stays light
    breach = _gates.context_of(token)
    if breach is None:
        return ""
    said = HUMAN["context"]
    template = said.get(breach.why) or said["outside"]
    value = breach.value
    shown = _num(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
        else str(value)
    return template.format(key=breach.key, value=shown,
                           interval=_interval(breach.lo, breach.hi))


def context_declared(context: Mapping[str, Any]) -> str:
    """``gate show``'s row for a declared operating context: `operating context:
    load_n in [0, 40] — outside it a pass does not count; a fail still does`."""
    said = HUMAN["context"]
    ranges = ", ".join(said["range"].format(key=key, interval=_interval(*context[key]))
                       for key in sorted(context))
    return said["declared"].format(ranges=ranges)


def verdict_line(verdict: Verdict, qualification: Any = None) -> str:
    """How one verdict streams in `check`: its own row (`Verdict.render`), unless
    the evaluator is unqualified — then its qualification line, or with no facts
    the reason in the table's words. Never `[ERR ]` and never *errored* for an
    unqualified evaluator: a crash's tag on something that crashed nothing
    (P2.3-D17; the slip P2.1's review closed in the count and left in the row)."""
    token = getattr(verdict, "unqualified", "") or ""
    if not token:
        return verdict.render()
    if is_outside(token):
        # Its qualification holds (its facts say qualified): what does not is
        # this pass's inputs (P2.4-D22).
        return f"{verdict.gate}{HUMAN['qualification']['id_sep']}{unqualified_text(token)}"
    if qualification is not None:
        return qualification_line(verdict.gate, qualification)
    q = HUMAN["qualification"]
    return (f"{verdict.gate}{q['id_sep']}{HUMAN['lead'][ClaimCause.UNQUALIFIED]}: "
            f"{qualification_reason(token)}")


def _value_words(measured: Any, limit: Any, units: str) -> str:
    unit = f" {units}" if units else ""
    if measured is None:
        return ""
    if limit is None:
        return f"{_num(measured)}{unit}"
    return HUMAN["qualification"]["detail"]["value"].format(
        measured=f"{_num(measured)}{unit}", limit=f"{_num(limit)}{unit}")


def qualification_detail(entry: Any, spec: Any, *, facts: Any = None) -> list[str]:
    """`gate show`'s rows under `qualification:`, read off the control entry —
    which known-good and known-bad controls, with their values; each mutation
    with its value before and after; every read value not mutated, and why."""
    d = HUMAN["qualification"]["detail"]
    rows: list[str] = []

    def row(head: str, body: str) -> None:
        rows.append(f"    {head:<12} {body}")

    nc = getattr(spec, "negative_control", None)
    good_ref = (getattr(nc, "good", "") or "").strip() if nc is not None else ""
    good = getattr(entry, "good", None) if entry is not None else None
    if entry is not None or facts is not None:
        if isinstance(good, Mapping) and good.get("outcome") != "not-run":
            source = good_ref or (d["baseline"] if getattr(spec, "pack", "") else d["known_good_py"])
            value = _value_words(good.get("measured"), good.get("limit"), good.get("units") or "")
            row(d["known_good"], source + (f" — {value}" if value else ""))
        elif (isinstance(good, Mapping) and good.get("outcome") == "not-run") or \
                (facts is not None and facts.known_good == "not-run"):
            row(d["known_good"], d["none"])
    if isinstance(good, Mapping):
        for group in good.get("goalpost") or ():
            for r in (group.get("runs") or ()) if isinstance(group, Mapping) else ():
                row(d["goalpost"], d["goalpost_row"].format(
                    key=group.get("key"), end=d["ends"].get(r.get("end"), r.get("end")),
                    limit=_num(r.get("limit")), outcome=r.get("outcome"),
                    value=_value_words(r.get("measured"), None, r.get("units") or "")
                    or d["no_value"]))
    if entry is not None:
        value = _value_words(entry.measured, entry.limit, entry.units or "")
        fixture = getattr(nc, "fixture", "") if nc is not None else ""
        row(d["known_bad"], fixture + (f" — {value}" if value else ""))
        walk = entry.mutation if isinstance(entry.mutation, Mapping) else None
        if walk is not None:
            kind, _sep, tier = (walk.get("boundary") or "").partition(":")
            if kind in ("no-limit", "at-limit", "tier", "budget"):
                row(d["mutation"], d[kind].format(tier=tier))
            for r in walk.get("results") or ():
                key = ".".join(str(p) for p in r["key"])
                body = d["result"].format(key=key, before=_num(r["before"]),
                                          after=_num(r["after"]), outcome=r["outcome"])
                value = _value_words(r.get("measured"), r.get("limit"), entry.units or "")
                row(d["mutation"], body + (f" — {value}" if value else ""))
            for r in walk.get("inconclusive") or ():
                key = ".".join(str(p) for p in r["key"])
                row(d["mutation"], d["inconclusive"].format(key=key, after=_num(r["after"]),
                                                            outcome=r["outcome"],
                                                            why=r.get("why") or ""))
            for r in walk.get("not_mutated") or ():
                key = ".".join(str(p) for p in r["key"])
                why = {"none": "none_value", "budget": "budget_key"}.get(r["why"], r["why"])
                row(d["not_mutated"], f"{key} — {_not_mutated_words(d, why, r['why'])}")
    return rows


def _not_mutated_words(d: Mapping[str, str], why: str, said: str) -> str:
    """A not-mutated reason's words; ``never-lands`` filled from the walk's own
    constants — the ladder's ends (``1/MUTATION_RUNGS[-1]`` to
    ``MUTATION_RUNGS[-1]``) and ``MUTATION_MARGIN`` — at render time."""
    template = d.get(why)
    if template is None:
        return said
    if why != "never-lands":
        return template
    from . import gates as _gates                  # not at import: report stays light
    top = max(_gates.MUTATION_RUNGS)
    return template.format(lo=_num(1.0 / top), hi=_num(top),
                           margin=_num(_gates.MUTATION_MARGIN * 100))


def _verdict_body(verdict: Verdict) -> str:
    """What explains a verdict, by its outcome — never the first non-empty flag:
    an error's first line (a crash's `detail` is its traceback, P2.0 F-1), a
    skip's reason, a pass's or a fail's detail."""
    outcome = verdict.outcome
    if outcome == "error":
        return (str(verdict.error).splitlines() or [""])[0]
    if outcome == "skipped":
        return verdict.skip_reason or verdict.detail or ""
    return verdict.detail or ""


def reason(composed: Any, ledger: Ledger, claim: Claim, *, full: bool = False,
           cut: bool | None = None,
           stale_reasons: Mapping[str, str] | None = None) -> str:
    """The shortest true sentence about why `claim` reads `composed.status` — ONE
    producer for every channel: `status` and the terminal report, `check`'s
    BLOCKING list, JUnit messages, `state.json`, the JSON views.

    Led by the fact (`HUMAN["lead"]`), then the evaluator, then its words: a
    fail cites `<gate> : <detail>` (+ ` (invalidated: <why>)` when the fail's
    inputs moved, D-08); a crash `errored: <gate> : <exception>`, never the
    traceback; a skip `skipped: <gate> : <reason>`; an evaluator not run
    behind a prerequisite `skipped: <gate> : prerequisite failed: <root>` (or
    `errored: …` when the root crashed: `prerequisite_phrase`); a refused
    evaluator `unqualified: <gate> : <why>`; an unrun one `unrun: <gates>`; an invalidated
    pass `invalidated: <gate> : <what moved>`. `full=True` is the long form —
    the report, JUnit and JSON — which also says what an unowned assumption
    waits for; `cut` (default: not `full`) cuts the evaluator's words to share a
    terminal row with the claim (`check`'s BLOCKING rows: short, never cut).
    `stale_reasons` is `{gate: why}` from the resolution, when the caller has it.

    What slipped through (S-68, P2.0 F-1/F-8): `status` and `check` each kept a
    copy of this, one fixed and one not, and every copy preferred `detail` — a
    crash's traceback — and fell back to the STATUS for words: a crash rode on
    FAIL's "failing", and moved alone to Skipped it would have read "blocked on
    missing tooling" in three places. The cause is `compose`'s now, and the
    words are here, once.
    """
    cutting = (not full) if cut is None else cut

    def cut_(text: str, limit: int) -> str:
        return _trunc(text, limit if cutting else None)

    cause = composed.cause
    lead = HUMAN["lead"][cause]
    verdict = composed.verdict
    stale_reasons = stale_reasons or {}
    if cause is ClaimCause.ACCEPTANCE and verdict is not None:
        said = HUMAN["acceptance"]
        unit = f" {verdict.units}" if verdict.units else ""
        body = (said["reason"] if verdict.limit is not None else said["reason_no_limit"]).format(
            gate=verdict.gate, value=f"{_num(verdict.measured)}{unit}", claim=claim.id,
            condition=claim.acceptance.render(), limit=f"{_num(verdict.limit)}{unit}")
        return f"{lead}: {body}"
    if cause in (ClaimCause.LOW_SCORE, ClaimCause.PROVISIONAL):
        gid = verdict.gate if verdict is not None else (composed.cites[0] if composed.cites else "")
        if cause is ClaimCause.PROVISIONAL:
            head = lead.format(owner=_one(claim.owner) or "owner")
            return f"{head}: {gid}" if gid else head
        return f"{lead}: {gid} (confirm on a built part or use a higher-score pack)" if gid else lead
    if cause in (ClaimCause.OUTSIDE_CONTEXT, ClaimCause.FALLBACK) and verdict is not None:
        words_ = context_words(verdict.unqualified)
        if cause is ClaimCause.FALLBACK:
            return f"{lead.format(owner=_one(claim.owner))}: {verdict.gate} : {words_}"
        text = f"{lead}: {verdict.gate} : {words_}"
        if not full:
            return text
        said = HUMAN["context"]
        owner = str(getattr(claim, "owner", "") or "").strip()
        fallback = str(getattr(claim, "fallback", "") or "").strip()
        hint = (said["fallback_unattributed"].format(owner=_one(owner), id=claim.id)
                if owner and fallback else said["fallback_hint"].format(id=claim.id))
        return f"{text} — {hint}"
    if cause is ClaimCause.FAILED and verdict is not None:
        body = _verdict_body(verdict)
        text = f"{verdict.gate} : {cut_(body, 56)}" if body else f"{verdict.gate} did not pass"
        moved = stale_reasons.get(verdict.gate)
        if moved and claim_logic.unseen_reason(moved):
            # Issue #15, review of D1: the fail of an evaluator nopekit cannot
            # see into is the last check run's, and still counts — never
            # "invalidated" of a design nobody touched, and never its channel
            # list (often 2 KB of solver paths: `doctor`'s).
            text += f" ({HUMAN['unseen']['failed']})"
        elif moved:
            text += f" ({HUMAN['lead'][ClaimCause.INVALIDATED]}: {cut_(moved, 80)})"
        return text
    if cause in (ClaimCause.PHYSICAL_FAIL, ClaimCause.CONTRADICTION, ClaimCause.JUDGED_FAIL):
        return _fail_reason(cause, claim, cut_)
    if cause in (ClaimCause.PREREQUISITE, ClaimCause.PREREQUISITE_ERRORED) \
            and verdict is not None:
        # Cut at 96, not the 56 a gate's own words get: the root's id is the
        # actionable half, and the phrase around it is bounded.
        return f"{lead}: {verdict.gate} : {cut_(prerequisite_phrase(verdict), 96)}"
    if cause in (ClaimCause.ERRORED, ClaimCause.SKIPPED, ClaimCause.UNQUALIFIED) \
            and verdict is not None:
        if cause is ClaimCause.UNQUALIFIED:
            body = (qualification_reason(verdict.unqualified) if verdict.unqualified
                    else _verdict_body(verdict))
        else:
            body = _verdict_body(verdict)
        return f"{lead}: {verdict.gate} : {cut_(body, 56)}" if body \
            else f"{lead}: {verdict.gate}"
    if cause is ClaimCause.NO_OWNER:
        return lead + (f" — an assumption reads Assumed only once its owner records it: "
                       f"name the owner in claims/{claim.id}.json (\"owner\"), and they run "
                       f"nopekit claim physical {claim.id} assume in their own shell"
                       if full else "")
    if cause is ClaimCause.OWNER_UNATTRIBUTED:
        return lead.format(owner=_one(claim.owner), id=claim.id)
    if cause in _PHYSICAL_CAUSES:
        return _physical_reason(composed, ledger, claim, full=full, cut_=cut_,
                                stale_reasons=stale_reasons)
    if cause is ClaimCause.UNRUN:
        shown = ", ".join(composed.cites[:3])
        more = f", +{len(composed.cites) - 3} more" if len(composed.cites) > 3 else ""
        return f"{lead}: {shown}{more}"
    if cause is ClaimCause.UNSEEN:
        # Issue #15, D1: the gate, then the one remedy. Never its channel
        # list, which is `doctor`'s (often 2 KB of solver paths).
        more = (f" (+{len(composed.cites) - 1} more)" if len(composed.cites) > 1 else "")
        return (f"{lead}: {', '.join(composed.cites[:1]) or 'every verdict'}{more}; "
                f"{HUMAN['unseen']['only']}")
    if cause is ClaimCause.INVALIDATED:
        named = [g for g in composed.cites if stale_reasons.get(g)]
        if named:
            gate = named[0]
            text = f"{lead}: {gate} : {cut_(stale_reasons[gate], 56)}"
            return text + (f" (+{len(composed.cites) - 1} more)"
                           if len(composed.cites) > 1 else "")
        return f"{lead}: {', '.join(composed.cites[:3]) or 'every verdict'}"
    if cause is ClaimCause.NO_ARTICLE:
        untested = not claim.note and claim.acceptance.limit is None \
            and not (claim.acceptance.quantity or "").strip()
        return lead + ("; no test written down" if untested else "")
    if cause is ClaimCause.OWNED:
        return f"{lead.format(owner=_one(claim.owner))}: {cut_(claim.rationale, 52)}"
    if cause is ClaimCause.PHYSICAL_PASS:
        standing = getattr(claim, "standing", None)
        if standing is None or not str(getattr(standing, "state", "")).startswith(
                "not-counted:"):
            # A raw ledger nobody judged: P2.1's words, unchanged (P2.5a-D13).
            result = claim.physical_result
            return lead.format(recorded=recorded_by(result.who if result else ""))
        entry = _entry(claim, standing.counted)
        return (f"{_not_counted(claim, standing.state[len('not-counted:'):])} "
                f"({recorded_by(getattr(entry, 'who', ''))})")
    return lead


def prerequisite_phrase(verdict: Verdict) -> str:
    """`prerequisite failed: <root>` / `prerequisite not established: <root>
    (<kind>)` for a verdict not run behind a prerequisite — from `HUMAN` and the
    spine's mark (`blocked_by`, `blocked_kind`), never from its `skip_reason`
    text (a gate cannot write the mark; it can write a reason)."""
    said = HUMAN["prerequisite"]
    root = (list(verdict.blocked_by) or [""])[0]
    kind = str(getattr(verdict, "blocked_kind", "") or "")
    if kind == "failed":
        return said["failed"].format(root=root)
    word = {"errored": HUMAN["outcome"]["error"], "skipped": HUMAN["outcome"]["skipped"],
            "unqualified": HUMAN["lead"][ClaimCause.UNQUALIFIED],
            "not-registered": said["not-registered"]}.get(kind, HUMAN["outcome"]["skipped"])
    return said["not-established"].format(root=root, kind=word)


def _one(text: Any) -> str:
    """A value a record supplied, as ONE line: whitespace runs, newlines
    included, collapsed to a space (`_trunc` that never cuts). Every value from
    a record file that reaches a line-oriented channel goes through it. What
    slipped through (review of P2.1): an owner, or a physical result's `who`,
    went into the reason raw, so a record holding a newline wrote its own lines
    — a second `## What is PROVEN` heading with a forged row in the report, a
    `[ok   ] C5 … — checked` row and a `ready:` line under the real `[FAIL ]`
    in `check` and `status`."""
    return _trunc(str(text or ""), None)


def recorded_by(who: Any) -> str:
    """`recorded by dana`, or `recorded, unattributed` with no one named
    (`HUMAN["recorded"]`; GLOSSARY §1, *recorded by*) — the one place a
    physical result's recorder is worded, on one line."""
    name = _one(who)
    said = HUMAN["recorded"]
    return said["named"].format(who=name) if name else said["unattributed"]


#: The causes `_physical_reason` words (P2.5a): each about a physical result or
#: an expert judgment, never an evaluator's verdict.
_PHYSICAL_CAUSES = frozenset({
    ClaimCause.NO_AUTHORITY, ClaimCause.AUTHORITY_UNATTRIBUTED, ClaimCause.ARTICLE_MOVED,
    ClaimCause.CLAIM_MOVED, ClaimCause.JUDGMENT_MOVED, ClaimCause.ARTICLE_UNJUDGED,
    ClaimCause.AWAITING_JUDGMENT, ClaimCause.ON_ARTICLE, ClaimCause.JUDGED})


def article12(article: Any) -> str:
    """An article as it prints: the first 12 hex of its hash (P2.5a-D8)."""
    found = article.get("hash") if isinstance(article, Mapping) else article
    return str(found or "")[:12]


def _entry(claim: Claim, index: Any) -> Any:
    results = list(getattr(claim, "results", ()) or ())
    if isinstance(index, int) and 0 <= index < len(results):
        return results[index]
    return claim.physical_result


def recorded_words(entry: Any) -> str:
    """Who recorded a physical result, and from where when that is not their own
    shell — `recorded by Dana`, `recorded by Dana, from an agent session`, `…,
    from a pipe or a script` (P2.5a-D18; GLOSSARY *recorded by*). A legacy
    entry, recorded before results carried a channel, reads as P2.1 worded it."""
    if entry is None:
        return recorded_by("")
    name = _one(getattr(entry, "who", ""))
    channel = str(getattr(entry, "channel", "") or "")
    said = HUMAN["recorded"]
    if not name:
        return said["unattributed"]
    if channel.startswith("agent-session"):
        return said["agent"].format(who=name)
    if channel == "non-interactive":
        return said["non_interactive"].format(who=name)
    return said["named"].format(who=name)


def terminal_word(claim: Claim) -> str:
    """Where ``claim``'s evidence bottoms out, in its display word (P2.5a-D1,
    D20): *measurement*, *expert judgment: <authority>*, *assumption*, or
    *automated* for every automated claim, declared or not."""
    said = HUMAN["terminal"]
    try:
        terminal = claim_logic.terminal_of(claim)
    except Exception:                                      # noqa: BLE001 — an unknown value
        return said["automated"]
    if terminal == "human":
        authority = _one(getattr(claim, "authority", ""))
        return said["human"].format(authority=authority) if authority \
            else said["human_unnamed"]
    if terminal in ("measurement", "none"):
        return said[terminal]
    return said["automated"]


def _not_counted(claim: Claim, why: str) -> str:
    """Why a pass does not count, in words (`HUMAN["not_counted"]`)."""
    judgment = getattr(claim, "terminal", "") == "human"
    table = HUMAN["judgment_not_counted"] if judgment else HUMAN["not_counted"]
    key, _sep, rest = why.partition(":")
    template = table.get(key) or HUMAN["not_counted"].get(key) or why
    return template.format(path=rest, authority=_one(getattr(claim, "authority", "")))


def _moves(standing: Any, limit: int | None = None) -> str:
    moved = [str(m) for m in (getattr(standing, "moved", ()) or ())]
    return verdict_logic._stale_text(moved) if moved else "the design moved"


def _judgment(claim: Claim) -> bool:
    """Whether ``claim`` ends in an expert judgment (terminal ``human``) — the
    one test every judgment-worded line asks (review of P2.5a)."""
    try:
        return claim_logic.terminal_of(claim) == "human"
    except Exception:                                      # noqa: BLE001 — an unknown value
        return False


def _fail_reason(cause: Any, claim: Claim, cut_: Callable[[str, int], str]) -> str:
    """A physical fail's reason: `failed on article <a>: <detail> (<recorded>)`
    — led by `contradiction:` and ended by the evaluator it contradicts when it
    carries one; the authority's own no in a judgment's words; and, when its
    article moved, `(invalidated: …)` — a fail keeps its power to fail across
    every change (R-3), and the reader learns which print the fix needs.

    A fail on an expert-judgment claim names no article and never "a new
    article is needed" (review of P2.5a: the row said a rebuild was needed for
    C8 while the rebuild prediction, rightly, left a judgment out — a person
    settles it, not a print). A fail whose claim file is gone says what to
    restore (`Ledger.removed`)."""
    result = claim.physical_result
    said = HUMAN["physical"]
    lead = HUMAN["lead"][cause]
    detail = cut_(result.detail if result and result.detail else "no detail recorded", 60)
    article = article12(getattr(result, "article", None) or {})
    standing = getattr(claim, "standing", None)
    removed = (" " + said["removed_tail"].format(id=claim.id)
               if getattr(standing, "state", "") == verdict_logic.REMOVED else "")
    if cause is ClaimCause.JUDGED_FAIL:
        return (f"{lead.format(authority=_one(claim.authority))}: {detail} "
                f"({_one(getattr(result, 'when', ''))})") + removed
    judgment = _judgment(claim)
    head = (said["failed_judgment"] if judgment
            else said["failed_on"].format(article=article) if article else said["failed"])
    text = f"{head}: {detail} ({recorded_words(result)})"
    entry = None
    if standing is not None and result is not None:
        results = list(getattr(claim, "results", ()) or ())
        index = max((i for i, item in enumerate(results) if item == result), default=None)
        entry = next((e for e in getattr(standing, "entries", ()) or ()
                      if e.index == index), None)
    if entry is not None and entry.article_state == "moved" and not judgment:
        text += " " + said["fail_moved"].format(
            article=article, moves=verdict_logic._stale_text(entry.moved))
    if cause is ClaimCause.CONTRADICTION:
        bits = []
        for item in getattr(result, "contradicts", None) or ():
            if isinstance(item, Mapping) and item.get("inside") is True:
                unit = f" {item.get('units')}" if item.get("units") else ""
                bits.append(said["had_passed"].format(
                    gate=item.get("gate"), value=f"{_num(item.get('value'))}{unit}"))
        text = f"{lead}: {text}" + (f" — {'; '.join(bits)}" if bits else "")
    return text + removed


def _physical_reason(composed: Any, ledger: Ledger, claim: Claim, *, full: bool,
                     cut_: Callable[[str, int], str],
                     stale_reasons: Mapping[str, str] | None) -> str:
    """The reason of a claim whose status a physical result or an expert
    judgment set (P2.5a's causes): led by the fact, naming the article, who
    recorded it, and — for a Stale one — what a person must do, which a check
    run cannot."""
    cause = composed.cause
    lead = HUMAN["lead"][cause]
    said = HUMAN["physical"]
    standing = getattr(claim, "standing", None)
    authority = _one(getattr(claim, "authority", ""))
    entry = _entry(claim, getattr(standing, "counted", None))
    article = article12(getattr(standing, "article", "") or
                        (getattr(entry, "article", None) or {}))
    if cause is ClaimCause.NO_AUTHORITY:
        return lead + (f" — {said['no_authority_full'].format(id=claim.id)}" if full else "")
    if cause is ClaimCause.AUTHORITY_UNATTRIBUTED:
        text = (f"{lead.format(authority=authority, id=claim.id)} — "
                f"{said['authority_act'].format(authority=authority, id=claim.id)}")
        return text + _uncounted_tail(claim, standing)
    if cause is ClaimCause.AWAITING_JUDGMENT:
        text = lead.format(authority=authority)
        if claim.rationale:
            text += f": {cut_(claim.rationale, 52)}"
        return text + _uncounted_tail(claim, standing)
    if cause is ClaimCause.ON_ARTICLE:
        text = f"{lead.format(article=article)} ({recorded_words(entry)})"
        superseded = tuple(getattr(standing, "superseded", ()) or ())
        if superseded:
            # P2.5b-D14: the fail it superseded named on the row, and kept on
            # the evaluator's track record.
            failed = _entry(claim, superseded[-1])
            text += " " + said["superseded"].format(
                article=article12(getattr(failed, "article", None) or {}))
        return text
    if cause is ClaimCause.JUDGED:
        return f"{lead.format(authority=authority)} ({_one(getattr(entry, 'when', ''))})"
    cited = ""
    named = [g for g in composed.cites if (stale_reasons or {}).get(g)]
    if composed.cites:
        gate = named[0] if named else composed.cites[0]
        why = (stale_reasons or {}).get(gate)
        cited = (f" (and {HUMAN['lead'][ClaimCause.INVALIDATED]}: {gate}"
                 + (f" : {cut_(why, 56)}" if why else "") + ")")
    if cause is ClaimCause.ARTICLE_MOVED:
        return (f"{lead}: " + said["moved_tail"].format(article=article,
                                                        moves=_moves(standing)) + cited)
    if cause is ClaimCause.CLAIM_MOVED and _judgment(claim):
        return said["judgment_claim_moved"].format(id=claim.id, authority=authority) + cited
    if cause is ClaimCause.CLAIM_MOVED:
        return (f"{lead.format(id=claim.id, article=article)} — "
                f"{said['claim_moved_tail']}" + cited)
    if cause is ClaimCause.JUDGMENT_MOVED:
        return (f"{lead.format(authority=authority)}: "
                + said["judgment_moved_tail"].format(moves=_moves(standing),
                                                     authority=authority) + cited)
    if cause is ClaimCause.ARTICLE_UNJUDGED and _judgment(claim):
        return (f"{said['judgment_unjudged'].format(authority=authority)} — "
                f"{said['judgment_unjudged_tail']}" + cited)
    if cause is ClaimCause.ARTICLE_UNJUDGED:
        return f"{lead.format(article=article)} — {said['unjudged_tail']}" + cited
    return lead


def _uncounted_tail(claim: Claim, standing: Any) -> str:
    """`, and <why a judgment did not count>` when a pass sits beside an
    unsettled judgment — said, so a reader who recorded one learns why it
    settles nothing (V-11 row g)."""
    state = str(getattr(standing, "state", "") or "")
    if state == "claim-moved" and _judgment(claim):
        # A judgment of earlier words (review of P2.5a): the claim reads as one
        # written fresh, and says why its judgment no longer counts.
        return " — " + HUMAN["physical"]["judgment_claim_moved"].format(
            id=claim.id, authority=_one(getattr(claim, "authority", "")))
    if not state.startswith("not-counted:"):
        return ""
    return " — " + _not_counted(claim, state[len("not-counted:"):])


def rebuild_line(found: Any) -> str:
    """`rebuild: article <a12> (C5, C9) — config.thickness 7.0 -> 7.5` — one
    article of the rebuild prediction (P2.5a-D16), as `check` and `status`
    print it. A prediction, never "you must"."""
    return HUMAN["physical"]["rebuild"].format(
        article=article12(found.article), claims=", ".join(found.claims),
        moves=verdict_logic._stale_text(found.moved) if found.moved else "the design moved")


def track_words(gate_id: str, contradictions: Iterable[Any], code_now: str) -> str:
    """`gate show`'s row (P2.5a-D14): `track record: N contradiction(s) at this
    version, M at earlier versions — <the newest>`. Keyed by the evaluator's
    code digest, so a contradiction at an earlier version never reads as this
    one's (V-10)."""
    found = list(contradictions or ())
    now = [c for c in found if c.code == code_now]
    earlier = [c for c in found if c.code != code_now]
    said = HUMAN["physical"]
    text = said["track"].format(
        now=f"{len(now)} {_plural(len(now), 'contradiction')}", earlier=len(earlier))
    newest = (now or earlier)[-1] if found else None
    if newest is not None:
        unit = f" {newest.units}" if newest.units else ""
        claim = newest.claim + (f" ({said['removed_tag']})"
                                if getattr(newest, "removed", False) else "")
        text += " — " + said["track_one"].format(
            claim=claim, article=article12(newest.article),
            when=_one(newest.when)[:10], recorded=recorded_words(newest),
            measured=(f"{_num(newest.measured)}{unit}" if newest.measured is not None
                      else "a fail"),
            value=f"{_num(newest.value)}{unit}")
    return text


def claim_json(claim: Claim, *, composed: Any = None,
               exports: Iterable[Any] | None = None) -> dict[str, Any]:
    """A claim as every JSON channel shows it (P2.5a-D20; additive, P2.1-D12):
    its record fields and `physical_result`, never the in-memory `results`,
    `attributions` and `standing` objects, and beside them `terminal` (as
    declared), `terminal_word`, `authority`, `article` (the deciding result's
    hash), `standing` (the judge's state) and `contradicts` (evaluator ids).
    From P2.5b, additive: `superseded` (the fails a pass on another exported
    article superseded, by index) and `latency` (`{seconds, source, article}`:
    measured from an export, else declared — `claims.latency`). From phase 1
    (SPEC decision 13), additive: `mechanism` — `{by, how, evaluators}` as
    declared, all three keys always present — in place of a flat `evaluators`
    (one spelling per channel); `requirements` stays flat, as the record holds it."""
    row = claim.to_dict()
    for name in ("results", "attributions", "standing", "evaluators"):
        row.pop(name, None)
    standing = getattr(claim, "standing", None)
    row["terminal"] = str(getattr(claim, "terminal", "") or "")
    row["terminal_word"] = terminal_word(claim)
    row["authority"] = str(getattr(claim, "authority", "") or "")
    row["article"] = str(getattr(standing, "article", "") or "")
    row["standing"] = str(getattr(standing, "state", "") or "")
    row["contradicts"] = list(composed.cites) if composed is not None and \
        composed.cause is ClaimCause.CONTRADICTION else []
    row["superseded"] = list(getattr(standing, "superseded", ()) or ())
    found = claim_logic.latency(claim, exports or ())
    row["latency"] = {"seconds": found.seconds, "source": found.source,
                      "article": found.article}
    row["mechanism"] = {"by": str(getattr(claim, "terminal", "") or ""),
                        "how": str(getattr(claim, "note", "") or ""),
                        "evaluators": list(getattr(claim, "evaluators", None) or ())}
    if claim.physical_result is not None and isinstance(row.get("physical_result"), dict):
        row["physical_result"].update(result_facts(claim, claim.physical_result))
    return row


def mechanism_body(claim: Claim) -> str:
    """`<by> — <how>` (SPEC decision 13): where the claim's evidence bottoms
    out, in its display word (`terminal_word`, never the raw token), and in
    words what would settle it — or that nothing says so yet, and where to say
    it. One line: `how` comes from a record (`_one`). Unlabelled, for a reader
    that labels it itself (the report's `**Mechanism:**`, `why`'s MECHANISM)."""
    said = HUMAN["mechanism"]
    how = _one(getattr(claim, "note", ""))
    if how:
        return said["body"].format(by=terminal_word(claim), how=how)
    return said["unsaid"].format(by=terminal_word(claim), id=claim.id)


def mechanism_line(claim: Claim) -> str:
    """`mechanism: <by> — <how>` — `mechanism_body`, labelled: `gap`'s line."""
    return HUMAN["mechanism"]["line"].format(body=mechanism_body(claim))


def mechanism_problem_words(problem: Any) -> str:
    """One `claims.MechanismProblem` in words — the line `check` warns with and
    `doctor` lists: the claim, the evaluator its mechanism names, and that no
    status moves."""
    said = HUMAN["mechanism"]
    return said[problem.kind].format(
        id=problem.claim, evaluator=problem.evaluator,
        filed=", ".join(problem.filed) or said["filed_none"])


#: How many requirements `status`'s one line names before `+N more`, and how
#: many of a requirement's worst claims each names. Eight keeps the line near
#: one screen width for the ids a project numbers R1..R8; *rejected:* one row
#: per requirement (lines out of status's ~40-line budget, and a `[tag]` row the
#: claim-row parsers would read as a claim).
_MAX_REQUIREMENT_ITEMS = 8
_MAX_WORST_IDS = 3


def status_word(status: Any, *, errored: bool = False) -> str:
    """A status's word with a crash said apart — `skipped, errored` — as the
    report's section heads say it (invariant 2: louder than a missing tool,
    wherever a status is rolled up and its tag is not printed beside it)."""
    shown = word(status, errored=errored)
    if errored and _norm_status(status) is ClaimStatus.BLOCKED:
        shown += f", {HUMAN['lead'][ClaimCause.ERRORED]}"
    return shown


# --------------------------------------------------------------------------- #
# rejected alternatives (SPEC 14, §0.2): `claims.rejection_rows` in words
# --------------------------------------------------------------------------- #
def condition_text(cond: Any) -> str:
    """A structured return condition as written — `C3 margin < 0.1` — or its
    text; `""` for none."""
    if cond is None:
        return ""
    text = str(getattr(cond, "text", "") or "")
    if text:
        return _one(text)
    return HUMAN["rejection"]["condition"].format(
        claim=_one(getattr(cond, "claim", "")), quantity=getattr(cond, "quantity", ""),
        comparator=getattr(cond, "comparator", ""), value=_num(getattr(cond, "value", "")))


def _type_phrase(kind: str, preference: Any, by: str = "") -> str:
    said = HUMAN["rejection"]
    if kind == "preferred_against":
        if preference is not None and getattr(preference, "state", "") == "recorded":
            return said["recorded"].format(name=_one(preference.name),
                                           when=_one(preference.when))
        name = getattr(preference, "name", "") if preference is not None else by
        return said["not_recorded"].format(name=_one(name) or "no one")
    return said["types"].get(kind or "untyped", _one(kind))


def _status_token_word(token: str) -> str:
    """A `STATUS_KEY` token (or `errored`) as its lower-case word."""
    if token == "errored":
        return status_word(ClaimStatus.BLOCKED, errored=True)
    for status, key in claim_logic.STATUS_KEY.items():
        if key == token:
            return word(status)
    return _one(token)


#: The public name of `_status_token_word` (architecture phase 3a): `round`'s
#: summary says a flipped status token in the same words as a return condition,
#: and the private name stays for its callers.
status_token_word = _status_token_word


def round_moved(moved: Iterable[str]) -> str:
    """`the records, the verdict cache and the design` — what moved since a
    round record, in `HUMAN["round"]["moved"]`'s words, in the record's order."""
    said = HUMAN["round"]["moved"]
    names = [said.get(key, key) for key in moved]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _flip_words(flip: Any) -> str:
    said = HUMAN["round"]
    if flip.before is None:
        return said["appeared"].format(id=flip.id, after=_status_token_word(flip.after))
    if flip.after is None:
        return said["gone"].format(id=flip.id, before=_status_token_word(flip.before))
    return said["flip"].format(id=flip.id, before=_status_token_word(flip.before),
                               after=_status_token_word(flip.after))


#: How many claim and requirement flips `round`'s paragraph names before `and N
#: more`, and how many new verdicts it names. Why 8: the status line's
#: requirement cap — one short paragraph is the hook's whole message, and a
#: round that flipped thirty claims says how many, never all thirty. *Rejected:*
#: every flip (a wall in a hook's message); none (the one flip a person needs
#: is the reason the paragraph exists).
_ROUND_FLIPS = 8
_ROUND_VERDICT_IDS = 4


def _round_changes(changes: Any) -> str:
    said = HUMAN["round"]
    flips = [_flip_words(f) for f in (*changes.claims, *changes.requirements)]
    parts: list[str] = []
    if flips:
        shown = flips[:_ROUND_FLIPS]
        if len(flips) > _ROUND_FLIPS:
            shown.append(said["more"].format(n=len(flips) - _ROUND_FLIPS))
        parts.append(", ".join(shown))
    if changes.verdicts:
        ids = list(changes.verdicts[:_ROUND_VERDICT_IDS])
        if len(changes.verdicts) > _ROUND_VERDICT_IDS:
            ids.append(said["ids_more"].format(k=len(changes.verdicts) - _ROUND_VERDICT_IDS))
        parts.append(said["verdicts"].format(n=len(changes.verdicts),
                                             verdicts=_plural(len(changes.verdicts), "verdict"),
                                             ids=", ".join(ids)))
    if changes.instructions:
        parts.append(said["instructions"].format(paths=", ".join(
            nid.split(":", 1)[-1] for nid in changes.instructions)))
    if getattr(changes, "unrecorded", False):
        parts.append(said["instructions_unrecorded"])
    if not parts:
        parts.append(said["no_status"].format(what=round_moved(changes.moved)
                                              or round_moved(("records",))))
    return "; ".join(parts)


def round_paragraph(shape: str, number: Any, changes: Any, *, view: Ledger,
                    composed: Mapping[str, Any], check: Mapping[str, Any],
                    site: Mapping[str, Any], wrote: bool, schema: Any, path: str,
                    trace: Mapping[str, Any] | None = None) -> str:
    """`nopekit round`'s one paragraph (architecture phase 3a): what changed since
    the last round record (``shape``: ``written``, ``first``, ``replaced``,
    ``unchanged`` or ``newer``), the count line, *ready* as last evaluated
    (`claims.unresolved`, through `readiness`), what the tier-0 check did, the
    site, the write, and (phase 3b) the background trace when one was started
    or is running — ``trace`` ``{"state", "log", "why"}``; nothing when the
    trace is current. One paragraph, because it is the Stop hook's message
    (phase 6)."""
    said = HUMAN["round"]
    if shape == "newer":
        opening = said["newer"].format(path=path, schema=schema)
    elif shape == "first":
        opening = said["first"]
    elif shape == "replaced":
        opening = said["replaced"].format(
            n=number, how=said["replaced_how"].get(changes.replaced, changes.replaced))
    elif shape == "unchanged":
        opening = said["unchanged"].format(n=number)
    else:
        opening = said["written"].format(n=number, changes=_round_changes(changes))
    found = readiness(view, composed)
    if found["ready"]:
        ready = said["ready"]
    else:
        k = len(found["unresolved"]) + len(found["missing"])
        n = len(found["required"]) + len(found["missing"])
        ready = said["not_ready"].format(k=k, n=n, claims=_plural(n, "claim"),
                                         are="is" if k == 1 else "are")
    if check.get("ran"):
        ran = said["check_ran"].format(executed=check.get("executed", 0),
                                       cached=check.get("cached", 0))
    else:
        ran = said["check_not_run"].format(why=str(check.get("why") or "").rstrip("."))
    if not site.get("present"):
        built = ""
    elif site.get("built") and site.get("warnings"):
        built = said["site_warnings"].format(n=site["warnings"],
                                             warnings=_plural(site["warnings"], "warning"))
    elif site.get("built"):
        built = said["site_built"]
    else:
        built = said["site_failed"].format(why=str(site.get("why") or "").rstrip("."))
    tail = said["wrote"].format(path=path) if wrote else ""
    return f"{opening} {count_line(composed)}. {ready} {ran}{built}{tail}" \
        f"{round_trace_sentence(trace)}"


def round_trace_sentence(trace: Mapping[str, Any] | None) -> str:
    """The background trace's sentence in `round`'s paragraph (architecture
    phase 3b), with its leading space: ``trace`` ``{"state", "log", "why"}``,
    the state `cli._round_start_trace` returns — ``started``, ``amber``,
    ``running``, ``incomplete`` or ``failed`` — else ``""``. One home for the
    words, because phase 6 appends it after the commit's sentence, where
    `round_paragraph` cannot."""
    said = HUMAN["round"]
    state = str((trace or {}).get("state") or "")
    log = str((trace or {}).get("log") or "")
    return {"started": said["trace_started"].format(log=log),
            "amber": said["trace_amber"].format(log=log),
            "running": said["trace_running"].format(log=log),
            "incomplete": said["trace_incomplete"],
            "failed": said["trace_failed"].format(
                why=str((trace or {}).get("why") or "").rstrip("."))}.get(state, "")


# --------------------------------------------------------------------------- #
# the round's commit (architecture phase 6, SPEC 24 with §0.3)
# --------------------------------------------------------------------------- #
#: How many paths a not-staged sentence names before ", and k more", and how many
#: boards the prose sentence names. One short paragraph is the hook's whole
#: message. *Rejected:* every path (a stray build directory of a thousand files
#: would be the message); none (the person must see what the round left out).
_ROUND_PATHS = 3
_ROUND_SUBJECTS = 4

#: The commit subject's limit: git's own convention (`git log --oneline` and
#: every forge cut a longer one). *Rejected:* no limit (a thirty-claim flip list
#: as a subject); 50 (most rounds' first flip would not fit).
COMMIT_SUBJECT_MAX = 72


def _paths_words(paths: Sequence[str], limit: int = _ROUND_PATHS) -> str:
    shown = ", ".join(str(p) for p in paths[:limit])
    if len(paths) > limit:
        shown += HUMAN["round"]["paths_more"].format(k=len(paths) - limit)
    return shown


def _sized(items: Sequence[Any]) -> list[str]:
    out = []
    for item in items:
        path, size = (item[0], item[1]) if isinstance(item, (tuple, list)) else \
            (item.get("path"), item.get("bytes"))
        size = int(size)
        out.append(f"{path} ({size / (1024 * 1024):.0f} MiB)" if size >= 1024 * 1024
                   else f"{path} ({size / 1024:.0f} KiB)")
    return out


def round_commit_sentence(commit: Any) -> str:
    """The sentences `round --commit` adds to the paragraph: what the commit
    did (``commit.why``: ``committed``, ``nothing-changed``, or why not), then
    the changed paths it named instead of staging — a name that looks like a
    secret, a file over the cap, what is not a file. ``commit`` is
    `cli.CommitOutcome`'s shape."""
    said = HUMAN["round"]
    why = getattr(commit, "why", "")
    named = [(key, list(getattr(commit, key, ()) or ()))
             for key in ("secret", "too_large", "not_files")]
    if why == "committed":
        n = len(commit.staged)
        text = said["committed"].format(oid=(commit.oid or "")[:7], who=commit.who,
                                        n=n, files=_plural(n, "file"))
    elif why == "nothing-changed":
        text = said["nothing_named"] if any(paths for _key, paths in named) else said["nothing"]
    elif why == "no-repository":
        text = said["no_repository"]
    elif why == "no-identity":
        text = said["no_identity"]
    elif why == "no-people":
        text = said["no_people"]
    elif why == "not-listed":
        text = said["not_listed"].format(who=commit.who)
    elif why == "committer-not-listed":
        text = said["committer_not_listed"].format(who=commit.who)
    elif why == "ignored":
        text = said["ignored"]
    elif why == "in-progress":
        text = said["in_progress"].format(operation=commit.detail)
    elif why == "detached":
        text = said["detached"]
    elif why == "newer-record":
        text = said["newer_record"]
    elif why == "add-failed":
        text = said["add_failed"].format(why=commit.detail)
    elif why == "unlisted":
        text = said["unlisted_changes"]
    elif why == "timeout":
        text = said["timeout"].format(s=commit.detail)
    else:
        text = said["refused"].format(why=commit.detail or why)
    for key, paths in named:
        if paths:
            text += said[key].format(paths=_paths_words(_sized(paths) if key == "too_large"
                                                        else paths))
    return text


def round_prose_sentence(prose: Iterable[Mapping[str, Any]]) -> str:
    """`" Board text written before the latest results: strength — …"`, or ``""``
    when every board's text is stamped against the current results (``prose``:
    `page.stamp_states`' rows). A file that names no board is not on the page,
    and `doctor` says so; it is not a board to restamp."""
    behind = [str(row.get("subject")) for row in prose
              if row.get("subject") and row.get("stamp") != "current"]
    if not behind:
        return ""
    return HUMAN["round"]["prose_behind"].format(
        subjects=_paths_words(behind, _ROUND_SUBJECTS))


#: Which `commit_parts` word a staged path falls under, by its first path part
#: (two parts under `.nopekit/`), in the order the subject names them. `files`
#: is a directory nopekit does not name (the acceptance run after phase 3b: a
#: round stages them now — `bom/`, `build/` — and they are not records).
_PART_ORDER = ("records", "model", "evaluators", "generators", "verdicts", "trace", "packs",
               "site_text", "site", "round", "project", "files")


def _commit_part(rel: str, round_rel: str = "") -> str:
    parts = str(rel).split("/")
    if round_rel and rel == round_rel:
        return "round"
    if parts[0] == store.NOPEKIT_DIR and len(parts) > 1:
        second = parts[1]
        if second == store.VERDICTS_NAME:
            return "verdicts"
        if second == "trace":
            return "trace"
        if second == store.PACKS_NAME:
            return "packs"
        return "project"
    head = parts[0]
    if len(parts) == 1:
        return "project"
    if head == "model":
        return "model"
    if head in ("gates", "selftest"):
        return "evaluators"
    if head == "generators":
        return "generators"
    if head == "site":
        return "site_text" if len(parts) > 2 and parts[1] == "content" else "site"
    if head in store.RECORD_DIRS:
        return "records"
    return "files"


def _commit_group(rel: str) -> str:
    parts = str(rel).split("/")
    if parts[0] == store.NOPEKIT_DIR and len(parts) > 2:
        return "/".join(parts[:2])
    return parts[0]


def _and_list(items: Sequence[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _wrap_message(text: str, width: int = COMMIT_SUBJECT_MAX) -> str:
    """One paragraph wrapped at ``width``, never leaving a line that starts with
    one token and a colon: `git interpret-trailers` reads such a line in the
    last paragraph as a trailer, and the commit carries none (the house rule:
    no attribution, nothing trailer-shaped)."""
    import textwrap
    lines = textwrap.wrap(" ".join(text.split()), width=width, break_long_words=False,
                          break_on_hyphens=False)
    out: list[str] = []
    for line in lines:
        if out and re.match(r"^[^\s:]+:(\s|$)", line):
            out[-1] = out[-1] + " " + line
        else:
            out.append(line)
    return "\n".join(out)


def round_commit_message(number: Any, shape: str, changes: Any, staged: Sequence[str],
                         not_files: Sequence[str], too_large: Sequence[Any],
                         secret: Sequence[str], earlier: tuple | None, paragraph: str, *,
                         round_rel: str = "") -> tuple[str, str]:
    """``(subject, body)`` of a round's commit (SPEC 24): ``round N: <what
    changed>`` — the flips and new verdicts when the record was written, ``the
    first round record`` for round 1, else which kinds of the project's files
    changed (a standing round's later work is still that round, so its number
    is reused); compacted to counts, then cut, past `COMMIT_SUBJECT_MAX`. The
    body: the paragraph the person saw, the files grouped by directory, the
    earlier rounds this commit also holds, and what it left out (a name that
    looks like a secret, a file over the cap, what is not a file). No trailer
    and no attribution. ``round_rel`` is `rounds.ROUND_REL`, handed in: the
    round record's file name has one home, and only `cli` imports `rounds`."""
    said = HUMAN["round"]
    if shape == "written":
        what = _round_changes(changes)
    elif shape == "first":
        what = said["commit_first"]
    else:
        kinds = {_commit_part(rel, round_rel) for rel in staged}
        words = [said["commit_parts"][k] for k in _PART_ORDER if k in kinds]
        what = said["commit_changed"].format(parts=_and_list(words))
    subject = said["commit_subject"].format(n=number, what=what)
    if len(subject) > COMMIT_SUBJECT_MAX and shape == "written":
        compact = said["commit_compact"]
        bits = []
        flips = len(getattr(changes, "claims", ())) + len(getattr(changes, "requirements", ()))
        if flips:
            bits.append(compact["statuses"].format(k=flips,
                                                   statuses=_plural(flips, "status", "statuses")))
        if getattr(changes, "verdicts", ()):
            n = len(changes.verdicts)
            bits.append(compact["verdicts"].format(v=n, verdicts=_plural(n, "verdict")))
        if getattr(changes, "instructions", ()):
            bits.append(compact["instructions"])
        if bits:
            subject = said["commit_subject"].format(n=number, what="; ".join(bits))
    if len(subject) > COMMIT_SUBJECT_MAX:
        subject = subject[:COMMIT_SUBJECT_MAX - 1].rstrip() + "…"
    paragraphs = [paragraph.strip()]
    groups: dict[str, int] = {}
    for rel in staged:
        key = _commit_group(rel)
        groups[key] = groups.get(key, 0) + 1
    group_words = ", ".join(f"{key} ({n})" for key, n in groups.items())
    paragraphs.append(said["commit_files"].format(n=len(staged),
                                                  files=_plural(len(staged), "file"),
                                                  groups=group_words))
    if earlier:
        a, b = earlier
        paragraphs.append(said["commit_earlier_one"].format(a=a) if a == b
                          else said["commit_earlier_many"].format(a=a, b=b))
    if secret:
        paragraphs.append(said["commit_secret"].format(paths=", ".join(secret)))
    if too_large:
        paragraphs.append(said["commit_too_large"].format(paths=", ".join(_sized(too_large))))
    if not_files:
        paragraphs.append(said["commit_not_files"].format(paths=", ".join(not_files)))
    body = "\n\n".join(_wrap_message(p) for p in paragraphs if p)
    return subject, body


def round_hook_message(outcome: Any) -> str:
    """The Stop hook's ``systemMessage`` (SPEC 24): ``nopekit `` and the
    paragraph `round --commit` prints, or, for a round that did not run, why
    and that nothing was committed. ``outcome`` has ``not_run`` and
    ``summary``."""
    if getattr(outcome, "not_run", ""):
        return HUMAN["round"]["hook_not_run"].format(
            why=str(outcome.not_run).rstrip(".") or "it did not run")
    return "nopekit " + str(getattr(outcome, "summary", "") or "").strip()


def round_hook_crash(exc: BaseException) -> str:
    """The Stop hook's message for a crash: its type and first line."""
    line = (str(exc).strip().splitlines() or [""])[0]
    return HUMAN["round"]["hook_crash"].format(kind=type(exc).__name__,
                                               line=line or "no message")


def _site_status_word(token: str) -> str:
    """A status token's word as the page bakes it (`page._word`'s rule: the
    status's row, the errored row for a crash's Skipped). Kept here because
    `page` imports this module; the two are one rule, and `page.status_problems`
    holds a baked return phrase to this function's."""
    errored = token == "errored"
    for status, key in claim_logic.STATUS_KEY.items():
        if key == ("skipped" if errored else token):
            return words(status, errored=errored).word
    return _one(token)


def return_words(row: Any, ledger: Ledger | None = None, *, register: str = "cli") -> str:
    """The state of `row`'s return condition now, in words — from its
    `ReturnState`, never computed here. `ledger` gives a value or a limit its
    claim's units.

    ``register="site"`` (the marketing page): the same branches in
    ``HUMAN["site"]["rejection"]``'s words, with no record text inside — a
    condition a person evaluates says only that (its text is baked apart, as
    record text, `condition_text`), and no condition says ``""``; a status
    inside it is the page's word for its token (`_site_status_word`). The CLI
    branch's bytes are untouched (its transcript is pinned)."""
    site = register == "site"
    said = HUMAN["site"]["rejection"] if site else HUMAN["rejection"]
    state = row.returns
    cond = row.condition
    if state.state == "none":
        return "" if site else said["none"]
    if state.state == "not-machine-checkable":
        return said["text"] if site else said["text"].format(text=condition_text(cond))
    claim = _one(state.claim or getattr(cond, "claim", ""))
    if state.state == "cannot-evaluate":
        if state.why == "status":
            return said["cannot"].format(
                claim=claim, status=(_site_status_word(state.status) if site
                                     else _status_token_word(state.status)))
        if state.why == "no-claim":
            return said["cannot_no_claim"].format(claim=claim)
        if state.why == "no-margin":
            if site:
                return said["cannot_no_margin"].format(claim=claim)
            detail = said["margin_why"].get(state.detail, _one(state.detail))
            return said["cannot_no_margin"].format(gate=state.gate or "its evaluator",
                                                   claim=claim, detail=detail)
        if state.why == "no-limit":
            return said["cannot_no_limit"].format(claim=claim)
        if state.why == "band":
            return said["cannot_band"].format(claim=claim)
        return said["cannot_no_value"].format(claim=claim)
    units = ""
    if ledger is not None and getattr(cond, "quantity", "") in ("value", "limit"):
        found = ledger.claim(state.claim)
        units = str(getattr(getattr(found, "acceptance", None), "units", "") or "") \
            if found is not None else ""
    observed = _num(state.observed) + (f" {_one(units)}" if units else "")
    key = "holds" if state.state == "holds" else "does_not_hold"
    if site:
        return said[key].format(condition=condition_text(cond), observed=observed)
    gate = f" ({state.gate})" if state.gate else ""
    return said[key].format(condition=condition_text(cond), observed=observed, gate=gate)


def _site_type_phrase(kind: str, preference: Any, by: str = "") -> str:
    """`_type_phrase` on the page: a preferred_against rejection is the CLI's
    phrase with a capital, built from the same template (`HUMAN["rejection"]`'s
    `recorded` / `not_recorded`), so invariant 13's *preferred against, not
    recorded by <name>* has one home; any other type is the page's word,
    ``""`` for none (the page then shows nothing, never "None")."""
    if kind == "preferred_against":
        phrase = _type_phrase(kind, preference, by)
        return phrase[:1].upper() + phrase[1:]
    return HUMAN["site"]["rejection"]["types"].get(kind or "untyped", "")


def rejection_words(row: Any, ledger: Ledger | None = None, *,
                    register: str = "cli") -> tuple[str, str]:
    """`(type phrase, condition phrase)` for one `claims.RejectionRow` — the
    words every reader of a rejection prints (`why`, `check`'s *may return*,
    and with ``register="site"`` the marketing page, which `page.status_problems`
    holds to this function)."""
    if register == "site":
        return (_site_type_phrase(row.type, row.preference, row.by),
                return_words(row, ledger, register="site"))
    return (_type_phrase(row.type, row.preference, row.by), return_words(row, ledger))


def rejection_facts(row: Any, ledger: Ledger | None = None) -> str:
    """`why`'s facts line under a decision's rejection: `{type} · {condition}`
    and, when an input is its source, `· source: input {id}`."""
    kind, condition = rejection_words(row, ledger)
    line = HUMAN["rejection"]["facts"].format(type=kind, condition=condition)
    if row.input:
        line += " · " + HUMAN["rejection"]["input"].format(input=_one(row.input))
    return line


def may_return_line(row: Any, ledger: Ledger | None = None) -> str:
    """`check`'s line for a rejected alternative whose return condition holds."""
    kind, condition = rejection_words(row, ledger)
    return HUMAN["rejection"]["may_return"].format(
        value=_one(row.value), decision=row.decision, type=kind, state=condition)


def rejection_suffix(rejection: Any, *, decision: str = "") -> str:
    """What `decide` prints after a rejection it wrote, and the decision log
    after each loser: its type, its condition as written and its input —
    static, never a live state. `decide` says a preference it just wrote is not
    recorded (true when it is written); the log (``decision`` given, its id)
    says only whom it names and where to read whether they recorded it, since
    the log is regenerated by `report --write`, not by a person's `prefer`.
    `""` for a legacy rejection that states none of them."""
    said = HUMAN["rejection"]
    kind = str(getattr(rejection, "type", "") or "")
    name = claim_logic.name_of(getattr(rejection, "by", ""))
    if kind == "preferred_against" and decision:
        head = said["named"].format(name=_one(name) or "no one", id=decision)
    else:
        head = _type_phrase(kind, None, name) if kind else ""
    parts: list[str] = []
    cond = getattr(rejection, "returns_if", None)
    if cond is not None and str(getattr(cond, "text", "") or ""):
        parts.append(said["returns_text"].format(text=_one(cond.text)))
    elif cond is not None:
        parts.append(said["returns_if"].format(condition=condition_text(cond)))
    if str(getattr(rejection, "input", "") or ""):
        parts.append(said["input"].format(input=_one(rejection.input)))
    if not head and not parts:
        return ""
    return " — " + " · ".join([p for p in (head, *parts) if p])


def requirement_statuses(ledger: Ledger, composed: Mapping[str, Any],
                         cover: Mapping[str, list[str]]) -> dict[str, Any]:
    """`claims.requirement_statuses` — the one producer, its statuses untouched —
    with each row's `disagree` filled: the serving claims whose status and
    evidence disagree (`_disagreement`, D18), record order. Every requirement
    reader asks this, so none prints a requirement bare "checked" over a claim
    the claim rows list as a contradiction. What slipped through (review of
    phase 1): the roll-up ranked by the composition alone, so a resolver
    regression the claim rows caught read `R1 checked` one line below them."""
    found = claim_logic.requirement_statuses(ledger, composed)
    cover = dict(cover)
    out: dict[str, Any] = {}
    for rid, row in found.items():
        bad = tuple(cid for cid in row.claims
                    if (claim := ledger.claim(cid)) is not None
                    and _disagreement(ledger, claim, composed[cid], cover))
        out[rid] = row._replace(disagree=bad) if bad else row
    return out


def _requirement_order(requirements: list[Any], found: Mapping[str, Any]) -> list[Any]:
    """The requirements `status`'s line names before `+N more`: worst first, in
    `claims.SEVERITY_ORDER` as the claim rows above it are (a disagreement
    first, as those rows list it), record order within a rank; Gap with no
    claim at Gap's rank. What slipped through (review of phase 1): the line cut
    at eight in record order, so a failing ninth read `+1 more` under eight
    checked ones."""
    def rank(requirement: Any) -> int:
        row = found[requirement.id]
        if row.disagree:
            return -1
        key = "errored" if row.errored else claim_logic.STATUS_KEY[row.status]
        return claim_logic.SEVERITY_ORDER.index(key)
    return sorted(requirements, key=rank)


def requirement_line(ledger: Ledger, composed: Mapping[str, Any],
                     cover: Mapping[str, list[str]] | None = None) -> str | None:
    """`requirements 4 — R1 failing (C1) · R2 gap (C7) · R4 checked` — the
    requirements line `status` prints (SPEC decision 12), or None when the
    project records none. Every status from `requirement_statuses` over
    `claims.requirement_statuses`, the one producer; record order while every
    one fits, else worst first (`_requirement_order`) with `+N more (k
    unresolved)`; Checked ones name no claim unless one disagrees with its
    evidence. ``cover`` is the caller's coverage (`_coverage`); None reads
    each claim's own cached list."""
    requirements = list(getattr(ledger, "requirements", None) or ())
    if not requirements:
        return None
    said = HUMAN["requirement"]
    if cover is None:
        cover = _coverage(ledger, None)
    found = requirement_statuses(ledger, composed, cover)
    shown_ones = (requirements if len(requirements) <= _MAX_REQUIREMENT_ITEMS
                  else _requirement_order(requirements, found)[:_MAX_REQUIREMENT_ITEMS])
    items = []
    for requirement in shown_ones:
        status = found[requirement.id]
        shown = status_word(status.status, errored=status.errored)
        if status.disagree:
            items.append(said["item_disagree"].format(
                id=requirement.id, word=shown, ids=", ".join(status.disagree)))
        elif not status.claims:
            items.append(said["item_none"].format(id=requirement.id, word=shown))
        elif status.status in (ClaimStatus.PASS, ClaimStatus.VERIFIED):
            items.append(said["item"].format(id=requirement.id, word=shown))
        else:
            ids = ", ".join(status.worst[:_MAX_WORST_IDS]) + (
                f", {said['more'].format(k=len(status.worst) - _MAX_WORST_IDS)}"
                if len(status.worst) > _MAX_WORST_IDS else "")
            items.append(said["item_worst"].format(id=requirement.id, word=shown, ids=ids))
    if len(requirements) > _MAX_REQUIREMENT_ITEMS:
        kept = {r.id for r in shown_ones}
        hidden = [found[r.id] for r in requirements if r.id not in kept]
        left = sum(1 for r in hidden if r.disagree or r.status not in (
            ClaimStatus.PASS, ClaimStatus.VERIFIED))
        items.append(said["more_unresolved"].format(k=len(hidden), u=left) if left
                     else said["more"].format(k=len(hidden)))
    return said["line"].format(n=len(requirements), items=said["sep"].join(items))


def requirement_json(requirement: Any, found: Any) -> dict[str, Any]:
    """A requirement as every JSON channel shows it — `status --json`, `report
    --json` and `state.json` (SPEC decision 12): its record, and its status from
    `claims.requirement_statuses` (`found`), worded once here."""
    return {"id": requirement.id, "statement": str(requirement.statement or ""),
            "source": str(requirement.source or ""), "status": found.status.value,
            "key": found.key, "word": status_word(found.status, errored=found.errored),
            "errored": bool(found.errored), "claims": list(found.claims),
            "worst": list(found.worst),
            # D18 carried up: the serving claims whose status and evidence
            # disagree (`requirement_statuses`); empty under the composition.
            "disagree": list(getattr(found, "disagree", ()) or ())}


def _section_requirements(ledger: Ledger, composed: Mapping[str, Any],
                          cover: Mapping[str, list[str]] | None = None) -> list[str]:
    """The report's `## Requirements` (SPEC decision 12): each requirement, its
    status from `claims.requirement_statuses`, its words, and the claims that
    serve it grouped by status, most urgent first. Empty when the project
    records none, so a report without requirements is byte-identical to one
    before phase 1. After the Failing section: SECTION_PROVEN stays first, and a
    requirement is never a claim row (no JUnit suite either)."""
    requirements = list(getattr(ledger, "requirements", None) or ())
    if not requirements:
        return []
    said = HUMAN["requirement"]
    found = requirement_statuses(ledger, composed,
                                 _coverage(ledger, None) if cover is None else cover)
    out = [HUMAN["heading"]["requirements"], "",
           said["intro"].format(gap=word(ClaimStatus.UNCLAIMED)), ""]
    for requirement in requirements:
        status = found[requirement.id]
        groups: dict[tuple, list[str]] = {}
        for cid in status.claims:
            one = composed[cid]
            groups.setdefault((claim_logic.severity(one), one.status, one.errored),
                              []).append(cid)
        claims = said["sep"].join(
            said["group"].format(ids=", ".join(ids), word=status_word(st, errored=err))
            for (_rank, st, err), ids in sorted(groups.items(), key=lambda kv: kv[0][0])
        ) or said["no_claim"]
        statement = _trunc(_one(requirement.statement), 160)
        if status.disagree:
            statement = said["md_disagree"].format(ids=", ".join(status.disagree)) + statement
        out.append(said["md_row"].format(
            id=requirement.id, word=status_word(status.status, errored=status.errored),
            statement=statement, claims=claims))
    out.append("")
    return out


#: A recorded result's token (follow-up after phase 3b): its outcome as the
#: judge counts it. ``pass`` is a pass that counts; ``fail`` a fail that counts,
#: which is every fail but one a pass on another exported article superseded
#: (R-3, P2.5b-D14); ``not-counted`` any other. Both pages colour and word a
#: recorded result from this token alone, through one table (format.js
#: `outcomeLook`). What slipped through: the front page's drawer coloured the
#: block on ``counts`` alone, so a counted fail read green beside its Failing
#: chip, and the technical record kept a second tone rule of its own.
#: *Rejected:* the bare outcome, ``pass`` or ``fail`` (a pass that does not count
#: would then read green, critique 3 of the P2.5a design); two flags the browser
#: combines (the page computes no tone, SPEC 32).
RESULT_TOKENS = ("pass", "fail", "not-counted")


def result_facts(claim: Claim, entry: Any, *, register: str = "cli") -> dict[str, Any]:
    """What a renderer may show about one recorded result (critique 3 of the
    P2.5a design): ``counts`` — the judge counted it (a pass that settles the
    claim now, or any fail: R-3); ``token`` — its `RESULT_TOKENS` entry, the one
    key a page colours it by; ``why`` — why not, in words; ``recorded`` — who
    and from where. The page paints the ok tone only on a pass that counts,
    never on ``passed`` (site.py's rule for verdict rows, now for results too).

    ``register="site"`` (follow-up after phase 3b): the same branches, the same
    ``counts`` and ``token``, worded by ``HUMAN["site"]["result"]`` for the
    front page's drawer, with ``word``, the token's site word; `state.json`, the
    technical record, keeps the CLI's words. One function, so the two pages
    never disagree on whether a result counts, or on how it looks."""
    site = register == "site"
    standing = getattr(claim, "standing", None)
    results = list(getattr(claim, "results", ()) or ())
    index = max((i for i, item in enumerate(results) if item == entry), default=None)
    found = next((e for e in getattr(standing, "entries", ()) or () if e.index == index),
                 None)
    superseded = tuple(getattr(standing, "superseded", ()) or ())
    if getattr(entry, "passed", None) is not True and index in superseded:
        # P2.5b-D14: a fail a pass on another exported article superseded is
        # the one fail that does not count — said, with the pass that did it.
        # What slipped through without it: `why` and the page read every fail
        # "it counts" (R-3's rule before P2.5b), beside a row reading Checked.
        passing = (_entry(claim, standing.counted)
                   if getattr(standing, "counted", None) is not None else None)
        counts = False
        why = (HUMAN["site"]["result"]["superseded"] if site
               else HUMAN["physical"]["superseded_by"]).format(
            article=article12(getattr(passing, "article", None) or {}))
    elif getattr(entry, "passed", None) is not True:
        counts, why = True, ""
    elif found is None:
        counts = False
        why = "" if standing is not None else (_site_not_counted(claim, "legacy") if site
                                               else HUMAN["not_counted"]["legacy"])
    else:
        counts = bool(found.counts)
        why = "" if counts else (_site_why_words(claim, found) if site
                                 else _why_words(claim, found))
    token = (("pass" if getattr(entry, "passed", None) is True else "fail") if counts
             else "not-counted")
    if site:
        said = HUMAN["site"]["result"]
        return {"counts": counts, "token": token, "word": HUMAN["site"]["outcome"][token],
                "why": why, "recorded": _site_recorded(entry),
                "heading": said["heading_judgment" if _judgment(claim) else "heading_test"]}
    said = HUMAN["physical"]
    return {"counts": counts, "token": token, "why": why, "recorded": recorded_words(entry),
            # The block's heading in the page's words (review of P2.5a: a
            # judgment read "A physical result was recorded").
            "heading": said["judgment_recorded" if _judgment(claim) else "result_recorded"]}


def _why_words(claim: Claim, found: Any) -> str:
    why = str(found.why or "")
    if why == "article-moved":
        return HUMAN["physical"]["moved_tail"].format(
            article=article12(found.article),
            moves=verdict_logic._stale_text(found.moved) if found.moved else "the design moved")
    if why == "judgment-moved":
        return HUMAN["lead"][ClaimCause.JUDGMENT_MOVED].format(
            authority=_one(getattr(claim, "authority", "")))
    authority = _one(getattr(claim, "authority", ""))
    if why == "claim-moved" and _judgment(claim):
        return HUMAN["physical"]["judgment_claim_moved"].format(id=claim.id,
                                                                authority=authority)
    if why == "claim-moved":
        return (HUMAN["lead"][ClaimCause.CLAIM_MOVED].format(
            id=claim.id, article=article12(found.article)) + " — "
                + HUMAN["physical"]["claim_moved_tail"])
    if why == "article-unjudged" and _judgment(claim):
        return HUMAN["physical"]["judgment_unjudged"].format(authority=authority)
    if why == "article-unjudged":
        return HUMAN["lead"][ClaimCause.ARTICLE_UNJUDGED].format(
            article=article12(found.article))
    return _not_counted(claim, why)


def _site_why_words(claim: Claim, found: Any) -> str:
    """`_why_words`, branch for branch, in the site's words."""
    said = HUMAN["site"]["result"]
    why = str(found.why or "")
    authority = _one(getattr(claim, "authority", ""))
    article = article12(found.article)
    if why == "article-moved":
        if found.moved:
            return said["moved"].format(article=article,
                                        moves=verdict_logic._stale_text(found.moved))
        return said["moved_bare"].format(article=article)
    if why == "judgment-moved":
        return said["judgment_moved"].format(authority=authority)
    if why == "claim-moved" and _judgment(claim):
        return said["judgment_claim_moved"].format(authority=authority)
    if why == "claim-moved":
        return said["claim_moved"].format(article=article)
    if why == "article-unjudged" and _judgment(claim):
        return said["judgment_unjudged"].format(authority=authority)
    if why == "article-unjudged":
        return said["unjudged"].format(article=article)
    return _site_not_counted(claim, why)


def _site_not_counted(claim: Claim, why: str) -> str:
    """`_not_counted` in the site's words: the judgment table for an expert
    judgment, the pass table's key otherwise, the token itself when no table
    knows it (as the CLI's)."""
    said = HUMAN["site"]["result"]
    table = said["judgment_not_counted"] if _judgment(claim) else said["not_counted"]
    key, _sep, rest = why.partition(":")
    template = table.get(key) or said["not_counted"].get(key) or why
    return template.format(path=rest, authority=_one(getattr(claim, "authority", "")))


def _site_recorded(entry: Any) -> str:
    """`recorded_words` in the site's words: who recorded a result, and from
    where when that is not their own shell."""
    said = HUMAN["site"]["result"]
    name = _one(getattr(entry, "who", "")) if entry is not None else ""
    channel = str(getattr(entry, "channel", "") or "") if entry is not None else ""
    if not name:
        return said["recorded_none"]
    if channel.startswith("agent-session"):
        return said["recorded_agent"].format(who=name)
    if channel == "non-interactive":
        return said["recorded_pipe"].format(who=name)
    return said["recorded"].format(who=name)


def status_view(composed: Any, ledger: Ledger, claim: Claim, *,
                stale_reasons: Mapping[str, str] | None = None) -> dict[str, Any]:
    """`{key, word, cause, reason, errored}` — a claim's status as every JSON
    channel adds it beside the kept enum `status` (P2.1-D12): the token, the
    word, the cause's identifier, the reason in full, and the crash mark."""
    row = words(composed.status, errored=composed.errored)
    return {"key": row.key, "word": row.word, "cause": str(composed.cause.value),
            "reason": reason(composed, ledger, claim, full=True, stale_reasons=stale_reasons),
            "errored": bool(composed.errored)}


def outcome_words() -> dict[str, str]:
    """`state.json`'s `outcome_words`: a verdict row's status (`pass`, `fail`,
    `skipped`, `errored`) -> its word, from `HUMAN` — the page's verdict chips
    own no word either (GLOSSARY §7: every status and outcome word comes from
    one table)."""
    said = HUMAN["outcome"]
    return {"pass": said["pass"], "fail": said["fail"], "skipped": said["skipped"],
            "errored": said["error"],
            # An unqualified evaluator's verdict row (P2.3-D17): never a crash's
            # word; Gap's tone on the page.
            "unqualified": HUMAN["lead"][ClaimCause.UNQUALIFIED],
            # A pass outside its operating context (P2.4-D22): the tally's word,
            # never `unqualified` (review of P2.4: the page said UNQUALIFIED).
            "outside-context": HUMAN["context"]["tally"]}


def words_table() -> dict[str, dict[str, str]]:
    """`state.json`'s `words`: `{enum value: {key, word, term, plural, hint}}`,
    the page's labels — read from `HUMAN`, so the site never owns a word (D-16),
    and an `errored` entry for the louder Skipped."""
    out = {str(status.value): {"key": row.key, "word": row.word, "term": row.term,
                               "plural": row.plural, "hint": row.hint}
           for status, row in HUMAN["status"].items()}
    row = HUMAN["errored"]
    out["errored"] = {"key": row.key, "word": row.word, "term": row.term,
                      "plural": row.plural, "hint": row.hint}
    return out


def page_phrases() -> dict[str, Any]:
    """`state.json`'s `phrases`: the rest of what the page says in the ledger's
    words — `invalidated` (GLOSSARY §4, a verdict whose read set moved), `need`,
    each gap record's state (`HUMAN["need"]`: `identified` for `open`, GLOSSARY
    §6), and `outcome_hint`, each verdict chip's title (`HUMAN["outcome_hint"]`). What slipped through (review of P2.1): the page
    held both itself — `≈ STALE` on its top bar when a verdict was invalidated
    and no claim read Stale, and its own copy of "identified" — beside a claim
    row that said "No gate covers this claim" for an unowned assumption. The
    site never owns a word (D-16)."""
    hints = HUMAN["outcome_hint"]
    return {"invalidated": HUMAN["lead"][ClaimCause.INVALIDATED],
            # A verdict not current only for a channel nopekit cannot see
            # (`claims.unseen_gates`; the row's `unseen`): the technical page's
            # flag, label and chip for it. What slipped through (review of issue
            # #15's D1): each read "≈ invalidated" beside a reason that said
            # nothing moved.
            "unseen": HUMAN["lead"][ClaimCause.UNSEEN],
            # The title the page puts on a claim whose status its evidence does
            # not back (P2.1-D18) — the page's own words until P2.5a, which said
            # "contradict", a second sense for GLOSSARY's *contradiction*
            # (P2.5a-D18). The site never owns a word.
            "disagree": "the resolver and the verdicts disagree — a defect to report",
            # A recorded physical result's block (critique 3 of the P2.5a
            # design): the page paints the ok tone only on a pass the judge
            # counted (`result_facts`), and says so in these words.
            "result_recorded": HUMAN["physical"]["result_recorded"],
            # An expert judgment's group (review of P2.5a: it sat under the
            # assumptions' blurb — "with a reason and an owner", where *owner*
            # is authority's Never-say — with no word saying whose judgment).
            "judgment_title": "Expert judgments",
            "judgment_blurb": "Each stays with the person or institution it names, who "
                              "settles it in their own shell — no evaluator here does. Each "
                              "row says whether its authority has recorded it.",
            # A chart view on the technical record (issue #15, P2.5): what
            # its box says when the chart library does not load, and when
            # the view holds nothing to draw. The engineering page's words.
            "chart_table": HUMAN["site"]["figure"]["table"],
            "chart_empty": HUMAN["site"]["figure"]["chart_empty"],
            "result_counts": "it counts",
            "result_not_counted": "it does not count",
            "need": {str(status.value): said for status, said in HUMAN["need"].items()},
            "outcome_hint": {"pass": hints["pass"], "fail": hints["fail"],
                             "skipped": hints["skipped"], "errored": hints["error"],
                             "outside-context": HUMAN["context"]["hint"]}}


def need_word(status: Any) -> str:
    """A gap record's state, in its word: `identified` for `open` (GLOSSARY §6)."""
    try:
        return HUMAN["need"][NeedStatus(status)]
    except ValueError:
        return str(status)


# --------------------------------------------------------------------------- #
# small render helpers
# --------------------------------------------------------------------------- #
def limit_words(acceptance: Any) -> str:
    """An acceptance condition's limit as a page or a line shows it beside a
    value: `0.5 mm`, a band's `0.2..0.8 mm`, ``""`` with no finite limit."""
    limit = getattr(acceptance, "limit", None)
    if not _finite(limit):
        return ""
    units = str(getattr(acceptance, "units", "") or "")
    comparator = getattr(acceptance, "comparator", None)
    hi = getattr(acceptance, "limit_hi", None)
    if str(getattr(comparator, "value", comparator) or "") == "between" and _finite(hi):
        return f"{_num(limit)}..{_num(hi)} {units}".strip()
    return f"{_num(limit)} {units}".strip()


def _finite(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _num(value: Any) -> str:
    """Render a measured number without trailing-zero noise: 220.0 -> `220`."""
    if isinstance(value, bool):          # bool is an int; check it first
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return str(value)


def _trunc(text: str, limit: int | None) -> str:
    """One line of `text`, cut to `limit` characters; `None` normalises and never
    cuts. Every control character left after the whitespace is collapsed is
    escaped as visible text (`util.printable`): what slipped through (review of
    P2.5a) — a claim statement holding `\x1b[1G\x1b[2K` erased itself on `claim
    physical`'s prompt and showed another claim's words, so a person typed the
    id of a claim they had not read."""
    text = printable(text or "")
    return text if limit is None or len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _cell(text: str) -> str:
    """Make free text safe inside a markdown table cell.

    A claim statement is written by a human and regularly contains a pipe
    ("|V| <= 4.2 V"), which silently splits the row into extra columns and
    shifts every evidence path one cell left. A misaligned evidence column in a
    readiness report is worse than an ugly one.
    """
    text = " ".join((text or "").split())
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _code(text: str) -> str:
    """Inline code span, with backticks stripped so the span cannot be broken."""
    return f"`{(text or '').replace('`', '')}`"


def _plural(n: int, one: str, many: str = "") -> str:
    return one if n == 1 else (many or one + "s")


def _tier_label(tier: Any) -> str:
    """`tier 1 (build)` — the number a user types plus the name they read."""
    try:
        t = Tier(int(tier))
    except (ValueError, TypeError):
        return f"tier {tier}"
    return f"tier {int(t)} ({t.name.lower()})"


def _claim_text(claim: Claim) -> str:
    return _trunc(claim.statement or claim.id, 120)


# --------------------------------------------------------------------------- #
# ledger / registry queries
# --------------------------------------------------------------------------- #
def _compositions(ledger: Ledger, registry: Any, stale: bool,
                  stale_gates: Collection[str] = (),
                  unseen_gates: Collection[str] = (),
                  gate_scores: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Every claim's `claims.Composed` — status AND cause — judged against the
    LIVE registry, not the cache.

    `claims.compositions` accepts the registry as a keyword and the difference
    is not cosmetic: without it, coverage is read from `claim.gates` alone, and
    a claim whose gate arrived with a pack installed after the claim was
    written reads Gap ("nobody can check this — go find a solver") instead of
    Open ("the evaluator is right there, run it"). Those two send an agent in
    opposite directions, and only one of them is true. No `owners`: nothing in
    P2.1 attributes an owner (the signing channel is later in Phase 2), so every
    assumption reads Gap here, as everywhere. `unseen_gates` as for
    `claims.compose`: the words of a Stale claim, never its status.
    """
    return claim_logic.compositions(ledger, registry=registry, stale=stale,
                                    stale_gates=stale_gates, unseen_gates=unseen_gates,
                                    gate_scores=gate_scores)


def _statuses(ledger: Ledger, registry: Any, stale: bool,
              stale_gates: Collection[str] = ()) -> dict[str, ClaimStatus]:
    """`_compositions`' statuses alone, for a reader that needs no cause."""
    return {cid: _norm_status(c.status)
            for cid, c in _compositions(ledger, registry, stale, stale_gates).items()}


def _coverage(ledger: Ledger, registry: Any) -> dict[str, list[str]]:
    """claim id -> gate ids that claim to cover it. The UNION, from `claims`.

    Deliberately `claims.effective_gates` and not `claims.coverage`: the union of
    the claim's cached `gates` list with live registry coverage, which is the
    same rule `claims.statuses` resolves against. There is one definition of
    coverage and it does not live here.

    It used to. This function took the live coverage alone whenever a registry
    was passed, and *dropped* the cached half — so a claim covered by a gate from
    a pack that is not loaded in this process lost that gate from `cover`,
    `_unproven_for` found nothing missing, and the PROVEN row printed with no
    **PARTIAL** caveat. The caveat disappeared in exactly the case it exists for:
    the pack is gone, nobody can run the gate, and the report looked *more*
    certain for it. A view of coverage that gets rosier as gates go missing is
    the failure this file exists to prevent.

    With no registry the union degenerates to the claim's own cached list. A
    report must still render on a machine where the packs are not installed —
    that is precisely the machine where someone is reading it to decide whether
    to trust the build — it just cannot name gates it has never seen.
    """
    return {cid: list(gids or [])
            for cid, gids in claim_logic.effective_gates(ledger, registry).items()}


def _specs(registry: Any) -> list[Any]:
    if registry is None:
        return []
    return list(registry.specs())


def _bases(registry: Any) -> dict[str, str]:
    """`{gate id: basis token}` of every registered evaluator (SPEC 38;
    `gates.basis_of`'s rule): an unregistered gate is absent, and shows none."""
    from .models import BASIS_UNDECLARED
    return {s.id: (getattr(s, "basis", "") or BASIS_UNDECLARED) for s in _specs(registry)}


def _unrun_specs(ledger: Ledger, registry: Any) -> list[Any]:
    """Gates that are registered but have no verdict at all: never run here.

    These are the quiet ones. They do not fail, they do not skip, they do not
    appear in `nopekit check` output at all — they are simply absent, and a
    claim they cover can read PASS on the strength of its *other* gates. Whole
    revisions ship in exactly this shape: a validator exists, is never invoked by
    the sweep, and its absence looks identical to success.
    """
    ran = {v.gate for v in ledger.verdicts}
    return [s for s in _specs(registry) if s.id not in ran]


def _needs(ledger: Ledger, registry: Any) -> list[Need]:
    """The capability gaps to report: what is live, plus what is still parked.

    `claims.find_gaps` is the live truth — MEASURABLE claims that no *registered*
    gate covers — and it already folds in each matching recorded Need, so the
    candidates and the user's "not yet" survive. What it cannot return is a Need
    whose gap is no longer live but whose work is not finished: one parked as
    DEFERRED, one half-way through INSTALLING, one PROPOSED and awaiting a yes.
    Those are appended here.

    SATISFIED and ABANDONED Needs are dropped: a closed gap in an open-gaps
    section is how a reader learns to skim the section.
    """
    live: list[Need] = []
    if registry is not None:
        live = list(claim_logic.find_gaps(ledger, registry))
    else:
        # Without a registry the only coverage visible is what each claim
        # remembers, which is a cached opinion — say so on the record rather
        # than reporting "no gaps" from a position of not having looked.
        for claim in ledger.claims:
            # `==`, not `is`: ClaimKind is a StrEnum, and a Claim built by hand
            # in a CLI path or a test keeps a plain `"measurable"` string that
            # `is` never matches. Identity here would drop that claim out of the
            # gap list entirely — a report that shows fewer open gaps because it
            # failed to recognise a claim is the exact direction of error this
            # file may not make. (`claims._kind` coerces for the same reason.)
            if claim.kind == ClaimKind.MEASURABLE and not claim.gates:
                live.append(Need(
                    id=f"gap-{claim.id}", claim_ids=[claim.id],
                    quantity=claim.acceptance.quantity or claim.statement,
                    note="derived without a registry; installed gates were not consulted",
                ))

    seen = {n.id for n in live}
    seen_claims: set[str] = set()
    for n in live:
        seen_claims.update(n.claim_ids or ())

    parked = {NeedStatus.PROPOSED, NeedStatus.DEFERRED, NeedStatus.INSTALLING}
    for need in ledger.needs:
        if need.id in seen or need.status not in parked:
            continue
        if any(cid in seen_claims for cid in (need.claim_ids or ())):
            continue
        live.append(need)
    return live


def _claim_verdicts(ledger: Ledger, claim: Claim) -> list[Verdict]:
    """Every verdict that speaks to this claim, by id **or tag**.

    Not `Ledger.verdicts_for`, which matches on claim id only. `run_gate` copies
    `claims` onto the verdict straight off the spec, so a pack gate bound to the
    tag "manufacturable" emits verdicts carrying that tag and no claim id at all.
    Matching on id alone silently drops exactly the gates a pack contributed —
    the report would show a claim as PENDING while the evidence that settled it
    sat two lines away in the same ledger.
    """
    return claim_logic.covering_verdicts(claim, ledger.verdicts)


def _ok_verdicts(ledger: Ledger, claim: Claim) -> list[Verdict]:
    """Verdicts that are *proof*: ran, did not crash, passed. See rule 1 above."""
    return [v for v in _claim_verdicts(ledger, claim) if v.ok]


def _unproven_for(claim_id: str, cover: dict[str, list[str]],
                  ledger: Ledger) -> list[tuple[str, str]]:
    """Covering gates that produced no pass that counts, each with its reason,
    led by the fact (`HUMAN["lead"]`): `unrun`, `errored: <exception>`,
    `skipped: <reason>`, `unqualified: <refusal>`, `fail: <detail>`.

    The test is `Verdict.ok` and the spine's mark — ran, passed, did not skip,
    did not error, is not refused — never merely "a verdict exists". Keying off
    existence was a live laundering hole: a claim covered by a cheap analytic
    gate and an expensive solver resolved PASS on the analytic one alone, and
    the gate that would have settled it vanished from the document. Under
    GLOSSARY §3's composition (P2.1) a Checked claim has none of these; a list
    beside a Checked status is a contradiction, never a PARTIAL row (D18).

    What slipped through (P2.0 F-10): a skipped-and-errored verdict's reason
    was its skip reason — a crash in a missing tool's words, on the page.
    """
    by_gate = {v.gate: v for v in ledger.verdicts}
    lead = HUMAN["lead"]
    out: list[tuple[str, str]] = []
    for gid in cover.get(claim_id, []):
        verdict = by_gate.get(gid)
        if verdict is None:
            out.append((gid, lead[ClaimCause.UNRUN]))
        elif getattr(verdict, "unqualified", ""):
            out.append((gid, unqualified_text(verdict.unqualified)))
        elif not verdict.ok:
            body = _verdict_body(verdict)
            head = {"error": lead[ClaimCause.ERRORED], "skipped": lead[ClaimCause.SKIPPED]
                    }.get(verdict.outcome, HUMAN["outcome"]["fail"])
            out.append((gid, f"{head}: {body}" if body else head))
    return out


def _disagreement(ledger: Ledger, claim: Claim, composed: Any,
                  cover: dict[str, list[str]]) -> str:
    """Why a claim the resolver calls `pass` disagrees with its evidence —
    `<gate> <why>; …` — or `""`. Under GLOSSARY §3's composition this never
    happens; when it does, the resolver and the verdicts disagree, and the
    report says so loudly, outside the checked section (P2.1-D18, review): a
    contradiction kept under PROVEN, even marked, is PARTIAL under a new name."""
    if composed.status is ClaimStatus.VERIFIED:
        # A physical or expert-judgment Checked stands on its standing, not on
        # verdicts (critique 2 of the P2.5a design: this check read PASS only,
        # so a resolver that minted VERIFIED over a moved article or beside an
        # unrun evaluator reached JUnit and the page as a clean Checked).
        standing = getattr(claim, "standing", None)
        why = []
        if standing is None:
            why.append("no physical result was judged")
        elif getattr(standing, "state", "") != "current":
            why.append(f"its physical result is {getattr(standing, 'state', '') or 'none'}, "
                       f"not current")
        elif not any(getattr(e, "counts", False) for e in getattr(standing, "entries", ())):
            why.append("no physical result counts")
        why += [f"{gid} {text}" for gid, text in _unproven_for(claim.id, cover, ledger)]
        return "; ".join(why)
    if composed.status is not ClaimStatus.PASS:
        return ""
    unproven = _unproven_for(claim.id, cover, ledger)
    if unproven:
        return "; ".join(f"{gid} {why}" for gid, why in unproven)
    if not _ok_verdicts(ledger, claim):
        return "no verdict recorded"
    return ""


def _ids(claims: Iterable[Claim], limit: int = 4) -> str:
    ids = [c.id for c in claims]
    if len(ids) <= limit:
        return ", ".join(ids)
    return ", ".join(ids[:limit]) + f", +{len(ids) - limit} more"


# --------------------------------------------------------------------------- #
# the verdict sentence
# --------------------------------------------------------------------------- #
def _groups(ledger: Ledger, composed: Mapping[str, Any], chosen: Iterable[Claim]) -> str:
    """`1 failing (C1); 2 gaps (C6, C7); 1 pending build (C5)` — `chosen` grouped
    by status word in severity order, Skipped written `N skipped (k errored)`
    with the errored claims first. One producer for the readiness sentence and
    `check`'s line, so the two cannot disagree about what is unresolved."""
    buckets: dict[str, list[Claim]] = {}
    for claim in in_severity(ledger, composed, chosen):
        buckets.setdefault(words(composed[claim.id].status).key, []).append(claim)
    parts: list[str] = []
    for members in buckets.values():
        status = composed[members[0].id].status
        n = len(members)
        text = f"{n} {word(status, n=n)}"
        errored = sum(1 for c in members if composed[c.id].errored)
        if errored:
            text += f" ({errored} {HUMAN['lead'][ClaimCause.ERRORED]})"
        parts.append(f"{text} ({_ids(members)})")
    return "; ".join(parts)


def readiness(ledger: Ledger, composed: Mapping[str, Any],
              milestone: Any = None) -> dict[str, Any]:
    """What *ready* turns on, as lists of claims (GLOSSARY §4, W3) — for
    ``milestone``, or with none for the project (``critical``, what ``check``
    blocks on): `required`; `unresolved` — required and not Checked, Pending
    build and Assumed included; `missing` — required ids no claim holds (P2.5b);
    `unbound` — the unresolved ones with a physical pass recorded that does not
    count; `ready` — at least one required claim, and none unresolved or
    missing. `claims.unresolved` — THE predicate (P2.5b-D3) — decides; this is
    its fields as the dict every reader took before. `ready` in a JSON summary
    is not this (it keeps "nothing stops check"). What slipped through (review
    of P2.1): an unbound pass read Checked everywhere but here, so *checked*
    meant two things."""
    found = claim_logic.unresolved(ledger, composed, milestone)
    return {"required": list(found.required), "unresolved": list(found.unresolved),
            "unbound": list(found.unbound), "missing": list(found.missing),
            "ready": found.ready}


def _missing_words(missing: Sequence[str]) -> str:
    return HUMAN["readiness"]["missing"].format(n=len(missing), ids=", ".join(missing))


def milestone_line(ledger: Ledger, composed: Mapping[str, Any], milestone: Any) -> str:
    """`print-v1: 3 of 4 required claims checked · 0 stale · 1 failing (C1)` —
    ONE line per milestone, one shape wherever it is printed (critique 20 of the
    P2.5b design): the `export` list, REPORT.md and `export <m>`. The stale
    count always printed (W11: "required claims checked and stale"), the other
    unresolved required claims grouped by word, ids no claim holds last.
    *Ready* is what the line's numbers say — k of n, nothing stale, nothing
    else — and the readiness sentence says the word."""
    name = str(getattr(milestone, "id", "") or "")
    found = claim_logic.unresolved(ledger, composed, milestone)
    said = HUMAN["milestone"]
    if not list(getattr(milestone, "requires", None) or ()):
        return said["nothing"].format(name=name)
    n = len(found.required) + len(found.missing)
    stale = [c for c in found.unresolved if composed[c.id].status is ClaimStatus.STALE]
    rest = [c for c in found.unresolved if composed[c.id].status is not ClaimStatus.STALE]
    tail = ""
    if rest:
        tail += " · " + _groups(ledger, composed, rest)
    if found.missing:
        tail += " · " + _missing_words(found.missing)
    return said["line"].format(
        name=name, k=len(found.required) - len(found.unresolved), n=n,
        claims=_plural(n, "claim"), checked=word(ClaimStatus.PASS), s=len(stale),
        stale=word(ClaimStatus.STALE, n=len(stale)),
        stale_ids=f" ({_ids(stale)})" if stale else "", rest=tail)


def _hardware_clause(ledger: Ledger, composed: Mapping[str, Any], *,
                     register: str = "cli") -> list[str]:
    """The readiness sentence's hardware clause (W13), in EVERY branch, ready
    included: `Pending build: N claims need an article (ids)` when any does —
    naming apart those with a pass that does not count — then one `Rebuild
    article <a12> (ids): <moved>.` per article the rebuild prediction names
    (`claims.rebuild`, the producer `### Articles to rebuild` reads), then
    `Checked on an article: N (ids).` or `No claim is checked on any article.`
    What slipped through before P2.5b: the sentence named what waited for an
    article and said nothing of what had been tested on one, or of the prints
    a design change had made obsolete — they were a heading below. *Rejected:*
    dropping the clause where no physical claim exists (that design is the one
    most easily read as built); "It is unverified in physical hardware"
    (GLOSSARY §9: *unverified* is Pending build's Never-say).

    ``register="site"`` (follow-up after phase 3b): the same three clauses,
    from the same lists, in ``HUMAN["site"]["readiness"]``'s words: a built
    part where the CLI says an article. What slipped through: phase 5 left
    this clause shared, since it passed the style scan, and the page said "1
    claim needs an article" to a reader who had never met the word."""
    status_of = {cid: c.status for cid, c in composed.items()}
    site = register == "site"
    said = HUMAN["site"]["readiness"] if site else HUMAN["readiness"]
    parts: list[str] = []
    pending = [c for c in ledger.claims if status_of.get(c.id) is ClaimStatus.UNVERIFIED]
    if pending:
        recorded = [c for c in pending if composed[c.id].cause is ClaimCause.PHYSICAL_PASS]
        if site:
            text = said["pending"].format(Pending=words(ClaimStatus.UNVERIFIED).term,
                                          n=len(pending), claims=_plural(len(pending), "claim"),
                                          need=_plural(len(pending), "needs", "need"),
                                          ids=_ids(pending))
        else:
            text = (f"{words(ClaimStatus.UNVERIFIED).term}: {len(pending)}"
                    f" {_plural(len(pending), 'claim')}"
                    f" {_plural(len(pending), 'needs', 'need')} an article ({_ids(pending)})")
        if recorded:
            text += "; " + HUMAN["physical"]["unbound"].format(
                ids=_ids(recorded), has=_plural(len(recorded), "has", "have"))
        parts.append(text + ".")
    for found in claim_logic.rebuild(ledger):
        parts.append(site_rebuild_text(found) if site else said["rebuild"].format(
            article=article12(found.article), claims=", ".join(found.claims),
            moves=verdict_logic._stale_text(found.moved) if found.moved
            else "the design moved"))
    on_article = [c for c in ledger.claims if c.id in composed
                  and composed[c.id].cause is ClaimCause.ON_ARTICLE]
    parts.append(said["on_article"].format(Checked=words(ClaimStatus.PASS).term,
                                           n=len(on_article), ids=_ids(on_article))
                 if on_article else said["none_on_article"].format(
                     checked=word(ClaimStatus.PASS)))
    return parts


def site_rebuild_text(found: Any) -> str:
    """One part to build again, in the site's words (`claims.rebuild`'s row):
    the readiness sentence's clause and next steps' row both say this, so the
    page never names one part two ways."""
    said = HUMAN["site"]
    values = {"article": article12(found.article), "claims": ", ".join(found.claims)}
    if found.moved:
        return said["rebuild"].format(moves=verdict_logic._stale_text(found.moved), **values)
    return said["rebuild_bare"].format(**values)


def limits_line(ledger: Ledger, register: str = "cli") -> str:
    """The limits line (M18.1; METHOD rule 9: "Say so, in the report, every
    time"): what a checked claim does not mean, and that nothing outside the
    claims was evaluated — REPORT.md's paragraph and `export`'s line, verbatim
    on both (critique 10 of the P2.5b design: `/ready` must carry it too).
    ``register="site"``: the same facts in the site's words (SPEC 34), the
    page's only "Checked does not mean true"."""
    n = len(ledger.claims)
    table = HUMAN["site"]["readiness"] if register == "site" else HUMAN["readiness"]
    return table["limits"].format(Checked=words(ClaimStatus.PASS).term, n=n,
                                  claims=_plural(n, "claim"))


def latency_words(claim: Claim, exports: Iterable[Any]) -> str:
    """A physical claim's latency in words (W3): `measured 26 h on article
    <a12> (expected 1 day)`, `expected 1 day (declared)`, or that none is
    declared (`claims.latency`)."""
    found = claim_logic.latency(claim, exports)
    said = HUMAN["latency"]
    declared = getattr(claim, "expected_latency", None) or {}
    declared_text = ""
    if isinstance(declared, Mapping) and declared.get("units"):
        value = declared.get("value")
        units = str(declared.get("units"))
        plural = units in ("day", "week", "year") and value != 1
        declared_text = f"{_num(value)} {units}{'s' if plural else ''}"
    if found.source == "measured":
        measured = _span(found.seconds)
        if declared_text:
            return said["measured"].format(measured=measured, article=found.article[:12],
                                           declared=declared_text)
        return said["measured_bare"].format(measured=measured, article=found.article[:12])
    if found.source == "declared":
        return said["declared"].format(declared=declared_text)
    return said["none"]


def _span(seconds: Any) -> str:
    """A measured span as a person reads it: minutes under an hour, hours under
    two days, days past that — rounded, the way a print log says it. Why these
    cuts: an hour is where "N min" stops reading at a glance; two days, so a
    print-and-test that took 26 h reads "26 h" (a day and a bit, said exactly)
    rather than "1 day", and anything a week or a winter long reads in days.
    *Rejected:* seconds (no person reads 93600 s); one unit per declared
    `expected_latency` unit (a measured span would change its unit when the
    declaration did); cutting at one day (26 h would read "1 day", 31 h too)."""
    value = float(seconds or 0.0)
    if value < 3600:
        return f"{round(value / 60)} min"
    if value < 2 * 86400:
        return f"{round(value / 3600)} h"
    days = round(value / 86400)
    return f"{days} {_plural(days, 'day')}"


def not_ready_line(ledger: Ledger, composed: Mapping[str, Any]) -> str:
    """`check`'s line when nothing blocks it: `ready: …` only when *ready* holds
    (GLOSSARY §4), otherwise what stands between the project and it. What it
    replaced said `ready: no critical claim is blocking` while a claim waited
    for an article — GLOSSARY's *clean bill of health*."""
    found = readiness(ledger, composed)
    checked = word(ClaimStatus.PASS)
    if found["ready"]:
        return f"ready: every required claim is {checked}"
    if not found["required"]:
        return (f"nothing stops this check run — no claim is required, so nothing is "
                f"ready (listed in `nopekit report`)")
    n = len(found["unresolved"])
    return (f"nothing stops this check run — {n} required "
            f"{_plural(n, 'claim')} {_plural(n, 'is', 'are')} unresolved: "
            f"{_groups(ledger, composed, found['unresolved'])} "
            f"(listed in `nopekit report`)")


def _verdict_sentence(ledger: Ledger, composed: Mapping[str, Any], registry: Any,
                      *, stale: bool, markdown: bool, milestone: Any = None,
                      boundary: bool = False, register: str = "cli") -> str:
    """The readiness sentence, then what stays true whatever it says. Bad news
    first, always.

    This function is the whole point of the report, so it is worth being explicit
    about the ordering rule it encodes: an unresolved required claim outranks any
    amount of good news. The moment a verdict is allowed to open with "8 of 9
    claims pass" while one required claim has no evaluator at all, the reader
    has been told the project is nearly done, and the one sentence that mattered
    is now a footnote.

    *Ready* only when every required claim reads Checked on the current inputs
    (GLOSSARY §4; `readiness`); otherwise `NOT ready`, with every unresolved
    required claim listed by its word — Pending build and Assumed included,
    because both are unresolved (GLOSSARY §3). What slipped through: the
    sentence said "clears every critical gate that is installed" while a claim
    waited for an article, and grouped only the blocking statuses under
    "unsettled", so a reader counted what was left wrong.

    The hardware sentence follows in EVERY branch, ready included — `Pending
    build: N claims need an article`, naming apart those with a pass recorded
    that no article binds — because that clause is what separates a design that
    clears its evaluators from a working thing (W13, GLOSSARY §9). What slipped
    through the P2.1 design (review): it folded the clause into the not-ready
    groups, so a ready project with a not-required physical claim said nothing
    about hardware. From P2.5b the clause also names each article the rebuild
    prediction names and what is checked on an article (`_hardware_clause`),
    in every branch, the no-claims one too.

    ``boundary`` (review of P2.5b): the sentence is the boundary's — `export`
    over its re-run, the package it writes — and says *ready* plainly. Every
    other caller reads the verdict cache, which the inner loop never re-executes
    and a hand can forge, so its *ready* (the project's or a milestone's) is
    "as last evaluated", said in the sentence (invariant 12). The default is the
    cache's: a new reader that forgets the flag says less, never more.

    ``milestone`` (P2.5b-D18): the same sentence for one spend — `<rev> is
    ready for <m>: …` / `<rev> is NOT ready for <m>: k of n required claims …`,
    from the one predicate (`claims.unresolved` with the milestone), an id no
    claim holds named among them; the hardware clause after it as for the
    project. One renderer: REPORT.md's milestone variant, the package's
    REPORT.md and `export`'s line all call this. *Rejected:* a second sentence
    builder for milestones (two answers to "is it ready").

    Every branch that is not ready SAYS so, the never-evaluated one included,
    and the claims not required are grouped by word as the required ones are,
    a crash counted apart. What slipped through (review of P2.1): a project
    with one typed physical pass and no verdict read "has never been evaluated
    … Nothing below is checked … 1 claim is checked on an article" — no NOT
    ready, and a contradiction in one sentence; and a crash on a claim not
    required was "unresolved", its errored said only on the count line.

    ``register="site"`` (architecture phase 5, SPEC 34): the same branches,
    the same predicate and the same groups, each branch's words from
    ``HUMAN["site"]["readiness"]`` in ASD-STE100, never markdown. The CLI
    branch's bytes are untouched (its transcript and shapes are pinned).
    *Rejected:* a second sentence builder for the page (two answers to "is it
    ready").
    """
    if register == "site":
        return _site_sentence(ledger, composed, registry, milestone=milestone,
                              boundary=boundary)
    rev = ledger.meta.revision or "this revision"
    bold = (lambda s: f"**{s}**") if markdown else (lambda s: s)
    total = len(ledger.claims)
    checked = word(ClaimStatus.PASS)

    if total == 0:
        return bold(f"{rev} has no claims recorded, so nothing has been evaluated.") + \
            " A project with no claims is not ready — start with one: write" \
            " `claims/C1.json`, a statement and an acceptance. " + \
            " ".join(_hardware_clause(ledger, composed))

    if milestone is not None:
        return " ".join([_milestone_sentence(ledger, composed, milestone, rev, bold,
                                             boundary=boundary),
                         *_hardware_clause(ledger, composed)])

    found = readiness(ledger, composed)
    status_of = {cid: c.status for cid, c in composed.items()}
    # Checked on an article counts as Checked (review of P2.5a: the tally read
    # PASS alone, so "3 of 7 claims are checked" sat above "7 claims · 4
    # checked" and a report listing C5 under the checked section).
    n_checked = sum(1 for s in status_of.values()
                    if s in (ClaimStatus.PASS, ClaimStatus.VERIFIED))
    tally = (f"{n_checked} of {total} {_plural(total, 'claim')} "
             f"{_plural(n_checked, 'is', 'are')} {checked} against the current inputs.")

    parts: list[str] = []
    # NB: "never evaluated" keys off whether any VERDICT exists, not off run
    # metadata. The sweep record this used to consult was bookkeeping a caller
    # could legitimately not have written; verdicts are the evidence.
    # A gate with nothing recorded reads "not yet qualified" from P2.3 — a
    # verdict the resolver words, of no run (`verdicts.never_run`): it is not an
    # evaluation, and a project whose only verdicts are those has never been
    # evaluated. What slipped through the first cut: the branch went dead.
    if not [v for v in ledger.verdicts if not verdict_logic.never_run(v)]:
        verdict = (f"{rev} has never been evaluated" if found["ready"]
                   else f"{rev} is NOT ready and has never been evaluated")
        parts.append(bold(f"{verdict}: no verdict of any kind is"
                          f" recorded against its {total} {_plural(total, 'claim')}."))
        parts.append(f"Nothing below is {checked}, because no evaluator has run —"
                     f" `nopekit check --tier 0` is the first step.")
    elif not found["required"]:
        parts.append(bold(f"{rev} is NOT ready: none of its {total}"
                          f" {_plural(total, 'claim')} is required."))
        parts.append(tally)
    elif found["unresolved"]:
        n, req = len(found["unresolved"]), len(found["required"])
        parts.append(bold(
            f"{rev} is NOT ready: {n} of {req} required {_plural(req, 'claim')}"
            f" {_plural(n, 'is', 'are')} unresolved —"
            f" {_groups(ledger, composed, found['unresolved'])}."))
        parts.append(tally)
    else:
        parts.append(bold(HUMAN["readiness"]["ready_last"].format(rev=rev, checked=checked)))

    other = [c for c in ledger.claims if not c.critical
             and status_of.get(c.id) not in (ClaimStatus.PASS, ClaimStatus.VERIFIED)]
    if other:
        parts.append(f"{len(other)} {_plural(len(other), 'claim')} not required"
                     f" {_plural(len(other), 'is', 'are')} unresolved —"
                     f" {_groups(ledger, composed, other)}.")

    unrun = _unrun_specs(ledger, registry)
    if unrun and ledger.verdicts:
        parts.append(f"{len(unrun)} registered {_plural(len(unrun), 'gate')}"
                     f" {_plural(len(unrun), 'is', 'are')}"
                     f" {HUMAN['lead'][ClaimCause.UNRUN]}.")

    parts += _hardware_clause(ledger, composed)
    return " ".join(parts)


def _first_sentence(template: str) -> str:
    """A branch template's first sentence, cut in the TEMPLATE before it is
    formatted, so a revision named ``v0.2`` or ``rev. 3`` never moves the cut."""
    head, dot, _rest = template.partition(". ")
    return head + "." if dot else template


def site_headline(ledger: Ledger, composed: Mapping[str, Any]) -> str:
    """The readiness sentence's first sentence on the page — `v0.2 is NOT
    ready.`, `v0.2 is ready, as last evaluated.` — from the one builder
    (`_site_sentence`'s branch, its template cut by `_first_sentence`), so the
    marketing page's large line is never a second answer to "is it ready".
    *Rejected:* splitting the baked sentence at its first ". " (a revision with
    a dot in it moves the cut); a headline table of its own (two producers)."""
    return _site_sentence(ledger, composed, None, headline=True)


def _site_sentence(ledger: Ledger, composed: Mapping[str, Any], registry: Any, *,
                   milestone: Any = None, boundary: bool = False,
                   headline: bool = False) -> str:
    """`_verdict_sentence`'s site register: branch for branch the CLI's, from
    the same `readiness`, `_groups`, `_unrun_specs` and `_hardware_clause`,
    worded by ``HUMAN["site"]["readiness"]``. ``headline`` returns only the
    first sentence of the project's branch (`site_headline`); no other part is
    built, so ``registry`` is not read."""
    said = HUMAN["site"]["readiness"]
    rev = ledger.meta.revision or "this revision"
    total = len(ledger.claims)
    checked = word(ClaimStatus.PASS)
    if total == 0:
        if headline:
            return _first_sentence(said["no_claims"]).format(rev=rev)
        return " ".join([said["no_claims"].format(rev=rev),
                         *_hardware_clause(ledger, composed, register="site")])
    if milestone is not None and not headline:
        return " ".join([_milestone_sentence(ledger, composed, milestone, rev, lambda t: t,
                                             boundary=boundary, register="site"),
                         *_hardware_clause(ledger, composed, register="site")])
    found = readiness(ledger, composed)
    status_of = {cid: c.status for cid, c in composed.items()}
    n_checked = sum(1 for st in status_of.values()
                    if st in (ClaimStatus.PASS, ClaimStatus.VERIFIED))
    tally = said["tally"].format(k=n_checked, n=total, claims=_plural(total, "claim"),
                                 is_=_plural(n_checked, "is", "are"), checked=checked)
    if not [v for v in ledger.verdicts if not verdict_logic.never_run(v)]:
        key = "never_ready" if found["ready"] else "never"
    elif not found["required"]:
        key = "none_required"
    elif found["unresolved"]:
        key = "not_ready"
    else:
        key = "ready_last"
    if headline:
        return _first_sentence(said[key]).format(rev=rev)
    parts: list[str] = []
    if key in ("never_ready", "never"):
        parts.append(said[key].format(rev=rev, n=total, claims=_plural(total, "claim")))
    elif key == "none_required":
        parts.append(said["none_required"].format(rev=rev, n=total,
                                                  claims=_plural(total, "claim")))
        parts.append(tally)
    elif key == "not_ready":
        n, req = len(found["unresolved"]), len(found["required"])
        parts.append(said["not_ready"].format(
            rev=rev, k=n, req=req, claims=_plural(req, "claim"), is_=_plural(n, "is", "are"),
            groups=_groups(ledger, composed, found["unresolved"])))
        parts.append(tally)
    else:
        parts.append(said["ready_last"].format(rev=rev, checked=checked))
    other = [c for c in ledger.claims if not c.critical
             and status_of.get(c.id) not in (ClaimStatus.PASS, ClaimStatus.VERIFIED)]
    if other:
        parts.append(said["other"].format(n=len(other), claims=_plural(len(other), "claim"),
                                          is_=_plural(len(other), "is", "are"),
                                          groups=_groups(ledger, composed, other)))
    unrun = _unrun_specs(ledger, registry)
    if unrun and ledger.verdicts:
        parts.append(said["unrun"].format(n=len(unrun),
                                          evaluators=_plural(len(unrun), "evaluator")))
    parts += _hardware_clause(ledger, composed, register="site")
    return " ".join(parts)


def _milestone_sentence(ledger: Ledger, composed: Mapping[str, Any], milestone: Any,
                        rev: str, bold: Callable[[str], str], *,
                        boundary: bool = False, register: str = "cli") -> str:
    """The milestone variant's head (P2.5b §2.4), from `claims.unresolved` —
    the boundary's words plainly, a cache reader's as last evaluated.
    ``register="site"``: the site's words for the same branches."""
    said = HUMAN["site"]["readiness"] if register == "site" else HUMAN["readiness"]

    name = str(getattr(milestone, "id", "") or "")
    if not list(getattr(milestone, "requires", None) or ()):
        return bold(said["requires_nothing"].format(rev=rev, m=name))
    found = claim_logic.unresolved(ledger, composed, milestone)
    tail = "" if boundary else "_last"
    if found.ready:
        return bold(said["ready_for" + tail].format(rev=rev, m=name,
                                                    checked=word(ClaimStatus.PASS)))
    n = len(found.required) + len(found.missing)
    k = len(found.unresolved) + len(found.missing)
    groups = "; ".join(part for part in (
        _groups(ledger, composed, found.unresolved) if found.unresolved else "",
        _missing_words(found.missing) if found.missing else "") if part)
    return bold(said["not_ready_for" + tail].format(rev=rev, m=name, k=k, n=n,
                                                    claims=_plural(n, "claim"),
                                                    is_=_plural(k, "is", "are"),
                                                    groups=groups))



from ._report_render import (  # noqa: E402, F401
    JUNIT_DEFAULT,
    OPAQUE_CONTROL_REASON,
    RATIONALE_UNKNOWN,
    _FAILING_SECTION,
    _JUNIT_SUITES,
    _LAUNCHERS,
    _REPRODUCE_COLUMN,
    _SELFTEST_SUFFIX,
    _XML_ILLEGAL,
    __all__,
    _bullet_rank,
    _claim_case,
    _code_files,
    _commented,
    _int_or,
    _junit_gate_case,
    _junit_measured,
    _junit_outcome,
    _junit_red,
    _junit_serialise,
    _junit_tally,
    _junit_time,
    _physical_test,
    _proven_physical,
    _rationale_unknown,
    _record_line,
    _section_amber,
    _section_assumed,
    _section_failing,
    _section_gaps,
    _section_pending_build,
    _section_proven,
    _section_reproduce,
    _stale_suffix,
    _terminal_reason,
    _tier_flag,
    _with_gates,
    _xml_properties,
    _xml_sub,
    _xml_text,
    junit_safe,
    render_junit,
    render_markdown,
    render_selftest_junit,
    render_terminal,
    unseen_qualification,
    unseen_words,
    write_report,
)

