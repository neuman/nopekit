# SPDX-License-Identifier: Apache-2.0
"""Report vocabulary table (HUMAN, StatusWords, SECTION_PROVEN, limits)."""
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


# --------------------------------------------------------------------------- #
# vocabulary: `HUMAN`, the one table every human word for a status comes from
# --------------------------------------------------------------------------- #
class StatusWords(NamedTuple):
    """One GLOSSARY §3 row, as every channel speaks it.

    ``key`` — the JSON token (``claims.STATUS_KEY``, GLOSSARY §8's rename-pass
    value); ``word`` — prose, counts and JSON ``word`` ("pending build");
    ``term`` — headings and page chips ("Pending build"); ``plural`` — a count
    above one ("gaps"); ``tag`` — the five-wide terminal tag; ``hint`` — what it
    means, one line (the page's chip title); ``rank`` — its place in
    `claims.SEVERITY_ORDER`, most urgent first, read from there (a rank is not
    a word; the one order and its rejected alternatives live beside it)."""

    key: str
    word: str
    term: str
    plural: str
    tag: str
    hint: str
    rank: int


def _status_row(status: ClaimStatus, word: str, term: str, plural: str, tag: str,
                hint: str) -> StatusWords:
    key = claim_logic.STATUS_KEY[status]
    return StatusWords(key, word, term, plural, tag, hint,
                       claim_logic.SEVERITY_ORDER.index(key))


# Each row is GLOSSARY §3's, typed here — the glossary is a development document
# the release bundle strips, so the words reach a user only through this table.
# (`P2.1-Dn`, here and below: the decision rows of `docs/plan/phase-2.md`, "P2.1's
# decision rows", each with what was rejected.)
#
# Tags are five wide, one per status (P2.1-D14): `ok   ` Checked, `FAIL `
# Failing, `STALE`, `assum` Assumed, `build` Pending build, `gap  ` Gap, `skip `
# Skipped and `SKIP ` a crash's Skipped, `open ` Open. Five, because every grep
# and P2.0's invariant parsers key on `\[.{5}\]`; the loud ones — upper case —
# are exactly Failing, errored and Stale, the tone `test_louder.tone_of` reads.
# *Rejected:* full-term tags (`[pending build]`: P2.0's parsers would need an
# R-6 edit to pass, so they wait for the taste batch, where the change is this
# table plus the parsers); `REFUT`, `phys `, `unrun` and `ok-hw` (each a GLOSSARY
# §3 Never-say, or the evaluator's word put on a claim); `[ERR  ]` on a claim
# row (an outcome's tag on a status row); `skip!` (loudness by punctuation, which
# no tone reader sees); `chkd ` and `check` for Checked (an abbreviation nobody
# says, and the verb `nopekit check`).
#
# From P2.3 Checked's hint says *qualified*: a pass counts only from an
# evaluator qualified at its version — known-good pass, known-bad fail, and for
# an evaluator not from a bundled pack every conclusive mutation a fail — so
# the word is now what Table 1 says Checked rests on. Until P2.3 it never said
# so: a known-bad-shown evaluator still counted, and saying it would have been
# the overclaim the P2.1 design rejected. It still never says "built from
# them": no article binds a physical pass yet (critique: the hint reaches the
# page's chip title).
#
# P2.4 widened four hints with the facts the composition gained (critique 11 of
# its design: "every evaluator qualified and passed" no longer implied Checked):
# a value compared with the claim's acceptance condition must meet it, and a
# pass counts only inside its evaluator's operating context.
_CHECKED = _status_row(
    ClaimStatus.PASS, "checked", "Checked", "checked", "ok   ",
    "every evaluator is qualified and passed on the current inputs, inside its operating "
    "context, and every value compared with the acceptance condition meets it — checked "
    "does not mean true")
_FAILING = _status_row(
    ClaimStatus.FAIL, "failing", "Failing", "failing", "FAIL ",
    "an evaluator failed the current design, a physical result failed, or an "
    "evaluator's value does not meet the claim's acceptance condition")
_STALE = _status_row(
    ClaimStatus.STALE, "stale", "Stale", "stale", "STALE",
    "a pass whose read set has changed since, or whose prerequisite is invalidated or "
    "unrun: nothing is checked now")
_ASSUMED = _status_row(
    ClaimStatus.ASSERTED, "assumed", "Assumed", "assumed", "assum",
    "accepted provisionally, with a reason and an owner — an assumption, or a claim carried "
    "outside an evaluator's operating context — unresolved")
_PENDING_BUILD = _status_row(
    ClaimStatus.UNVERIFIED, "pending build", "Pending build", "pending build", "build",
    "waits on an article: no physical result yet, or a pass no article binds to the "
    "current inputs")
_GAP = _status_row(
    ClaimStatus.UNCLAIMED, "gap", "Gap", "gaps", "gap  ",
    "no evaluator, none qualified, one unqualified, or one outside its operating context; "
    "or an assumption nobody owns")
# Skipped's hint and the skipped chip name all three causes of a skip (S-54):
# "skipped" had come to mean "install a tool" everywhere — the hints, and the
# skill's "install the tool, and re-run" — while packs skip themselves for a
# missing PARAMETER and, from P2.2, an evaluator is skipped behind a
# prerequisite that failed, where installing changes nothing.
_SKIPPED = _status_row(
    ClaimStatus.BLOCKED, "skipped", "Skipped", "skipped", "skip ",
    "an evaluator skipped — its tool is missing here, it skipped itself on its input, or "
    "a prerequisite is not established — and none failed: no usable verdict")
_OPEN = _status_row(
    ClaimStatus.PENDING, "open", "Open", "open", "open ",
    "an evaluator of the claim is unrun on the current inputs")
#: Skipped by a crash: the same status, louder (PLAN-v0.14 §1.5) — Failing's
#: tone in its tag, above every skipped row in its rank.
_SKIPPED_ERRORED = _SKIPPED._replace(
    tag="SKIP ", rank=claim_logic.SEVERITY_ORDER.index("errored"),
    hint="an evaluator errored: it crashed, so nothing was evaluated, and the evaluator "
         "itself is broken")

