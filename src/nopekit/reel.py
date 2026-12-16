# SPDX-License-Identifier: Apache-2.0
"""``nopekit site reel``: a one-minute video of a project, filmed from its
built site, for a post on a social network.

The beats, in order: the product, close, and its name; where its source is; the
exploded view with each group of parts named; its features, the camera on one
part at a time, inside or out; the test rig (a tile for each claim, the
grounding map, then a claim at a time: its value, its limit and its picture);
and the address again. ``site/reel.json`` names the features and says what each
is; every other word comes from the baked site.

**How it is filmed.** A local server puts ``reel_stage/`` (one page and its
director, shipped in this package) over the project's ``site/``, headless
Chromium draws the frame at each time, and ffmpeg encodes them. A frame depends
on its time alone, so a slow machine drops none and several browsers share the
work. *Rejected:* filming the project's own marketing and engineering pages (a
project that forked them, its scripts or its viewer has none of the hooks the
film needs, and the first project this was made for had forked all three);
recording the screen in real time (software WebGL draws a few frames a second);
``canvas.captureStream`` in a reader's browser (it records the 3D view alone,
without the map or the claims, and as WebM).

**What it may say.** A video outlives the page it was filmed from, and no
notice can be added to it later. So it is filmed only from a site that is
current and unedited (the CLI asks `_site_state`), and what a person or an
agent wrote in ``site/reel.json`` is held to the page's own rules, as a
refusal: no status word (`page.caption_status`), and no number that no baked
number matches (`prose.scan_numbers`). "Open source" is said only beside a
licence file: without one the video says where the source is and no more. The
claims shown by default are the first that have a picture, in the page's order
and whatever their status, and the count of every status is on screen. (What
slipped through the first draft: it picked the checked claims first, called a
project with no licence file "100% open hardware", and captioned every exploded
view "checked for fit, wall thickness and clearance".)

Standard library only: Chromium and ffmpeg are tools, looked for when a render
starts and named when they are absent.
"""
from __future__ import annotations

import base64
import difflib
import functools
import glob
import http.server
import json
import os
import posixpath
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from typing import Any, Iterable, Mapping

from . import page as page_logic
from . import prose, site, store, vcs
from .util import NopekitError, atomic_write_text, ensure_dir, read_json

__all__ = [
    "CONFIG_REL", "OUT_REL", "FORMATS", "MIN_S", "MAX_S", "SCHEMA",
    "public_address", "licence_of", "part_names", "read_config", "storyboard",
    "starter", "captions", "browsers", "film",
]

CONFIG_REL = "site/reel.json"
#: Where the videos go: the ignored scratch. *Rejected:* ``site/assets/`` (the
#: next ``site build`` deletes a file there that no view names, and a round
#: would commit tens of megabytes of video).
OUT_REL = ".nopekit/out/reel"
SCHEMA = 1
STAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reel_stage")

FORMATS: dict[str, tuple[int, int]] = {
    "landscape": (1920, 1080),       # X, Reddit, YouTube
    "portrait": (1080, 1920),        # Instagram Reels, Shorts
    "square": (1080, 1080),          # a feed
}

#: Seconds a beat lasts before ``duration_s`` scales them all. Each is a whole
#: number of beats at 120 a minute, so a track at 60 or 120 cuts with the picture.
#: *Rejected:* long enough to read every word twice (5 to 9 s a beat): the first
#: person to watch that cut called it flat.
SECONDS = {"name": 4.0, "source": 3.0, "explode": 4.5, "feature": 3.0, "tests": 3.5,
           "map": 4.5, "claim": 3.0, "end": 3.5}
#: The share of its beat at which each kind of still is taken: its words and its
#: drawing are in place, and it has not begun to leave.
SETTLED = 0.72
MIN_S, MAX_S = 20.0, 120.0
MAX_FEATURES, MAX_CLAIMS = 8, 6
DEFAULT_FEATURES, DEFAULT_CLAIMS = 4, 3
MAX_STAT = 16

_KEYS = ("schema", "title", "tagline", "hook", "theme", "up", "view", "viewer", "repo_url", "site_url",
         "accent", "duration_s", "features", "labels", "claims")
_FEATURE_KEYS = ("part", "title", "caption", "stat", "xray", "explode", "azimuth", "elevation", "zoom")

