# SPDX-License-Identifier: Apache-2.0
"""`nopekit site reel`: the video says what the site says, and no more
(invariant 14), and the pieces under it (addresses, licences, the strict reader
of ``site/reel.json``, a GLB's part names, the beats, the film server).

The video itself is drawn in `TheReelIsFilmed`, with a real headless Chromium:
the one class here that skips, where Chromium or ffmpeg is absent."""
from __future__ import annotations

import functools
import http.server
import json
import os
import pwd
import shutil
import struct
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request

import _env
import _projects

from nopekit import reel, site
from nopekit.util import NopekitError

GHOST_LICENCE = "Apache License\n   Version 2.0, January 2004\n"


def glb(names: list[str]) -> bytes:
    """A GLB that holds named nodes and nothing to draw."""
    doc = json.dumps({"asset": {"version": "2.0"}, "nodes": [{"name": n} for n in names]}).encode()
    doc += b" " * (-len(doc) % 4)
    return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(doc), len(doc), b"JSON") + doc


def claim(cid: str, token: str, *, picture: bool = True) -> dict:
    return {"id": cid, "token": token, "word": token, "kind_word": "Automated",
            "statement": f"{cid} holds", "gauges": [], "figures": [],
            "boxes": [{"kind": "image", "src": f"assets/{cid}.svg"}] if picture else []}


