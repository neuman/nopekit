# SPDX-License-Identifier: Apache-2.0
"""Viewer-agnostic visual boxes (`site/boxes/<id>/box.json`) baked into page.json."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import _env

from nopekit import site, store
from nopekit.models import Acceptance, Claim, ClaimKind, Comparator, ProjectMeta

# Minimal valid 1x1 transparent PNG
_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class SiteBoxesTests(unittest.TestCase):
    def test_collect_boxes_validates_and_skips_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok_dir = os.path.join(tmp, "site", "boxes", "pitch-plot")
            os.makedirs(ok_dir)
            with open(os.path.join(ok_dir, "plot.png"), "wb") as fh:
                fh.write(_PNG_1X1)
            with open(os.path.join(ok_dir, "box.json"), "w", encoding="utf-8") as fh:
                json.dump({
                    "schema": 1,
                    "kind": "image",
                    "title": "Impedance curve",
                    "caption": "Male and female peaks",
                    "src": "plot.png",
                    "thumbnail": "plot.png",
                    "view": "both",
                    "section": "claims",
                    "about": "owl.pitch",
                    "aspect": "16/9",
                }, fh)
            bad_dir = os.path.join(tmp, "site", "boxes", "broken-box")
            os.makedirs(bad_dir)
            with open(os.path.join(bad_dir, "box.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema": 1, "kind": "image", "src": "missing.png",
                           "thumbnail": "missing.png"}, fh)
            warnings: list[str] = []
            boxes = site.collect_boxes(tmp, warnings=warnings)
            self.assertEqual(len(boxes), 1)
            self.assertEqual(boxes[0]["id"], "pitch-plot")
            self.assertEqual(boxes[0]["src"], "boxes/pitch-plot/plot.png")
            self.assertEqual(boxes[0]["about"], "owl.pitch")
            self.assertEqual(boxes[0]["detail"], "Male and female peaks")
            self.assertTrue(any("broken-box" in w for w in warnings), warnings)

    def test_site_build_bakes_boxes_onto_claims_by_claim_and_gate_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "proj")
            os.makedirs(root)
            meta = ProjectMeta(name="owl", revision="v0.1", model_entry="model/thing.py")
            store.init(root, meta)
            os.makedirs(os.path.join(root, "model"), exist_ok=True)
            with open(os.path.join(root, "model", "thing.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "from dataclasses import dataclass\n"
                    "@dataclass\n"
                    "class CONFIG:\n"
                    "    pitch_hz: float = 290.0\n"
                    "def build(cfg):\n"
                    "    return {'pitch_hz': cfg.pitch_hz}\n"
                )
            os.makedirs(os.path.join(root, "gates"))
            os.makedirs(os.path.join(root, "selftest"))
            with open(os.path.join(root, "selftest", "known_good.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import dataclasses\n"
                    "def context(ctx):\n"
                    "    return dataclasses.replace(ctx, params={'pitch_hz': 290.0, 'config': {'pitch_hz': 290.0}})\n"
                )
            with open(os.path.join(root, "selftest", "bad_pitch.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import dataclasses\n"
                    "def make(ctx):\n"
                    "    return dataclasses.replace(ctx, params={'pitch_hz': 800.0, 'config': {'pitch_hz': 800.0}})\n"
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
                    "    negative_control=NegativeControl(fixture='selftest/bad_pitch.py', note='too high'),\n"
                    ")\n"
                    "def check_pitch(ctx):\n"
                    "    hz = float(ctx.params['pitch_hz'])\n"
                    "    return Verdict(\n"
                    "        gate='owl.pitch', passed=hz <= 320.0, claims=['C1'],\n"
                    "        measured=hz, limit=320.0, comparator='<=', units='Hz',\n"
                    "        detail=f'{hz:.1f} Hz',\n"
                    "    )\n"
                )
            store.write_record(root, "claims", Claim(
                id="C1",
                kind=ClaimKind.MEASURABLE,
                statement="Whistle hits <= 320 Hz",
                critical=True,
                acceptance=Acceptance(quantity="freq", comparator=Comparator.LE, limit=320.0, units="Hz"),
                gates=["owl.pitch"],
            ))
            r_init = _env.nopekit(["site", "init"], cwd=root)
            self.assertEqual(r_init.returncode, 0, r_init.stderr)

            # Add one box targeting the gate id and one targeting the claim id
            for box_id, about, title in (
                ("gate-spectrum", "owl.pitch", "Impedance spectrum"),
                ("claim-cutaway", "C1", "Chamber cutaway"),
            ):
                bdir = os.path.join(root, "site", "boxes", box_id)
                os.makedirs(bdir)
                with open(os.path.join(bdir, "img.png"), "wb") as fh:
                    fh.write(_PNG_1X1)
                with open(os.path.join(bdir, "box.json"), "w", encoding="utf-8") as fh:
                    json.dump({
                        "schema": 1, "kind": "image", "title": title,
                        "caption": f"{title} visual", "src": "img.png",
                        "thumbnail": "img.png", "view": "both",
                        "section": "claims", "about": about, "aspect": "4/3",
                    }, fh)

            r_build = _env.nopekit(["site", "build"], cwd=root)
            self.assertEqual(r_build.returncode, 0, r_build.stderr)

            with open(os.path.join(root, "site", "data", "page.json"), encoding="utf-8") as fh:
                page_doc = json.load(fh)
            self.assertEqual([b["id"] for b in page_doc["boxes"]], ["claim-cutaway", "gate-spectrum"])
            c1_boxes = [b["id"] for b in page_doc["claims"]["C1"]["boxes"]]
            self.assertEqual(c1_boxes, ["claim-cutaway", "gate-spectrum"])
            # Confirm boxes.js renderer was copied into site/lib/
            self.assertTrue(os.path.isfile(os.path.join(root, "site", "lib", "boxes.js")))

    def test_verdict_visual_evidence_and_gauges_baked_and_doctor_checks_E46(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(_env.nopekit(["init"], cwd=root).returncode, 0)
            os.makedirs(os.path.join(root, "model"), exist_ok=True)
            with open(os.path.join(root, "model", "params.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import dataclasses\n"
                    "@dataclasses.dataclass\n"
                    "class Config:\n"
                    "    pitch_hz: float = 328.0\n"
                    "CONFIG = Config()\n"
                    "def build(cfg): return {'pitch_hz': cfg.pitch_hz}\n"
                )
            pjson = os.path.join(root, ".nopekit", "project.json")
            with open(pjson, encoding="utf-8") as fh:
                pdoc = json.load(fh)
            pdoc["model_entry"] = "model/params.py"
            with open(pjson, "w", encoding="utf-8") as fh:
                json.dump(pdoc, fh, indent=2)
            os.makedirs(os.path.join(root, "selftest"), exist_ok=True)
            with open(os.path.join(root, "selftest", "known_good.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import dataclasses\n"
                    "def context(ctx):\n"
                    "    return dataclasses.replace(ctx, params={'pitch_hz': 328.0, 'config': {'pitch_hz': 328.0}})\n"
                )
            with open(os.path.join(root, "selftest", "bad_pitch.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import dataclasses\n"
                    "def make(ctx):\n"
                    "    return dataclasses.replace(ctx, params={'pitch_hz': 900.0, 'config': {'pitch_hz': 900.0}})\n"
                )
            os.makedirs(os.path.join(root, "gates"), exist_ok=True)
            with open(os.path.join(root, "gates", "pitch.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "import os\n"
                    "from nopekit.gates import gate\n"
                    "from nopekit.models import NegativeControl, Tier, Verdict\n"
                    "PNG = " + repr(_PNG_1X1) + "\n"
                    "@gate(\n"
                    "    id='owl.pitch', title='Pitch check', tier=Tier.INSTANT,\n"
                    "    claims=['C1'], basis='model-only',\n"
                    "    negative_control=NegativeControl(fixture='selftest/bad_pitch.py', note='too high'),\n"
                    ")\n"
                    "def check_pitch(ctx):\n"
                    "    hz = float(ctx.params['pitch_hz'])\n"
                    "    os.makedirs(ctx.out_dir, exist_ok=True)\n"
                    "    out = os.path.join(ctx.out_dir, 'spectrum.png')\n"
                    "    with open(out, 'wb') as fh:\n"
                    "        fh.write(PNG)\n"
                    "    return Verdict(\n"
                    "        gate='owl.pitch', passed=(312.0 <= hz <= 344.0), claims=['C1'],\n"
                    "        measured=hz, limit=312.0, comparator='between', units='Hz',\n"
                    "        detail=f'{hz:.1f} Hz', evidence=[out],\n"
                    "    )\n"
                )
            store.write_record(root, "claims", Claim(
                id="C1", kind=ClaimKind.MEASURABLE,
                statement="Whistle hits 312..344 Hz", critical=True,
                acceptance=Acceptance(quantity="freq", comparator=Comparator.BETWEEN,
                                      limit=312.0, limit_hi=344.0, units="Hz"),
                gates=["owl.pitch"],
            ))
            r_chk = _env.nopekit(["check"], cwd=root)
            self.assertIn(r_chk.returncode, (0, 1), r_chk.stderr + r_chk.stdout)
            self.assertEqual(_env.nopekit(["site", "init"], cwd=root).returncode, 0)
            r_build = _env.nopekit(["site", "build"], cwd=root)
            self.assertEqual(r_build.returncode, 0, r_build.stderr)
            with open(os.path.join(root, "site", "data", "page.json"), encoding="utf-8") as fh:
                page_doc = json.load(fh)
            c1 = page_doc["claims"]["C1"]
            # Verdict PNG evidence projected into boxes for drawer + board
            self.assertTrue(any(b["src"].endswith("spectrum.png") for b in c1["boxes"]), c1["boxes"])
            # Deterministic measured-vs-limit gauge baked from verdict floor
            self.assertEqual(len(c1["gauges"]), 1)
            g = c1["gauges"][0]
            self.assertEqual(g["gate"], "owl.pitch")
            self.assertEqual(g["tone"], "good")
            self.assertTrue(0.0 <= g["ok_lo"] < g["measured_pos"] < g["ok_hi"] <= 1.0, g)
            # Doctor reports falsifier-visuals ok
            doc = json.loads(_env.nopekit(["doctor", "--json"], cwd=root).stdout)
            vis_rows = [r for r in doc["checks"] if r["check"] == "falsifier-visuals"]
            self.assertEqual(len(vis_rows), 1)
            self.assertEqual(vis_rows[0]["status"], "ok", vis_rows)

    def test_stop_hook_finds_project_venv_python(self):
        import importlib.util
        hook_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "hooks", "stop.py")
        spec = importlib.util.spec_from_file_location("nk_stop_hook", hook_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, ".nopekit"))
            with open(os.path.join(root, ".nopekit", "project.json"), "w", encoding="utf-8") as fh:
                fh.write("{}")
            vbin = os.path.join(root, ".venv", "bin")
            os.makedirs(vbin)
            vpy = os.path.join(vbin, "python")
            with open(vpy, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(vpy, 0o755)
            sub = os.path.join(root, "model")
            os.makedirs(sub)
            self.assertEqual(mod._project_venv_python(sub), vpy)


if __name__ == "__main__":
    unittest.main()