#: The first lines of a licence file, and the short name each is known by. A
#: file that matches none is still a licence file, and is named by nothing.
_LICENCES: tuple[tuple[str, str], ...] = (
    (r"CERN Open Hardware Licence Version 2 - Strongly", "CERN-OHL-S-2.0"),
    (r"CERN Open Hardware Licence Version 2 - Weakly", "CERN-OHL-W-2.0"),
    (r"CERN Open Hardware Licence Version 2 - Permissive", "CERN-OHL-P-2.0"),
    (r"Apache License\s+Version 2\.0", "Apache-2.0"),
    (r"GNU AFFERO GENERAL PUBLIC LICENSE\s+Version 3", "AGPL-3.0"),
    (r"GNU LESSER GENERAL PUBLIC LICENSE\s+Version 3", "LGPL-3.0"),
    (r"GNU GENERAL PUBLIC LICENSE\s+Version 3", "GPL-3.0"),
    (r"GNU GENERAL PUBLIC LICENSE\s+Version 2", "GPL-2.0"),
    (r"Mozilla Public License Version 2\.0", "MPL-2.0"),
    (r"Attribution-ShareAlike 4\.0 International", "CC BY-SA 4.0"),
    (r"Attribution 4\.0 International", "CC BY 4.0"),
    (r"MIT License|Permission is hereby granted, free of charge", "MIT"),
    (r"BSD 3-Clause|Neither the name of", "BSD-3-Clause"),
)
_LICENCE_FILE = re.compile(r"^(LICEN[CS]E|COPYING)([-._].*)?$", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# what the project says
# --------------------------------------------------------------------------- #

def public_address(url: str | None) -> str:
    """``url`` (a git remote in any of its forms, or a web address) as a person
    types it: host and path, with no scheme, no user, no password, no port and
    no ``.git``. ``""`` for a local path or anything else with no host."""
    text = (url or "").strip()
    scp = re.match(r"^(?:[^@/\s]+@)?([\w.-]+\.[a-z]{2,}):(?!//)(.+)$", text, re.IGNORECASE)
    if scp:
        host, path = scp.group(1), scp.group(2)
    else:
        if "://" not in text:
            text = "https://" + text if re.match(r"^[\w-]+(\.[\w-]+)+(/|$)", text) else ""
        try:
            parts = urllib.parse.urlsplit(text)
            host, path = parts.hostname or "", parts.path
        except ValueError:
            return ""
    if "." not in host:
        return ""
    path = re.sub(r"\.git/?$", "", path).strip("/")
    return f"{host.lower()}/{path}" if path else host.lower()


def licence_of(root: str) -> tuple[bool, str]:
    """Whether the project's own folder holds a licence file, and its short
    name (``""`` when the text is none `_LICENCES` knows)."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return False, ""
    found = False
    for name in names:
        path = os.path.join(root, name)
        if not _LICENCE_FILE.match(name) or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = " ".join(fh.read(6000).split())
        if not text:
            continue
        found = True
        for pattern, short in _LICENCES:
            if re.search(pattern, text, re.IGNORECASE):
                return True, short
    return found, ""


def _baked(root: str, name: str) -> dict[str, Any]:
    path = os.path.join(root, site.SITE_DIR, site.DATA_DIR, name)
    doc = read_json(path, None)
    if not isinstance(doc, dict):
        raise NopekitError(f"no {site.SITE_DIR}/{site.DATA_DIR}/{name} — `nopekit site build` first")
    return doc


def part_names(root: str, view: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """``(movers, nodes)``: the parts the exploded view moves, in its order, and
    every named node of the view's GLB (its JSON chunk, read here so a wrong
    name is refused before a browser starts). A ``.gltf`` is JSON whole."""
    movers = ((view.get("meta") or {}).get("explode") or {}).get("movers") or {}
    order = sorted(movers, key=lambda name: (movers[name].get("rank", 0), name))
    path = os.path.join(root, site.SITE_DIR, *str(view.get("src") or "").split("/"))
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
            if head[:4] == site.GLB_MAGIC:
                doc = json.loads(fh.read(struct.unpack("<I", head[12:16])[0]))
            else:
                doc = json.loads(head + fh.read())
        nodes = sorted({str(n["name"]) for n in doc.get("nodes") or () if n.get("name")})
    except (OSError, ValueError, KeyError, struct.error, AttributeError) as exc:
        raise NopekitError(f"the 3D view's file {view.get('src')} cannot be read ({exc}) — "
                           f"`nopekit site build`") from exc
    return order, nodes


# --------------------------------------------------------------------------- #
# site/reel.json
# --------------------------------------------------------------------------- #

def _unknown(keys: Iterable[str], known: tuple[str, ...], where: str) -> None:
    for key in keys:
        if key not in known:
            close = difflib.get_close_matches(str(key), known, n=1, cutoff=0.6)
            raise NopekitError(f"{where}: unknown key {key!r}"
                               + (f" (did you mean {close[0]}?)" if close else "")
                               + f"; it takes {', '.join(known)}")


def _string(doc: Mapping[str, Any], key: str, where: str) -> str:
    value = doc.get(key, "")
    if not isinstance(value, str):
        raise NopekitError(f"{where}: {key} must be text")
    return " ".join(value.split())


def _number(doc: Mapping[str, Any], key: str, where: str, low: float, high: float,
            default: float | None) -> float | None:
    value = doc.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise NopekitError(f"{where}: {key} must be a number from {low:g} to {high:g}")
    return float(value)


def _choice(doc: Mapping[str, Any], key: str, where: str, allowed: tuple[str, ...]) -> str:
    value = doc.get(key, allowed[0])
    if value not in allowed:
        raise NopekitError(f"{where}: {key} must be one of {', '.join(allowed)}")
    return str(value)


def read_config(root: str, path: str | None = None) -> dict[str, Any]:
    """``site/reel.json`` (or ``path``), read strictly; every default when there
    is none. A wrong key, type or range is refused, naming it."""
    where = path or CONFIG_REL
    full = path if path and os.path.isabs(path) else os.path.join(root, where)
    doc = read_json(full, None)
    if doc is None:
        if path:
            raise NopekitError(f"{path}: no such file")
        doc = {"schema": SCHEMA}
    if not isinstance(doc, dict):
        raise NopekitError(f"{where} must be a JSON object")
    _unknown(doc, _KEYS, where)
    if doc.get("schema") != SCHEMA:
        raise NopekitError(f"{where}: schema must be {SCHEMA}")
    out: dict[str, Any] = {key: _string(doc, key, where)
                           for key in ("title", "tagline", "view", "repo_url", "site_url")}
    out["theme"] = _choice(doc, "theme", where, ("dark", "light"))
    out["up"] = _choice(doc, "up", where, ("z", "y"))
    out["viewer"] = _string(doc, "viewer", where) or "lib/viewer3d.js"
    clean = posixpath.normpath(out["viewer"])
    if clean != out["viewer"] or clean.startswith(("/", "..")) or not clean.endswith(".js"):
        raise NopekitError(f"{where}: viewer must be a script under {site.SITE_DIR}/, "
                           f"such as custom/viewer3d.js")
    out["duration_s"] = _number(doc, "duration_s", where, MIN_S, MAX_S, None)
    for key in ("repo_url", "site_url"):
        if out[key] and not public_address(out[key]):
            raise NopekitError(f"{where}: {key} is not a web address")
    out["accent"] = _string(doc, "accent", where)
    if out["accent"] and not re.fullmatch(r"#[0-9a-fA-F]{6}", out["accent"]):
        raise NopekitError(f"{where}: accent must be a colour such as #b070ff")
    hook = doc.get("hook", [])
    if not isinstance(hook, list) or len(hook) > 2 or not all(isinstance(h, str) for h in hook):
        raise NopekitError(f"{where}: hook must be a list of at most two short lines")
    out["hook"] = [" ".join(h.split()) for h in hook]
    labels = doc.get("labels", {})
    if not isinstance(labels, dict) or not all(isinstance(v, str) for v in labels.values()):
        raise NopekitError(f"{where}: labels must name each part in words, "
                           f'such as {{"main_pcb": "Main board"}}')
    out["labels"] = {key: _string(labels, key, f"{where}: labels") for key in labels}
    claims = doc.get("claims")
    if claims is not None and (not isinstance(claims, list) or len(claims) > MAX_CLAIMS
                               or not all(isinstance(c, str) for c in claims)):
        raise NopekitError(f"{where}: claims must be a list of at most {MAX_CLAIMS} claim ids")
    out["claims"] = claims
    features = doc.get("features")
    if features is not None and (not isinstance(features, list) or len(features) > MAX_FEATURES):
        raise NopekitError(f"{where}: features must be a list of at most {MAX_FEATURES}")
    out["features"] = None if features is None else [
        _feature(item, f"{where}: feature {n}") for n, item in enumerate(features, 1)]
    return out


def _feature(item: Any, where: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise NopekitError(f"{where} must be a JSON object")
    _unknown(item, _FEATURE_KEYS, where)
    part = item.get("part")
    parts = [part] if isinstance(part, str) else part
    if not isinstance(parts, list) or not parts or not all(isinstance(p, str) and p for p in parts):
        raise NopekitError(f"{where}: part must name a part of the 3D view, or a list of them")
    xray = item.get("xray", False)
    if not isinstance(xray, bool):
        raise NopekitError(f"{where}: xray must be true or false")
    stat = _string(item, "stat", where)
    if len(stat) > MAX_STAT:
        raise NopekitError(f'{where}: stat must be a number and its unit, such as "27 keys": '
                           f"at most {MAX_STAT} characters")
    return {"parts": parts, "title": _string(item, "title", where) or _spoken(parts[0]),
            "caption": _string(item, "caption", where), "stat": stat, "xray": xray,
            "explode": _number(item, "explode", where, 0.0, 1.0, 0.0),
            "azimuth": _number(item, "azimuth", where, -360.0, 360.0, None),
            "elevation": _number(item, "elevation", where, -85.0, 85.0, None),
            "zoom": _number(item, "zoom", where, 0.3, 4.0, 1.0)}


def _spoken(part: str) -> str:
    words = re.sub(r"[_\-\s]+", " ", part.split(site.MOVER_SEPARATOR)[0]).strip()
    return words[:1].upper() + words[1:]


def _written_problems(root: str, config: Mapping[str, Any], page: Mapping[str, Any],
                      map_doc: Mapping[str, Any]) -> list[str]:
    """What the written text says that the site does not: a status word, or a
    number with no baked number to match."""
    written = [("title", config["title"]), ("tagline", config["tagline"])]
    written += [("hook", text) for text in config["hook"]]
    for n, feature in enumerate(config["features"] or (), 1):
        written += [(f"feature {n}'s title", feature["title"]),
                    (f"feature {n}'s caption", feature["caption"]),
                    (f"feature {n}'s stat", feature["stat"])]
    written += [(f"the label of {part}", text) for part, text in config["labels"].items()]
    written = [(where, text) for where, text in written if text]
    if not written:
        return []
    pool = site.baked_pool(root, map_doc, page)
    out = []
    for where, text in written:
        word = page_logic.caption_status(text)
        if word:
            out.append(f'{where} says "{word}": a status is said by the site\'s own chips')
        _blocks, unmatched = prose.scan_numbers([{"type": "p", "runs": [{"t": text}]}], pool)
        out += [f"{where}: {number} matches no number the site bakes" for number in unmatched]
    return out


# --------------------------------------------------------------------------- #
# the storyboard
# --------------------------------------------------------------------------- #

def _picture(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """A claim's picture, as its drawer shows it: its first figure's still or
    chart, else its first image of evidence."""
    for figure in row.get("figures") or ():
        if figure.get("src"):
            return {"src": figure["src"]}
        if (figure.get("chart") or {}).get("spec"):
            return {"chart": figure["chart"]}
    for box in row.get("boxes") or ():
        if box.get("kind") == "image" and box.get("src"):
            return {"src": box["src"]}
    return None


def _claims(config: Mapping[str, Any], page: Mapping[str, Any], map_doc: Mapping[str, Any]
            ) -> list[str]:
    rows = page.get("claims") or {}
    if config["claims"] is not None:
        for cid in config["claims"]:
            if cid not in rows:
                raise NopekitError(f"{CONFIG_REL}: no claim {cid} on the page")
        return list(config["claims"])
    # The page's order: each board's claims as the map lists them, one board
    # after the other. Never sorted by status.
    boards = [n.get("claims") or [] for n in map_doc.get("nodes") or () if n.get("kind") == "board"]
    ordered = [c for claims in boards for c in claims if c in rows]
    ordered += [c for c in rows if c not in ordered]
    return [c for c in ordered if _picture(rows[c])][:DEFAULT_CLAIMS]


def _view(config: Mapping[str, Any], page: Mapping[str, Any], state: Mapping[str, Any]
          ) -> dict[str, Any] | None:
    solid = {v.get("id"): v for v in state.get("views") or () if v.get("kind") == "model3d" and v.get("src")}
    if config["view"]:
        if config["view"] not in solid:
            raise NopekitError(f"{CONFIG_REL}: no 3D view {config['view']}; the site has "
                               f"{', '.join(sorted(solid)) or 'none'}")
        return solid[config["view"]]
    shown = (page.get("representation") or {}).get("view")
    return solid.get(shown) or next(iter(solid.values()), None)


def storyboard(root: str, *, config: Mapping[str, Any] | None = None, fmt: str = "landscape"
               ) -> dict[str, Any]:
    """The beats, with their times and words, and ``notices``: what the video
    leaves out and why. Refuses what the site does not back."""
    config = config if config is not None else read_config(root)
    page, map_doc = _baked(root, site.PAGE_NAME), _baked(root, site.MAP_NAME)
    state = _baked(root, site.STATE_NAME)
    problems = _written_problems(root, config, page, map_doc)
    if problems:
        raise NopekitError(f"{CONFIG_REL} says what the site does not:\n  " + "\n  ".join(problems))
    meta = page.get("meta") or {}
    name = config["title"] or str(meta.get("name") or "")
    notices: list[str] = []
    beats: list[dict[str, Any]] = []

    def add(kind: str, scene: str, **more: Any) -> None:
        beats.append({"kind": kind, "scene": scene, "eyebrow": "", "title": "", "line": "",
                      "address": "", **more})

    view = _view(config, page, state)
    movers, nodes = part_names(root, view) if view else ([], [])
    if not view:
        notices.append("the site has no 3D view, so the video has no model in it")
    scene = "model" if view else "card"
    known = set(movers) | set(nodes)

    def named(part: str, where: str) -> None:
        if part not in known:
            close = difflib.get_close_matches(part, sorted(known), n=3, cutoff=0.4)
            raise NopekitError(f"{CONFIG_REL}: {where}the 3D view {view['id']} has no part {part!r}"
                               + (f"; close: {', '.join(close)}" if close else "")
                               + " (`nopekit site reel --parts` lists them)")

    features = config["features"]
    if view and features is None:
        step = max(1, len(movers) // DEFAULT_FEATURES)
        features = [_feature({"part": m, "xray": True}, "") for m in movers[::step][:DEFAULT_FEATURES]]
        if features:
            notices.append(f"no {CONFIG_REL}: the features are parts picked in order, with no words. "
                           f"`nopekit site reel --init` writes one to fill in")
    features = list(features or ()) if view else []
    for feature in features:
        for part in feature["parts"]:
            named(part, "")
    for part in config["labels"] if view else ():
        named(part, "labels: ")
    # The first second: two parts seen from close by, before the whole.
    glimpses = [f["parts"] for f in features if not f["xray"]][:2]
    add("name", scene, eyebrow=str(meta.get("revision") or ""), title=name,
        line=config["tagline"] or str(meta.get("summary") or ""), glimpses=glimpses,
        hook=config["hook"])

    repo = public_address(config["repo_url"] or vcs.remote_url(root))
    held, short = licence_of(root)
    if repo:
        host = "GitHub" if repo.startswith("github.com/") else repo.split("/")[0]
        add("source", scene, address=repo, eyebrow=f"{short} licence" if short else "",
            title=f"Open source, on {host}" if held else f"The source is on {host}",
            line="The design, its checks and their results." if held else "", tiles=_counts(page, movers))
    if not repo:
        notices.append("no public address for the source: set repo_url in " + CONFIG_REL
                       + " or add a git remote")
    elif not held:
        notices.append("no licence file in the project, so the video does not say \"open source\"")

    if view and len(movers) >= 2:
        add("explode", scene, title="What is inside", line=f"{len(movers)} groups of parts",
            labels=[{"part": m, "text": config["labels"].get(m) or _spoken(m)} for m in movers])
    for n, feature in enumerate(features, 1):
        more = {k: v for k, v in feature.items() if k not in ("title", "caption")}
        add("feature", scene, title=feature["title"], line=feature["caption"],
            eyebrow="Inside" if feature["xray"] else "", n=n, of=len(features), **more)

    claims = _claims(config, page, map_doc)
    # True of every project: the registry refuses a gate with no negative control
    # (invariant 3).
    add("tests", "tests", eyebrow="Built-in test rig", title="A check that cannot fail is refused")
    add("map", "map", eyebrow="Built-in test rig", title="Every claim on one map", lit=claims)
    for cid in claims:
        row = page["claims"][cid]
        add("claim", "claim", claim=cid, eyebrow=str(row.get("kind_word") or ""), picture=_picture(row))
    add("end", scene, title=name, address=public_address(config["site_url"]) or repo)

    total = sum(SECONDS[b["kind"]] for b in beats)
    want = config["duration_s"] or min(total, MAX_S)
    at = 0.0
    for beat in beats:
        beat["duration"] = round(SECONDS[beat["kind"]] * want / total, 3)
        beat["start"] = round(at, 3)
        at += beat["duration"]
    shown = {k: view.get(k) for k in ("id", "kind", "src", "meta")} if view else None
    return {"format": fmt, "theme": config["theme"], "accent": config["accent"], "up": config["up"],
            "viewer": config["viewer"],
            "view": shown, "beats": beats, "duration": round(at, 3), "notices": notices}


def _counts(page: Mapping[str, Any], movers: list[str]) -> list[dict[str, Any]]:
    """How many records the project holds: no status, and none that is zero."""
    rows = ((page.get("requirements"), "requirement", "requirements"),
            (page.get("claims"), "claim", "claims"), (movers, "group of parts", "groups of parts"))
    return [{"n": len(held), "label": one if len(held) == 1 else many} for held, one, many in rows if held]


def starter(root: str, *, force: bool = False) -> str:
    """Write ``site/reel.json`` with one feature for each group of parts, in
    the exploded view's order, for the agent to order, name and caption."""
    path = os.path.join(root, *CONFIG_REL.split("/"))
    if os.path.exists(path) and not force:
        raise NopekitError(f"{CONFIG_REL} exists; --force replaces it")
    page, map_doc = _baked(root, site.PAGE_NAME), _baked(root, site.MAP_NAME)
    empty = read_config(root, None) if not os.path.exists(path) else {"claims": None, "view": ""}
    view = _view(empty, page, _baked(root, site.STATE_NAME))
    movers = part_names(root, view)[0] if view else []
    doc = {"schema": SCHEMA,
           "features": [{"part": m, "title": _spoken(m), "caption": "", "stat": "", "xray": True}
                        for m in movers[:MAX_FEATURES]],
           "labels": {m: _spoken(m) for m in movers},
           "claims": _claims(empty, page, map_doc)}
    atomic_write_text(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return CONFIG_REL


def captions(board: Mapping[str, Any], page: Mapping[str, Any]) -> str:
    """The words of each beat as SubRip, for a network that takes captions
    apart from the video."""
    def clock(seconds: float) -> str:
        ms = round(seconds * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    tally = ", ".join(t["label"] for t in (page.get("verdict") or {}).get("tally") or ())
    out = []
    for n, beat in enumerate(board["beats"], 1):
        if beat["kind"] == "claim":
            row = page["claims"][beat["claim"]]
            words = [f"{beat['claim']} ({row.get('word') or row.get('token')}): {row.get('statement')}"]
        else:
            words = [beat["title"], " ".join(w for w in (beat.get("stat"), beat["line"]) if w),
                     beat["address"], tally if beat["kind"] == "tests" else ""]
        out.append(f"{n}\n{clock(beat['start'])} --> {clock(beat['start'] + beat['duration'])}\n"
                   + "\n".join(w for w in words if w) + "\n")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# filming
# --------------------------------------------------------------------------- #

class _Handler(http.server.SimpleHTTPRequestHandler):
    """The project's ``site/``, with this package's renderer and the stage over
    it: a site built by an older nopekit films with this one's modules."""

    def __init__(self, *args: Any, board: bytes, site_dir: str, **kwargs: Any) -> None:
        self.board, self.site_dir = board, site_dir
        super().__init__(*args, directory=site_dir, **kwargs)

    def log_message(self, *_args: Any) -> None:
        """Nothing: a render asks for a hundred files."""

    def translate_path(self, path: str) -> str:
        clean = posixpath.normpath(urllib.parse.unquote(urllib.parse.urlsplit(path).path)).lstrip("/")
        if clean.startswith("_reel"):
            base, inside = STAGE_DIR, clean[len("_reel"):].lstrip("/") or "index.html"
        elif clean in ("page.css", "map.css", "img/made-with-nopekit.png") or clean.startswith("lib/"):
            base, inside = site.TEMPLATE_DIR, clean
        else:
            return super().translate_path(path)
        full = os.path.realpath(os.path.join(base, *inside.split("/")))
        within = os.path.commonpath([full, os.path.realpath(base)]) == os.path.realpath(base)
        return full if within else os.path.join(self.site_dir, ".absent")

    def do_GET(self) -> None:  # noqa: N802 — the base class's name
        if self.path.split("?")[0] != "/_reel/storyboard.json":
            super().do_GET()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.board)))
        self.end_headers()
        self.wfile.write(self.board)