#: The site's words (architecture phase 5, SPEC 34 and 35): every string the
#: front page (`page.json`, `map.json`) bakes that is not record text, in
#: ASD-STE100 — short sentences, one word for one thing, present tense, the
#: imperative for an instruction, no contraction, no em-dash aside, no "not X
#: but Y", no question. CLI output and REPORT.md keep the glossary's register
#: (`HUMAN`'s other keys); the readiness sentence has one builder with two
#: registers (`_verdict_sentence(..., register="site")`), so the page and the
#: terminal never give two answers to "is it ready". `test_style` scans every
#: string here, formatted with sample values. *Rejected:* rewriting the CLI's
#: strings to STE (its transcript and shapes are pinned byte for byte, and the
#: glossary is that channel's rule); a second sentence builder for the page.
#:
#: The page is for a newcomer, so it says no word the paper or the code made
#: (follow-up after phase 3b): a built part where the CLI says an article
#: (GLOSSARY §1 forbids *real part* and *built object*, not this), "showed that
#: it can fail" for qualified, "does not count" for an unqualified evaluator's
#: outcome, "the current design" for the current inputs (the page's hints
#: already said it), "the results" for the verdict cache. What slipped
#: through: the page read "Pending build: 1 claim needs an article (C5). No
#: claim is checked on any article." — the CLI's hardware clause, which phase 5
#: let through because it passed the style scan — and "This test on the real
#: part", an article's Never-say. `test_style.TheSiteSaysABuiltPart` fails on
#: "article" in any string here, in what the build bakes, or in the template.
_SITE_WORDS: Mapping[str, Any] = MappingProxyType({
    "generated": "nopekit site build wrote this file from the records, the results in "
                 ".nopekit/verdicts/ and site/content/. It is not a source. Change those, "
                 "then build again.",
    "other_board": "Other",
    "all_board": "Claims",
    "other_zone": "Other choices",
    "all_zone": "Choices",
    "no_representation": "Add a model3d view to show the design here. An image view or a "
                         "diagram view also works.",
    "value": "{measured} {units} against a limit of {limit}",
    "value_bare": "{measured} {units}",
    "margin_inside": ", {pct} inside the limit",
    "margin_past": ", {pct} past the limit",
    "margin_at": ", at the limit",
    "chart_margin": MappingProxyType({"inside": "{delta} inside the limit",
                                      "past": "{delta} past the limit"}),
    # One producer for a part to build again (`site_rebuild_text`): the
    # readiness sentence's clause and next steps' row say it alike.
    "rebuild": "Part {article} is from an earlier design. Build a new part for {claims}. "
               "These values changed: {moves}.",
    "rebuild_bare": "Part {article} is from an earlier design. Build a new part for "
                    "{claims}.",
    "ready_word": "ready",
    "not_ready_word": "not ready",
    # The readiness sentence in the site's register: one key per branch of
    # `_verdict_sentence`, mirrored one for one.
    "readiness": MappingProxyType({
        "no_claims": "{rev} has no claims, so nothing is evaluated. A project with no claims "
                     "is not ready. Write claims/C1.json with a statement and an acceptance "
                     "condition to start.",
        "never": "{rev} is NOT ready. No evaluator ran on its {n} {claims}. Run nopekit "
                 "check --tier 0 to start.",
        "never_ready": "{rev} is ready, as last evaluated. No evaluator ran on its {n} "
                       "{claims}.",
        "none_required": "{rev} is NOT ready. None of its {n} {claims} is required.",
        "not_ready": "{rev} is NOT ready. {k} of {req} required {claims} {is_} unresolved: "
                     "{groups}.",
        "tally": "{k} of {n} {claims} {is_} {checked} on the current design.",
        "ready_last": "{rev} is ready, as last evaluated. Every required claim is {checked} "
                      "on the current design.",
        "other": "{n} {claims} that {is_} not required {is_} unresolved: {groups}.",
        "unrun": "{n} {evaluators} did not run.",
        "ready_for": "{rev} is ready for {m}. Every claim that {m} requires is {checked} "
                     "on the current design.",
        "not_ready_for": "{rev} is NOT ready for {m}. {k} of {n} required {claims} {is_} "
                         "unresolved: {groups}.",
        "ready_for_last": "{rev} is ready for {m}, as last evaluated. Every claim that {m} "
                          "requires is {checked} on the current design.",
        "not_ready_for_last": "{rev} is NOT ready for {m}, as last evaluated. {k} of {n} "
                              "required {claims} {is_} unresolved: {groups}.",
        "requires_nothing": "{rev} is NOT ready for {m}. {m} requires no claim. Add the "
                            "claims that it needs to milestones/{m}.json.",
        # The hardware clause (`_hardware_clause(register="site")`), in every
        # branch as the CLI's: the parts to build again are `rebuild` above.
        "pending": "{Pending}: {n} {claims} {need} a test on a built part ({ids})",
        "on_article": "{Checked} on a built part: {n} ({ids}).",
        "none_on_article": "No claim is {checked} on any built part.",
        # "the {n} {claims} on this page", never "these {n}": "these 1 claim"
        # (review of P2, the one-claim demo project).
        "limits": "{Checked} does not mean true. Its evaluators have shown that they can "
                  "fail. They have not shown that they are correct or sufficient. Nothing "
                  "outside the {n} {claims} on this page is evaluated.",
    }),
    # Each status token's hint on the page. The checked hint does not say
    # "does not mean true": the page says that once, in `verdict.limits`.
    "hint": MappingProxyType({
        "checked": "Every evaluator showed that it can fail, and each one passed on the "
                   "current design.",
        "failing": "An evaluator or a test on a built part failed the current design.",
        "errored": "An evaluator stopped with an error. A crash settles nothing.",
        # Every cause of a skip (S-54), as the CLI's hint says them. What slipped
        # through (P8, the motorbike demo): a claim skipped behind a guard that
        # FAILED carried "A tool that it needs is missing." on its chip.
        "skipped": "An evaluator did not run. A tool or a value that it needs is missing, "
                   "or an evaluator that it needs first did not pass.",
        "gap": "Nothing can settle this claim yet.",
        "open": "An evaluator can settle this claim. It did not run on the current design.",
        # Both of Stale's evaluator causes (issue #15, D1): a moved design, or
        # an evaluator nopekit cannot see into. What slipped through: the hint
        # said "The design changed" beside a solver's result on an untouched
        # design.
        "stale": "The design changed after the result, or nopekit cannot see if the result "
                 "is current.",
        "pending_build": "Only a test on a built part can settle this claim.",
        "assumed": "A person accepts this claim for now.",
    }),
    # One sentence per ClaimCause: why a claim reads what it reads.
    "cause": MappingProxyType({
        "failed": "An evaluator failed the current design.",
        "physical-fail": "A test on a built part failed.",
        "errored": "An evaluator stopped with an error. A crash settles nothing.",
        "prerequisite-errored": "An evaluator that this claim needs first stopped with an "
                                "error.",
        "skipped": "An evaluator did not run because a tool that it needs is missing.",
        "prerequisite": "An evaluator that this claim needs first did not pass, so the next "
                        "evaluator did not run.",
        "unqualified": "An evaluator did not show that it can fail, so its result does not "
                       "count.",
        "no-evaluator": "No evaluator checks this claim yet.",
        "no-owner": "This assumption has no owner.",
        "owner-unattributed": "The owner of this assumption did not record it in their own "
                              "shell.",
        "no-reason": "This assumption has no reason.",
        "unrun": "An evaluator did not run on the current design.",
        "invalidated": "The design changed after the result.",
        # Issue #15, D1: a solver's own reads happen in a program that
        # nopekit does not watch, so between check runs nothing can say that
        # its result is current. *Rejected:* "The design changed" (false: it
        # did not); "is not current" (nopekit does not know that either).
        "unseen": "An evaluator reads inputs that nopekit cannot see. Only a check run can "
                  "show that its result is current.",
        # Not a cause of its own: Failing `failed`, when the failing evaluator
        # is unseen (`page.bake_page`). What slipped through (review of D1):
        # "An evaluator failed the current design." sat over the row that said
        # nopekit cannot show that the same result is current.
        "failed_unseen": "An evaluator failed the design in the last check run. It reads "
                         "inputs that nopekit cannot see, and a fail counts until a check "
                         "run passes it.",
        "no-article": "No test on a built part is recorded.",
        "owned": "Its owner accepts this assumption for now.",
        "physical-pass": "A pass is recorded. It does not count for the current design.",
        "checked": "Every evaluator showed that it can fail, and each one passed on the "
                   "current design.",
        "acceptance": "An evaluator passed. Its value does not meet the acceptance "
                      "condition.",
        "outside-context": "The design is outside the range that the evaluator was tested "
                           "on.",
        "fallback": "The design is outside the range of the evaluator. A person accepts the "
                    "claim for now.",
        "contradiction": "A test on a built part failed a claim that an evaluator passed.",
        "judged-fail": "An expert judged that the claim fails.",
        "no-authority": "The claim names no expert to judge it.",
        "authority-unattributed": "The expert did not record the judgment in their own "
                                  "shell.",
        "article-moved": "The design changed after the test on the built part.",
        "claim-moved": "The claim changed after its test or its judgment.",
        "judgment-moved": "The design changed after the expert judgment.",
        "article-unjudged": "The model does not load, so the test cannot be compared with "
                            "the design.",
        "awaiting-judgment": "The claim waits for the judgment of its expert.",
        "on-article": "A test on a part built from the current design passed.",
        "judged": "The expert judged that the claim holds.",
        "low-score": "The evaluator passed. Its score is below the project trust bar.",
        "provisional": "The evaluator passed below the trust bar. A person accepts it for now.",
    }),
    # What settles each cause: STE text and the commands (`page.settle`).
    "settle": MappingProxyType({
        "fix": "Change the design until {id} passes. Then run the check again.",
        "built_fail": "A test on a built part failed {id}. Change the design, build a new "
                      "part and test it again.",
        "crash": "An evaluator stopped with an error. Repair it, then run the check again.",
        "tool": "A tool that an evaluator needs is missing. Install it, then run the check "
                "again.",
        # A skip behind a prerequisite (`page.settle`): the root, never the
        # missing tool. What slipped through (P8, the motorbike demo): C1,
        # skipped because the mesh ladder of C7 FAILED, read "A tool that an
        # evaluator needs is missing. Install it" beside `nopekit doctor`, and
        # installing changes nothing when a guard failed. {first} is the claim
        # the root covers, or the root itself when it covers none.
        "prerequisite": "{first} fails first: {root} failed, so {gate} did not run. Change "
                        "the design until {first} passes. Then run the check again.",
        "prerequisite_open": "{gate} did not run, because {root} did not pass first. Settle "
                             "{first} first. Then run the check again.",
        "prerequisite_crash": "{root} stopped with an error, so {gate} did not run. Repair "
                              "{root}, then run the check again.",
        # A root nothing registers (a pack left out of `packs`, a misspelled
        # `needs`): `gate show <root>` refuses it, and `doctor` names it.
        # What slipped through (review of P8): the page gave `nopekit gate show
        # x.gone`, which exits 2 with "no gate 'x.gone'".
        "prerequisite_unregistered": "{gate} did not run, because the evaluator it needs "
                                     "first, {root}, is not registered here. Add the pack "
                                     "that has it, or correct the name. Then run the check "
                                     "again.",
        "run": "Run the check. It runs the evaluators and shows that each one can fail.",
        # Review of D1: "Run the check." promised what a check run cannot do —
        # the page reads the same after it. With a milestone that requires the
        # claim, the step is the boundary's, which runs the evaluator again.
        "unseen": "{gate} reads inputs that nopekit cannot see. Its result is from the last "
                  "check run, and this page cannot show that it is still current. Only the "
                  "output of a check run can.",
        "unseen_spend": "{gate} reads inputs that nopekit cannot see. Its result is from the "
                        "last check run, and this page cannot show that it is still current. "
                        "Before the spend, nopekit export {milestone} runs it again.",
        "outside": "The design is outside the range that the evaluator was tested on.",
        "low_score": "Use a higher-score pack or solver, confirm on a built part, or accept it provisionally.",
        "find": "No evaluator checks {id} yet. Find one or write one.",
        "owner": "{id} is an assumption. Its owner records it in their own shell.",
        "reason": "{id} is an assumption with no reason. Write the reason in the claim file.",
        "owned": "Its owner accepts {id} for now. A test can replace the assumption.",
        "article": "{id} needs a test on a built part. Build the part, test it and record "
                   "the result in your own shell.",
        "article_free": "{id} needs a test on a built part. Build the part from the current "
                        "design, test it and record the result in your own shell. "
                        "To build it with nopekit export, name {id} in a milestone file.",
        "no_authority": "{id} needs an expert judgment, and the claim names no expert.",
        "judgment": "{id} needs a judgment from {authority}. That person records it in their "
                    "own shell.",
        "missing": "{milestone} requires {id}, and no claim file holds it.",
    }),
    "lanes": MappingProxyType({"requirements": "What was asked", "zones": "Choices",
                               "stations": "Shared values", "boards": "Claims"}),
    "kinds": MappingProxyType({"measurable": "Automated", "physical": "Test on a built part",
                               "assumption": "Assumption"}),
    "by": MappingProxyType({
        "automated": "An evaluator settles it.",
        "closed_form": "A formula settles it.",
        "solver": "A solver settles it.",
        "datasheet": "A datasheet settles it.",
        "measurement": "A measurement on a built part settles it.",
        "human": "A person settles it.",
        "none": "Nothing settles it. It is accepted for now.",
    }),
    "basis": MappingProxyType({
        "established": "An existing tool gives the answer.",
        "sourced": "The logic follows a cited outside source.",
        "model-only": "A model wrote the logic. It has no outside source.",
        "undeclared": "The evaluator does not say where its answers come from.",
    }),
    "outcome": MappingProxyType({
        "pass": "pass", "fail": "fail", "skipped": "skipped", "errored": "errored",
        "unqualified": "does not count", "outside-context": "outside its range",
        "unrun": "did not run",
        # A recorded result the judge does not count (`RESULT_TOKENS`): the
        # same words as an unqualified evaluator's, one thing said one way.
        "not-counted": "does not count",
    }),
    # The marketing page's headings are here, never literals in its script:
    # every heading either page prints is a word the build bakes and the style
    # scan reads (`story` to `whole_decision`, the two pages).
    "headings": MappingProxyType({"map": "Grounding map", "next": "Next steps",
                                  "floor": "Show the data", "technical": "Technical record",
                                  "project": "This revision", "open": "Other open claims",
                                  "rebuild": "Parts to build again",
                                  "made_with": "Made with nopekit",
                                  "story": "The story", "asked": "What it must do",
                                  "decisions": "The choices behind it",
                                  "losers": "Other values and what lost to them",
                                  "evidence": "See the evidence",
                                  "unsettled": "What is not settled",
                                  "whole_decision": "Read the whole decision"}),
    "notices": MappingProxyType({
        "prose_stale": "This text was written before the latest results. The data below "
                       "shows the results now.",
        "prose_unstamped": "This text has no stamp. It can be older than the results. The "
                           "data below shows the results now.",
        "unmatched": "No result on this page has this number.",
        "unmatched_note": "A number with this mark is not in a result on this page.",
        "build_failed": "The last build failed. This page shows the build before it.",
        "no_intro": "Add site/content/intro.md to describe the design.",
        "no_story": "Add site/content/story.md to tell the story of the design.",
        "invalidated": "Some results are older than the design. Run nopekit check, then "
                       "build the site again.",
        # Issue #15, D1: every result that is not current reads inputs that
        # nopekit cannot see. The command carries the tier that reaches them
        # (a plain `nopekit check` is tier 0 and runs no solver).
        # Review of D1: "Run nopekit check --tier 2, then build the site
        # again." gave back this same notice after both; and the notice is
        # chosen by the resolution's stale gates, not the Stale claims, so a
        # Failing claim's unseen fail reads it too (`site.state`'s
        # `meta.stale_unseen`).
        "unseen": "Some evaluators read inputs that nopekit cannot see. Their results are "
                  "from the last check run, and this page cannot show that they are still "
                  "current. Only the output of a check run can: nopekit check{tier_flag}.",
        # The marketing page's stale notice: the fact without the command. A
        # reader of that page is not the person who runs `nopekit check`, and
        # the engineering page one link away says what to run.
        "stale_public": "Some results are older than the design.",
        "unseen_public": "This page cannot show that some results are current.",
        "reads_all": "This evaluator reads every value of the design.",
        "disagree": "The status and the evidence of this claim disagree. This is a defect "
                    "in nopekit. Report it.",
    }),
    # Architecture phase 3b: the map's middle (the trace) and amber, in the
    # site's register. "Assumption", never decision 39's "estimate": one word
    # for one thing, and the baked kind word is already "Assumption".
    "trace": MappingProxyType({
        "notice_traced": "At round {round}, the model was built again with each choice "
                         "changed by 10%. A thin line joins a group of choices to each shared "
                         "value that moved.",
        "notice_traced_no_round": "The model was built again with each choice changed by "
                                  "10%. A thin line joins a group of choices to each shared "
                                  "value that moved.",
        "notice_untraced": "The links from the choices are not measured yet. Each line starts "
                           "at the values that its evaluators read.",
        "running": "The links from the choices are being measured now.",
        "skipped": "The test did not change {n} choices: {names}. The map cannot show what "
                   "they change.",
        "skipped_one": "The test did not change the choice {names}. The map cannot show what "
                       "it changes.",
        "unmoved": "The test did not see {n} shared values change: {names}. This does not "
                   "show that no choice changes them.",
        "unmoved_one": "The test did not see the shared value {names} change. This does not "
                       "show that no choice changes it.",
        "caption": "Each line is one claim. It goes through the shared values that its "
                   "evaluators read, in the order that the test found. It ends on its board.",
        "amber_legend": "Amber: passes if the assumptions hold.",
        "amber_flips": "This pass changes to a fail if an assumption is wrong by 10%.",
        # A requirement's or a board's amber (`page._group_marks`: one of its
        # claims flips). What slipped through (review of SPEC 40): the group's
        # chip carried the claim's word, so a Failing requirement read "This
        # pass changes to a fail" beside its own fail.
        "amber_group": "A pass of one of its claims changes to a fail if an assumption is "
                       "wrong by 10%.",
        "amber_holds": "This pass stays a pass if an assumption is wrong by 10%.",
        "amber_unclear": "The assumption test for this pass did not give an answer.",
        "amber_not_current": "The assumption test for this pass is out of date.",
        "amber_untraced": "The assumptions under this pass are not tested yet.",
        "amber_item": "If {choice} changes by {step} ({assumption}), {evaluator} gives "
                      "{value_text}.",
        "rides": "Rides",
        "fed_by": "Fed by",
        "upstream_stop": "The test puts this value before the values that this claim reads.",
        "upstream_rides": "Before them, from the test",
        "unseen_line": "The test did not see a change in the values that this claim reads.",
        "sets": "This assumption sets choices that change these shared values.",
        "settles": "This test on a built part settles the assumptions at these shared "
                   "values.",
        "zones_summary": "{n} choices in {z} groups. The bar shows where each number comes "
                         "from.",
        "zone_idle": "No line uses these choices.",
        "zone_unmeasured": "The test did not measure what these choices change.",
        "feeds_key": "A thin line shows which shared values a group of choices changes.",
        "sources": MappingProxyType({"chosen": "Design choice", "datasheet": "Datasheet",
                                     "estimate": "Estimate", "assumption": "Assumption",
                                     "unrecorded": "No source recorded"}),
    }),
    # The words beside evidence that is not on the page. They depend only on
    # the path: why a file inside the project was not copied (its size, a
    # directory, gone) reads one machine's disk, so the build warns with it
    # and never bakes it (review of phase 5: a fresh clone baked "not on this
    # computer" where the author's machine baked the file's size).
    "evidence": MappingProxyType({
        "outside": "Not on the page. The file is outside the project.",
        "not_copied": "Not on the page. The site build gives the reason.",
    }),
    # A bound figure's currency (issue #15, B.1.5; `page.FIGURE_CURRENCIES`):
    # one sentence per word, never a reason that reads this computer's disk
    # (why a figure is absent goes to the build's warnings), so a clone bakes
    # the same bytes. *Rejected:* "pvbatch is not on this computer" on the page
    # (the author's machine and a clone would bake two pages from one record).
    "figure": MappingProxyType({
        "current": "This picture is from the result on this page.",
        "stale": "This picture is from the result on this page. That result is not current.",
        # Issue #15, D1: the served result's evaluator reads inputs nopekit
        # cannot see; the picture is that result's, and only a check run can
        # say if it is current.
        "unseen": "This picture is from the result on this page. Its evaluator reads inputs "
                  "that nopekit cannot see, so only a check run can show that the result "
                  "is current.",
        "older": "This picture is from another result. The result on this page has no "
                 "picture yet.",
        "none": "No picture of this result is on the page.",
        # P1.4: the words beside a figure (`page.figure_row`). ``drawn`` is the
        # other result's own outcome and value, from its cache entry, beside
        # an ``older`` picture. ``shown`` and ``other`` name the result each
        # gate's pictures come from, once per gate and result. "Another", never
        # "earlier": the picture beside a design that went A, B, A is B's, the
        # later run (P1.3's first word said "an earlier result" there).
        # *Rejected:* "These pictures come from result ..." once per claim (two
        # gates' pictures under one claim would share one sentence that names
        # one result); a short entry name such as "9c1e...-3a7b..." (two entries
        # can share both ends, and the folder on disk has the whole name).
        # The evaluator's own words on a card that does not pass
        # (`page.card_reason`): the gate, then its detail. What slipped through
        # (P8, the motorbike demo): C7's card said "An evaluator failed the
        # design in the last check run" and never why, while the check log said
        # "level 2 (2674337 cells) is not converged".
        "reason": "{gate}: {text}",
        "reason_prerequisite": "{gate} did not run, because {root} did not pass first.",
        "reason_prerequisite_named": "{gate} did not run, because {root} did not pass first "
                                     "({claims}).",
        "drawn": "That other result: {outcome}, {value}.",
        "drawn_bare": "That other result: {outcome}.",
        "shown": "The pictures of {gate} come from its result {entry}. This page shows "
                 "that result.",
        "other": "The pictures of {gate} come from its result {entry}. This page shows "
                 "another result of {gate}.",
        "limit_label": "Limit {limit}",
        "turn": "Turn it in 3D",
        # Where the 3D file is, and when the site keeps it (review of P2:
        # "on this computer only" said nothing a reader could act on).
        "live": "This 3D view is on this computer only. The site keeps it after nopekit "
                "export runs this result again.",
        # O10: a renderer accepted by an environment bypass, not by the pack's
        # lock (Phase 2's test stand-in), says so beside its picture.
        "tool_unchecked": "The tool that drew this picture is not the build that the pack "
                          "locks.",
        # P1.5: the claim card's own words (`lib/figures.js`), here so that the
        # page owns no sentence and the scan reads each. ``judged`` names the
        # evaluator whose value the large line is; ``pictures`` is the
        # drawer's one line, which links to the card; ``table`` stands where a
        # chart's library did not load, above the numbers it would draw;
        # ``turn_failed`` where the 3D view did not load. What slipped through
        # (review of P1): both places printed the error's own English, a
        # sentence the page owned and no scan read.
        # *Rejected:* "from the result that this page shows" in the drawer line
        # (false beside an older picture; each figure's own currency sentence
        # says which result it is).
        "judged": "Value from {gate}",
        "others": "Other evaluators",
        "pictures": "Pictures: {n}. Show them.",
        "table": "The chart did not load. This table shows its numbers.",
        # The rows of a long series a chart's table leaves out, and a band's
        # two ends, in `page.chart_table` (review of P2).
        "table_more": "{n} more rows are not in this table.",
        "table_band": "{lo} to {hi}",
        "chart_empty": "This chart has no series. There is nothing to draw.",
        "turn_failed": "The 3D view did not load.",
    }),
    # Design P2: a figure with several colour scales (`page.SCALE_ON`) names
    # where each is drawn beside its legend's glyph (a swatch for a surface, a
    # line for lines), and a lit 3D view (`page.LIGHTS`) has a toggle to its
    # flat colours, whose pixels are the key's. Baked into the figure row only
    # where a sidecar states them (`page.figure_row`), so a one-scale page
    # bakes the bytes it did. *Rejected:* "Unlit" for the toggle (a word of
    # the renderer, not of the reader).
    "light": MappingProxyType({
        "surface": "On the surface",
        "lines": "On the lines",
        "flat": "Flat colours",
    }),
    # A rejected alternative on the marketing page (`rejection_words(register=
    # "site")`), branch for branch `HUMAN["rejection"]`'s: the type, and the
    # state of the return condition with no record text inside it (the
    # condition as written is baked apart, as record text). A preferred_against
    # rejection has no entry here: its phrase is `HUMAN["rejection"]`'s own
    # `recorded` / `not_recorded`, capitalised, so invariant 13's "preferred
    # against, not recorded by <name>" has one home. What it closes before it
    # could slip through: the CLI's words (`may_return`'s em-dash, "infeasible",
    # "dominated") baked under a word key, or a type word "preferred against"
    # beside a preference word the page could drop.
    "rejection": MappingProxyType({
        "types": MappingProxyType({
            "infeasible": "Not possible", "dominated": "Another option is better on every count",
            "unevaluated": "Not evaluated", "untyped": ""}),
        "holds": "The return condition holds: {condition}, now {observed}.",
        "does_not_hold": "The return condition does not hold: {condition}, now {observed}.",
        "cannot": "The return condition cannot be evaluated: {claim} is {status}.",
        "cannot_no_claim": "The return condition cannot be evaluated: {claim} is not a claim.",
        "cannot_no_value": "The return condition cannot be evaluated: no value of {claim} is "
                           "compared with its acceptance condition.",
        "cannot_no_margin": "The return condition cannot be evaluated: {claim} has no margin.",
        "cannot_no_limit": "The return condition cannot be evaluated: {claim} states no limit.",
        "cannot_band": "The return condition cannot be evaluated: the acceptance condition of "
                       "{claim} is a band.",
        "text": "A person evaluates the return condition.",
        # Baked counts, so the browser does no plural arithmetic.
        "lost_one": "1 option lost",
        "lost": "{n} options lost",
        "more_one": "1 more decision",
        "more": "{n} more decisions",
    }),
    # A recorded result in the drawer (`result_facts(register="site")`): its
    # heading, who recorded it, and why it does not count, in the branches of
    # the CLI's `HUMAN["physical"]`, `["not_counted"]` and `["recorded"]`.
    # What slipped through (follow-up after phase 3b): the page baked the
    # CLI's own words here ("the result on article 3f2a… was recorded on a
    # design that has since moved — a new article is needed, not a rerun"),
    # exempt from the style scan as a shared producer.
    "result": MappingProxyType({
        "heading_test": "Test on a built part",
        "heading_judgment": "Expert judgment",
        "recorded": "Recorded by {who}.",
        "recorded_agent": "Recorded by {who} from an agent session.",
        "recorded_pipe": "Recorded by {who} from a pipe or a script.",
        "recorded_none": "No person is named for this result.",
        "superseded": "A pass on part {article} replaces this fail, because the design "
                      "changed. The fail counts again if the design changes back.",
        "moved": "The design changed after part {article} was built. These values "
                 "changed: {moves}. Build a new part and test it.",
        "moved_bare": "The design changed after part {article} was built. Build a new part "
                      "and test it.",
        "claim_moved": "The claim changed after the test on part {article}. Test it again.",
        "unjudged": "The model does not load, so part {article} cannot be compared with the "
                    "design.",
        "judgment_moved": "{authority} judged an earlier design. {authority} judges it "
                          "again.",
        "judgment_claim_moved": "The claim changed after {authority} judged it. {authority} "
                                "judges it again.",
        "judgment_unjudged": "The model does not load, so the judgment of {authority} cannot "
                             "be compared with the design.",
        "not_counted": MappingProxyType({
            "agent-session": "A pass recorded from an agent session does not count.",
            "non-interactive": "A pass recorded from a pipe or a script does not count. The "
                               "person who did the test records it in their own shell.",
            "legacy": "A pass recorded before results were tied to a built part does not "
                      "count. Record it again in your own shell.",
            "who": "A pass that names no person does not count.",
            "measured": "A pass at a value that does not meet the acceptance condition does "
                        "not count.",
            "evidence": "The evidence file {path} changed or is missing since the pass was "
                        "recorded. The pass does not count. Record it again.",
            "beside": "An evaluator settles this claim, so a pass on a built part settles "
                      "nothing here.",
            "none": "A pass does not settle an assumption. Its owner records it.",
            "authority": "A judgment that {authority} did not record does not count.",
            "export-missing": "No export record holds the built part of this pass, so the "
                              "pass does not count. Restore the export record from git, or "
                              "record the result again.",
        }),
        "judgment_not_counted": MappingProxyType({
            "agent-session": "A judgment recorded from an agent session does not count.",
            "non-interactive": "A judgment recorded from a pipe or a script does not count.",
            "legacy": "A judgment recorded before results were tied to the design does not "
                      "count.",
            "who": "A judgment that names no person does not count.",
            "authority": "A judgment that {authority} did not record does not count.",
            "evidence": "The evidence file {path} changed since the judgment was recorded. "
                        "The judgment does not count. {authority} records it again.",
            "measured": "A judgment at a value that does not meet the acceptance condition "
                        "does not count.",
        }),
    }),
})