def baked_site(root: str, *, config: dict | None = None, claims: list[dict] | None = None,
               solid: bool = True) -> None:
    """A built site as `reel` reads it: the three baked files and a GLB."""
    claims = claims if claims is not None else [claim("C1", "checked")]
    movers = {"shell": {"nodes": ["shell__0"], "rank": 1}, "board": {"nodes": ["board__0"], "rank": 0}}
    view = {"id": "assembly", "kind": "model3d", "src": "assets/a.glb", "meta": {"explode": {"movers": movers}}}
    docs = {
        "page.json": {"meta": {"name": "Widget", "revision": "v1", "summary": "A widget of 42 mm"},
                      "claims": {c["id"]: c for c in claims},
                      "verdict": {"tally": [{"key": "checked", "label": "1 checked"}]},
                      "representation": {"view": "assembly"}},
        "map.json": {"nodes": [{"id": "board:b", "kind": "board", "claims": [c["id"] for c in claims]}]},
        "state.json": {"views": [view] if solid else [], "params": [{"value": 42.0, "units": "mm"}]},
    }
    os.makedirs(os.path.join(root, "site", "data"), exist_ok=True)
    os.makedirs(os.path.join(root, "site", "assets"), exist_ok=True)
    for name, doc in docs.items():
        with open(os.path.join(root, "site", "data", name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
    with open(os.path.join(root, "site", "assets", "a.glb"), "wb") as fh:
        fh.write(glb(["shell__0", "board__0"]))
    if config is not None:
        with open(os.path.join(root, "site", "reel.json"), "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, **config}, fh)


class Planted(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def beats(self, **kw) -> dict:
        baked_site(self.root, **kw)
        return reel.storyboard(self.root)

    def refused(self, **config) -> str:
        with self.assertRaises(NopekitError) as caught:
            self.beats(config=config)
        return str(caught.exception)


class TheReelSaysWhatTheSiteSays(Planted):
    """(invariant 14) A video cannot be corrected once it is posted, so what the
    page would mark or flag, the reel refuses. What slipped through the first
    draft: it picked the checked claims first, and said "100% open hardware" of
    a project with no licence file."""

    def test_a_written_status_is_refused(self):
        for text in ("Every wall is checked", "Well inside the limit"):
            with self.subTest(text):
                said = self.refused(features=[{"part": "shell", "caption": text}])
                self.assertIn("feature 1's caption says", said)
        self.assertIn("title says", self.refused(title="Checked Widget"))
        self.assertIn("hook says", self.refused(hook=["Every wall is checked"]))
        self.assertIn("the label of shell says", self.refused(labels={"shell": "Checked shell"}))

    def test_a_number_the_site_does_not_bake_is_refused(self):
        said = self.refused(features=[{"part": "shell", "caption": "Only 17 mm thick"}])
        self.assertIn("17 mm matches no number the site bakes", said)
        self.assertIn("feature 1's stat: 17 mm matches", self.refused(features=[{"part": "shell", "stat": "17 mm"}]))
        board = self.beats(config={"features": [{"part": "shell", "caption": "It is 42 mm long", "stat": "42 mm"}]})
        self.assertEqual([b["stat"] for b in board["beats"] if b["kind"] == "feature"], ["42 mm"])
        self.assertEqual([b["line"] for b in board["beats"] if b["kind"] == "feature"], ["It is 42 mm long"])

    def test_open_source_is_said_only_beside_a_licence(self):
        config = {"repo_url": "https://github.com/someone/widget"}
        board = self.beats(config=config)
        source = next(b for b in board["beats"] if b["kind"] == "source")
        self.assertEqual(source["title"], "The source is on GitHub")
        self.assertNotIn("open source", json.dumps(board["beats"]).lower())
        self.assertTrue(any("no licence file" in n for n in board["notices"]), board["notices"])
        with open(os.path.join(self.root, "LICENSE"), "w", encoding="utf-8") as fh:
            fh.write(GHOST_LICENCE)
        source = next(b for b in reel.storyboard(self.root)["beats"] if b["kind"] == "source")
        self.assertEqual((source["title"], source["eyebrow"]),
                         ("Open source, on GitHub", "Apache-2.0 licence"))

    def test_the_claims_shown_are_in_the_pages_order_whatever_their_status(self):
        rows = [claim("C1", "failing"), claim("C2", "checked", picture=False),
                claim("C3", "stale"), claim("C4", "checked"), claim("C5", "checked")]
        board = self.beats(claims=rows)
        self.assertEqual([b["claim"] for b in board["beats"] if b["kind"] == "claim"], ["C1", "C3", "C4"])
        text = reel.captions(board, json.load(open(os.path.join(self.root, "site", "data", "page.json"),
                                                   encoding="utf-8")))
        self.assertIn("C1 (failing): C1 holds", text)

    def test_the_director_computes_no_truth(self):
        import test_site_truth
        with open(os.path.join(reel.STAGE_DIR, "stage.js"), encoding="utf-8") as fh:
            source = fh.read()
        self.assertEqual(test_site_truth.browser_truth({"stage.js": source}), [])
        planted = source + "\nconst go = rows.every((c) => c.token === \"checked\");\n"
        self.assertTrue(test_site_truth.browser_truth({"stage.js": planted}))

    def test_only_a_current_unedited_site_is_filmed(self):
        root = _projects.bracket_copy(os.path.join(self.root, "bracket"), migrated=True)
        for args in (["site", "init"], ["site", "build"]):
            self.assertEqual(_env.nopekit(args, cwd=root).returncode, 0)
        dry = _env.nopekit(["site", "reel", "--dry-run", "--json"], cwd=root)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(json.loads(dry.stdout)["site_behind"], "")
        page = os.path.join(root, "site", "data", "page.json")
        with open(page, encoding="utf-8") as fh:
            built = fh.read()
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(built.replace('"checked"', '"failing"', 1))
        out = _env.nopekit(["site", "reel", "--stills"], cwd=root)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("edited by hand", out.stderr)
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(built)
        record = os.path.join(root, "claims", "C1.json")
        with open(record, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["statement"] += " It moved."
        with open(record, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        out = _env.nopekit(["site", "reel", "--stills"], cwd=root)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("the site is behind", out.stderr)
        self.assertFalse(os.path.exists(os.path.join(root, *reel.OUT_REL.split("/"))))


class TheStoryboard(Planted):
    def test_the_beats_in_order_and_their_times(self):
        board = self.beats(config={"repo_url": "github.com/someone/widget",
                                   "features": [{"part": "board", "xray": True}]})
        self.assertEqual([b["kind"] for b in board["beats"]],
                         ["name", "source", "explode", "feature", "tests", "map", "claim", "end"])
        at = 0.0
        for beat in board["beats"]:
            self.assertAlmostEqual(beat["start"], at, places=2)
            at += beat["duration"]
        self.assertAlmostEqual(board["duration"], at, places=2)

    def test_every_beat_falls_on_the_half_second(self):
        for kind, seconds in reel.SECONDS.items():
            with self.subTest(kind):
                self.assertEqual(seconds * 2, round(seconds * 2))

    def test_the_labels_name_each_group_of_parts(self):
        board = self.beats(config={"labels": {"shell": "Printed shell"}})
        explode = next(b for b in board["beats"] if b["kind"] == "explode")
        self.assertEqual(explode["labels"], [{"part": "board", "text": "Board"}, {"part": "shell", "text": "Printed shell"}])
        self.assertIn("labels: the 3D view assembly has no part 'shel'; close: shell", self.refused(labels={"shel": "x"}))

    def test_a_length_scales_every_beat_and_never_passes_two_minutes(self):
        board = self.beats(config={"duration_s": 30})
        self.assertAlmostEqual(board["duration"], 30.0, places=1)
        many = [{"part": "shell"}] * reel.MAX_FEATURES
        claims = [claim(f"C{n}", "checked") for n in range(reel.MAX_CLAIMS)]
        board = self.beats(config={"features": many, "claims": [c["id"] for c in claims]}, claims=claims)
        self.assertLessEqual(board["duration"], reel.MAX_S + 0.1)

    def test_a_project_with_no_3d_view_gets_cards(self):
        board = self.beats(solid=False, config={"repo_url": "github.com/someone/widget"})
        self.assertEqual([(b["kind"], b["scene"]) for b in board["beats"]],
                         [("name", "card"), ("source", "card"), ("tests", "tests"), ("map", "map"), ("claim", "claim"), ("end", "card")])

    def test_an_unknown_part_names_the_close_ones(self):
        said = self.refused(features=[{"part": "bord"}])
        self.assertIn("no part 'bord'; close: board", said)

    def test_the_starter_is_one_the_reader_takes(self):
        baked_site(self.root)
        self.assertEqual(reel.starter(self.root), reel.CONFIG_REL)
        self.assertEqual([f["parts"] for f in reel.read_config(self.root)["features"]], [["board"], ["shell"]])
        reel.storyboard(self.root)
        with self.assertRaisesRegex(NopekitError, "--force"):
            reel.starter(self.root)


class TheConfigIsReadStrictly(Planted):
    def test_each_wrong_value_is_refused_by_name(self):
        for config, words in (
                ({"feature": []}, "did you mean features"),
                ({"features": [{"part": "shell", "x_ray": True}]}, "did you mean xray"),
                ({"features": [{"title": "No part"}]}, "part must name"),
                ({"features": [{"part": "shell", "zoom": 40}]}, "zoom must be a number from 0.3 to 4"),
                ({"features": [{"part": "shell", "xray": "yes"}]}, "xray must be true or false"),
                ({"viewer": "../../evil.js"}, "viewer must be a script under site/"),
                ({"viewer": "/etc/x.js"}, "viewer must be a script under site/"),
                ({"accent": "purple"}, "accent must be a colour such as #b070ff"),
                ({"labels": ["shell"]}, "labels must name each part"),
                ({"hook": ["a", "b", "c"]}, "hook must be a list of at most two"),
                ({"features": [{"part": "shell", "stat": "forty-two whole millimetres"}]}, "at most 16 characters"),
                ({"theme": "sepia"}, "theme must be one of dark, light"),
                ({"duration_s": 900}, "duration_s must be a number from 20 to 120"),
                ({"claims": ["C9"]}, "no claim C9 on the page"),
                ({"view": "gone"}, "no 3D view gone; the site has assembly"),
                ({"schema": 2}, "schema must be 1")):
            with self.subTest(config):
                self.assertIn(words, self.refused(**config))


class AddressesAndLicences(Planted):
    def test_an_address_never_shows_a_password(self):
        for url, want in (
                ("git@github.com:Someone/widget.git", "github.com/Someone/widget"),
                ("ssh://git@github.com:22/someone/widget.git", "github.com/someone/widget"),
                ("https://me:s3cret@github.com/someone/widget.git", "github.com/someone/widget"),
                ("https://ghp_token@github.com/someone/widget", "github.com/someone/widget"),
                ("github.com/someone/widget/", "github.com/someone/widget"),
                ("https://someone.github.io/widget/", "someone.github.io/widget"),
                ("/srv/git/widget.git", ""), ("../widget", ""), ("file:///srv/widget", ""),
                (r"C:\widget", ""), ("", ""), (None, "")):
            with self.subTest(url):
                self.assertEqual(reel.public_address(url), want)

    def test_a_licence_is_read_from_its_file(self):
        self.assertEqual(reel.licence_of(self.root), (False, ""))
        for text, want in ((GHOST_LICENCE, (True, "Apache-2.0")),
                           ("CERN Open Hardware Licence Version 2 - Strongly Reciprocal", (True, "CERN-OHL-S-2.0")),
                           ("GNU GENERAL PUBLIC LICENSE\n Version 3, 29 June 2007", (True, "GPL-3.0")),
                           ("All rights are mine to state.", (True, "")), ("\n", (False, ""))):
            with self.subTest(text):
                with open(os.path.join(self.root, "LICENCE.txt"), "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.assertEqual(reel.licence_of(self.root), want)


class TheFilmServer(Planted):
    """The stage and this package's renderer over the project's site, and
    nothing outside the two."""

    def test_what_it_serves(self):
        baked_site(self.root)
        for rel, text in (("lib/dom.js", "old"), ("custom/viewer3d.js", "mine")):
            path = os.path.join(self.root, "site", *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        with open(os.path.join(self.root, "secret.txt"), "w", encoding="utf-8") as fh:
            fh.write("secret")
        handler = functools.partial(reel._Handler, board=b'{"beats": []}',
                                    site_dir=os.path.join(self.root, "site"))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def get(path: str) -> bytes | int:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}{path}") as res:
                    return res.read()
            except urllib.error.HTTPError as err:
                with err:
                    return err.code

        self.assertEqual(get("/_reel/storyboard.json"), b'{"beats": []}')
        self.assertIn(b"stage.js", get("/_reel/"))
        self.assertIn(b"export function el", get("/lib/dom.js"))       # this package's, not the site's
        self.assertEqual(get("/custom/viewer3d.js"), b"mine")
        self.assertIn(b"Widget", get("/data/page.json"))
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/_reel/../../secret.txt",
                     "/_reel/%2e%2e/%2e%2e/cli.py", "/lib/%2e%2e/%2e%2e/cli.py"):
            with self.subTest(path):
                self.assertNotIn(get(path), (b"secret",))
                self.assertEqual(get(path), 404)


#: Under the account's own home, never ``$HOME``: the suite runs each test under
#: a temporary one (`_env`).
CACHE = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".cache", "ms-playwright")


def _tools() -> str:
    with unittest.mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": CACHE}):
        found = reel.browsers()
    return "" if found and shutil.which("ffmpeg") else "not walked: no Chromium, or no ffmpeg"


@unittest.skipIf(_tools(), _tools())
class TheReelIsFilmed(unittest.TestCase):
    """The bracket, which has no 3D view, so no test here needs the network."""

    def test_the_bracket_makes_a_video_and_dirties_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _projects.bracket_copy(os.path.join(tmp, "bracket"), migrated=True, git=True)
            for args in (["site", "init"], ["site", "build"]):
                self.assertEqual(_env.nopekit(args, cwd=root).returncode, 0)
            before = _env.run(["git", "status", "--porcelain"], cwd=root).stdout
            out = _env.nopekit(["site", "reel", "--preview", "--duration", "20", "--workers", "2", "--json"],
                               cwd=root, env={"PLAYWRIGHT_BROWSERS_PATH": CACHE}, timeout=300)
            self.assertEqual(out.returncode, 0, out.stderr)
            made = json.loads(out.stdout)["reels"][0]
            self.assertEqual((made["width"], made["height"], made["frames"]), (960, 540, 240))
            for key in ("video", "cover", "captions"):
                self.assertTrue(os.path.getsize(os.path.join(root, made[key])))
            self.assertEqual(sorted(os.listdir(os.path.join(root, *reel.OUT_REL.split("/")))),
                             ["reel-landscape-preview.jpg", "reel-landscape-preview.mp4",
                              "reel-landscape-preview.srt"])
            self.assertEqual(_env.run(["git", "status", "--porcelain"], cwd=root).stdout, before)


if __name__ == "__main__":
    unittest.main()