#: Every flag a frame needs: no first-run page, no scroll bar, colours as CSS
#: says them, and the GPU for the 3D view alone. What slipped through the first
#: GPU render: the driver (Mesa over D3D12, under WSL) filled each status chip's
#: border across its word, "12 checked" struck through; the page drawn in
#: software and the 3D view on the GPU is right, and as fast.
_BROWSER_ARGS = ("--headless=new", "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
                 "--disable-extensions", "--ignore-gpu-blocklist", "--hide-scrollbars",
                 "--force-color-profile=srgb", "--mute-audio", "--disable-gpu-rasterization")
#: The computer's GPU, then software. Measured on 2026-12-15 on an 8 MB model
#: at 1080x1920: 70 ms a frame on a laptop's integrated GPU, 1.25 s on
#: SwiftShader (Chromium's headless default), so a minute of video took a
#: minute or eleven.
_GRAPHICS = (("--use-angle=gl-egl", "--enable-gpu"),
             ("--use-angle=swiftshader", "--enable-unsafe-swiftshader"))
#: Which graphics a page gets: "" for none, "software", or "gpu".
_DRAWS_WITH = """(() => {
  const gl = document.createElement("canvas").getContext("webgl2");
  if (!gl) return "";
  const named = gl.getExtension("WEBGL_debug_renderer_info");
  const said = String(named ? gl.getParameter(named.UNMASKED_RENDERER_WEBGL) : "");
  return /swiftshader|llvmpipe|softpipe/i.test(said) ? "software" : "gpu";
})()"""
#: A child that moves its two pipes to descriptors 3 and 4 and becomes the
#: browser. *Rejected:* ``preexec_fn`` (not safe beside the other browsers'
#: threads); ``sh -c 'exec ... 3<&12'`` (dash reads one digit there, so it
#: worked for the first browser and for no other).
_MOVE_PIPES = ("import fcntl, os, sys; "
               "r, w = (fcntl.fcntl(int(n), fcntl.F_DUPFD, 10) for n in sys.argv[1:3]); "
               "os.dup2(r, 3); os.dup2(w, 4); os.execv(sys.argv[3], sys.argv[3:])")