HUMAN: Mapping[str, Any] = MappingProxyType({
    # ClaimStatus -> its row. Ten members, eight rows: a physical pass is
    # Checked and a physical fail Failing — the terminal is the claim's, not
    # the status's (GLOSSARY §8).
    "status": MappingProxyType({
        ClaimStatus.PASS: _CHECKED, ClaimStatus.VERIFIED: _CHECKED,
        ClaimStatus.FAIL: _FAILING, ClaimStatus.REFUTED: _FAILING,
        ClaimStatus.STALE: _STALE, ClaimStatus.ASSERTED: _ASSUMED,
        ClaimStatus.UNVERIFIED: _PENDING_BUILD, ClaimStatus.UNCLAIMED: _GAP,
        ClaimStatus.BLOCKED: _SKIPPED, ClaimStatus.PENDING: _OPEN,
    }),
    "errored": _SKIPPED_ERRORED,
    # ClaimCause -> how its reason leads (P2.1-D15). "The reason line says
    # which" (GLOSSARY §3): the lead names the fact, then the evaluator.
    "lead": MappingProxyType({
        ClaimCause.FAILED: "",
        ClaimCause.PHYSICAL_FAIL: "failed on an article",
        ClaimCause.ERRORED: "errored",
        ClaimCause.PREREQUISITE_ERRORED: "errored",
        ClaimCause.SKIPPED: "skipped",
        ClaimCause.PREREQUISITE: "skipped",
        ClaimCause.UNQUALIFIED: "unqualified",
        ClaimCause.NO_EVALUATOR: "no evaluator",
        ClaimCause.NO_OWNER: "no owner recorded",
        ClaimCause.OWNER_UNATTRIBUTED: "owner {owner} is named in claims/{id}.json and "
                                       "has not recorded it — {owner} records it in their "
                                       "own shell: nopekit claim physical {id} assume",
        ClaimCause.NO_REASON: "no reason recorded",
        ClaimCause.UNRUN: "unrun",
        ClaimCause.INVALIDATED: "invalidated",
        # Issue #15, D1: not "invalidated" — nothing moved that nopekit sees.
        ClaimCause.UNSEEN: "unseen inputs",
        ClaimCause.NO_ARTICLE: "needs an article",
        ClaimCause.OWNED: "assumed by {owner}",
        ClaimCause.PHYSICAL_PASS: "a pass {recorded}, not bound to an article",
        ClaimCause.CHECKED: "—",
        # P2.4: a value outside the claim's condition (D9), a pass outside its
        # evaluator's operating context (D15), and one an owned fallback carries.
        ClaimCause.ACCEPTANCE: "acceptance condition not met",
        ClaimCause.OUTSIDE_CONTEXT: "outside operating context",
        ClaimCause.FALLBACK: "assumed by {owner} outside operating context",
        # P2.5a (its D18, D19): the physical path and expert judgment. No
        # *signed*, *confirmed* or *verified* (GLOSSARY Never-says), and the
        # console is "their own shell" — never "a terminal", GLOSSARY §6's
        # *terminal* being where evidence bottoms out.
        ClaimCause.CONTRADICTION: "contradiction",
        ClaimCause.JUDGED_FAIL: "judged failing by {authority}",
        ClaimCause.NO_AUTHORITY: "no authority named",
        ClaimCause.AUTHORITY_UNATTRIBUTED: "awaits {authority}: named in claims/{id}.json, "
                                           "not recorded by them",
        ClaimCause.ARTICLE_MOVED: "invalidated",
        ClaimCause.CLAIM_MOVED: "{id} changed since article {article} was tested",
        ClaimCause.JUDGMENT_MOVED: "{authority} judged it on other inputs",
        ClaimCause.ARTICLE_UNJUDGED: "article {article} cannot be judged: the model does "
                                     "not load",
        ClaimCause.AWAITING_JUDGMENT: "awaits {authority}'s judgment",
        ClaimCause.ON_ARTICLE: "checked on article {article}",
        ClaimCause.JUDGED: "judged by {authority}",
        ClaimCause.LOW_SCORE: "below falsifier score bar",
        ClaimCause.PROVISIONAL: "provisional, accepted by {owner}",
    }),
    # Where a claim's evidence bottoms out, as every human channel prints it
    # (P2.5a-D1, D20; GLOSSARY §1 *terminal*). In P2.5a every automated claim
    # prints *automated*, declared or not: a declared closed_form, solver or
    # datasheet is validated and carried in JSON, but no human line prints
    # "simulation" over evidence nobody has judged to be one — P2.5b's
    # `terminal-unmet` judges the declaration, then its word prints (critique
    # 14 of the P2.5a design: closed-form calculation, simulation and datasheet
    # are P2.5b's). `none` prints *assumption*, the display word GLOSSARY §1
    # gives an assumption's terminal (added with P2.5a: GLOSSARY's "a claim
    # with no terminal is a Gap" is said by its status, Gap until an owner
    # records it).
    "terminal": MappingProxyType({
        "measurement": "measurement", "human": "expert judgment: {authority}",
        "human_unnamed": "expert judgment", "none": "assumption", "automated": "automated"}),
    # Why a pass does not count (P2.5a-D11), by `EntryStanding.why`. A
    # judgment's own forms where the claim ends in expert judgment.
    "not_counted": MappingProxyType({
        "agent-session": "a pass recorded from an agent session does not count",
        "non-interactive": "a pass recorded from a pipe or a script does not count — the "
                           "person who tested it records it in their own shell",
        "legacy": "a pass recorded before results were bound to articles does not count — "
                  "record it again in your own shell",
        "who": "a pass recorded by no one does not count",
        "measured": "a pass at a value its acceptance condition does not admit does not "
                    "count",
        "evidence": "a pass whose evidence {path} changed or went missing since it was "
                    "recorded does not count — record it again",
        "beside": "a physical pass beside the automated evaluator settles nothing",
        "none": "nothing settles an assumption with a pass",
        "authority": "a judgment recorded by anyone but {authority} does not count",
        # P2.5b-D15: a pass on an exported article counts only while the export
        # that built it is on record — an export removed to escape a rebuild
        # prediction leaves the pass counting for nothing.
        "export-missing": "a pass on an exported article no record in exports/ holds does "
                          "not count — restore the export record from git, or record the "
                          "result again on an article an export holds",
    }),
    "judgment_not_counted": MappingProxyType({
        "agent-session": "a judgment recorded from an agent session does not count",
        "non-interactive": "a judgment recorded from a pipe or a script does not count",
        "legacy": "a judgment recorded before results were bound does not count",
        "who": "a judgment recorded by no one does not count",
        "authority": "a judgment recorded by anyone but {authority} does not count",
        "evidence": "a judgment whose evidence {path} changed since it was recorded does "
                    "not count — {authority} records it again",
        "measured": "a judgment at a value its acceptance condition does not admit does "
                    "not count",
    }),
    # `claim physical`'s own lines (P2.5a §2, the R-11 targets): the prompt a
    # person reads before typing the claim's id, the recorded lines, the help,
    # and every refusal — each naming the way, never only the wall.
    "signing": MappingProxyType({
        "help": "record a physical result, or an owner or authority, in your own shell",
        "act_help": "pass or fail — a physical result; assume — the owner (or, for an "
                    "expert-judgment claim, its authority) accepting the claim",
        "detail_help": "what was observed (say when it was observed, too)",
        "evidence_help": "a photo, log or measurement file under the project (repeatable; a "
                         "pass on a physical claim needs one)",
        "measured_help": "the value measured, in the claim's acceptance units — it decides "
                         "pass or fail where the claim has a limit",
        "authority_help": "the authority the claim file names, typed as a confirmation (an "
                          "expert-judgment claim)",
        "article_help": "the exported article it was measured on: at least 12 hex of its "
                        "hash, as `nopekit export` prints it",
        # The flags' help (review of P2.5a: "(what the report prints)" stopped
        # being true when the report moved to the positional `pass|fail`).
        "pass_help": "same as the positional `pass`",
        "fail_help": "same as the positional `fail`",
        # A positional act and a flag that disagree, and `assume` with an
        # outcome's flag (review of P2.5a: `fail --pass` recorded and counted a
        # PASS, reported in --json as act "fail"; `assume --fail` recorded an
        # attribution).
        "act_disagrees": "you typed {act} and {flag} — say one outcome. Nothing was written.",
        "assume_flags": "assume records an owner or an authority accepting {id}; it takes no "
                        "{flag}. Nothing was written.",
        "meets": "meets",
        "fails": "fails",
        # Which agent marker made this shell an agent session (review of P2.5a:
        # a person's own exported Claude Code setting made their shell read as an
        # agent's, and nothing said which variable did it).
        "marker": " ({marker} is set in this shell, as in an agent session)",
        "who": "--who is not accepted: who recorded a result is read from git's identity "
               "(git config user.name and user.email), never typed. Nothing was written.",
        "when": "--when is not accepted: a result is dated when it is recorded — say when "
                "it was observed in --detail. Nothing was written.",
        "no_identity": "no git identity here — set git config user.name and user.email, "
                       "then record it again. Nothing was written.",
        "no_act": "say what happened: nopekit claim physical {id} pass|fail (or assume), "
                  "with --detail saying what was observed. Nothing was written.",
        "typed": "you typed {typed}, not {id} — nothing was recorded",
        "assume_channel": "assume records a person accepting {id}; it is typed in their own "
                          "shell, never from an agent session or a script{why}. Nothing was "
                          "written. Ask {name} to run: nopekit claim physical {id} assume{flag}",
        "assume_pipe": " (stdin is not a terminal)",
        "assume_nothing": "{id} has nothing to assume: an owner records an assumption or a "
                          "fallback (\"owner\" and \"fallback\" in claims/{id}.json), an "
                          "authority an expert-judgment claim. Nothing was written.",
        "no_owner": "{id} names no owner — write \"owner\" in claims/{id}.json, then the "
                    "owner records it. Nothing was written.",
        "no_reason": "{id} gives no reason to carry it — write its {field} in claims/{id}.json "
                     "first. Nothing was written.",
        "not_owner": "{id}'s {role} is {name!r} in claims/{id}.json, and this shell's git "
                     "identity is {who!r} — only the {role} records it: run it in their "
                     "shell, or name the {role} as git names them. Nothing was written.",
        "no_authority": "{id} ends in expert judgment and names no authority — write "
                        "\"authority\" in claims/{id}.json. Nothing was written.",
        "authority_flag": "{id} is settled by its authority's judgment: add --authority "
                          "\"{authority}\" to confirm whose. Nothing was written.",
        "authority_other": "--authority {given!r} is not {id}'s authority ({authority!r}, in "
                           "claims/{id}.json). Nothing was written.",
        "authority_not_here": "--authority is for a claim that ends in expert judgment, and "
                              "{id} does not. Nothing was written.",
        "none_pass": "nothing settles an assumption with a pass — its owner records it: "
                     "nopekit claim physical {id} assume. Nothing was written.",
        "no_test": "{id} has no test written down — a pass needs an acceptance condition or a "
                   "mechanism saying what was done (\"mechanism\": {{\"how\": …}} in "
                   "claims/{id}.json). Nothing was written.",
        "no_evidence": "a pass on {id} needs --evidence <file>: a photo, a log or a "
                       "measurement file under the project. Nothing was written.",
        "bad_evidence": "--evidence {path}: {why}. Nothing was written.",
        "not_text": "{flag} holds bytes that are not text (not UTF-8) — type it again as "
                    "text. Nothing was written.",
        "no_model": "the model does not load, so there is no article to bind a pass to: "
                    "{error}. Nothing was written.",
        "unread": "{gates} never ran here, so the files the design's evaluators read are "
                  "not known and the article would leave them out — run nopekit check, "
                  "then record the pass on {id}. Nothing was written.",
        "measured_bad": "--measured {value} is not a finite number. Nothing was written.",
        "measured_disagrees": "--measured {value} {verdict} {condition}, and you typed "
                              "{act}. Nothing was written.",
        "measured_no_limit": "{id} has no limit, so --measured {value} decides nothing: "
                             "say pass or fail. Nothing was written.",
        "prompt_status": "{terminal} · {required} · reads now: {status}",
        "required": "required",
        "not_required": "not required",
        "you_record": "you record: {act} — {detail}",
        "no_detail": "no detail",
        "you_record_measured": "you record: {act} — {measured} against {condition}",
        "article": "on article {article}: the design as the model holds it now ({values})",
        # P2.5b-D13: a result bound to an exported article, and `--article`'s
        # refusals — each naming the way.
        "article_exported": "article {article} — exported for {milestone} by {who}, {when} "
                            "(revision {revision})",
        "article_short": "--article takes at least 12 hex of an exported article's hash, as "
                         "`nopekit export` prints it. Nothing was written.",
        "article_unknown": "no export recorded article {article} — `nopekit export` lists "
                           "each milestone's last export. Nothing was written.",
        "article_ambiguous": "--article {article} names two articles: {articles} — give more "
                             "of the hash. Nothing was written.",
        "no_article": "no article: the model does not load ({error})",
        "revision": "revision {revision}",
        "dirty": ", with uncommitted changes to model/",
        "contradicts": "this contradicts {gate}, which passed {id} at {value} (version {code})",
        "assume_row": "you record: {name} as {id}'s {role} — {reason}",
        "recorded_by": "recorded by: {who}",
        "type": "type {id} to record it (anything else records nothing): ",
        "recorded": "recorded {id} {act} in results/{id}.json (entry {n})",
        "recorded_assume": "recorded {id}'s {role} {name} in results/{id}.json "
                           "(attribution {n})",
        "agent_pass": " — from an agent session: a pass recorded here does not count; the "
                      "person who tested it records it in their own shell{marker}",
        "agent_fail": " — from an agent session: a fail counts wherever it is recorded"
                      "{marker}",
        "pipe_pass": " — from a pipe or a script: a pass recorded here does not count; the "
                     "person who tested it records it in their own shell",
        "pipe_fail": " — from a pipe or a script: a fail counts wherever it is recorded",
        "beside": " — beside an automated evaluator, a physical pass settles nothing; a "
                  "fail would",
    }),
    # The physical path's own sentences (P2.5a §2, the R-11 targets).
    "physical": MappingProxyType({
        "failed_on": "failed on article {article}",
        "failed": "failed on an article",
        "moved_tail": "the result on article {article} was recorded on a design that has "
                      "since moved: {moves} — a new article is needed, not a rerun",
        "fail_moved": "(invalidated: article {article}'s design moved: {moves} — a new "
                      "article is needed)",
        "claim_moved_tail": "test it again",
        "judgment_moved_tail": "{moves} — {authority} judges it again",
        "unjudged_tail": "fix the model; the result is judged again on the next read",
        "had_passed": "{gate} had passed it at {value}",
        "awaiting_tail": "{rationale}",
        "authority_act": "{authority} records it in their own shell: nopekit claim "
                         "physical {id} assume --authority \"{authority}\"",
        "no_authority_full": "an expert-judgment claim names the person or institution it "
                             "stays with: \"authority\" in claims/{id}.json",
        "beside": "a physical pass beside the automated evaluator, recorded {when}: it "
                  "settles nothing an evaluator settles",
        "record": "`nopekit claim physical {id} pass|fail --evidence <file> --detail "
                  "\"...\"` — run by the person who tested it, in their own shell",
        "record_article": "`nopekit claim physical {id} pass|fail --article {article} "
                          "--evidence <file> --detail \"...\"` — run by the person who "
                          "tested it, in their own shell",
        "rebuild": "rebuild: article {article} ({claims}) — {moves}",
        "rebuild_heading": "### Articles to rebuild",
        "rebuild_intro": "A result counts on the article it was recorded on, and the design "
                         "these were recorded on has moved. Each needs a new article — a "
                         "check run cannot restore it:",
        "rebuild_row": "- article `{article}` ({claims}) — {moves}",
        "contradicts": "contradicts: {gate} (version {code}) — on its track record",
        "contradiction_row": "- **Contradiction:** {gate} (version {code}) had passed it at "
                             "{value}; the physical result {measured}",
        "track": "track record: {now} at this version, {earlier} at earlier versions",
        "track_one": "{claim} on article {article} ({when}, {recorded}: {measured} where it "
                     "gave {value})",
        "track_none": "no contradiction recorded",
        "counts": "it counts",
        "does_not_count": "it does not count: {why}",
        "contradiction_of": "a contradiction of {gate} (version {code}), which gave {value}",
        "checked_article": "Checked on an article",
        # P2.5b-D14 (PLAN Q2.11): a fail a pass on another exported article
        # superseded, named on the claim's row — kept on the evaluator's track
        # record, and counting again the moment the design returns to it.
        "superseded": "(the fail on article {article} is superseded: the design is no "
                      "longer the one that failed, and it counts again if it returns)",
        # The superseded fail's own row (`result_facts`): why it does not count
        # now, naming the pass that superseded it.
        "superseded_by": "superseded by the pass on article {article}: the design is no "
                         "longer the one that failed, and it counts again if it returns",
        "checked_judgment": "Checked by expert judgment",
        # An expert judgment in its own words (review of P2.5a): it read as an
        # article test — "C8 changed since article … was tested — test it
        # again", "a new article is needed", a `PHYSICAL RESULTS` block, "A
        # physical result was recorded" — where GLOSSARY §1's physical result
        # is a physical evaluator's verdict on one article, `contradicted_by`
        # says "an expert judgment is not a physical result", and D18 gives a
        # judgment its own words ("<authority> judges it again").
        "failed_judgment": "a fail was recorded",
        "judgment_claim_moved": "{id} changed since {authority} judged it — {authority} "
                                "judges it again",
        "judgment_unjudged": "{authority}'s judgment cannot be compared with the design: "
                             "the model does not load",
        "judgment_unjudged_tail": "fix the model; the judgment is compared again on the next "
                                  "read",
        "results_head": "PHYSICAL RESULTS ({n}, oldest first)",
        "judgments_head": "JUDGMENTS ({n}, oldest first)",
        "result_recorded": "A physical result was recorded:",
        "judgment_recorded": "A judgment was recorded:",
        "failed_row": "- Physical result: failed {when}{on}, {recorded} — {detail}",
        "judgment_failed_row": "- Judgment recorded: fail, {when}, {recorded} — {detail}",
        # A results file no claim file holds (`Ledger.removed`, review of P2.5a:
        # a claim file renamed away from its sealed fail stopped failing).
        "removed_tail": "— no claims/{id}.json holds it: restore claims/{id}.json — a result "
                        "is sealed to its claim's id, and a fail counts across every edit",
        "removed_tag": "its claim file removed",
        # `doctor`'s results rows (P2.5a-D21; review of P2.5a: a fail's changed
        # photo was told "its pass does not count").
        "doctor_evidence": "evidence {id}: {path} {how} since it was recorded — {then}",
        "doctor_evidence_pass": "its pass does not count until recorded again",
        "doctor_evidence_fail": "the fail still counts (a fail counts whatever happens to its "
                                "evidence); the file no longer shows what was recorded",
        "doctor_removed": "results/{id}.json holds {n} fail(s) on {id} — the latest: {detail} — "
                          "and no claims/{id}.json holds that claim: the fail still counts and "
                          "stops check. Restore claims/{id}.json: a result is sealed to its "
                          "claim's id, so a renamed claim leaves its results behind",
        "doctor_removed_passes": "results/{id}.json holds results on {id}, and no "
                                 "claims/{id}.json holds that claim — its passes settle nothing",
        "unbound": "{ids} {has} a pass that does not count",
        # Each Stale cause's advice in the failing section (critique 9 of the
        # P2.5a design: a moved article was told `nopekit check` re-runs what
        # moved, which a check run cannot do).
        "stale_advice": MappingProxyType({
            # `{check}` is `nopekit check` with the tier that reaches the gates.
            "invalidated": "`{check}` re-runs what moved.",
            "unseen": "Only a check run can show that it is current: `{check}`.",
            "article-moved": "A new article is needed — a check run cannot restore it.",
            "claim-moved": "Test it again on an article — a check run cannot restore it.",
            "judgment-moved": "{authority} judges it again — a check run cannot restore it.",
            "article-unjudged": "Fix the model so the article can be judged.",
            "judgment-unjudged": "Fix the model so {authority}'s judgment can be compared "
                                 "with the design.",
        }),
    }),
    # An evaluator's operating context (P2.4, GLOSSARY §2): the words after
    # `outside operating context: <evaluator> : `, by the breach's kind; the
    # declaration as `gate show` prints it; `check`'s and `status`'s tally word;
    # and the long reason's hints — split by what the claim file already says
    # (critique 12 of the design: an owner who had named themselves and a
    # fallback was told to go and name them).
    "context": MappingProxyType({
        "outside": "{key} = {value}, qualified on {interval}",
        "absent": "{key} absent, qualified on {interval}",
        "not-a-number": "{key} = {value} (not a number), qualified on {interval}",
        "unread": "{key} not read by the run that passed, qualified on {interval}",
        "declared": "operating context: {ranges} — outside it a pass does not count; a fail "
                    "still does",
        # The report's subsection under Gaps (review of P2.4: it was a literal
        # beside this table, a second copy of `declared`'s words).
        "gaps_intro": "An evaluator was qualified on a range of its inputs; outside it a "
                      "{pass_} does not count, so its claim is a {gap} — and a {fail} outside "
                      "it still does.",
        "range": "{key} in {interval}",
        "tally": "outside operating context",
        # The page's chip title for such a pass (`page_phrases`).
        "hint": "the evaluator passed on inputs outside the range it was qualified on — "
                "the pass does not count; a fail there would",
        # P2.5a: the act that records the owner now exists (`assume`).
        "fallback_hint": "an owned assumption would carry it as Assumed: name its owner and a "
                         "fallback reason in claims/{id}.json (owner, fallback), and the owner "
                         "records it in their own shell: nopekit claim physical {id} assume",
        "fallback_unattributed": "{owner} is named with a fallback in claims/{id}.json and "
                                 "has not recorded it — {owner} records it in their own shell: "
                                 "nopekit claim physical {id} assume",
    }),
    # Issue #15, D1 ("own word, keep stale"): an evaluator whose entry read
    # through a channel nopekit cannot see — a solver's own reads in a
    # subprocess — is never current outside the check run that ran it. Each
    # reader says so in these words, never "the design changed". The channel
    # list itself (often 2 KB of paths) is `doctor`'s `opaque-inputs` row;
    # every other reader prints a count and one example. *Rejected:* the list
    # in full on `status` and `site build` (the line the eye needs was below
    # it); hiding it entirely (a person who asks "which files?" gets no
    # answer).
    "unseen": MappingProxyType({
        "only": "only a check run can show that the result is current",
        # Review of D1: the line said "Only a check run can show that their
        # results are current: nopekit check --tier 2", and a person who ran
        # it got this same line back, every time — no reader after a check run
        # can say more. It says where the results are from, what can show them
        # current (a check run's own output), and, with a milestone, the
        # command that runs them again where it counts (`export`).
        "status": "unseen inputs: {shown} — {n} {evaluators} {read} inputs that nopekit "
                  "cannot see ({k} in all, for example {example}; the full list: "
                  "nopekit doctor). {Their} {results} {are} from the last check run, and no "
                  "reader after it can show that {they} {are} still current. Only the "
                  "output of a check run can: nopekit check{tier_flag}{spend}",
        # `status`'s clause when the project has a milestone: the boundary that
        # spends re-runs every evaluator a required claim rests on (invariant 12).
        "spend": "; before a spend, nopekit export <milestone> runs them again",
        # A fail's suffix (`reason`): the fail still counts (D-08).
        "failed": "from the last check run: nopekit cannot see all of its inputs, and a fail "
                  "counts until a check run passes it",
        # `gate show` and `doctor`, for an evaluator whose controls read
        # through such a channel (`verdicts._control_moved`: "an opaque control
        # is never current"). What slipped through (review of D1): both said
        # "not yet qualified at this version — the next check run qualifies
        # it" right after a check run had, and after every check run since.
        "qualification": "qualified at this version in the check run that ran its "
                         "controls; they read inputs that nopekit cannot see, so between "
                         "check runs no reader can show that this qualification is current",
        "doctor_q": "{n} {evaluators} qualified at {their} version in the check run that ran "
                    "{their} controls; the controls read inputs that nopekit cannot see, so "
                    "between check runs no reader can show that the qualification is "
                    "current: {rows}",
        # `meta.stale_reason`'s clause for them (`site._stale_reason`), which
        # `site build`, `site status`, `doctor` and the technical page print.
        "meta": "{shown} {read} inputs that nopekit cannot see ({k} in all, for example "
                "{example}), so only a check run can show that {their} {results} {are} current",
        "ready": "note: this ready holds for this check run only. {n} {evaluators} that it "
                 "rests on {read} inputs that nopekit cannot see ({shown}), so status, the "
                 "report and the site read {their} claims stale: only a check run can show "
                 "that {their} {results} {are} current",
        "doctor": "{n} {evaluators} {read} inputs that nopekit cannot see, so {their} "
                  "claims read stale between check runs, and only a check run can show "
                  "that {their} {results} {are} current: {rows}",
    }),
    # The claim comparison and the goalposts (P2.4-D9-D13): the Failing
    # reason's body, the checked table's columns (GLOSSARY §9: the value column
    # is *Value*, the evaluator column *Evaluator* — critique 13 of the design:
    # `Gate`, a Never-say, beside the word it moved), the not-compared note and
    # the limit-disagreement warning.
    "acceptance": MappingProxyType({
        # "its limit when it ran", not "its own limit" (review of issue #15's
        # D2): a gate that reads the claim's condition (`ctx.acceptance`) has
        # no limit of its own, and after the claim's limit moved the verdict's
        # is the claim's old one — "its own limit 5 Pa" told the reader the
        # evaluator kept a second limit, the S-35 slip D2 removed.
        "reason": "{gate} : {value} against {claim}'s {condition} (its limit when it ran: "
                  "{limit})",
        "reason_no_limit": "{gate} : {value} against {claim}'s {condition}",
        "columns": ("Claim", "Acceptance", "Value", "Evaluator", "Evidence"),
        "no_value": "(no value compared with it)",
        "not_compared_head": "Not compared with its claim's acceptance condition — each of "
                             "these values is judged against its evaluator's own limit only:",
        "not_compared_row": "- **{claim}** `{gate}` : {value} ({settles}, not {quantity})",
        "not_compared_units": "- **{claim}** `{gate}` : {value} (in {units}, not {wanted})",
        "limits": "{gate} : its limit {limit} is not {claim}'s acceptance condition "
                  "({condition}) — one number in two places",
        "warning": "warning: {line}",
        # The checked table's closing sentence: what every row stands on beyond
        # "ran and passed" (P2.4), and what keeps a claim out of it.
        "closing_counts": "inside its operating context, and every value compared with the "
                          "claim's acceptance condition meets it",
        "closing_more": "or one outside its operating context, or a value its claim's "
                        "acceptance condition does not admit",
        "doctor_ok": "every compared evaluator judges against its claim's own limit",
        # `why`'s acceptance line with none written (review of P2.5a: it said
        # "NONE — without a threshold this is a wish, not a claim" for a physical
        # claim whose note is its written test, which P2.5a-D9 accepts, and for an
        # expert judgment, which takes none by design; *threshold* is the
        # acceptance condition's Never-say).
        "why_none": "acceptance: no acceptance condition",
        "why_note": "acceptance: none — the test is its mechanism",
        "why_judgment": "acceptance: none — settled only by {authority}'s judgment",
        "doctor_warn": "{n} evaluator limit(s) part from their claim's: {list}",
        # The limits row's clause for each covering evaluator it compared no
        # limit of: its result is not current here (`cli._limits_left_out`).
        # What slipped through (holdout, general packs, round 2, D06): the row
        # read "ok" over an evaluator that reads inputs nopekit cannot see,
        # which no reader after a check run calls current, so the row never
        # compared it and said nothing of it. `check` compares it in its own
        # run, and warns there.
        # The command unquoted, as `unseen`'s "nopekit check{tier_flag}": a code
        # span is a command `test_docs_commands` parses, and a template's
        # placeholder in one reads as part of the subcommand.
        "doctor_left_out": "not compared: {list} — nopekit check{tier_flag} compares {them}, "
                           "and warns for each limit that parts",
        "left_out_unseen": "{gate} (it reads inputs that nopekit cannot see)",
        "left_out_stale": "{gate} (its result is stale)",
        # The same row's clause for an evaluator not registered here: an
        # orphan entry, which no check run compares. What slipped through
        # (review of J5): it read "(its result is stale) — nopekit check
        # compares it", beside the orphan-entries row's "nothing here can
        # re-run them".
        "doctor_left_out_orphan": "not compared, not registered here: {list} — nothing "
                                  "here runs {them}",
    }),
    # Who entered a physical result (GLOSSARY §1, *recorded by*): named, or the
    # unattributed form. What slipped through (review of P2.1): one template for
    # both, filled with the word "unattributed" — "recorded by unattributed".
    "recorded": MappingProxyType({"named": "recorded by {who}",
                                  "unattributed": "recorded, unattributed",
                                  # P2.5a: the channel beside the name (D18).
                                  "agent": "recorded by {who}, from an agent session",
                                  "non_interactive": "recorded by {who}, from a pipe or a "
                                                     "script"}),
    # NeedStatus -> its word. `open` is a claim status only (GLOSSARY §6): a gap
    # record nobody has acted on is *identified*.
    "need": MappingProxyType({
        NeedStatus.OPEN: "identified", NeedStatus.PROPOSED: "proposed",
        NeedStatus.DEFERRED: "deferred", NeedStatus.INSTALLING: "installing",
        NeedStatus.SATISFIED: "satisfied", NeedStatus.ABANDONED: "abandoned",
    }),
    # Verdict.outcome -> its word (GLOSSARY §1: pass, fail, skipped, errored),
    # and its tag: `models._RENDER_TAG` itself, re-exported — one table, so a
    # tag changed there is changed here (critique of the P2.1 design: a copy
    # held equal by a test only says so by failing).
    "outcome": MappingProxyType({"pass": "pass", "fail": "fail", "skipped": "skipped",
                                 "error": "errored"}),
    # Each outcome in a line, for the page's verdict chips (their title). The
    # page held these itself until P2.1's review (D-16: the site never owns a
    # word, and an outcome word is one).
    "outcome_hint": MappingProxyType({
        "pass": "the evaluator ran and passed",
        "fail": "the evaluator ran and failed",
        "skipped": "nothing was evaluated: its tool is missing here, it skipped itself on "
                   "its input, or a prerequisite is not established",
        "error": "the evaluator crashed — nothing was evaluated, and the evaluator itself "
                 "is broken",
    }),
    "outcome_tag": MappingProxyType(_RENDER_TAG),
    # A claim Skipped behind a prerequisite (P2.2-D10, D11): the phrase after
    # `skipped: <evaluator> : ` — `prerequisite failed: <root>` only when the
    # root failed (D-03), `prerequisite not established: <root> (<kind>)`
    # otherwise — and the kind word with no glossary term. The other kind words
    # are the outcome words above (errored, skipped) and the lead `unqualified`.
    # What slipped through the design (critique): the words lived in `gates`,
    # a second outcome-word table no sentinel reached; the spine keeps its own
    # spelling for the gate channel (`gates.PREREQUISITE_FAILED`, a skip reason)
    # and this table words the claim channel.
    "prerequisite": MappingProxyType({
        "failed": "prerequisite failed: {root}",
        "not-established": "prerequisite not established: {root} ({kind})",
        "not-registered": "not registered",
    }),
    # The report's section headings (GLOSSARY §9), SECTION_PROVEN's text excepted:
    # it changes only with METHOD's (A-11, PLAN D-14).
    "heading": MappingProxyType({
        "pending_build": "## Pending build",
        "gaps": "## Gaps",
        "assumed": "## Assumed",
        "failing": "## Failing, stale, skipped or open",
        "reproduce": "## Reproduce",
        "gaps_context": "### Outside an evaluator's operating context",
        "requirements": "## Requirements",
    }),
    # A milestone's one line (P2.5b-D18; critique 20 of its design: one shape
    # everywhere — the `export` list, REPORT.md, `export <m>`), the list's head,
    # and REPORT.md's: *ready* as last evaluated, from the verdicts on record
    # (critique 17: the boundary's is `export <m> --dry-run`'s). GLOSSARY §4:
    # *milestone*, *required claim*, *ready*; no *blocking*, *non-critical*.
    "milestone": MappingProxyType({
        "line": "{name}: {k} of {n} required {claims} {checked} · {s} {stale}{stale_ids}"
                "{rest}",
        "nothing": "{name}: requires no claim, so nothing can be ready for it — list the "
                   "claims it needs in milestones/{name}.json (\"requires\")",
        "missing": "{n} with no claim file ({ids})",
        "last_export": " · last export {article} by {who}, {when}",
        "list_head": "{n} {milestones}, as last evaluated — `nopekit export <milestone> "
                     "--dry-run` re-runs what each requires",
        "none": "no milestone declared — a milestone is milestones/<name>.json: "
                "{\"description\": \"…\", \"requires\": [\"C1\", …]}",
        "report_head": "Milestones, as last evaluated — `nopekit export <milestone> "
                       "--dry-run` re-runs what each requires:",
    }),
    # The readiness sentence's milestone forms and its hardware clause, in every
    # branch (W13; P2.5a's hand-off), and the limits paragraph (M18.1: "Say so,
    # in the report, every time"). GLOSSARY §9: no *unverified in physical
    # hardware* — Pending build's Never-say.
    "readiness": MappingProxyType({
        # The boundary's (`export` over its re-run, and the package it writes):
        # said plainly. Every other reader reads the cache, and says *ready* as
        # last evaluated (invariant 12; review of P2.5b: `report --milestone`
        # said the boundary's words over a forged cache).
        "ready_for": "{rev} is ready for {m}: every claim it requires is checked against "
                     "the current inputs.",
        "not_ready_for": "{rev} is NOT ready for {m}: {k} of {n} required {claims} {is_} "
                         "unresolved — {groups}.",
        "ready_for_last": "{rev} is ready for {m}, as last evaluated: every claim it "
                          "requires is checked against the current inputs.",
        "not_ready_for_last": "{rev} is NOT ready for {m}, as last evaluated: {k} of {n} "
                              "required {claims} {is_} unresolved — {groups}.",
        "ready_last": "{rev} is ready, as last evaluated: every required claim is {checked} "
                      "against the current inputs.",
        "requires_nothing": "{rev} is NOT ready for {m}: {m} requires no claim, so nothing "
                            "can be ready for it — list the claims it needs in "
                            "milestones/{m}.json (\"requires\").",
        "missing": "{n} with no claim file ({ids})",
        "rebuild": "Rebuild article {article} ({claims}): {moves}.",
        # The status word comes from its row, as every channel's does (D-16):
        # `{Checked}` the term, `{checked}` the word. "on any article", so the
        # clause never reads as P2.1's "checked on an article" said of a pass
        # that does not count (`ReadyIsThePredicate`'s rule).
        "on_article": "{Checked} on an article: {n} ({ids}).",
        "none_on_article": "No claim is {checked} on any article.",
        # Its evaluators "have shown they can fail": qualification's own words
        # are its table's alone (`HUMAN["qualification"]`).
        "limits": "{Checked} does not mean true: its evaluators have shown they can fail, "
                  "not that they are right or enough, and nothing outside the {n} "
                  "{claims} here has been evaluated.",
        "title_for": "{name} — readiness for {m} ({rev})",
        "as_last_evaluated": "Claims {m} does not require are shown as last evaluated: "
                             "`nopekit export {m}` re-runs only the evaluators of the {n} "
                             "it requires.",
        # `report --milestone` (the cache's): nothing was re-run, the required
        # claims included — never the package's line above, which implies they
        # were (review of P2.5b, finding 3).
        "nothing_rerun": "Nothing here was re-run: every claim is shown as last evaluated — "
                         "`nopekit export {m} --dry-run` re-runs the evaluators of the {n} "
                         "it requires, at the boundary.",
    }),
    # A physical claim's latency (W3; GLOSSARY §5: "declared ahead only for a
    # physical evaluator, until an article measures it") — never *duration*,
    # *run time* or *turnaround*.
    "latency": MappingProxyType({
        "declared": "expected {declared} (declared)",
        "measured": "measured {measured} on article {article} (expected {declared})",
        "measured_bare": "measured {measured} on article {article}",
        "none": "no expected latency declared",
        # `why`'s and `claim show`'s row (P2.5b-D19), only where one is declared
        # or measured: an empty row on every physical claim says nothing.
        "row": "latency: {words}",
    }),
    # `export` (P2.5b §2): every line it prints. A boundary *refuses*
    # (GLOSSARY §6); a disagreement is "two outcomes" — the words the filed
    # re-run reads as everywhere after (critique 14 of the design: *disagree*
    # is the status-and-evidence defect's word).
    "export": MappingProxyType({
        "head": "{name} — {description}",
        "rerun": "re-run: {n} {evaluators} at tier {tier}, with their controls — {how}",
        "as_recorded": "every outcome as recorded",
        "differ": "{k} {differs} from the record",
        "rerun_none": "re-run: none — no evaluator settles a claim {m} requires",
        "rerun_model": "re-run: none — the model does not load, so none of the {n} "
                       "{evaluators} {m} requires could run",
        "model_broken": "the model does not load, so none of the {n} evaluators {m} "
                        "requires ran: {why}",
        "not_required": "not required by {m}, unresolved: {groups}",
        "two_outcomes": "[two outcomes] {gate} : recorded {before} at ρ {rho} (entry "
                        "{entry}), a re-run gives {after}{detail}",
        "two_outcomes_records": "[two outcomes] {gate} : {text}",
        "two_outcomes_qualification": "[two outcomes] {gate} : qualified on the record, "
                                      "unqualified when re-run — {why}",
        "would_refuse": "export: would refuse — {reasons}",
        "refused": "export: refused — {reasons}",
        "would_write": "export: would write {path}/ — article {article} · package {package} "
                       "· {n} {files} (dry run: nothing written)",
        "written": "export: {path}/ — article {article} · package {package} · {n} {files}, "
                   "recorded in exports/{m}.json",
        "unresolved": "{id} {word}",
        "reprint": "{id} failed on article {article}, which the design has since moved "
                   "from: building a new article to test it again is a decision — "
                   "nopekit export {m} --proceed --why \"…\"",
        # A fail no reprint can release (review of P2.5b, finding 17): its
        # article is not one an export built and traced.
        "reprint_never": "{id} failed on article {article}, {which}: no pass on a reprint "
                         "releases that fail, so it counts on every design — going ahead "
                         "over it is a decision each time: nopekit export {m} --proceed "
                         "--why \"…\"",
        "reprint_unexported": "which no export built (recorded without --article)",
        "reprint_untraced": "whose export did not trace what its generator read",
        "missing": "{m} requires {id}, which no claim file holds",
        "requires_nothing": "{m} requires no claim",
        # The way out that works (review of P2.5b, findings 12, 20): two
        # outcomes at one ρ are two entries in the cache, and one of them is
        # not this evaluator's output. A re-run cannot clear it (the refused
        # export filed one already, and `check --force` only files another),
        # nor can a go-ahead (D7). *Rejected:* "`nopekit check --force` records
        # the re-run" — what it said, and the next export said it again.
        "disagrees": "{gate}: two outcomes for one read set — its entries in "
                     ".nopekit/verdicts/{gate}/ named above disagree, so one is not this "
                     "evaluator's output: remove the one that is wrong, or find why it "
                     "does not repeat (no re-run and no go-ahead clears it)",
        "generator_errored": "generator errored: {first}",
        "generator_none": "generator wrote no file",
        "generator_outside": "generator wrote {path}, outside its directory",
        "generator_linked": "generator linked {path} into its directory — a package holds "
                            "the bytes it hands the builder, never a link to a project "
                            "file: copy it",
        "generator_load": "generator does not load: {why}",
        "generator_model": "the model does not load, so the generator cannot run: {why}",
        "package_foreign": "out/{m}/{file} was not written by an export of {m}",
        "package_edited": "out/{m}/{file} was edited after export {package}",
        "package_moved": "inputs moved during export: {what} — run nopekit export {m} again",
        "identity": "no git identity: an export names who spent — set git config "
                    "user.name and user.email",
        "legacy": "the project keeps its records in the legacy .nopekit/ledger.json — "
                  "run nopekit check, which migrates it",
        "proceed_shell": "going ahead with unresolved claims is a decision a person records "
                         "in their own shell: they run nopekit export {m} --proceed --why "
                         "\"…\"{why}",
        "proceed_agent": " (this shell is an agent session: {marker} is set)",
        "proceed_pipe": " (stdin is not a terminal)",
        "proceed_why": "--proceed needs --why \"…\": why a person goes ahead is part of the "
                       "decision recorded. Nothing was written.",
        "proceed_dry": "a dry run records no decision — drop --proceed or --dry-run. "
                       "Nothing was written.",
        # The prompt ends as `claim physical`'s does (`HUMAN["signing"]["type"]`):
        # one convention for every line a person answers by typing a name.
        "proceed_prompt": "go ahead over {groups}? type {m} to record that decision "
                          "(anything else records nothing): ",
        "proceed_nothing": "nothing to decide: every required claim is checked",
        "decided": "decided by {who}: go ahead over {groups} — {why}",
        "typed": "you typed {typed}, not {m} — nothing was recorded",
        "no_milestone": "no milestone {name!r} — {declared}",
        "declared": "the declared ones are {names}",
        "none_declared": "none is declared: a milestone is milestones/<name>.json",
        "card_head": "test card for article {article}: {n} physical {results} to record, "
                     "{k} {checks}",
        "card_heading": "### Test card for article {article}",
        "card_row": "{id} {statement} — {test} — {latency}",
        "card_command": "nopekit claim physical {id} pass|fail --article {article} "
                        "--evidence <file> --detail \"…\"",
        "card_cross": "cross-check {id} {statement} — {condition}; its evaluators: {gates}",
        # The value decides the outcome (P2.5a-D15), never a typed `fail`: a
        # measurement that agrees is recorded too — E4's denominator — where a
        # hard-coded `fail` was refused for it (review of P2.5b, finding 22).
        "card_cross_command": "nopekit claim physical <id> --article {article} "
                              "--measured <value> --detail \"…\" — the value decides; a "
                              "fail on a cross-check contradicts its evaluator, on its track "
                              "record",
        "no_test": "no test written down: a pass needs one in claims/{id}.json "
                   "(\"mechanism\": {{\"how\": …}})",
        "help": "the boundary that spends: re-run what a milestone requires, refuse while "
                "a required claim is unresolved, and write its package",
        "milestone_help": "the milestone (milestones/<name>.json); none lists them",
        "dry_run_help": "the same run, writing nothing: what the export would do",
        "proceed_help": "go ahead over unresolved required claims — a decision a person "
                        "records in their own shell, typing the milestone's name",
        "why_help": "why the person goes ahead (with --proceed)",
    }),
    # Qualification (GLOSSARY §2, P2.3-D13, D14): every word of the line, the
    # reasons a claim's Gap row gives, `gate show`'s rows, `gate selftest`'s
    # summary and pack rows, `check`'s controls line and `doctor`'s rows. The
    # spine records facts and mints tokens (`verdicts.QualificationFacts`,
    # `Verdict.unqualified`); only this table words them. What it replaced:
    # four vocabularies for one fact — `last selftest: fired`, `6 fired, 0
    # BROKEN`, `re-verified`, and the refusal text the spine minted (`not
    # admitted: PASSED its own known-bad fixture`), reworded here by string
    # surgery until P2.3 rewrote the source.
    "qualification": MappingProxyType({
        "known_good": "known-good",
        "known_bad": "known-bad",
        # A control's outcome on the line: GLOSSARY §1's outcome words, `not
        # run` for a known-good control that does not exist (§2's own reason
        # for known-bad shown), `reads the current design` for one handed the
        # live design (GLOSSARY §1: a *candidate* is an alternative design with
        # a disposition, SPEC decision 15; the design in the checkout is the
        # current design).
        "outcome": MappingProxyType({"pass": "pass", "fail": "fail", "errored": "errored",
                                     "skipped": "skipped", "not-run": "not run",
                                     "live": "reads the current design",
                                     # P2.4-D19: it passed outside its own
                                     # operating context.
                                     "outside": "outside its operating context"}),
        # A known-bad control declared `expect="error"` that raised, as declared.
        "raised": "fail (raised, as declared)",
        "sep": " · ",
        "id_sep": " : ",
        "mutation": "mutation {fails}/{conclusive} fail",
        "none": "mutation 0 conclusive",
        "inconclusive": " ({k} inconclusive)",
        "none_made": " (none made: {why})",
        "why": MappingProxyType({"no-limit": "no value against a limit",
                                 "at-limit": "its value is at its limit",
                                 "tier": "tier {tier}"}),
        "could_not_run": "mutation could not run",
        "could_not_finish": "mutation could not finish",
        "walk_errored": "mutation errored",
        # One segment per channel fact (review of P2.3: `channels differ` was
        # printed for channels:check too, where both controls hand the SAME
        # keys — one word for two facts, the conflation D8 fixed for `none
        # made` — and an author who "fixed" the channels got the line again).
        "channels": "channels differ",
        "check_channel": "known-good and known-bad via ctx.extra",
        "ledger": "check run reads another ledger",
        # P2.4 (critique 1): the known-good value moved with a limit it read.
        # No *goalpost* on a human channel (GLOSSARY §1: the acceptance
        # condition, or its limit — review of P2.4).
        "goalpost": "value moves with its limit",
        "blocker": MappingProxyType({"two-outcomes": "two outcomes",
                                     "tier": "outcomes differ by tier",
                                     "differs": "outcome differs from its cached entry",
                                     # Review of P2.4: the writer made an entry
                                     # its own reader refuses — a defect, held.
                                     "unwritable": "qualification not recorded"}),
        "qualified": "→ qualified",
        "unqualified": "→ unqualified",
        # The reason after `unqualified: <evaluator> : ` — the FIRST fact that
        # does not hold, in the rule's order (P2.3-D15), by the token's kind.
        "reason": MappingProxyType({
            "known-bad:pass": "known-bad pass",
            "known-bad:errored": "known-bad errored: {text}",
            "known-bad:skipped": "known-bad skipped itself: {text}",
            "known-good:fail": "known-good fail",
            "known-good:errored": "known-good errored: {text}",
            "known-good:skipped": "known-good skipped itself: {text}",
            "known-good:not-run": "known-good not run",
            "known-good:live": "known-good control reads the current design",
            "known-good:outside": "known-good outside its operating context",
            "goalpost:moves": "its known-good value moves when the acceptance condition it "
                              "reads ({text}) moves: a value is measured, never chosen by the "
                              "limit it is judged against",
            "channels:differ": "known-good and known-bad reach it through different channels "
                               "(ctx.extra: known-bad {{{bad}}}, known-good {{{good}}})",
            "channels:check": "its controls reach it through ctx.extra, which a check run never "
                              "hands it (known-bad {{{bad}}}, known-good {{{good}}})",
            "channels:ledger": "its check run read ledger {keys} at a value no qualification "
                               "run read: hand its known-good design the same claims",
            "mutation:pass": "mutation {text} fail",
            "mutation:could-not-run": "mutation pass could not run: {text}",
            "mutation:could-not-finish": "mutation pass could not finish: the values that move "
                                         "its value need more than {text} runs",
            "mutation:errored": "mutation pass errored and did not repeat it: {text}",
            "control:two-outcomes": "two control outcomes recorded for identical inputs "
                                    "({text})",
            "control:tier": "qualification differs by ctx.tier ({text}): unqualified on one "
                            "tier's path",
            "control:differs": "control outcome differs from its cached entry ({text})",
            "control:unwritable": "its qualification could not be recorded — nopekit made "
                                  "a control entry its own reader refuses ({text}); a defect "
                                  "to report, and the next check run tries again",
            "qualification:not-yet": "not yet qualified at this version — {how}",
        }),
        # `channels:ledger` over an acceptance condition (P2.4's `acceptance:` and
        # `acceptance-shape:` keys): its own words, never the raw keys. What
        # slipped through (review of P2.4): the reason printed `ledger
        # acceptance-shape:C1` and said "hand its known-good design the same
        # claims" — copying the live C1 into CLAIMS, the coupling D2 measured as
        # wrong (the live C1 at 0.4 read `known-good fail`).
        "acceptance_ledger": "the acceptance condition of {claims} is not one a qualification "
                             "run read, and only a limit its qualification moved may differ: "
                             "state {claims} in selftest/known_good.py CLAIMS with the same "
                             "quantity, comparator and units, keeping the limit it was "
                             "calibrated at",
        # What to do, after a pack-mode problem's reason (`packs._unqualified_problem`),
        # by the token's kind; none where the reason says it.
        "remedy": MappingProxyType({
            "known-bad:pass": "the fixture is not bad in the way this evaluator checks, "
                              "or the evaluator is a logger",
            "known-good:fail": "the known-good fixture is not good or the evaluator is "
                               "wrong, and its known-bad control shows nothing until one "
                               "of them is fixed",
            "channels:differ": "declare a known-good fixture (NegativeControl.good) that "
                               "hands it the same keys",
        }),
        # A prerequisite that does not pass a dependent's known-bad control
        # (P2.2-D13): `gate selftest`'s note and `pack validate`'s problem.
        "isolation": "control not isolated — its prerequisite {need} does not pass "
                     "{gate}'s known-bad control ({word}: {body})",
        "isolation_fix": "; the guard pre-empts the control wherever both run. Make the "
                         "control move only what {gate} judges, or drop the edge",
        "how": MappingProxyType({"plain": "the next check run qualifies it",
                                 "tier": "nopekit check --tier {tier} qualifies it",
                                 # A dependent its prerequisite prunes: no check run
                                 # reaches its qualification until the root holds
                                 # (review of P2.3: it was promised the next one).
                                 "once": "it qualifies once {root} is established"}),
        # `gate show`'s `qualification:` row, for the states with no line.
        "pending": "due to re-qualify — {moved} moved; the next check run re-qualifies it",
        "undemonstrated": "not yet qualified at this version — the next check run qualifies it",
        "last": "(last: {line})",
        # `gate show`'s detail rows under it.
        "detail": MappingProxyType({
            "known_good": "known-good", "known_bad": "known-bad", "mutation": "mutation",
            "not_mutated": "not mutated", "why": "why",
            "none": "none: no known-good control exists for it (a pack's "
                    "selftest/baseline.json, a project's selftest/known_good.py, or a "
                    "good= fixture)",
            "baseline": "selftest/baseline.json", "known_good_py": "selftest/known_good.py",
            "value": "{measured} (limit {limit})",
            "result": "{key} {before} -> {after}: {outcome}",
            "inconclusive": "{key} -> {after}: {outcome} ({why})",
            "no-limit": "none: it reports no value against a limit",
            "at-limit": "none: its value is exactly at its limit",
            "tier": "none: the walk runs at tier 0, and this evaluator is tier {tier}",
            "budget": "it could not finish: the values that move its value need more runs",
            # A template: the ladder's ends and the margin are the walk's own
            # constants (`gates.MUTATION_RUNGS`, `MUTATION_MARGIN`), filled when the
            # row is rendered — never a second home for the numbers (review of
            # P2.3: retuning the margin would have left this saying 15%).
            "never-lands": "from x{lo} to x{hi} its value never landed {margin}% past its "
                           "limit",
            "word": "a word: not walked", "zero": "zero: not walked", "none_value": "None: "
            "not walked", "not-finite": "not a finite number: not walked",
            "other": "not a number, a flag or a list of numbers: not walked",
            "budget_key": "the walk's budget ran out before it",
            # One row per run with a limit moved (`gates.goalpost_runs`).
            "goalpost": "limit moved",
            "goalpost_row": "{key} {end} -> {limit}: {outcome}, {value}",
            "ends": MappingProxyType({"limit": "limit", "limit_hi": "upper limit"}),
            "no_value": "no value",
        }),
        "selftest_summary": "{n} evaluators in {t}: {q} qualified, {u} unqualified, "
                            "{s} skipped",
        "pack_row": "{pack} ({origin}) : {q} qualified",
        "pack_unqualified": ", {u} unqualified",
        "pack_skipped": ", {s} skipped",
        "controls": "controls: {run} run, {preserved} preserved, {requalified} re-qualified",
        "doctor": MappingProxyType({
            "ok": "every evaluator qualified at its version",
            "unqualified": "{n} evaluator(s) unqualified: {list}",
            "also_waiting": "; {n} more not yet qualified at their version",
            "not_yet": "{n} evaluator(s) not yet qualified at their version: {list}",
            "known_good_ok": "every project evaluator has a known-good control",
            "known_good": "{n} project evaluator(s) with no known-good control ({list}): "
                          "each reads \"known-good not run\", so its claims read Gap; write "
                          "selftest/known_good.py's context(ctx) returning the design every "
                          "control is one change from, or declare a good= fixture",
        }),
        "help": "run each evaluator's known-good and known-bad controls, and the mutation "
                "pass for one not from a bundled pack; exits 1 on any unqualified evaluator",
    }),
    # SPEC decision 13: what would settle a claim, and the cross-check of the
    # evaluators its mechanism names (never coverage, never a status). Never
    # "not run" (Open's word): a mechanism "has yet to run".
    "mechanism": MappingProxyType({
        # The label apart from the body (review of phase 1): the report's gap
        # section puts its own bold label in front, and read "**Mechanism:**
        # mechanism: automated — …".
        "line": "mechanism: {body}",
        "body": "{by} — {how}",
        "unsaid": "{by} — what would settle it is not written down: say it in "
                  "claims/{id}.json (\"mechanism\": {{\"how\": …}})",
        "names": "evaluators it expects: {evaluators}",
        "unregistered": "{id}'s mechanism names {evaluator}, which is not registered here — "
                        "no status moves; install the pack that provides it, or fix the "
                        "name in claims/{id}.json",
        # Never "tag the claim for it" (review of phase 1): tags are coverage,
        # so that advice turned the cross-check into coverage — C7 (first
        # mode) read Checked on the bearing-stress pass once tagged `bearing`.
        "uncovered": "{id}'s mechanism names {evaluator}, which is not one of {id}'s "
                     "evaluators (it is filed under {filed}) — no status moves; it "
                     "settles another claim's quantity: fix the name in "
                     "claims/{id}.json, or name an evaluator that computes {id}'s own",
        "filed_none": "nothing",
        "warning": "warning: {line}",
        "doctor_ok": "every evaluator a claim's mechanism names is registered here and "
                     "covers that claim",
        "doctor_none": "no claim's mechanism names an evaluator",
        "doctor_warn": "{n} evaluator name(s) in claims' mechanisms do not match the "
                       "registry: {list}",
        "modelled_part": "a pack's evaluator can check a modelled part of {id}; its pass "
                         "never settles {id} — {by} does",
        "empty": "nothing to list: no claim reads {gap}, {pending_build} or {assumed}",
        "footer": "{n} {claims} whose mechanism has yet to run: {counts}. Name the "
                  "quantity, try the analytic answer first, and only then propose a "
                  "solver — with its real cost said out loud.",
        "need": "gap record {id} {quantity} ({word})",
        "no_match": "no installed pack settles this vocabulary — this is the extension "
                    "protocol's trigger (docs/EXTENSION_PROTOCOL.md)",
        # A physical, judged or assumed claim (review of phase 1): the protocol
        # never fires there, so no pack is not its trigger.
        "no_match_settled": "no installed pack checks a modelled part of this — and "
                            "none is needed: {by} settles it, never a solver",
        "footer_settled": "{n} {claims} whose mechanism has yet to run: {counts}. Each "
                          "is settled by its mechanism — a test on an article, a "
                          "person's judgment or an owner — never by a solver.",
    }),
    # SPEC decision 12: what the person asked for, rolled up from its claims by
    # `claims.requirement_statuses`, the one producer. Never a status of its
    # own: the eight words, and *ready* stays the claims'.
    "requirement": MappingProxyType({
        "intro": "What the person asked for, in their words. Each reads the worst status "
                 "among the claims that serve it, and one no claim serves reads {gap}. "
                 "Ready is judged on the claims a milestone requires, never on these.",
        "md_row": "- **{id}** *({word})* {statement} — {claims}",
        "group": "{ids} {word}",
        "sep": " · ",
        "no_claim": "no claim serves it",
        "line": "requirements {n} — {items}",
        "item": "{id} {word}",
        "item_worst": "{id} {word} ({ids})",
        "item_none": "{id} {word} (no claim)",
        # D18 carried up (review of phase 1): a requirement over a claim the
        # resolver calls Checked while its evidence says otherwise is never a
        # bare "checked" — the claim rows list that claim as a contradiction.
        "item_disagree": "{id} {word} (status and evidence disagree: {ids})",
        "md_disagree": "**status and evidence disagree: {ids}** — ",
        "why_disagree": "status and evidence disagree on {ids} — the resolver and the "
                        "verdicts disagree, a defect to report",
        "more": "+{k} more",
        "more_unresolved": "+{k} more ({u} unresolved)",
        "why_head": "requirement  {id}  [{word}]",
        "why_source": "source: {source}",
        "why_claims": "CLAIMS ({n})",
        "why_none": "(none — no claim names {id} in \"requirements\", so it reads {gap}: "
                    "write a claim that settles it, and name {id} there)",
        "serves": "serves: {ids}",
        "serves_missing": "{id} (no requirements/{id}.json)",
        "doctor_ok": "{n} requirement(s), each served by a claim",
        "doctor_none": "none recorded — a requirement is requirements/<id>.json: the "
                       "person's words",
        "doctor_unserved": "{ids}: served by no claim — each reads {gap} until a claim "
                           "names it in \"requirements\"",
        "doctor_dangling": "claims/{claim}.json names requirement {id}, which has no "
                           "requirements/{id}.json",
    }),
    # SPEC 14, §0.2 (architecture phase 2): what lost, why, and what would
    # bring it back — `claims.rejection_rows`' tokens in words. A condition on
    # a claim that is not Checked says so; it never silently reads false.
    "rejection": MappingProxyType({
        "types": MappingProxyType({
            "infeasible": "infeasible", "dominated": "dominated",
            "preferred_against": "preferred against", "unevaluated": "unevaluated",
            "untyped": "untyped"}),
        "recorded": "preferred against, recorded by {name} ({when})",
        "not_recorded": "preferred against, not recorded by {name}",
        "condition": "{claim} {quantity} {comparator} {value}",
        "holds": "holds: {condition}, now {observed}{gate}",
        "does_not_hold": "does not hold: {condition}, now {observed}{gate}",
        "cannot": "cannot be evaluated: {claim} is {status}",
        "cannot_no_claim": "cannot be evaluated: {claim} is not a claim",
        "cannot_no_value": "cannot be evaluated: no value of {claim} is compared with its "
                           "acceptance condition",
        "cannot_no_margin": "cannot be evaluated: {gate} gives {claim} no margin ({detail})",
        "cannot_no_limit": "cannot be evaluated: {claim} states no limit",
        "cannot_band": "cannot be evaluated: {claim}'s acceptance condition is a band",
        "margin_why": MappingProxyType({
            "no-value": "it gave no value", "no-limit": "it gave no limit",
            "band": "its limit is a band", "no-side": "its comparator has no side",
            "zero-limit": "its limit is zero",
            "disagrees": "its side and its outcome disagree",
            "no-comparator": "it names no side of its limit",
            "no-verdict": "it gave no usable verdict"}),
        "text": "not machine-checkable: {text}",
        "none": "no return condition",
        "input": "source: input {input}",
        "facts": "{type} · {condition}",
        "may_return": "may return: {value} — rejected in decision {decision} ({type}); {state}",
        # `decide`'s static row and the generated log: never a live state (the
        # log is a generated document; the row is what was just written).
        "returns_if": "returns if {condition}",
        "returns_text": "returns if (not machine-checkable) \"{text}\"",
        # The generated log's phrase: it is regenerated only by `report --write`,
        # so it never says whether the person recorded it (a state that moves
        # without the log), only where to read it.
        "named": "preferred against, naming {name} — nopekit why {id} says whether they "
                 "recorded it",
        "records_it": "{name} records it in their own shell: nopekit prefer {id}",
        "doctor_ok": "{n} decision(s), {m} rejection(s): every pointer resolves, every "
                     "preference recorded",
        "doctor_none": "no decision records a rejected alternative",
        "doctor_dangling": "{where} names {what}, which has no {home}",
        "doctor_orphan": "preferences/{id}.json: no decisions/{id}.json holds that decision",
        "doctor_unrecorded": "{k} preferred_against rejection(s) not recorded: {items}",
        "doctor_unrecorded_item": "{decision} ({value}, by {name}) — {name} runs: nopekit "
                                  "prefer {decision}",
    }),
    # SPEC 38: where an evaluator's or a proposer's verdict logic comes from.
    # Each word equals its token; shown, never a status. A basis word is said
    # beside "basis" (GLOSSARY §6: `basis established`, apart from invariant
    # 10's *prerequisite not established*) — review of phase 2.
    "basis": MappingProxyType({
        "established": "established", "sourced": "sourced", "model-only": "model-only",
        "undeclared": "undeclared",
        "doctor_ok": "every evaluator declares its basis",
        "doctor_undeclared": "{n} evaluator(s) declare no basis and show as undeclared: "
                             "{ids}",
        "doctor_inputs": "{k} input(s) say they were proposed by something no discoverable "
                         "pack declares: {ids}",
        "proposed_by": "proposed by {id} (basis {basis})",
    }),
    # `decide`'s per-rejection flags (SPEC 14): each refusal writes nothing.
    "decide": MappingProxyType({
        "part_first": "{flag} applies to the --rejected before it, and none comes before "
                      "it. Nothing was written.",
        "part_twice": "{flag} is given twice for \"{value}\". Nothing was written.",
        "both": "--returns-if and --returns-text both given for \"{value}\" — a return "
                "condition is one or the other. Nothing was written.",
        "bad_type": "--type \"{v}\" is not a rejection type{guess} — one of infeasible, "
                    "dominated, preferred_against, unevaluated. Nothing was written.",
        "grammar": "--returns-if \"{v}\" is not a return condition: say \"<claim> "
                   "margin|value|limit <|<=|>|>= <number>\", e.g. \"C1 margin > 0.02\"; a "
                   "condition in words goes in --returns-text. Nothing was written.",
        "no_claim": "--returns-if names {cid}, which is no claim (claims/{cid}.json) — check "
                    "evaluates the condition against that claim. Nothing was written.",
        "no_input": "--input {aid!r} is no input (inputs/{aid}.json){close}. Nothing was "
                    "written.",
        "preferred_needs_by": "a preferred_against rejection is a person's preference: name "
                              "them with --by \"<their name, as git knows them>\"; they "
                              "record it with nopekit prefer <decision id>. Nothing was "
                              "written.",
        "by_needs_type": "--by names whose preference a rejection is, and \"{value}\" is not "
                         "--type preferred_against. Nothing was written.",
        "type_help": "the --rejected before it: infeasible, dominated, preferred_against "
                     "(a person's preference, recorded with nopekit prefer) or unevaluated",
        "by_help": "the --rejected before it is this person's preference (with --type "
                   "preferred_against), named as git knows them",
        "returns_if_help": "the --rejected before it returns when \"<claim> "
                           "margin|value|limit <op> <number>\" holds, e.g. \"C1 margin > "
                           "0.02\" — check evaluates it",
        "returns_text_help": "what would bring the --rejected before it back, in words — "
                             "shown, never evaluated",
        "input_help": "the input (inputs/<id>.json) the --rejected before it rests on",
    }),
    # `nopekit prefer` (SPEC 14, invariant 13): the person's channel for a
    # preference, the shape of `claim physical`'s owner path.
    "prefer": MappingProxyType({
        "help": "record your preference against a rejected alternative, typed in your own "
                "shell; the rejection's \"by\" must name you as git does",
        "value_help": "which preferred_against alternative, by its value, when the decision "
                      "names you for several",
        "who": "--who is not accepted: who records a preference is read from git's identity "
               "(git config user.name and user.email), never typed. Nothing was written.",
        "when": "--when is not accepted: a preference is dated when it is recorded. Nothing "
                "was written.",
        "no_decision": "no decision {id!r} — decisions/ holds each one, and nopekit why "
                       "<decision id> shows one. Nothing was written.",
        "none_preferred": "decision {id} has no preferred_against rejection — nothing in it "
                          "is a person's preference to record. Nothing was written.",
        "channel": "a preference counts only as its person records it, typed in their own "
                   "shell, never from an agent session or a script{why}. Nothing was "
                   "written. Ask {names} to run: nopekit prefer {id}",
        "not_by": "decision {id} names {names} for its preferred_against rejections, and this "
                  "shell's git identity is {who!r} — only the person named records it: run "
                  "it in their shell, or name them in \"by\" as git names them. Nothing was "
                  "written.",
        "which": "decision {id} names you for {n} preferred_against rejections ({values}) — "
                 "name one with --value. Nothing was written.",
        "no_value": "decision {id} names you for no preferred_against rejection {value!r} — "
                    "it names you for {values}. Nothing was written.",
        "already": "{name}'s preference against {value!r} is already recorded ({when}) for "
                   "the rejection as it reads now. Nothing was written.",
        "row": "you record: your preference against {value!r} — {why}",
        "returns_row": "reconsider: {condition}",
        "recorded": "recorded {name}'s preference against {value!r} in preferences/{id}.json "
                    "(entry {n})",
    }),
    # Architecture phase 3a (SPEC 18, 24): `nopekit round`'s one paragraph, and
    # the round record's state as `status` and `doctor` say it. `{path}` is
    # `rounds.ROUND_REL`, filled by the caller: the file's name has one home.
    # *Ready* is said as last evaluated (invariant 12): nothing a round reads
    # was re-run at a boundary.
    "round": MappingProxyType({
        "help": "end a round: a tier-0 check, the site rebuilt when site/ exists, and {path} "
                "written when anything it records moved; with --commit, a commit of every "
                "file in the project that git does not ignore, as a listed person; never "
                "blocks",
        # Architecture phase 6 (SPEC 24 with §0.3): the round's commit, the Stop
        # hook's message, the commit message, and doctor's `people` row.
        "commit_help": "then commit every file in the project's directory that git does not "
                       "ignore (one over 50 MiB or named like a secret is named instead), only "
                       "when git's identity is one of .nopekit/project.json's people; never "
                       "pushes",
        "hook_help": "Claude Code's Stop hook: read the hook's JSON on stdin, run --commit, "
                     "print one JSON object; always exits 0",
        "committed": " Committed {oid} as {who}: {n} {files}.",
        "nothing": " Nothing to commit: no file in the project's directory changed.",
        # The acceptance run after phase 3b: nothing staged, and something
        # named below — "no file changed" beside "not staged: .env" would
        # contradict itself.
        "nothing_named": " Nothing to commit but what a round never stages.",
        "no_repository": " Not committed: the project is in no git repository (`git init` "
                         "starts one), or git is not on PATH.",
        "no_identity": " Not committed: git has no user.name and user.email configured here.",
        "no_people": " Not committed: .nopekit/project.json lists no people; a round commits "
                     "only as a person listed there.",
        "not_listed": " Not committed: git's identity here, {who}, is not in "
                      ".nopekit/project.json's people.",
        "committer_not_listed": " Not committed: git's committer here, {who} "
                                "(committer.name and committer.email, or GIT_COMMITTER_*), "
                                "is not in .nopekit/project.json's people.",
        "ignored": " Not committed: the enclosing git repository ignores this project "
                   "(.nopekit/project.json is ignored), so no change here is ever listed; "
                   "un-ignore the project's directory, or `git init` in it.",
        "in_progress": " Not committed: a {operation} is in progress in this repository; the "
                       "next round commits after it ends.",
        "detached": " Not committed: HEAD is detached; a round commits only on a branch.",
        "newer_record": " Not committed: the round record was written by a newer nopekit.",
        "add_failed": " Not committed: git did not stage the round's files ({why}).",
        "refused": " Not committed: git refused the commit ({why}); the round's files are "
                   "left staged.",
        "unlisted_changes": " Not committed: git did not answer when asked which files "
                            "changed.",
        "timeout": " Not committed: git commit did not finish in {s} s (a slow commit hook?); "
                   "the round's files are left staged.",
        "secret": " Not staged, named like a secret: {paths}.",
        "too_large": " Not staged, over 50 MiB: {paths}.",
        "not_files": " Not staged, not a file: {paths}.",
        "prose_behind": " Board text written before the latest results: {subjects} — read it "
                        "against the page, rewrite it, then `nopekit site stamp <board>`.",
        "paths_more": ", and {k} more",
        "hook_not_run": "nopekit round not run: {why}. Nothing was committed.",
        "hook_crash": "nopekit round crashed ({kind}: {line}); the round may be incomplete. "
                      "Run `nopekit round` in the project to see the traceback.",
        "commit_subject": "round {n}: {what}",
        "commit_first": "the first round record",
        "commit_compact": MappingProxyType({
            "statuses": "{k} {statuses} moved", "verdicts": "{v} new {verdicts}",
            "instructions": "instructions moved"}),
        "commit_files": "{n} {files} committed: {groups}.",
        "commit_earlier_one": "Round {a} was not committed; this commit holds it too.",
        "commit_earlier_many": "Rounds {a} to {b} were not committed; this commit holds them "
                               "too.",
        "commit_secret": "Not committed, named like a secret: {paths}.",
        "commit_too_large": "Not committed, over 50 MiB: {paths}.",
        "commit_not_files": "Not committed, not a file: {paths}.",
        "commit_parts": MappingProxyType({
            "records": "records", "model": "the model", "evaluators": "evaluators",
            "generators": "generators", "verdicts": "verdicts", "site_text": "site text",
            "site": "the site", "trace": "the trace", "packs": "packs",
            "project": "project files", "round": "the round record",
            "files": "other files"}),
        "commit_changed": "{parts} changed",
        "people_ok": "{n} listed ({names}); git's identity here is listed, so rounds commit",
        "people_none": "none listed — rounds make no commit; the person adds themselves to "
                       "\"people\" in .nopekit/project.json as {{\"name\": \"...\", "
                       "\"email\": \"...\"}}",
        "people_not_listed": "{n} listed ({names}); git's identity here, {who}, is not one of "
                             "them — rounds make no commit",
        "people_no_identity": "{n} listed; git has no user.name and user.email here — rounds "
                              "make no commit",
        "people_committer_not_listed": "{n} listed ({names}); git's committer here, {who}, "
                                       "is not one of them — rounds make no commit",
        "people_no_repo": "{n} listed; the project is in no git repository — rounds make no "
                          "commit (`git init`)",
        "written": "round {n}: {changes}.",
        "first": "round 1: the first round record.",
        "replaced": "round {n}: the last round record was {how}, so nothing is compared.",
        "replaced_how": MappingProxyType({"edited": "edited by hand",
                                          "unreadable": "unreadable"}),
        "unchanged": "round {n} stands: nothing it records moved.",
        "newer": "round: {path} was written by a newer nopekit (schema {schema}); this one "
                 "does not rewrite it.",
        "ready": "Ready, as last evaluated.",
        "not_ready": "NOT ready, as last evaluated: {k} of {n} required {claims} {are} "
                     "unresolved.",
        "check_ran": "Tier-0 check: {executed} run, {cached} from the cache.",
        "check_not_run": "Tier-0 check not run: {why}.",
        "site_built": " Site built.",
        "site_warnings": " Site built with {n} {warnings} — `nopekit site build` lists them.",
        "site_failed": " Site not built: {why}.",
        "wrote": " Wrote {path}.",
        "not_run": "round not run: {why}.",
        "no_project": "round: no nopekit project here — nothing to record.",
        "flip": "{id} {before} -> {after}",
        "appeared": "{id} new ({after})",
        "gone": "{id} gone (was {before})",
        "more": "and {n} more",
        "verdicts": "{n} new {verdicts} ({ids})",
        "ids_more": "+{k} more",
        "instructions": "instructions moved ({paths})",
        "instructions_unrecorded": "instructions not recorded (the model does not load)",
        "no_status": "no status moved ({what} moved)",
        "moved": MappingProxyType({"records": "the records", "verdicts": "the verdict cache",
                                   "design": "the design", "trace": "the trace",
                                   "resolution": "the resolution (an evaluator's code, its "
                                                 "controls, a pack or a tool)"}),
        "state_head": "round record: {line}",
        "state_absent": "none — `nopekit round` writes the first",
        "state_current": "{round}current with the records, the verdict cache and the design",
        "state_behind": "{round}behind the records — {what} moved since it was written; "
                        "`nopekit round` writes the next",
        "state_edited": "{round}edited by hand — its digest does not match what it holds; "
                        "`nopekit round` writes it again, and nothing reads it for truth",
        "state_unreadable": "does not read ({why}) — `nopekit round` writes it again",
        "state_newer": "written by a newer nopekit (schema {schema}) — this one neither reads "
                       "nor rewrites it",
        "graph_ok": "{n} nodes, {m} edges ({k} rests on, {r} resolves)",
        "graph_untraced": "; derivation not traced yet — each rests-on edge is a direct read",
        "graph_traced": "; derivation {traced}",
        "traced_at": "traced at round {r}",
        "traced": "traced (no round record named it)",
        # Architecture phase 3b: what the trace observed, and amber, in `why`.
        "amber_flips": "amber: flips — {choice} {step} ({aid}, not confirmed) gives "
                       "{evaluator} {measured} against {limit} {units}; shown beside Checked, it "
                       "changes no status",
        "amber_holds": "amber: holds — ±10% on {choices} ({aids}) leaves it Checked",
        "amber_unclear": "amber: could not tell — {token} at {choice} {step}",
        "amber_not_current": "amber: not current — {why}; `nopekit model trace`",
        "amber_untraced": "amber: not traced — {why}",
        "moves": "moves: {items} — {traced}",
        "moves_none": "moves: nothing at ±10%",
        "moves_raised": "moves: not observed — both moved builds raised {type}",
        "moves_raised_one": "the {step} build raised {type}: nothing observed that way",
        "moves_size": " (an integer: moved {lo} and {hi})",
        "not_moved": "not moved by the trace: {word}",
        "derived_from": "derived from: {items} — {traced}",
        "after_of": "after: {before} · before: {after} (inferred from the trace: it moves with "
                    "every choice that moves each of them, and with more)",
        "ties": "moves together with: {ids}; the trace cannot order them",
        "single": "moved by one choice only; the trace does not order it",
        "unmoved": "not seen to move under any ±10% move; that does not show that it depends "
                   "on nothing",
        "changed": "changed",
        "trace_started": " Tracing the derivation in the background (log {log}).",
        "trace_amber": " Re-running amber in the background (log {log}).",
        "trace_running": " A trace is running already (log {log}).",
        "trace_incomplete": " The last trace stopped before it finished; `nopekit model trace` "
                            "tries again.",
        "trace_failed": " The trace did not start: {why}.",
        # `why`'s lines (SPEC 10, 19): what reads a value, what sources it, and
        # what a claim rests on, resolves or is resolved by.
        "read_by": "read by: {ids}",
        "read_by_none": "read by: none — no evaluator's verdict on record read it",
        "sourced_from": "sourced from: {items}",
        "sourced_from_none": "sourced from: nothing recorded",
        "source_assumption": "assumption {id} ({word})",
        "source_input": "input {id}",
        "derived_from_untraced": "derived from: not traced yet",
        "value_head": "value {name}{value}   (derived by build() in {entry})",
        "rests_on": "rests on: {items}",
        "rests_on_item": "{id} ({word}; {via})",
        "rests_on_via": "{evaluator} read {value}",
        "rests_on_untraced": "rests on, through derived values: not traced yet — only the "
                             "values its evaluators read directly are followed",
        "resolves": "resolves: {items}",
        "resolved_by": "resolved by: {items}",
        "item": "{id} ({word})",
        "item_missing": "{id} (no such claim)",
    }),
    # `nopekit propose` (SPEC 22, 25): a pack's tool proposes, never settles.
    # The noun "proposer" stays in keys and flags (SPEC §0.9).
    "propose": MappingProxyType({
        "help": "run a tool a pack ships to propose options or evidence, and record each "
                "file it writes as an input — a proposal settles nothing",
        "row": "{id}  basis {basis}  {description}  (pack {pack})",
        "footer": "nopekit propose <id> [arguments] runs one and records each file it writes "
                  "as an input",
        "empty": "no discoverable pack ships anything to propose — a pack declares it in "
                 "pack.json's provides_proposers",
        "errored": "{id} exited {code}; nothing was recorded. Its last lines: {tail}",
        "timeout": "{id} ran past --timeout {t:g} s and was stopped; nothing was recorded",
        "outside": "{id} wrote outside $NOPEKIT_PROPOSAL_DIR while it ran: {paths}; nothing "
                   "was recorded — a proposal writes only into that directory, and what it "
                   "wrote here is not undone: git status shows it",
        "outside_more": " and {n} more",
        "none": "{id} wrote no file; nothing was recorded",
        "known": "{where} is already recorded as {aid} — its record is unchanged",
        "done": "{n} input(s) recorded, proposed by {id} (basis {basis}). A proposal "
                "settles nothing: extract what each shows, and let an evaluator check what "
                "it is the source of.",
        "desc": "proposed by {id}",
        "ingest_known": "{where} is already recorded as {aid} {was}; its record is unchanged",
        "ingest_was_none": "with no proposer",
        "proposer_help": "what produced this file (a pack's provides_proposers id), when the "
                         "agent ran it by hand",
        "kind_help": "the kind of every file it writes (default: from each extension)",
        "desc_help": "a description for every file it writes (default: proposed by <id>)",
        "timeout_help": "seconds before it is stopped (default 600)",
        "args_help": "what the script is handed; a flag of the script's goes after --, as in "
                     "nopekit propose <id> -- --limit 5",
    }),
    # `nopekit model trace` and every reader of the trace and of amber
    # (architecture phase 3b, SPEC 39). Never "independent": a value not seen
    # to move under a ±10% move is said as not seen to move, and the trace is
    # one point of a nonlinear model (invariant 16).
    "trace": MappingProxyType({
        "help": "rebuild the model in copies with each choice moved -10% and +10%, and record "
                "which derived values moved (the trace) and which passes an assumption's move "
                "flips (amber)",
        "choices_help": "trace only these choices (comma-separated, repeatable); the trace "
                        "file is written when every choice is traced",
        "workers_help": "builds at once (default: {n}, the cores less one, at most 8)",
        "timeout_help": "seconds a build may take (default: the larger of {floor:.0f} and "
                        "{factor:.0f}x the base build)",
        "skip": MappingProxyType({
            "yes-no": "a yes/no choice", "word": "a word", "none": "no value",
            "structure": "a structure", "zero": "zero: no relative move",
            "not-finite": "not a finite number", "fixed": "not settable (init=False)"}),
        "refuse": MappingProxyType({
            "legacy": "this project's records are still in the legacy ledger: `nopekit check` "
                      "migrates them first",
            "no_model": "the model does not load, so nothing can be traced: {why}",
            "unrecorded": "the model's code was not recorded (code loaded from a string or "
                          "exec), so no trace can be keyed to it",
            "unknown_choice": "--choices names {name}, which is not a choice of {entry} (its "
                              "Config){hint}",
            "hint": "; did you mean {hint}?",
            "workers": "--workers must be 1 or more",
            "inside": "its temp directory {base} is inside {clash}: a build's copy would land "
                      "in the tree the trace may not write (set TMPDIR outside the project)",
            "running": "a trace is already running for this project (process {pid}; log "
                       "{log}); wait for it",
            "big": "the project is {size} without .git, out/, site/ and caches, more than the "
                   "1 GiB a trace copies; the largest directories are {dirs}",
            "base_raised": "the design does not build in a copy of the project: {line}",
            "edited": "{path} reads {state}: {line}. Delete it to trace this design again",
            "wrote": "{choice} {step}: the build wrote inside the project: {paths} — the "
                     "trace keeps every build in a copy; make build() write under its own "
                     "directory",
            "wrote_base": "the base build wrote inside the project: {paths} — the trace "
                          "keeps every build in a copy; make build() write under its own "
                          "directory",
        }),
        "head": "trace: {entry}, design {key12} — {n} choices to move by ±10% ({builds} builds "
                "on {workers} workers)",
        "not_nudged": "  not moved: {items}",
        "and_more": " and {n} more",
        "steady": "  base built twice: steady",
        "unsteady": "  base built twice: {names} differ between builds; the trace draws no "
                    "edge to them",
        "progress": "  [{done:>4}/{total}] {choice} {step}: {n} values moved",
        "progress_raised": "  [{done:>4}/{total}] {choice} {step}: raised {type}: {line}",
        "timed_out": "{choice} {step}: no result in {s:.0f} s (timed out)",
        "dead": "{choice} {step}: the build process exited {code} with no result {why}",
        "base_timed_out": "the base build gave no result in {s:.0f} s (timed out)",
        "base_dead": "the base build exited {code} with no result: {why}",
        "environmental": "{choice} {step}: raised {a}, then {b} when run alone — an "
                         "environmental failure",
        "written": "traced: {n} choices moved both ways; {moved} derived values moved, "
                   "{unmoved} not seen to move ({names})",
        "order": "  derives {d} edges · after {a} edges · {t} groups move together · {s} "
                 "values moved by one choice",
        "amber": "amber: {n} automated claims evaluated on {k} assumption-sourced choices; "
                 "{flips}",
        "amber_flip_item": "{id} flips",
        "amber_none": "none flips",
        "wrote": "written: {paths} ({seconds:.0f} s)",
        "current": "trace: current for this design ({path}); amber current — nothing to "
                   "observe",
        "partial": "traced {done} of {total} choices for this design; the trace is written "
                   "when every choice is traced — `nopekit model trace`",
        "incomplete": "trace not written: {n} build(s) did not finish ({items}). The {k} that "
                      "finished are kept for the next run",
        "retry": "  run again with --timeout {suggest:.0f}",
        # amber's reasons, said after "not traced —" or "not current —"
        "amber_why": MappingProxyType({
            "no_trace": "the design has no trace yet",
            "skipped": "the trace does not move {name} ({word})",
            "no_file": "no amber run holds it yet",
            "not_run": "amber did not run on {name}",
            "evaluators": "the evaluators changed",
            "acceptance": "the acceptance condition changed",
            "gate": "{gate} changed",
        }),
        # `status`
        "status_none": "trace: not traced for this design — `nopekit round` starts it in the "
                       "background; `nopekit model trace` runs it here",
        "status_running": "trace: running (process {pid}; log {log})",
        "status_incomplete": "trace: incomplete for this design — {k} build(s) did not "
                             "finish; `nopekit model trace --timeout {s:.0f}` tries again",
        "status_edited": "trace: {path} reads {state} — nothing reads it; delete it and run "
                         "`nopekit model trace`",
        "status_unrecorded": "trace: not traced — {why}",
        "unrecorded_why": "the model's code was not recorded",
        "amber_head": "amber: {items}",
        "status_flips": "flips ({aid} {choice} {step})",
        "status_not_current": "not current ({why})",
        "status_unclear": "could not tell ({token} at {choice} {step})",
        "status_untraced": "not traced",
        "status_item": "{id} {words}",
        # `doctor`
        "doctor_ok": "current for this design: {n} choices moved, {k} not moved; after {a} "
                     "edges, {t} groups move together",
        "doctor_others": "{m} trace files for other designs ({size}); git keeps them; `git rm` "
                         "the ones you do not need",
        # `site build`
        "map_traced": "map: {lines} lines, {boards} boards, {zones} zones, {stations} stations "
                      "in {layers} layers, {feeds} feeds; derivation {traced}",
        # the report's `## Amber`
        "report_heading": "Amber",
        "report_line": "Amber changes no status.",
    }),
    # Architecture phase 5: the front page's words, in ASD-STE100 (`_SITE_WORDS`).
    "site": _SITE_WORDS,
})



