# SPDX-License-Identifier: Apache-2.0
"""4-step falsifier escalation ladder coverage records and Schema-2 candidate gate."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import _env

from nopekit import coverage, packs, receive, store
from nopekit.models import (
    Acceptance,
    Claim,
    ClaimKind,
    Comparator,
    Need,
    PackManifest,
    ProjectMeta,
)


def _make_scored_project(tmp: str) -> str:
    root = os.path.join(tmp, "owl")
    os.makedirs(root, exist_ok=True)
    _env.git(["init", "-q"], cwd=root)
    _env.git(["config", "user.name", "Alex"], cwd=root)
    _env.git(["config", "user.email", "alex@example.com"], cwd=root)
    r = _env.nopekit(
        ["init", "--name", "owl", "--model", "model/thing.py", "--score-bar", "40"],
        cwd=root,
    )
    assert r.returncode == 0, r.stderr
    os.makedirs(os.path.join(root, "model"), exist_ok=True)
    with open(os.path.join(root, "model", "thing.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "from dataclasses import dataclass\n"
            "@dataclass\n"
            "class CONFIG:\n"
            "    pitch_hz: float = 880.0\n"
            "def build(cfg):\n"
            "    return {'pitch_hz': cfg.pitch_hz}\n"
        )
    os.makedirs(os.path.join(root, "gates"), exist_ok=True)
    os.makedirs(os.path.join(root, "selftest"), exist_ok=True)
    with open(os.path.join(root, "selftest", "known_good.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "import dataclasses\n"
            "def context(ctx):\n"
            "    return dataclasses.replace(ctx, params={'pitch_hz': 880.0, 'config': {'pitch_hz': 880.0}})\n"
        )
    with open(os.path.join(root, "selftest", "bad_pitch.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "import dataclasses\n"
            "def make(ctx):\n"
            "    return dataclasses.replace(ctx, params={'pitch_hz': 100.0, 'config': {'pitch_hz': 100.0}})\n"
        )
    with open(os.path.join(root, "gates", "owl.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "import os\n"
            "from nopekit.gates import gate\n"
            "from nopekit.models import NegativeControl, Tier, Verdict\n"
            "@gate(\n"
            "    id='owl.pitch',\n"
            "    title='Pitch check',\n"
            "    tier=Tier.INSTANT,\n"
            "    claims=['C1'],\n"
            "    basis='model-only',\n"
            "    negative_control=NegativeControl(fixture='selftest/bad_pitch.py', note='too low'),\n"
            ")\n"
            "def check_pitch(ctx):\n"
            "    hz = float(ctx.params['pitch_hz'])\n"
            "    os.makedirs(ctx.out_dir, exist_ok=True)\n"
            "    out = os.path.join(ctx.out_dir, 'pitch.svg')\n"
            "    with open(out, 'w', encoding='utf-8') as f:\n"
            "        f.write('<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"10\" height=\"10\"/>')\n"
            "    return Verdict(\n"
            "        gate='owl.pitch', passed=hz >= 600.0, claims=['C1'],\n"
            "        measured=hz, limit=600.0, comparator='>=', units='Hz',\n"
            "        detail=f'{hz:.1f} Hz', evidence=[out],\n"
            "    )\n"
        )
    claim = Claim(
        id="C1",
        kind=ClaimKind.MEASURABLE,
        statement="Whistle sounds at >= 600 Hz",
        critical=True,
        acceptance=Acceptance(quantity="freq", comparator=Comparator.GE, limit=600.0, units="Hz"),
        gates=["owl.pitch"],
    )
    store.write_record(root, "claims", claim)
    os.makedirs(os.path.join(root, "spec"), exist_ok=True)
    with open(os.path.join(root, "spec", "packs.json"), "w", encoding="utf-8") as fh:
        json.dump({"schema": 1, "packs": {}}, fh)
    _env.nopekit(["check"], cwd=root)
    return root


class CoverageValidationTests(unittest.TestCase):
    def test_from_scratch_requires_all_four_steps_and_justification(self) -> None:
        bad = {
            "schema": 1,
            "claim": "C1",
            "tier": "from-scratch",
            "bundled": [],
            "github": {},
            "oss": {},
            "solver": {},
            "justification": "short",
        }
        problems = coverage.validate_record(bad, claim_id="C1")
        self.assertTrue(any("github" in p for p in problems), problems)
        self.assertTrue(any("oss" in p for p in problems), problems)
        self.assertTrue(any("solver" in p for p in problems), problems)
        self.assertTrue(any("justification" in p for p in problems), problems)

    def test_cli_coverage_check_and_schema2_candidate_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_scored_project(tmp)
            # Without coverage/C1.json, coverage check fails (exit 1)
            r_chk = _env.nopekit(["coverage", "check"], cwd=root)
            self.assertEqual(r_chk.returncode, 1)
            self.assertIn("C1", r_chk.stdout)

            # Without coverage/C1.json, Schema-2 candidate is refused with E45
            r_cand_bad = _env.nopekit(
                ["candidate", "D.1", "--line", "mainline", "--model", "test-model",
                 "-m", "initial draft"],
                cwd=root,
            )
            self.assertEqual(r_cand_bad.returncode, 1, r_cand_bad.stdout + r_cand_bad.stderr)
            self.assertIn("E45", r_cand_bad.stdout + r_cand_bad.stderr)

            # Unstage before recording coverage so clean staging plan works
            _env.git(["reset", "-q"], cwd=root)

            # Record 4-step ladder coverage for C1
            r_rec = _env.nopekit(
                [
                    "coverage", "record", "C1",
                    "--tier", "from-scratch",
                    "--gate", "owl.pitch",
                    "--bundled", "fdm-print:no:no acoustic evaluator",
                    "--github-query", "gh search repos --topic nopekit-pack helmholtz whistle",
                    "--oss-query", "open source ocarina helmholtz calculator",
                    "--oss-reason", "no validated standalone library for cavity whistles",
                    "--solver-domain", "acoustics",
                    "--solver-name", "elmer",
                    "--solver-reason", "heavy FEM deferred until prototype build",
                    "--justification", "Analytic Helmholtz check as temporary bridge before FEM or physical print.",
                ],
                cwd=root,
            )
            self.assertEqual(r_rec.returncode, 0, r_rec.stderr)

            # Now coverage check passes (exit 0)
            r_chk2 = _env.nopekit(["coverage", "check"], cwd=root)
            self.assertEqual(r_chk2.returncode, 0, r_chk2.stdout + r_chk2.stderr)

            # And Schema-2 candidate is accepted (exit 0)!
            r_cand_ok = _env.nopekit(
                ["candidate", "D.1", "--line", "mainline", "--model", "test-model",
                 "-m", "initial draft with coverage"],
                cwd=root,
            )
            self.assertEqual(r_cand_ok.returncode, 0, r_cand_ok.stdout + r_cand_ok.stderr)

            # Confirm the commit carries Nope-Schema: 2
            msg = _env.git(["log", "-1", "--format=%B", "cand/mainline"], cwd=root).stdout
            self.assertIn("Nope-Schema: 2", msg)


class PackMatchingNoiseTests(unittest.TestCase):
    def test_weak_prose_only_overlap_does_not_match_unrelated_pack(self) -> None:
        pcb = PackManifest(
            name="pcb-kicad",
            version="0.1.0",
            description="KiCad PCB checks",
            settles=["drc", "board clearance", "enclosure fit"],
            claim_classes=["electrical", "pcb"],
        )
        washing = Need(
            id="N1",
            quantity="washability",
            claim_class="hygiene",
            claim_ids=["C9"],
        )
        # "fit" appearing once in prose must NOT cause pcb-kicad to fire for washing
        self.assertEqual(
            packs.score(washing, pcb, how="water must drain cleanly so it is fit for washing"),
            0.0,
        )


if __name__ == "__main__":
    unittest.main()