#: Seconds one answer may take: a software frame takes one, a model's load a few.
_ANSWER_S = 180.0
_ON_PATH = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge")
_ON_A_MAC = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
             "/Applications/Chromium.app/Contents/MacOS/Chromium")


def browsers() -> list[str]:
    """The Chromiums a render may drive, best first: ``NOPEKIT_BROWSER`` alone
    when it is set, else each that Playwright has downloaded (newest first, a
    headless shell before the full browser), then those on PATH."""
    named = os.environ.get("NOPEKIT_BROWSER", "")
    if named:
        found = named if os.path.isfile(named) else shutil.which(named)
        return [found] if found else []
    home = os.path.expanduser("~")
    out: list[str] = []
    for cache in (os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.join(home, ".cache", "ms-playwright"),
                  os.path.join(home, "Library", "Caches", "ms-playwright")):
        builds = []
        for shell, pattern in ((1, "chromium_headless_shell-*/*/chrome-headless-shell"),
                               (1, "chromium_headless_shell-*/*/headless_shell"),
                               (0, "chromium-*/chrome-linux*/chrome"),
                               (0, "chromium-*/chrome-mac*/*.app/Contents/MacOS/*")):
            for path in glob.glob(os.path.join(cache, pattern)) if cache else ():
                build = re.search(r"-(\d+)$", os.path.relpath(path, cache).split(os.sep)[0])
                builds.append((shell, int(build.group(1)) if build else 0, path))
        out += [path for _shell, _build, path in sorted(builds, reverse=True)]
    out += [str(shutil.which(name)) for name in _ON_PATH if shutil.which(name)]
    out += [path for path in _ON_A_MAC if os.path.isfile(path)]
    return list(dict.fromkeys(out))