#: The PROVEN section's heading, as the report emits it and as every test that
#: inspects that section finds it. The section's qualifier (`_proven_qualifier`)
#: follows it on the same line and is NOT part of it.
#:
#: What slipped through (S-15): invariant 4's tests located the section by a
#: literal copy of this text and read "no heading" as "an empty section", so
#: `assertNotIn(gate, section)` passed on nothing. A rename of the heading —
#: which P2's REPORT.md proposes (PLAN D-14, ask A-11) — would have kept the
#: invariant green while it tested no report at all. Now the report and the tests
#: share this one constant, and the tests fail when the report stops emitting it.
#:
#: Why this value: it is today's heading, so no rendered report changes; METHOD
#: rule 9 and invariant 4 both say PROVEN, and changing the word is a METHOD edit
#: (A-11), so a rename changes this constant's TEXT, never its name. *Rejected:*
#: the qualifier inside the constant — it is prose that changes on its own (P1.2
#: made it "machine-verified, current", P2.1 says checked), and every such edit
#: would move the key the tests search for. *Rejected:* matching any heading
#: containing "PROVEN" — a second section that happened to use the word would be
#: tested in its place. It is the ONE place a human channel still prints a word
#: GLOSSARY §3 retires, allowlisted by name in `test_vocabulary` until A-11.
SECTION_PROVEN = "## What is PROVEN"




#: Caps for the terminal render. The contract is "under ~40 lines for a healthy
#: project"; a *sick* project must still not scroll a terminal off its history,
#: so the lists truncate with an honest count of what was cut and a pointer to
#: the markdown report, which never truncates.
_MAX_TERMINAL_CLAIMS = 14
_MAX_TERMINAL_GAPS = 6
_MAX_REPRODUCE_GATES = 16

