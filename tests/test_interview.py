# SPDX-License-Identifier: Apache-2.0
"""Phase 5 post-manufacture interview workflow and human-channel enforcement."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from unittest import mock

import _env

from nopekit import cli, interview, scores, store
from nopekit.models import Acceptance, Claim, ClaimKind, Comparator, ProjectMeta


def _make_project(tmp: str, *, score_bar: int = 40) -> str:
    root = os.path.join(tmp, "proj")
    os.makedirs(root, exist_ok=True)
    meta = ProjectMeta(
        name="owl-test",
        revision="v0.1",
        model_entry="model/thing.py",
        score_bar=score_bar,
    )
    store.init(root, meta)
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
            "    ok = hz >= 600.0\n"
            "    return Verdict(\n"
            "        gate='owl.pitch', passed=ok, claims=['C1'],\n"
            "        measured=hz, limit=600.0, comparator='>=', units='Hz',\n"
            "        detail=f'{hz:.1f} Hz',\n"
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
    _env.git(["init", "-q"], cwd=root)
    _env.git(["config", "user.name", "Alex"], cwd=root)
    _env.git(["config", "user.email", "alex@example.com"], cwd=root)
    return root


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class InterviewWorkflowTests(unittest.TestCase):
    def test_draft_and_refuse_agent_session_on_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp)
            # Run check first so verdict exists (score 20 < bar 40 => exit 1)
            r = _env.nopekit(["check"], cwd=root)
            self.assertEqual(r.returncode, 1)

            # Agent drafts the post-manufacture interview
            r_draft = _env.nopekit(
                ["interview", "draft", "--item", "C1:pass:falsifier:measured 878 Hz", "--json"],
                cwd=root,
            )
            self.assertEqual(r_draft.returncode, 0, r_draft.stderr)
            payload = json.loads(r_draft.stdout)
            draft_rel = payload["path"]
            self.assertTrue(os.path.isfile(os.path.join(root, draft_rel)))
            self.assertEqual(payload["draft"]["items"][0]["predicted"], "pass")
            self.assertEqual(payload["draft"]["items"][0]["observed"], "pass")

            # Agent trying to run confirm is refused (non-TTY / agent marker)
            r_confirm = _env.nopekit(["interview", "confirm", draft_rel], cwd=root)
            self.assertEqual(r_confirm.returncode, 2)
            self.assertIn("own terminal", r_confirm.stderr)
            self.assertFalse(os.path.exists(os.path.join(root, "results", "C1.json")))
            self.assertFalse(os.path.exists(os.path.join(root, ".nopekit", "scores.json")))

    def test_human_confirm_seals_result_and_climbs_score_past_bar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, score_bar=40)
            _env.nopekit(["check"], cwd=root)

            # Confirm two distinct physical builds so from-scratch score climbs 20 -> 38 -> 52 (>= 40)
            for idx, (slug, detail) in enumerate([
                ("build1", "first print 878 Hz"),
                ("build2", "second print 882 Hz"),
            ]):
                r_draft = _env.nopekit(
                    ["interview", "draft", "--slug", slug,
                     "--item", f"C1:pass:falsifier:{detail}"],
                    cwd=root,
                )
                self.assertEqual(r_draft.returncode, 0, r_draft.stderr)
                draft_rel = f".nopekit/out/interview-{slug}.json"
                clean_env = {k: v for k, v in os.environ.items()
                             if "CLAUDE" not in k and "CODEX" not in k and "CURSOR" not in k
                             and "AGENT" not in k and "ANTIGRAVITY" not in k}
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch("sys.stdin", _FakeTTY("confirm\n")),
                    mock.patch("sys.stdout", out_buf),
                    mock.patch("sys.stderr", err_buf),
                    mock.patch("nopekit.cli.utcnow_iso", return_value=f"2026-12-08T12:0{idx}:00Z"),
                ):
                    code = cli.main(["-C", root, "interview", "confirm", draft_rel, "--json"])
                self.assertEqual(code, 0, err_buf.getvalue())
                applied = json.loads(out_buf.getvalue())
                self.assertEqual(applied["recorded_claims"][0]["claim"], "C1")

            # Verify sealed results file loads cleanly through strict reader
            res_path = os.path.join(root, "results", "C1.json")
            parsed = store.read_record(res_path, "results")
            self.assertEqual(len(parsed), 2)

            # Score should now be 52 >= 40, so `nopekit check` exits 0 (ready!)
            r_check = _env.nopekit(["check"], cwd=root)
            self.assertEqual(r_check.returncode, 0, r_check.stdout + r_check.stderr)

    def test_manufacturing_cause_does_not_drop_falsifier_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, score_bar=0)
            _env.nopekit(["check"], cwd=root)
            _env.nopekit(
                ["interview", "draft", "--slug", "badprint",
                 "--item", "C1:fail:manufacturing:nozzle clogged during print"],
                cwd=root,
            )
            clean_env = {k: v for k, v in os.environ.items()
                         if "CLAUDE" not in k and "CODEX" not in k and "CURSOR" not in k
                         and "AGENT" not in k and "ANTIGRAVITY" not in k}
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, clean_env, clear=True),
                mock.patch("sys.stdin", _FakeTTY("confirm\n")),
                mock.patch("sys.stdout", out_buf),
                mock.patch("sys.stderr", err_buf),
                mock.patch("nopekit.cli.utcnow_iso", return_value="2026-12-08T13:00:00Z"),
            ):
                code = cli.main(["-C", root, "interview", "confirm",
                                 ".nopekit/out/interview-badprint.json", "--json"])
            self.assertEqual(code, 0, err_buf.getvalue())
            applied = json.loads(out_buf.getvalue())
            # Score stays at from-scratch starting prior (20), zero contradictions counted
            self.assertEqual(applied["updated_scores"]["owl.pitch"]["score"], 20)
            self.assertEqual(applied["updated_scores"]["owl.pitch"]["contradictions"], 0)


if __name__ == "__main__":
    unittest.main()
