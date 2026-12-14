# SPDX-License-Identifier: Apache-2.0
"""Empirical falsifier scores and score-bar weighing.

Scores start in the middle mechanically by source (never from self-declared
basis prose without external tools), move ONLY from post-manufacture physical
interviews (confirmed climbs, contradicted drops sharply, assumption/manufacturing
causes do not poison a sound falsifier), reset current-version counts when
code changes while keeping prior-version receipts visible, are validated by
`packs.validate` against receipts, never alter verdict `out8` (no N04
collisions), and weigh claim readiness when `project.score_bar > 0`.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from nopekit import claims, gates, report, scores, verdicts
from nopekit.models import (
    Acceptance,
    Claim,
    ClaimKind,
    ClaimStatus,
    Comparator,
    GateSpec,
    Ledger,
    NegativeControl,
    ProjectMeta,
    Tier,
    Verdict,
)


def _spec(
    gid: str,
    *,
    pack: str = "",
    basis: str = "model-only",
    requires_tools: tuple[str, ...] = (),
    requires_python: tuple[str, ...] = (),
    claims_list: tuple[str, ...] = ("C1",),
) -> GateSpec:
    return GateSpec(
        id=gid,
        title=gid,
        tier=Tier.INSTANT,
        pack=pack,
        entry=f"{gid}:check",
        claims=list(claims_list),
        basis=basis,
        requires_tools=list(requires_tools),
        requires_python=list(requires_python),
        negative_control=NegativeControl(fixture="selftest/bad.py", note="known bad"),
    )


class ColdStartPriors(unittest.TestCase):
    def test_from_scratch_starts_at_20(self) -> None:
        spec = _spec("owl.pitch")
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("from-scratch", 20))
        snap = scores.compute_score(prior, source)
        self.assertEqual(snap.score, 20)
        self.assertEqual(snap.prior, 20)
        self.assertEqual(snap.builds, 0)

    def test_self_declared_established_without_tools_is_not_promoted(self) -> None:
        # An agent writing gates/foo.py cannot cheat into solver-pack by
        # putting basis="established" without actually depending on external tools.
        spec = _spec("owl.fake_solver", basis="established")
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("from-scratch", 20))
        self.assertEqual(scores.compute_score(prior, source).score, 20)

    def test_project_gate_wrapping_external_solver_starts_at_50(self) -> None:
        spec = _spec("owl.fem_pitch", requires_tools=("gmsh", "elmer"))
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("solver-project", 50))
        self.assertEqual(scores.compute_score(prior, source).score, 50)

    def test_project_gate_using_generic_mesh_libs_stays_from_scratch_at_20(self) -> None:
        # Generic math/mesh libraries (trimesh, numpy, scipy, manifold3d) do NOT
        # promote a custom project gate out of from-scratch (owl-bench-v2 finding).
        spec = _spec("owl.size", requires_python=("trimesh", "numpy", "manifold3d", "scipy"))
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("from-scratch", 20))
        self.assertEqual(scores.compute_score(prior, source).score, 20)

    def test_project_gate_wrapping_domain_solver_python_lib_starts_at_50(self) -> None:
        spec = _spec("owl.pitch_openwind", requires_python=("openwind", "numpy"))
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("solver-project", 50))
        self.assertEqual(scores.compute_score(prior, source).score, 50)

    def test_pack_gate_sourced_starts_at_45(self) -> None:
        spec = _spec("beam.deflection", pack="beam-euler", basis="sourced")
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("sourced-pack", 45))
        self.assertEqual(scores.compute_score(prior, source).score, 45)

    def test_pack_gate_wrapping_solver_starts_at_55(self) -> None:
        spec = _spec("pcb.drc", pack="pcb-kicad", basis="established",
                     requires_tools=("kicad-cli",))
        source, prior = scores.source_tier(spec)
        self.assertEqual((source, prior), ("solver-pack", 55))
        self.assertEqual(scores.compute_score(prior, source).score, 55)


class EmpiricalUpdatesAndReceipts(unittest.TestCase):
    def test_confirmations_climb_from_scratch_past_bar(self) -> None:
        spec = _spec("owl.pitch")
        source, prior = scores.source_tier(spec)
        receipts = [
            {"kind": "confirmed", "cause": "falsifier", "code_digest": "aaa",
             "when": "2026-12-01T00:00:00Z"},
            {"kind": "confirmed", "cause": "falsifier", "code_digest": "aaa",
             "when": "2026-12-02T00:00:00Z"},
        ]
        # 20 -> 20 + round(80*0.22)=38 -> 38 + round(62*0.22)=52
        snap = scores.compute_score(prior, source, receipts, current_code="aaa")
        self.assertEqual(snap.score, 52)
        self.assertEqual(snap.builds, 2)
        self.assertEqual(snap.confirmations, 2)
        self.assertEqual(snap.contradictions, 0)

    def test_contradiction_drops_solver_pack_below_bar(self) -> None:
        spec = _spec("pcb.drc", pack="pcb-kicad", basis="established",
                     requires_tools=("kicad-cli",))
        source, prior = scores.source_tier(spec)
        receipts = [
            {"kind": "contradicted", "cause": "falsifier", "code_digest": "bbb",
             "when": "2026-12-01T00:00:00Z"},
        ]
        # 55 - max(25, round(55*0.45)=25) = 30 (< default bar 40)
        snap = scores.compute_score(prior, source, receipts, current_code="bbb")
        self.assertEqual(snap.score, 30)
        self.assertEqual(snap.contradictions, 1)
        self.assertLess(snap.score, scores.DEFAULT_SCORE_BAR)

    def test_assumption_and_manufacturing_defects_do_not_poison_falsifier(self) -> None:
        spec = _spec("pcb.drc", pack="pcb-kicad", basis="established",
                     requires_tools=("kicad-cli",))
        source, prior = scores.source_tier(spec)
        receipts = [
            {"kind": "contradicted", "cause": "manufacturing", "code_digest": "bbb",
             "when": "2026-12-01T00:00:00Z"},
            {"kind": "contradicted", "cause": "assumption", "code_digest": "bbb",
             "when": "2026-12-02T00:00:00Z"},
        ]
        snap = scores.compute_score(prior, source, receipts, current_code="bbb")
        self.assertEqual(snap.score, 55)
        self.assertEqual(snap.builds, 0)
        self.assertEqual(snap.contradictions, 0)

    def test_code_edit_resets_current_version_but_keeps_prior_counts(self) -> None:
        spec = _spec("owl.pitch")
        source, prior = scores.source_tier(spec)
        receipts = [
            {"kind": "confirmed", "cause": "falsifier", "code_digest": "old-hash",
             "when": "2026-12-01T00:00:00Z"},
            {"kind": "contradicted", "cause": "falsifier", "code_digest": "old-hash",
             "when": "2026-12-02T00:00:00Z"},
        ]
        snap = scores.compute_score(prior, source, receipts, current_code="new-hash")
        self.assertEqual(snap.score, 20)
        self.assertEqual(snap.builds, 0)
        self.assertEqual(snap.prior_builds, 2)
        self.assertEqual(snap.prior_contradictions, 1)

    def test_pack_validate_refuses_hand_inflated_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = _spec("demo.check", pack="demo", basis="sourced")
            with open(os.path.join(tmp, scores.SCORES_FILE), "w", encoding="utf-8") as fh:
                json.dump({
                    "schema": 1,
                    "gates": {
                        "demo.check": {
                            "score": 95,
                            "prior": 45,
                            "source": "sourced-pack",
                            "builds": 0,
                            "confirmations": 0,
                            "contradictions": 0,
                            "false_alarms": 0,
                            "receipts": [],
                        }
                    },
                }, fh)
            problems = scores.validate_scores(tmp, [spec])
            self.assertTrue(any("computed" in p or "disagrees" in p or "95" in p for p in problems),
                            problems)

    def test_record_receipt_round_trips_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = _spec("demo.check", pack="demo", basis="sourced")
            source, prior = scores.source_tier(spec, in_pack=True)
            snap = scores.record_receipt(
                tmp,
                "demo.check",
                {"kind": "confirmed", "cause": "falsifier", "claim": "C1",
                 "detail": "printed and measured 880 Hz",
                 "when": "2026-12-08T12:00:00Z", "who": "Alex <alex@example.com>"},
                prior=prior,
                source=source,
                current_code="abc123",
            )
            self.assertGreater(snap.score, 45)
            self.assertEqual(snap.builds, 1)
            problems = scores.validate_scores(tmp, [spec])
            self.assertEqual(problems, [])


class ScoreBarWeighing(unittest.TestCase):
    def _ledger(
        self,
        *,
        score_bar: int,
        owner: str = "",
        fallback: str = "",
    ) -> tuple[Ledger, gates.Registry]:
        claim = Claim(
            id="C1",
            kind=ClaimKind.MEASURABLE,
            statement="Whistle plays 880 Hz",
            critical=True,
            acceptance=Acceptance(quantity="freq", comparator=Comparator.GE, limit=800.0,
                                  units="Hz"),
            gates=["owl.pitch"],
            owner=owner,
            fallback=fallback,
        )
        verdict = Verdict(gate="owl.pitch", passed=True, claims=["C1"], detail="880 Hz")
        ledger = Ledger(
            meta=ProjectMeta(name="owl", score_bar=score_bar),
            claims=[claim],
            verdicts=[verdict],
        )
        reg = gates.Registry()
        spec = _spec("owl.pitch", claims_list=("C1",))
        reg.register(spec, lambda ctx: Verdict.passed("owl.pitch", "880 Hz"))
        return ledger, reg

    def test_legacy_score_bar_zero_leaves_pass_checked(self) -> None:
        ledger, reg = self._ledger(score_bar=0)
        source, prior = scores.source_tier(_spec("owl.pitch"))
        gate_scores = {"owl.pitch": scores.compute_score(prior, source)}
        found = claims.compositions(ledger, registry=reg, gate_scores=gate_scores)["C1"]
        self.assertEqual(found.status, ClaimStatus.PASS)
        self.assertEqual(found.cause, claims.ClaimCause.CHECKED)

    def test_low_score_turns_pass_into_gap_and_blocks_ready(self) -> None:
        ledger, reg = self._ledger(score_bar=40)
        source, prior = scores.source_tier(_spec("owl.pitch"))
        gate_scores = {"owl.pitch": scores.compute_score(prior, source)}  # score 20 < 40
        composed = claims.compositions(ledger, registry=reg, gate_scores=gate_scores)
        found = composed["C1"]
        self.assertEqual(found.status, ClaimStatus.UNCLAIMED)
        self.assertEqual(found.cause, claims.ClaimCause.LOW_SCORE)
        blockers = claims.blocking(ledger, reg, gate_scores=gate_scores)
        self.assertEqual([c.id for c, _ in blockers], ["C1"])
        summary = claims.summarise(ledger, reg, gate_scores=gate_scores)
        self.assertFalse(summary["all_required_checked"])
        self.assertTrue(report.reason(found, ledger, ledger.claims[0]))

    def test_human_owner_turns_low_score_into_provisional_still_blocking(self) -> None:
        from types import SimpleNamespace
        ledger, reg = self._ledger(
            score_bar=40,
            owner="Alex <alex@example.com>",
            fallback="accept provisional until prototype test",
        )
        owners = {
            "C1": SimpleNamespace(
                owner="Alex <alex@example.com>",
                reason="accept provisional until prototype test",
            )
        }
        source, prior = scores.source_tier(_spec("owl.pitch"))
        gate_scores = {"owl.pitch": scores.compute_score(prior, source)}
        found = claims.compositions(ledger, registry=reg, owners=owners,
                                    gate_scores=gate_scores)["C1"]
        self.assertEqual(found.status, ClaimStatus.ASSERTED)
        self.assertEqual(found.cause, claims.ClaimCause.PROVISIONAL)
        # Signed-off provisional assumptions do not block `check` (so prototyping
        # can proceed), while `all_required_checked` (ready) stays False.
        self.assertEqual(claims.blocking(ledger, reg, owners=owners, gate_scores=gate_scores), [])
        summary = claims.summarise(ledger, reg, owners=owners, gate_scores=gate_scores)
        self.assertFalse(summary["all_required_checked"])

    def test_confirmed_score_above_bar_settles_claim(self) -> None:
        ledger, reg = self._ledger(score_bar=40)
        source, prior = scores.source_tier(_spec("owl.pitch"))
        snap = scores.compute_score(prior, source, [
            {"kind": "confirmed", "cause": "falsifier"},
            {"kind": "confirmed", "cause": "falsifier"},
        ])
        self.assertGreaterEqual(snap.score, 40)
        found = claims.compositions(ledger, registry=reg, gate_scores={"owl.pitch": snap})["C1"]
        self.assertEqual(found.status, ClaimStatus.PASS)
        self.assertEqual(found.cause, claims.ClaimCause.CHECKED)
        self.assertEqual(claims.blocking(ledger, reg, gate_scores={"owl.pitch": snap}), [])


class ScoreDoesNotTriggerN04(unittest.TestCase):
    def test_score_field_is_outside_out8_and_existing_differs(self) -> None:
        v = Verdict(gate="owl.pitch", passed=True, claims=["C1"], detail="880 Hz")
        out8 = verdicts.out8(v)
        body1 = {
            "gate": "owl.pitch", "rho": "a" * 64, "code": "c" * 64, "spine": "s" * 64,
            "reads": {}, "instruments": {}, "verdict": v.to_dict(), "digest": out8,
            "score": {"score": 20, "source": "from-scratch", "builds": 0},
        }
        body2 = dict(body1, score={"score": 52, "source": "from-scratch", "builds": 2})
        existing = json.dumps(body1, sort_keys=True).encode("utf-8")
        status, _note = verdicts._existing_differs(existing, body2, "owl.pitch",
                                                   f"{'a' * 16}-{out8}", hint="instruments")
        self.assertEqual(status, "exists")


class CircularityDetector(unittest.TestCase):
    def test_flags_pure_config_arithmetic_gate(self) -> None:
        spec = _spec("owl.vol")
        reads = {"params": {"diameter": 10.0, "height": 20.0}, "files": {}, "subprocesses": []}
        self.assertTrue(scores.is_model_arithmetic_only(spec, reads))

    def test_does_not_flag_gate_that_reads_file_or_runs_tool(self) -> None:
        spec = _spec("owl.mesh")
        reads = {"params": {}, "files": {"out/owl.stl": "sha256:abc"}, "subprocesses": []}
        self.assertFalse(scores.is_model_arithmetic_only(spec, reads))

    def test_does_not_flag_pack_or_solver_gate(self) -> None:
        spec = _spec("owl.fem", requires_tools=("gmsh",))
        reads = {"params": {"diameter": 10.0}, "files": {}, "subprocesses": []}
        self.assertFalse(scores.is_model_arithmetic_only(spec, reads))


if __name__ == "__main__":
    unittest.main()