class _Browser:
    """One headless Chromium with one page, driven over the DevTools protocol's
    pipe: JSON messages, each ended by a zero byte, on the browser's file
    descriptors 3 and 4. Standard library only, so the reel asks for a browser
    and for no Python package. *Rejected:* importing Playwright (no module of
    the spine imports a third party's, in a function or out of one); a
    WebSocket on ``--remote-debugging-port`` (a client to write, and a port any
    local process can drive the browser through)."""

    def __init__(self, binary: str, graphics: Iterable[str], size: tuple[int, int]) -> None:
        self._profile = tempfile.TemporaryDirectory(prefix="nopekit-reel-", ignore_cleanup_errors=True)
        to_read, self._out = os.pipe()
        self._in, to_write = os.pipe()
        argv = [binary, *_BROWSER_ARGS, *graphics, f"--user-data-dir={self._profile.name}", "about:blank"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            argv.insert(1, "--no-sandbox")       # Chromium refuses to start as root with it (a container)
        try:
            self._proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _MOVE_PIPES, str(to_read), str(to_write), *argv],
                pass_fds=(to_read, to_write), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            os.close(self._out)
            os.close(self._in)
            self._profile.cleanup()
            raise NopekitError(f"the browser {binary} did not start: {exc}") from exc
        finally:
            os.close(to_read)
            os.close(to_write)
        self._left, self._count, self._session = b"", 0, ""
        try:
            target = self._ask("Target.createTarget", url="about:blank")["targetId"]
            self._session = self._ask("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            self._ask("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1],
                      deviceScaleFactor=1, mobile=False)
            self._ask("Page.enable")
        except BaseException:
            self.close()
            raise

    def _ask(self, method: str, **params: Any) -> dict[str, Any]:
        self._count += 1
        message: dict[str, Any] = {"id": self._count, "method": method, "params": params}
        if self._session:
            message["sessionId"] = self._session
        try:
            data = memoryview(json.dumps(message).encode("utf-8") + b"\0")
            while data:
                data = data[os.write(self._out, data):]
        except OSError as exc:
            raise NopekitError("the browser ended before the last frame") from exc
        until = time.monotonic() + _ANSWER_S
        while True:
            answer = self._next(until, method)
            if answer.get("id") == self._count:
                if "error" in answer:
                    raise NopekitError(f"the browser refused {method}: {answer['error'].get('message')}")
                return answer.get("result") or {}

    def _next(self, until: float, method: str) -> dict[str, Any]:
        pieces = [self._left]
        while b"\0" not in pieces[-1]:
            wait = until - time.monotonic()
            if wait <= 0 or not select.select([self._in], [], [], wait)[0]:
                raise NopekitError(f"the browser did not answer {method} in {_ANSWER_S:.0f} s")
            piece = os.read(self._in, 1 << 20)
            if not piece:
                raise NopekitError("the browser ended before the last frame")
            pieces.append(piece)
        message, self._left = b"".join(pieces).split(b"\0", 1)
        return json.loads(message)

    def open(self, url: str) -> None:
        self._ask("Page.navigate", url=url)

    def value(self, expression: str) -> Any:
        """What ``expression`` gives in the page, a promise waited for."""
        found = self._ask("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in found:
            said = found["exceptionDetails"]
            raise NopekitError("the stage failed: " + str(
                (said.get("exception") or {}).get("description") or said.get("text")).splitlines()[0])
        return (found.get("result") or {}).get("value")

    def picture(self) -> bytes:
        return base64.b64decode(self._ask("Page.captureScreenshot", format="jpeg", quality=95)["data"])

    def close(self) -> None:
        for fd in (self._out, self._in):
            try:
                os.close(fd)
            except OSError:
                pass
        # Its own session: the browser's helpers end with it.
        try:
            os.killpg(self._proc.pid, signal.SIGKILL)
        except OSError:
            pass
        self._proc.wait()
        self._profile.cleanup()


def _camera() -> tuple[str, tuple[str, ...]]:
    """The browser and graphics flags every worker films with, asked once: the
    first browser that reaches the GPU, else the first that draws WebGL in
    software. Measured on 2026-12-15 under WSL: builds 1208 to 1217 reach the
    GPU and 1234 to 1255 do not, with the same flags, so the newest browser
    alone would film ten times slower than one beside it."""
    found = browsers()
    if not found:
        raise NopekitError("the reel is filmed with a headless Chromium, and none was found: install Chrome or "
                           "Chromium, or run `npx playwright install chromium`, or name one in NOPEKIT_BROWSER")
    software: tuple[str, tuple[str, ...]] | None = None
    problem = ""
    for graphics in _GRAPHICS:
        for binary in found[:8]:
            try:
                browser = _Browser(binary, graphics, (320, 240))
            except NopekitError as exc:
                problem = f" ({exc})"
                continue
            try:
                draws = browser.value(_DRAWS_WITH)
            except NopekitError as exc:
                draws, problem = "", f" ({exc})"
            finally:
                browser.close()
            if draws == "gpu":
                return binary, graphics
            if draws and software is None:
                software = binary, graphics
        if software:
            return software
    raise NopekitError(f"no browser here draws WebGL{problem}: {', '.join(found[:8])}")


def _shoot(camera: tuple[str, tuple[str, ...]], url: str, size: tuple[int, int], times: list[tuple[str, float]],
           stop: threading.Event, failed: list[BaseException], done: Any) -> None:
    """One browser: draw each ``(file, second)`` of ``times`` and write it."""
    browser = None
    try:
        browser = _Browser(*camera, size)
        browser.open(f"{url}/_reel/")
        until = time.monotonic() + _ANSWER_S
        while not browser.value("!!window.reel && (window.reel.ready || !!window.reel.error)"):
            if stop.is_set():
                return
            if time.monotonic() > until:
                raise NopekitError("the stage did not start: the page or its 3D model did not load")
            time.sleep(0.05)
        error = browser.value("window.reel.error")
        if error:
            raise NopekitError(f"the stage did not start: {error}")
        last, image = None, b""
        for path, second in times:
            if stop.is_set():
                return
            key = browser.value(f"window.reel.seek({second!r})")
            if key != last:
                image, last = browser.picture(), key
            with open(path, "wb") as fh:
                fh.write(image)
            done()
    except Exception as exc:  # noqa: BLE001 — one browser's end stops the others, then is raised
        failed.append(exc)
        stop.set()
    finally:
        if browser is not None:
            browser.close()


def _run_browsers(camera: tuple[str, tuple[str, ...]], url: str, size: tuple[int, int], times: list[tuple[str, float]], workers: int,
                  progress: Any) -> None:
    stop, failed, lock, count = threading.Event(), [], threading.Lock(), [0]

    def done() -> None:
        with lock:
            count[0] += 1
            progress(count[0], len(times))

    workers = max(1, min(workers, len(times)))
    share = -(-len(times) // workers)
    threads = [threading.Thread(target=_shoot, args=(camera, url, size, times[i:i + share], stop, failed, done))
               for i in range(0, len(times), share)]
    for thread in threads:
        thread.start()
    try:
        for thread in threads:
            thread.join()
    except BaseException:
        stop.set()
        raise
    if failed:
        first = failed[0]
        raise first


def _encode(ffmpeg: str, frames: str, fps: int, out: str, audio: str | None, seconds: float) -> None:
    """H.264 in BT.709, 4:2:0, the index first: what X, Reddit and Instagram
    each take as it is. The sound is padded or cut to the picture's length and
    fades out (with ``-shortest`` alone a short track cut the video). The scaler
    rounds exactly: its fast path drew the dark page's grey 13,13,13 as 11,14,11."""
    argv = [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", os.path.join(frames, "%06d.jpg")]
    if audio:
        argv += ["-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k",
                 "-af", f"apad,afade=t=out:st={max(0.0, seconds - 1.5):.3f}:d=1.5"]
    argv += ["-vf", "scale=out_color_matrix=bt709:out_range=tv:"
                    "flags=bicubic+accurate_rnd+full_chroma_int+full_chroma_inp,format=yuv420p",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-t", f"{seconds:.3f}",
             "-movflags", "+faststart", "-f", "mp4", out]
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if proc.returncode:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-4:]
        raise NopekitError("ffmpeg failed: " + " / ".join(tail))


def _ignored(root: str) -> None:
    """Put the ignore blocks in place only when the one that ignores
    `OUT_REL` is missing: a render has no reason to touch a tracked file."""
    try:
        with open(os.path.join(root, store.NOPEKIT_DIR, ".gitignore"), encoding="utf-8") as fh:
            lines = {line.strip() for line in fh}
    except OSError:
        lines = set()
    if "out/" not in lines:
        store.ensure_ignore_blocks(root)


def film(root: str, board: Mapping[str, Any], *, fps: int = 30, preview: bool = False,
         stills: bool = False, audio: str | None = None, workers: int | None = None,
         progress: Any = lambda _n, _of: None) -> dict[str, Any]:
    """Film ``board``: the video, its captions and its cover under `OUT_REL`;
    with ``stills``, one image for each beat and no video. ``preview`` is half
    the size at 12 frames a second."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg and not stills:
        raise NopekitError("the reel is encoded with ffmpeg, which is not on PATH")
    if audio and not os.path.isfile(audio):
        raise NopekitError(f"{audio}: no such file")
    if os.name != "posix":
        raise NopekitError("the reel is filmed on Linux and macOS (on Windows, in WSL)")
    viewer = str(board["viewer"])
    if not viewer.startswith("lib/") and not os.path.isfile(
            os.path.join(root, site.SITE_DIR, *viewer.split("/"))):
        raise NopekitError(f"{CONFIG_REL}: no {site.SITE_DIR}/{viewer}")
    fmt = board["format"]
    width, height = FORMATS[fmt]
    if preview:
        width, height, fps = width // 2, height // 2, 12
    camera = _camera()
    _ignored(root)
    out_dir = ensure_dir(os.path.join(root, *OUT_REL.split("/")))
    page = _baked(root, site.PAGE_NAME)
    workers = workers or max(1, min(6, (os.cpu_count() or 2) // 3))
    handler = functools.partial(_Handler, board=json.dumps({**board, "fps": fps}).encode("utf-8"),
                                site_dir=os.path.join(root, site.SITE_DIR))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    name = f"reel-{fmt}" + ("-preview" if preview else "")
    try:
        with tempfile.TemporaryDirectory(prefix=".frames-", dir=out_dir) as frames:
            if stills:
                files = [f"still-{fmt}-{n:02d}-{b['kind']}.jpg" for n, b in enumerate(board["beats"], 1)]
                times = [(os.path.join(frames, f), b["start"] + b["duration"] * SETTLED)
                         for f, b in zip(files, board["beats"])]
                _run_browsers(camera, url, (width, height), times, workers, progress)
                for old in os.listdir(out_dir):
                    if old.startswith(f"still-{fmt}-"):
                        os.unlink(os.path.join(out_dir, old))
                for f in files:
                    os.replace(os.path.join(frames, f), os.path.join(out_dir, f))
                return {"stills": [f"{OUT_REL}/{f}" for f in files], "format": fmt}
            total = round(board["duration"] * fps)
            times = [(os.path.join(frames, f"{i:06d}.jpg"), i / fps) for i in range(total)]
            _run_browsers(camera, url, (width, height), times, workers, progress)
            whole = os.path.join(frames, "reel.mp4")
            _encode(str(ffmpeg), frames, fps, whole, audio, total / fps)
            os.replace(whole, os.path.join(out_dir, name + ".mp4"))
            settled = min(total - 1, round(board["beats"][0]["duration"] * SETTLED * fps))
            cover = os.path.join(frames, f"{settled:06d}.jpg")
            os.replace(cover, os.path.join(out_dir, name + ".jpg"))
        atomic_write_text(os.path.join(out_dir, name + ".srt"), captions(board, page))
    finally:
        server.shutdown()
        server.server_close()
    return {"video": f"{OUT_REL}/{name}.mp4", "cover": f"{OUT_REL}/{name}.jpg",
            "captions": f"{OUT_REL}/{name}.srt", "format": fmt, "width": width, "height": height,
            "fps": fps, "frames": total, "seconds": round(total / fps, 3),
            "bytes": os.path.getsize(os.path.join(out_dir, name + ".mp4"))}
