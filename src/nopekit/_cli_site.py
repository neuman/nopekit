# SPDX-License-Identifier: Apache-2.0
"""CLI commands: site (init, build, serve, stamp, badge, vendor, status) and detached live server."""
from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import difflib
import importlib.util
import io
import json
import math
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, NamedTuple
from . import __version__
from . import (artifacts, claims, coverage, decisions, derivation, gates, graph, interview,
               milestones, modelio, packs, page, prose, receive, report, scores, site,
               store, vcs, verdicts)
from .models import (
    ArtifactKind,
    Claim,
    ClaimKind,
    ClaimStatus,
    Extraction,
    Ledger,
    PhysicalResult,
    ProjectMeta,
    REJECTION_TYPES,
    Tier,
    Verdict,
    sha256_file,
)
from .util import (
    NopekitError,
    FileDigests,
    FileLock,
    _HOST,
    _pid_alive,
    atomic_write_json,
    atomic_write_text,
    human_bytes,
    human_duration,
    printable,
    read_json,
    rel,
    seal,
    short_hash,
    utcnow_iso,
)
from . import cli as _cli


# --------------------------------------------------------------------------- #
# site
# --------------------------------------------------------------------------- #
def _load_viewgens(directory: str, registry: Any, *,
                   pack: str, root: str) -> list[Any]:
    """`site.load_viewgens`: moved there so `pack validate` (`packs.validate`)
    loads a pack's views through the same code as a build."""
    return site.load_viewgens(directory, registry, pack=pack, root=root)


def _view_registry(root: str, ledger: Ledger, *,
                   strict: bool = True) -> tuple[Any, list[str]]:
    """Load every viewgen this project can see. Returns `(registry, problems)`.

    A FRESH registry per call, where `_registry` reuses the module-level gate
    one. The asymmetry is deliberate: gates are swept once per process, but a
    site gets built, then inspected by `site status`, then built again after an
    edit, and a shared registry would carry one project's views into the next
    build in the same process. A view leaking across projects is not a tidiness
    problem — every `Locator` addresses a view by a bare string, so an inherited
    `assembly` silently answers another project's locators.

    `strict=False` turns a broken view module into a reported problem instead of
    an exception, for `site status`, which is what you run when the site is
    already wrong.
    """
    registry = site.ViewRegistry()
    problems: list[str] = []
    sources: list[tuple[str, str, str]] = []
    for name in packs.installed(root, ledger=ledger):
        pack_dir = packs.find(name, root)
        if pack_dir:
            sources.append((f"pack {name}", os.path.join(pack_dir, _cli.VIEWGEN_DIR), name))
        # A pack in meta.packs that is not on any search path is already a FAIL
        # row in `status` and `doctor`; repeating it here would be a second
        # opinion about the same fact.
    sources.append(("project views", os.path.join(root, _cli.VIEWGEN_DIR), ""))

    for label, directory, pack in sources:
        try:
            _load_viewgens(directory, registry, pack=pack, root=root)
        except NopekitError as exc:
            if strict:
                raise
            problems.append(f"{label} did not load: {exc}")
    return registry, problems


def _vendor_words(info: Mapping[str, Any]) -> str:
    """Where the page loads three.js from, in `site status`'s and `doctor`'s
    words: ``vendored``; a ``site/vendor/`` that holds only some of
    `site.vendor_urls`, each missing path named (the page finds vendor/ and
    loads from it, so it is never "from the CDN"); or the CDN."""
    if info.get("vendored"):
        return "vendored"
    missing = list(info.get("vendor_missing") or ())
    if info.get("vendor_files") and missing:
        return (f"partly vendored: site/vendor/ is missing "
                f"{', '.join(p.split('/', 1)[1] for p in missing)} (`nopekit site vendor`)")
    return "from the CDN (`nopekit site vendor`)"


def _site_state(root: str, *, resolved: tuple | None = None) -> dict:
    """What is on disk under `site/`, read-only, running no gate, fixture or
    viewgen.

    Shared by `site status`, `status` and `doctor` so the three cannot drift
    into three opinions about whether the site is current — which is the
    property the site itself exists to have.

    Staleness here is the SITE's staleness (would a rebuild now show something
    else?), which is a different question from the verdicts' staleness (did a
    gate's inputs move since its verdict?). Both are reported, separately,
    because the fixes are different commands: `nopekit site build` for the
    first and `nopekit check` for the second.

    A site is present only when `site/index.html` exists (`site.scaffolded`,
    architecture phase 5): a project that tracks only `site/content/` has text
    for a page and no page. The checks, in order, the first that fires deciding
    the stale reason: the records (`meta.records_digest`, cli:H16) and what the
    page judged (`meta.resolution_digest`, against `site.state` over
    `_resolved`'s view now — review, `repro_site`: a check that FAILed C1 moved
    no record, so all three readers called a page showing C1 PASS current); the
    front page's two files missing (an older build); a seal that fails on either
    (*edited by hand*); a token the resolution does not say while both digests
    hold (*edited by hand*: a resealed forgery, `page.status_problems`); the
    text in `site/content/` against what the page was built from. A page with a
    digest missing was built by an older spine and cannot say what it was built
    from: stale.

    `resolved` — the caller's `(view, registry, resolution, params)`, from
    `_resolved` with the registry it loaded and `_shown_params` over the model
    it loaded, so `status` and `doctor` judge the page by the resolution and the
    parameters they print. Without it this resolves for itself exactly as they
    do (strict=False, `_projection_safe`).
    """
    site_dir = os.path.join(root, site.SITE_DIR)
    data_dir = os.path.join(site_dir, site.DATA_DIR)
    state_path = os.path.join(data_dir, site.STATE_NAME)
    vendor_dir = os.path.join(site_dir, site.VENDOR_DIR)
    assets_dir = os.path.join(site_dir, site.ASSETS_DIR)

    info: dict[str, Any] = {
        "present": site.scaffolded(root),
        "dir": site.SITE_DIR,
        "built": False,
        "state": rel(state_path, root),
        "built_at": "",
        "age": "",
        "error": "",
        "views": [],
        "locator_problems": [],
        "stale": False,
        "stale_reason": "",
        "verdicts_stale": False,
        "verdicts_stale_reason": "",
        "verdicts_stale_check": "",
        "verdicts_stale_unseen": False,
        "assets": 0,
        "asset_bytes": 0,
        "vendored": False,
        "vendor_files": 0,
        "vendor_missing": [],
        "three_version": site.THREE_VERSION,
        "edited": [],
        "outline": None,
        "prose": [],
        "prose_behind": [],
        "map": {},
    }
    if not info["present"]:
        info["stale_reason"] = "no site/index.html — `nopekit site init`"
        return info
    info["outline"] = site.outline_of(root)
    # The two pages: the file the outline was read from, and whether the root
    # is a front page from before them (`site.old_layout`).
    info["outline_file"] = site.outline_file(root)
    info["old_layout"] = site.old_layout(root)

    total = size = 0
    for walk_dir, _dirnames, filenames in os.walk(assets_dir):
        for name in filenames:
            total += 1
            try:
                size += os.path.getsize(os.path.join(walk_dir, name))
            except OSError:             # raced a rebuild; a byte count is not worth failing
                pass
    info["assets"], info["asset_bytes"] = total, size

    if os.path.isdir(vendor_dir):
        vendored = [p for p in site.vendor_urls()
                    if os.path.isfile(os.path.join(site_dir, p.replace("/", os.sep)))]
        info["vendor_files"] = len(vendored)
        # Partially vendored is NOT vendored: a vendor/ holding three of four
        # files shadows the CDN import map and 404s on the fourth.
        info["vendored"] = len(vendored) == len(site.vendor_urls())
        # And it is not "from the CDN" either: the page's probe finds vendor/
        # and loads from it. What slipped through (review of SPEC 40): the
        # meshopt decoder joined `vendor_urls`, so every site vendored before
        # it read "three.js from the CDN" in `site status` while the page
        # loaded vendor/ and, offline, 404'd on the one file nothing named.
        info["vendor_missing"] = [p for p in site.vendor_urls() if p not in vendored]

    if not os.path.isfile(state_path):
        info["stale_reason"] = "never built — `nopekit site build`"
        return info

    try:
        payload = read_json(state_path, None)
    except NopekitError as exc:
        info["error"] = str(exc)
        return info
    if not isinstance(payload, dict):
        info["error"] = f"{rel(state_path, root)} is not a state document"
        return info

    meta = payload.get("meta") or {}
    info["built"] = True
    # The build time is in the ignored `build.json` from phase 5 (SPEC 32); an
    # older page's `state.json` still says it.
    try:
        clock = read_json(os.path.join(data_dir, site.BUILD_NAME), None)
    except NopekitError:
        clock = None
    info["built_at"] = str((clock or {}).get("built") or meta.get("built") or "")
    info["age"] = _cli._age(info["built_at"])
    info["views"] = [{"id": v.get("id", ""), "kind": v.get("kind", ""),
                      "src": v.get("src", ""), "pack": v.get("pack", "")}
                     for v in (payload.get("views") or [])]
    info["locator_problems"] = list(payload.get("locator_problems") or [])
    info["verdicts_stale"] = bool(meta.get("stale"))
    info["verdicts_stale_reason"] = str(meta.get("stale_reason") or "")
    # The command the build baked, with the tier that reaches the stale gates
    # (a page from before it: a plain `nopekit check`, as it said then).
    info["verdicts_stale_check"] = str(meta.get("stale_check") or "nopekit check")
    info["verdicts_stale_unseen"] = bool(meta.get("stale_unseen"))
    info["claims"] = len(payload.get("claims") or [])
    info["verdicts"] = len(payload.get("verdicts") or [])

    def stale(reason: str) -> dict:
        info["stale"] = True
        info["stale_reason"] = reason
        return info

    built_from = str(meta.get("records_digest") or "")
    judged_from = str(meta.get("resolution_digest") or "")
    try:
        records_now = store.records_digest(root)
    except (NopekitError, OSError) as exc:
        return stale(f"the records cannot be read ({exc}) — fix them, then "
                     f"`nopekit site build`")
    try:
        now, view, registry, resolution, live_amber, live_feeds = _site_judgement(root,
                                                                                  resolved)
    except (NopekitError, OSError) as exc:
        return stale(f"what the page would show now cannot be worked out "
                     f"({exc}) — fix that, then `nopekit site build`")
    gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
    composed = claims.compositions(view, registry=registry,
                                   stale_gates=frozenset(resolution.stale_gates),
                                   unseen_gates=claims.unseen_gates(resolution),
                                   gate_scores=gate_scores)
    tokens = graph.tokens(view, resolution, registry, composed=composed,
                          gate_scores=gate_scores)
    try:
        info["prose"] = [{"file": row["file"], "subject": row["subject"], "stamp": row["stamp"]}
                         for row in page.stamp_states(root, view, tokens)]
    except OSError:
        info["prose"] = []
    info["prose_behind"] = [row["file"] for row in info["prose"]
                            if row["subject"] is not None and row["stamp"] != "current"]

    docs: dict[str, Any] = {}
    for name in (site.MAP_NAME, site.PAGE_NAME):
        try:
            docs[name] = read_json(os.path.join(data_dir, name), None)
        except NopekitError as exc:
            info["edited"].append(f"data/{name} is unreadable ({exc}): a build writes it again")
            docs[name] = None
    for name, doc in docs.items():
        if isinstance(doc, dict) and doc.get("self") != page.seal(doc):
            info["edited"].append(f"data/{name} was edited by hand: a build writes it again")
    map_doc, page_doc = docs.get(site.MAP_NAME), docs.get(site.PAGE_NAME)
    # Each view row and view file at the bytes the build sealed into page.json
    # (review of P1): a payload edited by hand reads so, whether or not prose
    # names one of its numbers.
    if isinstance(page_doc, dict) and page_doc.get("self") == page.seal(page_doc):
        info["edited"].extend(f"{problem}: edited by hand, a build writes it again"
                              for problem in site.view_problems(
                                  site_dir, payload, page_doc))
    if isinstance(map_doc, dict):
        info["map"] = {"lines": len(map_doc.get("lines") or ()),
                       "boards": sum(1 for n in map_doc.get("nodes") or ()
                                     if n.get("kind") == "board"),
                       "zones": sum(1 for n in map_doc.get("nodes") or ()
                                    if n.get("kind") == "zone"),
                       "stations": sum(1 for n in map_doc.get("nodes") or ()
                                       if n.get("kind") == "station")}

    if not built_from:
        return stale("the page does not say which records it was built from "
                     "(an older build) — `nopekit site build`")
    if built_from != records_now:
        return stale("the records have changed since the site was built "
                     "— `nopekit site build`")
    if not judged_from:
        return stale("the page does not say which verdicts it was built from "
                     "(an older build) — `nopekit site build`")
    if now["meta"]["resolution_digest"] != judged_from:
        moved = site.resolution_moved(payload, now)
        shown = moved[:verdicts.MAX_STALE_REASONS]
        more = len(moved) - len(shown)
        named = (f" ({'; '.join(shown)}{f' (+{more} more)' if more > 0 else ''})"
                 if shown else "")
        return stale(f"what the page shows has changed since the site was built"
                     f"{named} — `nopekit site build`")
    if not isinstance(map_doc, dict) or not isinstance(page_doc, dict):
        return stale("the page has no front-page data (an older build): `nopekit site build`")
    if not info["edited"] and all(
            (d.get("meta") or {}).get("resolution_digest") == judged_from
            for d in (map_doc, page_doc)):
        as_of: dict[str, Any] = {}
        for subject, path in page.prose_files(root):
            try:
                with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    as_of[subject] = prose.parse_front_matter(fh.read()).as_of
            except OSError:
                continue
        # The figures (issue #15, B.5) against the disk: each file the page
        # links hashed against its sidecar, the currency read again from the
        # served entry, a chart's limit against the floor.
        found = page.status_problems(map_doc, page_doc, view, composed, tokens,
                                     prose_as_of=as_of,
                                     pool=site.baked_pool(root, map_doc, page_doc),
                                     amber=live_amber, feeds=live_feeds,
                                     figures=page.figure_facts(
                                         root, resolution, now, view, composed, registry,
                                         baked_views=payload.get("views") or ()))
        if found:
            info["edited"].append(f"the page data (data/{site.PAGE_NAME}, "
                                  f"data/{site.MAP_NAME}) was edited by hand: {found[0]}")
    if info["edited"]:
        return stale(f"{info['edited'][0]} — `nopekit site build`")
    if (page_doc.get("meta") or {}).get("content_digest") != page.content_digest(root):
        return stale("the text in site/content/ changed since the site was built: "
                     "`nopekit site build`")
    info["stale_reason"] = "current with the records and the verdicts"
    return info


def _site_judgement(root: str, resolved: tuple | None) -> tuple:
    """``(state, view, registry, resolution)``: the `state.json` a `site build`
    would write now, less its views — the one producer (`site.state`) over the
    one resolution (`_resolved`, R-5), handed in by the caller or resolved here
    the way `status` resolves (the gates loaded with strict=False and the model
    through `_projection_safe`, because the question is asked by the commands
    that must survive a broken pack or a model mid-edit) — and what it was
    judged over. No viewgen runs: the views are not judged
    (`site._UNJUDGED_KEYS`)."""
    if resolved is None:
        ledger = _cli._load(root)
        registry, _problems = _cli._registry(root, ledger, strict=False)
        model, projection, model_error = _cli._projection_safe(root, ledger)
        view, resolution = _cli._resolved(root, ledger, registry, projection, model_error,
                                     now="", model=model)
        params = _cli._shown_params(root, ledger, model, model_error, resolution, registry,
                               projection=projection)
    else:
        view, registry, resolution, params = resolved[:4]
        if len(resolved) >= 6:
            model, projection = resolved[4], resolved[5]
        else:
            ledger = _cli._load(root)
            model, projection, _model_error = _cli._projection_safe(root, ledger)
    judged = verdicts.view(view, resolution)
    # Architecture phase 3b: the trace's state and amber, as `site build`
    # bakes them into `state.json` (inside its resolution digest).
    traced = _cli._trace_for(root, model, projection, resolution)
    built = graph.of(root, judged, resolution, registry, projection=projection, model=model,
                     views=params, bases=_cli._input_bases(root, _cli._load(root)), trace=traced.trace)
    found = graph.tokens(judged, resolution, registry)
    amber = _cli._amber_for(root, judged, registry, built, found.claims, traced)
    payload = derivation.state_payload(traced, built, amber)
    try:
        lay = page.layout(judged, built, projection=projection, params=params,
                          registry=registry, resolution=resolution)
        feeds = page.live_feeds(lay, built, found)
    except Exception:                       # noqa: BLE001 - the checker runs without them
        feeds = None
    return (site.state(root, judged, registry, resolution=resolution, params=params,
                       trace=payload),
            judged, registry, resolution, amber, feeds)


def _site_brief(info: dict) -> dict:
    """The handful of site fields `status --json` and `doctor` carry.

    Trimmed rather than embedded whole: `nopekit status --json` is read by
    agents with a context budget, and a site's full view list and locator
    problem records belong to `nopekit site status`, which is the command that
    was asked about them.
    """
    return {
        "present": info["present"], "built": info["built"],
        "built_at": info["built_at"], "stale": info["stale"],
        "views": len(info["views"]), "dangling_locators": len(info["locator_problems"]),
        "vendored": info["vendored"], "vendor_missing": list(info.get("vendor_missing") or ()),
        "error": info["error"],
        "outline": info.get("outline"), "old_layout": bool(info.get("old_layout")),
        "edited": list(info.get("edited") or ()),
        "prose_behind": list(info.get("prose_behind") or ()),
    }


def _site_line(info: dict) -> str:
    """One line about the site for `nopekit status`. Leads with what is wrong."""
    if info["error"]:
        return f"site: {info['state']} is unreadable — {info['error']}"
    if not info["built"]:
        return "site: scaffolded, never built — `nopekit site build`"
    dangling = len(info["locator_problems"])
    bits = [f"{len(info['views'])} view(s)"]
    if info.get("edited"):
        bits.insert(0, "edited by hand")
    if dangling:
        bits.append(f"{dangling} dangling locator(s)")
    if info.get("prose_behind"):
        n = len(info["prose_behind"])
        bits.append(f"{n} text(s) written before the latest results")
    if info["stale"]:
        # The reason `_site_state` found, never a fixed sentence (review,
        # `repro_site`).
        bits.append(f"STALE: {info['stale_reason']}")
    elif info["age"]:
        bits.append(f"built {info['age']}")
    elif not info["built_at"]:
        bits.append("built (time unknown)")
    return f"site: {', '.join(bits)}"


def _project_name(root: str, ledger: Any = None) -> str:
    """The name a launch entry shows: the project's own, else its directory's."""
    try:
        name = (ledger if ledger is not None else _cli._load(root)).meta.name
    except Exception:       # noqa: BLE001 - a name for a menu entry is never worth a refusal
        name = ""
    return (name or os.path.basename(os.path.abspath(root).rstrip(os.sep)) or "project").strip()


def cmd_site_init(args: argparse.Namespace) -> int:
    """Scaffold `site/`, refusing to overwrite the shell.

    `index.html` is the one file this will not replace without `--force`: the
    contract calls it *hackable, yours, never regenerated after init*, and
    someone who spent an afternoon on their project's page must not lose it to
    the command they ran to pick up a renderer fix. From the two pages it is a
    redirect to `engineering/`, and the engineering and marketing pages are
    shells of their own (`site.SHELLS`): written when absent, kept when present,
    replaced only with `--force`. Everything else in the template IS refreshed,
    because `app.js` and `style.css` are ours and a project that could never
    receive a fix would be stuck with the bugs of the day it was created.
    """
    root = _cli._root(args)
    with _cli._lock(root):
        written = site.scaffold(root, force=bool(args.force))
        launch = site.ensure_launch(root, _project_name(root))

    if args.json:
        _cli._dump({"root": root, "site": site.SITE_DIR, "wrote": written, "launch": launch,
               "pages": {name: posixpath.join(site.SITE_DIR, path, "index.html")
                         for name, path in site.PAGES},
               "next": ["nopekit site build", "nopekit site serve"]})
        return 0
    _cli._say(f"scaffolded {site.SITE_DIR}/ in {root}")
    for path in written:
        _cli._say(f"  {path}")
    if launch:
        _cli._say(f"  {launch}   (Run and Debug: builds and opens this site)")
    _cli._say("")
    _cli._say(f"  two pages: {site.SITE_DIR}/engineering/index.html (the claims, the map and the "
         f"evidence; {site.SITE_DIR}/index.html opens it) and "
         f"{site.SITE_DIR}/marketing/index.html (the model, the story and the choices)")
    _cli._say(f"  they are yours — edit them; `site init` will not overwrite them again")
    _cli._say("next: nopekit site build   (writes data/ and assets/), then "
         "nopekit site serve")
    return 0


def _site_build(root: str, ledger: Ledger, registry: gates.Registry, model: Any,
                projection: Any, view: Ledger, resolution: verdicts.Resolution, *,
                now: str, built: Any = None, live: bool = False,
                traced: derivation.TraceRead | None = None) -> dict:
    """`site build`'s work under the caller's lock, over the caller's resolution:
    the viewgens, `site.build`, and the launch entry. `round` calls it with the
    resolution its round record is computed from (architecture phase 3a), so
    the page and the record cannot disagree about a claim — and, from phase 5,
    with its graph (``built``), so the map and the round record share one."""
    view_registry, _ = _view_registry(root, ledger)
    params = _cli._shown_params(root, ledger, model, "", resolution, registry, projection=projection)
    if traced is None:
        traced = _cli._trace_for(root, model, projection, resolution)
    if built is None:
        built = graph.of(root, view, resolution, registry, projection=projection, model=model,
                         views=params, bases=_cli._input_bases(root, ledger), trace=traced.trace)
    summary = site.build(root, view, registry, view_registry, model=model,
                         projection=projection, now=now, resolution=resolution,
                         params=params, graph=built, live=live, traced=traced)
    # A groundspace made before `init` wrote one gains its launch entry here, the
    # first time its site is built; an existing file is never touched.
    summary["launch"] = site.ensure_launch(root, _project_name(root, ledger))
    return summary


def cmd_site_build(args: argparse.Namespace) -> int:
    """Run the viewgens, collect the ledger, and write `site/data/` + `site/assets/`.

    **This never runs gates.** It renders the verdict cache as `_resolved`
    judges it and stamps each verdict with its own age. A build that re-ran the cheap gates on the way past
    would publish a page whose tier-0 numbers are ten seconds old beside tier-2
    numbers from last week, under one "built at" stamp, with nothing on the page
    saying which is which. If the results are stale the honest fix is
    `nopekit check`, and the page's job is to make that impossible to miss.

    The gate registry is loaded STRICTLY, unlike `status` and `doctor`. Claim
    coverage and the readiness sentence are resolved against it, so a pack that
    failed to import produces a page full of UNCLAIMED rows that are an artefact
    of an import error rather than a statement about the design — published, in
    the one artifact whose entire job is to be trusted when a gate says
    something is wrong.

    It also refreshes the renderer — every template file but the shells
    (`site.SHELLS`), and writes a shell that is absent, the root's excepted —
    when this nopekit's differs (`site.refresh_renderer`), so a page scaffolded
    by an older spine never reads new data with old words.

    Dangling locators never fail the build and are never silent. A verdict
    addressing a view that does not exist is a gate that believes it is drawing
    and is not, which from the outside looks exactly like a gate that found
    nothing; it is a warning line here and a flag in `--json`, and it rides in
    `state.json` so the page can say it too.
    """
    root = _cli._root(args)
    # Everything under one lock, the way `check` sweeps under one lock, and for
    # two reasons. `clean_assets` deletes every file under site/assets/ that THIS
    # run did not write or reference, so two concurrent builds would each delete
    # the other's output and both would report success. And the ledger is read
    # inside it, so the verdicts that reach the page are the ones on disk at the
    # moment of the build rather than the ones from before a `check` that landed
    # while the viewgens were still importing.
    with _cli._lock(root):
        ledger = _cli._load(root)
        registry, _ = _cli._registry(root, ledger)
        model, projection = _cli._projection(root, ledger)
        now = _cli.utcnow_iso()
        # The page renders the resolver's answer, the one every other reader
        # prints (`_resolved`, R-5), handed over rather than recomputed: the page
        # and `status` built from one resolution cannot disagree about a gate.
        view, resolution = _cli._resolved(root, ledger, registry, projection, "", now=now,
                                     model=model)
        summary = _site_build(root, ledger, registry, model, projection, view, resolution,
                              now=now, live=bool(getattr(args, "live", False)))

    problems = summary.get("locator_problems") or []
    counts = summary.get("counts") or {}
    if args.json:
        _cli._dump({**summary, "has_dangling_locators": bool(problems)})
        return 0

    for row in summary["views"]:
        where = row.get("src") or row.get("data_url") or "(inline)"
        _cli._say(f"{_cli._tag('ok')} {row['id']:<20} {row['kind']:<9} {where}")
    for note in summary["viewgens"]:
        # `empty` is not a warning and never appears in summary["warnings"]: a
        # CAD viewgen in a project with no geometry has nothing to draw, and
        # that is a normal outcome rather than a fault. It is still printed,
        # because "why is there no assembly view?" must be answerable here.
        if note["status"] == "empty":
            _cli._say(f"{_cli._tag('none')} {note['view']:<20} {note['kind']:<9} {note['note']}")
    for warning in summary["warnings"]:
        # Unavailable dependencies (named), crashed viewgens, ledger/viewgen id
        # collisions and every dangling locator, in one place. Never filtered:
        # the whole failure mode this list covers is silence.
        _cli._say(f"{_cli._tag('warn')} {warning}")
    for notice in summary.get("notices") or ():
        _cli._say(f"{_cli._tag('none')} {notice}")

    if not summary["views"]:
        if not summary["viewgens"]:
            _cli._say("no viewgens are registered — nothing in this project draws anything "
                 "yet. Add one at views/<name>.py, or install a pack that ships them.")
        else:
            _cli._say("no views: every viewgen ran and had nothing to draw.")
        _cli._say("That is not a broken build. The page still carries the claims, the "
             "verdicts, the evidence, the provenance and the readiness sentence — "
             "3D is one view kind, not the point.")
    _cli._say(f"{counts.get('claims', 0)} claim(s), {counts.get('verdicts', 0)} verdict(s), "
         f"{counts.get('views', 0)} view(s), {counts.get('assets', 0)} asset(s) from "
         f"viewgens")
    # Architecture phase 5: the front page's map, its text and its evidence.
    shape = summary.get("map") or {}
    if shape.get("traced"):
        _cli._say(report.HUMAN["trace"]["map_traced"].format(
            lines=shape.get("lines", 0), boards=shape.get("boards", 0),
            zones=shape.get("zones", 0), stations=shape.get("stations", 0),
            layers=shape.get("layers", 0), feeds=shape.get("feeds", 0),
            traced=decisions.traced_words(shape.get("round"))))
    else:
        _cli._say(f"map: {shape.get('lines', 0)} lines, {shape.get('boards', 0)} boards, "
             f"{shape.get('zones', 0)} zones, {shape.get('stations', 0)} stations"
             "; derivation not traced yet: lines start at the values each evaluator read")
    prose_counts = summary.get("prose_counts") or {}
    if any(row.get("subject") for row in summary.get("prose") or ()):
        n = sum(1 for row in summary["prose"] if row.get("subject"))
        _cli._say(f"prose: {n} piece(s): {prose_counts.get('current', 0)} current, "
             f"{prose_counts.get('stale', 0)} stale, {prose_counts.get('unstamped', 0)} "
             f"unstamped; {prose_counts.get('unmatched', 0)} unmatched number(s)")
    else:
        _cli._say("prose: none (write site/content/intro.md, story.md and one file per board)")
    found = summary.get("evidence") or {}
    _cli._say(f"evidence: {found.get('copied', 0)} file(s) copied, {found.get('kept', 0)} kept from "
         f"an earlier build, {found.get('missing', 0)} not on the page")
    if summary.get("refreshed"):
        _cli._say(f"refreshed the renderer to this nopekit's template: "
             f"{', '.join(summary['refreshed'])}")
    # A shell the build wrote because it was absent is a page, never the
    # renderer (review of SPEC 40: it was listed as "refreshed the renderer").
    if summary.get("pages"):
        _cli._say(f"wrote the missing pages: {', '.join(summary['pages'])}")
    _cli._say(f"wrote {len(summary['wrote'])} file(s), removed {len(summary['removed'])} "
         f"stale file(s) -> {summary['state']}")
    if summary.get("launch"):
        _cli._say(f"wrote {summary['launch']} — Run and Debug builds and opens this site")
    if problems:
        _cli._say(f"{len(problems)} locator(s) point at something that does not exist. A gate "
             f"that thinks it is drawing and is not looks exactly like a gate that found "
             f"nothing — fix the gate's locator or the view's node names.")
    if summary["stale"]:
        # The tier that reaches the gates it names: a plain `nopekit check` is
        # tier 0, and advised it for a solver's results (issue #15, D1).
        command = "nopekit check" + report._tier_flag(registry, resolution.stale_gates)
        _cli._say(f"verdicts are STALE: {summary['stale_reason']} — `{command}`")
    return 0


# --------------------------------------------------------------------------- #
# the detached live server (the acceptance run after phase 3b)
# --------------------------------------------------------------------------- #
# `nopekit site serve --watch --detach` starts the server as a process of its
# own: a new session (no controlling terminal, its own process group), stdin
# from /dev/null and its output to `SERVE_LOG_REL`, so it holds nothing of the
# shell that started it, and it outlives that shell. What slipped through (the
# acceptance run after phase 3b): the agent started `site serve --watch` as a
# background task, and a background task lives at most two hours there — the
# person's live page died mid-session — while under headless `claude -p` a
# running background task keeps the turn from ending at all. `_serve_detach`
# starts it and `_serve_stop` stops it; the rest keeps its state: what runs and
# where, read by `site status` and `doctor`, which write nothing. Here and not
# in `site.py`: fdm-print's and cad-solid's gates import `nopekit.site` (its
# `MOVER_SEPARATOR`), so a code edit there re-keys every one of their verdicts in
# every project (`verdicts.code_digest`'s `spine_extras`), and a live server
# moves no verdict.

#: The detached server's record, under the project's ignored `.nopekit/out/`:
#: its pid, address, URL, whether it watches, when it started and on which
#: machine. Written by the server itself once its socket is bound (so ``-p 0``
#: records the port it got), removed by the server as it stops.
SERVE_STATE_REL = ".nopekit/out/serve.json"

#: The lock the server holds for its whole life (`flock`, exclusive): the
#: witness that it runs. The kernel drops it when the process ends, however it
#: ends, so a pid in `SERVE_STATE_REL` counts only while this is held.
#: *Rejected:* the pid alone (after a reboot, or hours later, the OS hands that
#: pid to another process: `--stop` would signal a stranger, and a second
#: `--detach` would print a URL nothing serves); an HTTP probe of the port (a
#: server busy rebuilding reads dead, and anything listening there reads alive).
SERVE_LOCK_REL = ".nopekit/out/serve.lock"

#: The server's output: the ready line, every rebuild, every failed request.
SERVE_LOG_REL = ".nopekit/out/serve.log"

#: How long a starting server tries to take the lock: a reader's probe holds a
#: shared lock for microseconds, and a start that met one must not read it as a
#: server already running.
SERVE_LOCK_WAIT_S = 1.0

#: The sentence for a platform with no `flock` and no new session (Windows).
SERVE_DETACH_UNSUPPORTED = ("`--detach` is not supported on Windows yet: run `nopekit site "
                            "serve --watch` in a terminal of its own and leave it open")


class Served(NamedTuple):
    """What `_serve_state` found: ``state`` — ``none`` (no detached server),
    ``running``, ``starting`` (the lock is held and the record names no live
    pid yet), ``stale`` (a record whose process is gone), ``elsewhere`` (a
    record from another machine) or ``unsupported`` (not POSIX); the record's
    ``pid``, ``url``, ``watch``, ``started`` and ``node`` (the machine)."""

    state: str
    pid: int | None = None
    url: str = ""
    watch: bool = False
    started: str = ""
    node: str = ""


def _serve_path(root: str, rel_path: str) -> str:
    return os.path.join(root, *rel_path.split("/"))


def _serve_record(root: str) -> dict:
    try:
        doc = read_json(_serve_path(root, SERVE_STATE_REL), None)
    except (NopekitError, OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _serve_lock_held(root: str) -> bool | None:
    """Whether a process holds the detached server's lock: a shared,
    non-blocking `flock` probe of an existing lock file, released at once.
    None when it cannot be known (not POSIX, or the file does not open).
    Read-only: an absent lock file is ``False``, never created."""
    if os.name != "posix":
        return None
    import fcntl
    try:
        fd = os.open(_serve_path(root, SERVE_LOCK_REL), os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return None
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _session_leader(pid: int) -> bool:
    """Whether ``pid`` leads its own session, as the detached server always
    does (`start_new_session`): one more witness that a live pid in the record
    is the server and not a process the OS gave its number to. True when the
    OS will not say (macOS may refuse another session's id): the lock decides."""
    try:
        return os.getsid(pid) == pid
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _serve_state(root: str) -> Served:
    """The detached server for ``root``, read-only (`Served`): ``running``
    only while the lock is held AND the record names a live pid on this
    machine that leads its own session. A record whose lock is free is
    ``stale`` whatever machine it names: a host renamed (a container's, at
    every start) must not leave a record that reads alive for good."""
    if os.name != "posix":
        return Served("unsupported")
    doc = _serve_record(root)
    pid = doc.get("pid")
    pid = pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None
    found = dict(pid=pid, url=str(doc.get("url") or ""), watch=bool(doc.get("watch")),
                 started=str(doc.get("started") or ""), node=str(doc.get("node") or ""))
    if _serve_lock_held(root):
        if found["node"] and found["node"] != _HOST:
            return Served("elsewhere", **found)
        alive = pid is not None and _pid_alive(pid) and _session_leader(pid)
        return Served("running" if alive and found["url"] else "starting", **found)
    if doc:
        return Served("stale", **found)
    return Served("none")


def _hold_serve_lock(root: str, *, wait_s: float = SERVE_LOCK_WAIT_S) -> int | None:
    """Take the detached server's lock for the life of this process: the
    file descriptor that holds it (never inherited by a child: Python's are
    not), or None when another process holds it past ``wait_s``."""
    import fcntl
    path = _serve_path(root, SERVE_LOCK_REL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline = time.monotonic() + max(0.0, float(wait_s))
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.02)


def _write_serve_state(root: str, *, pid: int, host: str, port: int, url: str, watch: bool,
                       started: str) -> None:
    """Write the detached server's record (atomically): what `_serve_state`
    reads."""
    atomic_write_json(_serve_path(root, SERVE_STATE_REL),
                      {"pid": int(pid), "host": host, "port": int(port), "url": url,
                       "watch": bool(watch), "started": started, "node": _HOST,
                       "log": SERVE_LOG_REL})


def _clear_serve_state(root: str, pid: int | None) -> bool:
    """Remove the record when it names ``pid`` (any record when ``pid`` is
    None: a stale one); True when it did."""
    if pid is not None and _serve_record(root).get("pid") != pid:
        return False
    try:
        os.remove(_serve_path(root, SERVE_STATE_REL))
    except OSError:
        return False
    return True


def _serve_lease(root: str, pid: int, lock_fd: int) -> bool:
    """Whether the running server ``pid`` still owns its place: the record
    names it, its lock file is the one it holds (same inode: a deleted
    `.nopekit/out/` and a new server's file are not), and the site is still
    there. A server whose lease is gone stops itself (`_serve_lease_loop`):
    what slipped through the first draft — a test's temporary project, deleted
    with its server running, left a server serving nothing, and a `git clean
    -X` would leave two servers for one project."""
    if _serve_record(root).get("pid") != pid or not site.scaffolded(root):
        return False
    try:
        return os.stat(_serve_path(root, SERVE_LOCK_REL)).st_ino == os.fstat(lock_fd).st_ino
    except OSError:
        return False


def cmd_site_serve(args: argparse.Namespace) -> int:
    """Serve `site/` with the standard library and nothing else.

    This is `python3 -m http.server` with three fixes it does not have, each for
    a failure that otherwise looks like a bug in the page:

    * **`Cache-Control: no-store`** — without it a rebuilt `state.json` is served
      from the browser cache and the page shows yesterday's verdicts with
      today's confidence. A site whose entire job is to be current must not have
      a caching layer that makes it silently not be.
    * **an explicit MIME map for `.js` / `.mjs`** — `mimetypes` reads the Windows
      registry, where `.js` is frequently `text/plain`, and a module script
      served as `text/plain` is refused by every browser. The page then renders
      as an unstyled "Loading data/state.json…" with one console line.
    * **threading**, so one slow asset fetch does not block the page that is
      waiting to draw it.

    Binds loopback by default: the page carries an unreleased design, its
    rejected alternatives and its failing claims.

    **`--detach`** (the acceptance run after phase 3b) starts this same server
    as a process of its own and returns once it listens (`_serve_detach`);
    **`--stop`** stops that process (`_serve_stop`). The detached process runs
    this function with the hidden ``--detached-server``: it holds
    `SERVE_LOCK_REL` for its life, records where it listens in
    `SERVE_STATE_REL` once bound, logs only failed requests, stops on
    SIGTERM between requests, stops by itself when its lease is gone
    (`_serve_lease`), and removes its record as it stops.
    """
    # Deferred: `http.server` pulls in socketserver, email, html and mimetypes —
    # ~40 ms measured — and every `nopekit check` in an inner loop would pay it
    # to not start a server.
    import errno
    import http.server
    import threading
    import webbrowser

    root = _cli._root(args)
    if getattr(args, "stop", False):
        return _serve_stop(root, args)
    if getattr(args, "detach", False):
        return _serve_detach(root, args)
    detached = bool(getattr(args, "detached_server", False))
    site_dir = os.path.join(root, site.SITE_DIR)
    if not site.scaffolded(root):
        raise NopekitError(
            f"no {site.SITE_DIR}/index.html at {root} — `nopekit site init` first")
    state_path = os.path.join(site_dir, site.DATA_DIR, site.STATE_NAME)
    built = os.path.isfile(state_path)
    watch = bool(getattr(args, "watch", False))
    interval = max(0.2, float(getattr(args, "interval", 1.0) or 1.0))
    lock_fd = None
    if detached:
        if os.name != "posix":
            raise NopekitError(SERVE_DETACH_UNSUPPORTED)
        lock_fd = _hold_serve_lock(root)
        if lock_fd is None:
            running = _serve_state(root)
            raise NopekitError(
                f"a live site server already runs for this project"
                f"{' at ' + running.url if running.url else ''} — `nopekit site serve "
                f"--stop` stops it")
        # A record that does not name this process is a dead server's: gone
        # before the bind, so no reader pairs this lock with that pid.
        _clear_serve_state(root, None)

    class Handler(http.server.SimpleHTTPRequestHandler):
        # A class attribute, not an instance one: SimpleHTTPRequestHandler reads
        # `extensions_map` through the instance but the mapping is shared, and
        # copying the module's dict rather than mutating it keeps this process's
        # fix out of anything else that imports mimetypes.
        extensions_map = {
            **http.server.SimpleHTTPRequestHandler.extensions_map,
            ".js": "text/javascript", ".mjs": "text/javascript",
            ".json": "application/json", ".css": "text/css",
            ".svg": "image/svg+xml", ".glb": "model/gltf-binary",
            ".gltf": "model/gltf+json", ".wasm": "application/wasm",
        }

        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, directory=site_dir, **kw)

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store, max-age=0")
            super().end_headers()

        def log_request(self, code: Any = "-", size: Any = "-") -> None:
            # Detached, only a failed request reaches the log: a live page polls
            # data/build.json every 2 s, and a line per poll grows the log by
            # megabytes a day that nobody reads.
            if detached and str(getattr(code, "value", code)).isdigit() \
                    and int(getattr(code, "value", code)) < 400:
                return
            super().log_request(code, size)

        def log_message(self, fmt: str, *a: Any) -> None:
            # stderr, so `--json` output and a piped stdout stay clean. Kept
            # rather than silenced: a 404 on an asset is the single most common
            # thing to debug here and the log line names it.
            _cli._warn(f"  {self.address_string()} {fmt % a}")

    try:
        try:
            server = http.server.ThreadingHTTPServer((args.host, int(args.port)), Handler)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise NopekitError(
                    f"port {args.port} on {args.host} is already in use — something else is "
                    f"listening there (another `nopekit site serve`, or any other server). "
                    f"Use `-p <other port>`, or `-p 0` to let the OS pick a free one."
                ) from exc
            if exc.errno in (errno.EACCES, errno.EPERM):
                raise NopekitError(
                    f"not allowed to bind {args.host}:{args.port} — ports below 1024 need "
                    f"root on most systems. Use `-p 8000` or any port above 1024."
                ) from exc
            raise NopekitError(
                f"cannot serve on {args.host}:{args.port}: {exc.strerror or exc}") from exc

        host, port = server.server_address[0], server.server_address[1]
        # The bound port, not the requested one: `-p 0` means "any free port", and
        # printing the 0 back would be a URL that goes nowhere.
        url = f"http://{host}:{port}/"
        if detached:
            _write_serve_state(root, pid=os.getpid(), host=str(host), port=int(port),
                               url=url, watch=watch, started=_cli.utcnow_iso())

        if args.json:
            _cli._dump({"url": url, "host": host, "port": port, "root": root,
                   "serving": rel(site_dir, root), "built": built,
                   "pages": site.page_urls(url)})
        else:
            _cli._say(site.SERVE_READY_LINE.format(served=rel(site_dir, root), url=url))
            # The two pages' addresses, after the ready line and never matching
            # its pattern: the editor opens the root, which redirects.
            _cli._say(site.pages_line(url))
            if watch:
                _cli._say(f"watching {len(site.watch_snapshot(root))} path(s); a change rebuilds "
                     f"site/ (no evaluator runs: `nopekit check` does that)")
            elif not built:
                _cli._say(f"{_cli._tag('warn')} {rel(state_path, root)} does not exist yet — the page "
                     f"will load with no data. Run `nopekit site build`.")
            _cli._say("`nopekit site serve --stop` to stop" if detached else "Ctrl-C to stop")
        stop = threading.Event()
        if detached:
            import signal

            def _stop_serving(_signum: int, _frame: Any) -> None:
                # Between requests, never mid-build: `shutdown` waits for the
                # loop, so it is asked from a thread of its own.
                threading.Thread(target=server.shutdown, daemon=True,
                                 name="nopekit-site-stop").start()

            signal.signal(signal.SIGTERM, _stop_serving)
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            threading.Thread(target=_serve_lease_loop, args=(root, server, lock_fd, stop),
                             daemon=True, name="nopekit-site-lease").start()
        if watch:
            # SPEC 33: one build before serving, then a daemon thread that rebuilds
            # on a change. The page polls data/build.json while it reads live.
            before = site.watch_snapshot(root)
            ok, error, _moved = _watch_rebuild(root, quiet=True)
            if not ok:
                _cli._warn(f"{_cli._tag('warn')} rebuild failed: {error}; the page keeps the last build")
            threading.Thread(target=_watch_loop, args=(root, interval, stop, before),
                             daemon=True, name="nopekit-site-watch").start()

        if not args.no_browser and not detached:
            # Safe to open now: the socket is bound and listening from the
            # constructor, so a request that arrives before `serve_forever` queues
            # rather than being refused.
            try:
                webbrowser.open(url)
            except Exception as exc:        # noqa: BLE001 - a headless box is not an error
                _cli._warn(f"  could not open a browser ({exc}); open {url} yourself")

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            # Exit 0: Ctrl-C is how a server is meant to be stopped, and a non-zero
            # code here would fail every script that starts one and stops it.
            if not args.json:
                _cli._say("")
                _cli._say("stopped")
        else:
            if detached and not args.json:
                _cli._say("stopped")
        finally:
            stop.set()
            server.server_close()
    finally:
        if lock_fd is not None:
            _clear_serve_state(root, os.getpid())
            os.close(lock_fd)
    return 0


def _serve_lease_loop(root: str, server: Any, lock_fd: int, stop: Any) -> None:
    """A detached server's lease (`_serve_lease`), checked every
    `SERVE_LEASE_S`: when its record no longer names it, its lock file is not
    the one it holds, or the site is gone, it says why and stops serving."""
    pid = os.getpid()
    while not stop.wait(_cli.SERVE_LEASE_S):
        if not _serve_lease(root, pid, lock_fd):
            _cli._warn(f"stopping: {SERVE_STATE_REL} no longer names this server (pid {pid}), "
                  f"or {site.SITE_DIR}/index.html is gone")
            server.shutdown()
            return


def _serve_words(found: Served) -> str:
    """How a detached server reads on one line: its pid, whether it watches,
    and when it started."""
    bits = [f"pid {found.pid}", "watching" if found.watch else "not watching"]
    if found.started:
        bits.append(f"since {found.started}")
    return ", ".join(bits)


def _serve_said(root: str, args: argparse.Namespace, found: Served, *,
                already: bool) -> int:
    """`--detach`'s answer: the ready line `site serve` prints (so the launch
    pattern and a reader of it find the URL), then who serves it and how to
    stop it."""
    served = rel(os.path.join(root, site.SITE_DIR), root)
    if args.json:
        _cli._dump({"url": found.url, "pid": found.pid, "watch": found.watch,
               "started": found.started, "log": SERVE_LOG_REL, "already": already,
               "root": root, "serving": served, "detached": True,
               "pages": site.page_urls(found.url) if found.url else {}})
        return 0
    _cli._say(site.SERVE_READY_LINE.format(served=served, url=found.url))
    if found.url:
        _cli._say(site.pages_line(found.url))
    if already:
        _cli._say(f"already running ({_serve_words(found)}): nothing new was started — "
             f"`nopekit site serve --stop` stops it, to start it with other options")
    else:
        _cli._say(f"detached ({_serve_words(found)}); it outlives this shell, and its log is "
             f"{SERVE_LOG_REL} — `nopekit site serve --stop` stops it")
    return 0


def _serve_log_tail(path: str, offset: int) -> str:
    """The last line the server wrote to its log past ``offset``: why it did
    not start, without the ``error: `` with which `main` prints a refusal (the
    refusal quoting it says that already)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, int(offset)))
            lines = [line.strip() for line in fh.read().decode("utf-8", "replace").splitlines()
                     if line.strip()]
    except OSError:
        return "it wrote nothing"
    last = lines[-1] if lines else "it wrote nothing"
    return last[len("error: "):] if last.startswith("error: ") else last


def _serve_settled(root: str, wait_s: float) -> Served:
    """`_serve_state`, waited on while it reads ``starting`` (a server
    between its lock and its record) for up to ``wait_s`` seconds."""
    deadline = time.monotonic() + max(0.0, wait_s)
    found = _serve_state(root)
    while found.state == "starting" and time.monotonic() < deadline:
        time.sleep(0.05)
        found = _serve_state(root)
    return found


def _serve_detach(root: str, args: argparse.Namespace) -> int:
    """`site serve --detach` (the acceptance run after phase 3b): start the
    server as a process of its own and exit 0 once it listens, printing its
    URL; when one already runs for the project, print its URL and start
    nothing. The process: ``python -m nopekit site serve --detached-server``
    in a new session (POSIX `setsid`: no controlling terminal, its own process
    group, so neither a hang-up nor a signal to the starter's group reaches
    it), started in nopekit's own directory (as the background trace is:
    ``-m`` puts the starting directory first on ``sys.path``), its stdin
    /dev/null and its stdout and stderr appended to `SERVE_LOG_REL` — no
    descriptor of the starter's. What slipped through: a background task lives
    at most two hours in the acceptance run's environment, and under headless
    `claude -p` one that still runs keeps the turn from ending; a server that
    kept the caller's stdout would keep the caller's pipe open as long. Never a
    browser: a browser started from here would hold the caller's descriptors
    for as long as it ran."""
    if os.name != "posix":
        raise NopekitError(SERVE_DETACH_UNSUPPORTED)
    if not site.scaffolded(root):
        raise NopekitError(
            f"no {site.SITE_DIR}/index.html at {root} — `nopekit site init` first")
    found = _serve_settled(root, _cli.SERVE_DETACH_WAIT_S)
    if found.state == "running":
        return _serve_said(root, args, found, already=True)
    if found.state == "elsewhere":
        raise NopekitError(f"{SERVE_STATE_REL} names a live site server on {found.node}, "
                           f"another machine; stop it there")
    if found.state == "starting":
        raise NopekitError(f"a live site server holds {SERVE_LOCK_REL} and records no "
                           f"address; see {SERVE_LOG_REL}")
    if found.state == "stale":
        _clear_serve_state(root, None)
    log = _serve_path(root, SERVE_LOG_REL)
    os.makedirs(os.path.dirname(log), exist_ok=True)
    try:
        offset = os.path.getsize(log)
    except OSError:
        offset = 0
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = package_parent + (os.pathsep + env["PYTHONPATH"]
                                          if env.get("PYTHONPATH") else "")
    argv = [_cli.sys.executable, "-m", "nopekit", "site", "serve", "-C", os.path.abspath(root),
            "--host", str(args.host), "-p", str(int(args.port)),
            "--interval", repr(max(0.2, float(getattr(args, "interval", 1.0) or 1.0))),
            "--no-browser", "--detached-server"]
    if getattr(args, "watch", False):
        argv.append("--watch")
    try:
        with open(log, "ab") as out:
            proc = subprocess.Popen(argv, cwd=package_parent, env=env,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                    close_fds=True, start_new_session=True)
    except OSError as exc:
        raise NopekitError(f"the live site could not be started: {exc}") from exc
    deadline = time.monotonic() + _cli.SERVE_DETACH_WAIT_S
    while True:
        found = _serve_state(root)
        if found.state == "running" and found.pid == proc.pid:
            return _serve_said(root, args, found, already=False)
        if proc.poll() is not None:
            found = _serve_state(root)
            if found.state == "running":            # another --detach got there first
                return _serve_said(root, args, found, already=True)
            raise NopekitError(f"the live site did not start: {_serve_log_tail(log, offset)} "
                               f"(its log is {SERVE_LOG_REL})")
        if time.monotonic() >= deadline:
            import signal
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            raise NopekitError(f"the live site did not say where it listens in "
                               f"{_cli.SERVE_DETACH_WAIT_S:.0f} s, so it was stopped (its log is "
                               f"{SERVE_LOG_REL})")
        time.sleep(0.05)


def _serve_stopped(root: str, wait_s: float) -> bool:
    deadline = time.monotonic() + max(0.0, wait_s)
    while _serve_lock_held(root):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _serve_stop(root: str, args: argparse.Namespace) -> int:
    """`site serve --stop`: stop the detached server for the project — SIGTERM
    to its pid (only while it holds its lock, so a stale pid the OS gave to
    another process is never signalled), then SIGKILL after
    `SERVE_STOP_WAIT_S` — and remove its record. Exit 0 when none runs too: a
    stop asked twice is not an error."""
    if os.name != "posix":
        raise NopekitError(SERVE_DETACH_UNSUPPORTED)
    import signal
    found = _serve_settled(root, 5.0)
    if found.state == "elsewhere":
        raise NopekitError(f"{SERVE_STATE_REL} names a live site server on {found.node}, "
                           f"another machine; stop it there")
    if found.state != "running" or found.pid is None:
        stale = found.state == "stale"
        if stale:
            _clear_serve_state(root, None)
        if args.json:
            _cli._dump({"stopped": False, "state": found.state, "pid": found.pid, "url": found.url})
        else:
            _cli._say("no detached site server runs for this project"
                 + (f" (the record of pid {found.pid} was stale, and is removed)"
                    if stale and found.pid else ""))
        return 0
    with contextlib.suppress(ProcessLookupError):
        os.kill(found.pid, signal.SIGTERM)
    if not _serve_stopped(root, _cli.SERVE_STOP_WAIT_S):
        with contextlib.suppress(ProcessLookupError):
            os.kill(found.pid, signal.SIGKILL)
        if not _serve_stopped(root, 5.0):
            raise NopekitError(f"the live site server (pid {found.pid}) did not stop; it holds "
                               f"{SERVE_LOCK_REL} still")
    _clear_serve_state(root, found.pid)
    if args.json:
        _cli._dump({"stopped": True, "state": "running", "pid": found.pid, "url": found.url})
    else:
        _cli._say(f"stopped the live site at {found.url} (pid {found.pid})")
    return 0


def _serve_line(found: Served) -> str:
    """`site status`'s line about the detached server."""
    if found.state == "running":
        return (f"live: serving at {found.url} ({_serve_words(found)}) — `nopekit site "
                f"serve --stop` stops it")
    if found.state == "starting":
        return f"live: a detached server is starting (see {SERVE_LOG_REL})"
    if found.state == "elsewhere":
        return f"live: a detached server runs on {found.node}, another machine"
    if found.state == "unsupported":
        return "live: --detach is not supported on Windows yet"
    stale = (f" (the record of pid {found.pid} is stale)" if found.state == "stale"
             and found.pid else "")
    return (f"live: no detached server runs{stale} — `nopekit site serve --watch --detach` "
            f"starts one")


def _serve_json(found: Served) -> dict:
    return {"state": found.state, "pid": found.pid, "url": found.url, "watch": found.watch,
            "started": found.started, "log": SERVE_LOG_REL}


def cmd_site_stamp(args: argparse.Namespace) -> int:
    """Write the ``as_of`` stamp into ``site/content/`` prose (SPEC 30): the
    digest of the status tokens of the claims the text is about, now — a
    board's claims for ``<board>.md``, every claim, the readiness and each
    milestone for ``intro.md``, ``next.md`` and ``story.md``
    (`page.PROSE_SUBJECTS`). It writes only the ``as_of``
    line (`prose.stamp_text`), never a record (invariant 8), and needs no
    ``site/index.html``: the bracket tracks its text without a built page.

    The stamp says "I read the results as they are now and the text says
    nothing they contradict". It guards age, never correctness: the page flags
    a stamp the resolution has moved past, and the number scan guards the
    numbers. What slipped through before it: nothing kept prose from saying a
    claim passes after it failed."""
    root = _cli._root(args)
    if not getattr(args, "all", False) and not getattr(args, "subject", None):
        raise NopekitError(f"site stamp needs a board name, {', '.join(page.PROSE_SUBJECTS)} "
                           f"or --all")
    with _cli._lock(root):
        folder = page.content_dir(root)
        if not os.path.isdir(folder) and getattr(args, "all", False):
            if args.json:
                _cli._dump({"stamped": [], "unchanged": [], "skipped": []})
            else:
                _cli._say("no text in site/content/ to stamp")
            return 0
        if not os.path.isdir(folder):
            raise NopekitError(f"no site/content/ at {root}: write site/content/<board>.md "
                               f"first; the stamp records the results the text was written "
                               f"against")
        ledger = _cli._load(root)
        registry, _ = _cli._registry(root, ledger)
        try:
            model, projection = _cli._projection(root, ledger)
        except NopekitError as exc:
            raise NopekitError(f"the model does not load, so there are no results to stamp "
                               f"against: {_cli._first_line(exc)}") from None
        view, resolution = _cli._resolved(root, ledger, registry, projection, "", now=_cli.utcnow_iso(),
                                     model=model)
        gate_scores = scores.for_registry(registry, root=root, ledger=view, resolution=resolution)
        composed = claims.compositions(view, registry=registry,
                                       stale_gates=resolution.stale_gates,
                                       unseen_gates=claims.unseen_gates(resolution),
                                       gate_scores=gate_scores)
        tokens = graph.tokens(view, resolution, registry, composed=composed,
                              gate_scores=gate_scores)
        boards = page.boards_of(view)
        known = page.subjects(boards)
        files = page.prose_files(root)
        skipped: list[dict] = []
        if getattr(args, "all", False):
            targets = [(subject, path) for subject, path in files if subject in known]
            skipped = [{"file": f"site/content/{subject}.md", "why": "names no board"}
                       for subject, _path in files if subject not in known]
        else:
            subject = str(args.subject)
            if subject not in known:
                raise NopekitError(
                    f"no board named {subject!r}: boards are "
                    f"{', '.join(b.id for b in boards) or 'none'} "
                    f"(and {', '.join(page.PROSE_SUBJECTS)})")
            path = os.path.join(folder, f"{subject}.md")
            if not os.path.isfile(path):
                raise NopekitError(f"site/content/{subject}.md does not exist: write the text "
                                   f"first, then stamp it")
            targets = [(subject, path)]
        stamped: list[dict] = []
        unchanged: list[str] = []
        current_of: dict[str, str] = {}
        for subject, path in targets:
            with open(path, "r", encoding="utf-8", newline="") as fh:
                text = fh.read()
            found_front = prose.parse_front_matter(text)
            before = found_front.as_of
            current = prose.stamp_digest(subject, page.subject_tokens(
                subject, boards, tokens, named=page.prose_named(found_front.body,
                                                                tokens.claims)))
            rel_path = f"site/content/{subject}.md"
            if before == current:
                unchanged.append(rel_path)
                current_of[rel_path] = current
                continue
            stamped_text = prose.stamp_text(text, current)
            site._atomic_write_bytes(path, stamped_text.encode("utf-8"))
            stamped.append({"file": rel_path, "subject": subject, "as_of": current,
                            "before": before,
                            "state_before": "unstamped" if not before else "stale"})
    if args.json:
        _cli._dump({"stamped": stamped, "unchanged": unchanged, "skipped": skipped})
        return 0
    if not targets:
        _cli._say("no text in site/content/ to stamp")
    for row in stamped:
        was = (f"was {row['before']}, stale" if row["before"] else "was unstamped")
        _cli._say(f"{row['file']}: as_of {row['as_of']} ({was})")
    for rel_path in unchanged:
        _cli._say(f"{rel_path}: already current ({current_of[rel_path]})")
    for row in skipped:
        _cli._say(f"{_cli._tag('warn')} {row['file']}: {row['why']}; not stamped")
    return 0


def cmd_site_badge(args: argparse.Namespace) -> int:
    """Write the Made-with-nopekit block at the bottom of ``README.md`` (SPEC
    36), creating the file when absent — the block `init` writes, for a project
    made before it did. Writes no record and builds no page."""
    root = _cli._root(args)
    with _cli._lock(root):
        try:
            meta = store.read_project(root)
            name, summary = meta.name, meta.summary
        except NopekitError:
            name, summary = "", ""
        wrote = store.ensure_readme_badge(root, name, summary)
    if args.json:
        _cli._dump({"readme": "README.md", "wrote": wrote})
        return 0
    _cli._say("wrote the Made-with-nopekit block at the bottom of README.md" if wrote
         else "README.md already carries the Made-with-nopekit block")
    return 0


def _watch_rebuild(root: str, *, quiet: bool) -> tuple[bool, str, list[str]]:
    """One `nopekit site build --live --json` in a fresh process (SPEC 33):
    ``(ok, error, moved)``. A fresh process reloads the model and the gates
    cleanly. *Rejected:* an in-process loop (module and gate caches would carry
    state from one build to the next)."""
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = package_parent + (os.pathsep + env["PYTHONPATH"]
                                          if env.get("PYTHONPATH") else "")
    before = None
    state_path = os.path.join(root, site.SITE_DIR, site.DATA_DIR, site.STATE_NAME)
    try:
        before = read_json(state_path, None)
    except NopekitError:
        before = None
    proc = subprocess.run([_cli.sys.executable, "-m", "nopekit", "site", "build", "-C", root,
                           "--live", "--json"], capture_output=True, text=True, env=env,
                          check=False)
    if proc.returncode != 0:
        lines = [line for line in (proc.stderr or proc.stdout or "").splitlines()
                 if line.strip()]
        return False, (lines[-1].strip() if lines else f"exit {proc.returncode}"), []
    moved: list[str] = []
    try:
        after = read_json(state_path, None)
        if isinstance(before, dict) and isinstance(after, dict):
            moved = site.resolution_moved(before, after)
    except NopekitError:
        pass
    return True, "", moved


def _lock_taken(root: str) -> bool:
    """Whether another command holds the project's lock: its file exists
    (`FileLock.age`; `FileLock.held` says only whether THIS object holds it)."""
    return _cli._lock(root).age() is not None


def _lock_words(root: str) -> str:
    holder = _cli._lock(root).holder()
    what = str(holder.get("command") or holder.get("argv") or "another nopekit command")
    pid = holder.get("pid")
    return f"{what} (pid {pid})" if pid else what


def _watch_loop(root: str, interval: float, stop: Any, built_from: dict | None = None) -> None:
    """Poll `site.watch_snapshot` every ``interval`` seconds; rebuild when the
    snapshot differs from the last one built and was equal on two polls in a
    row; wait while the lock is held; never run `check`. ``built_from`` is the
    snapshot the page was last built from — taken by the caller before its own
    first build, so an edit that lands before this thread starts is still seen."""
    if built_from is None:
        built_from = site.watch_snapshot(root)
    last = built_from
    said_waiting = False
    while not stop.wait(interval):
        try:
            now = site.watch_snapshot(root)
        except OSError:
            continue
        if now != last:
            last = now
            continue
        if now == built_from:
            continue
        if _lock_taken(root):
            if not said_waiting:
                _cli._warn(f"waiting: {_lock_words(root)}")
                said_waiting = True
            continue
        said_waiting = False
        # The snapshot the build starts from, never one taken after it: an edit
        # that lands while the build runs is a change the next poll still sees.
        # What slipped through the first cut: under load the snapshot was taken
        # after the build, so a model broken during it read as built.
        built_from = now
        ok, error, moved = _watch_rebuild(root, quiet=True)
        if ok:
            shown = moved[:4]
            _cli._warn("rebuilt: " + ("; ".join(shown) + (f" (+{len(moved) - 4} more)"
                                                     if len(moved) > 4 else "")
                                 if shown else "nothing the page shows moved"))
            continue
        if _lock_taken(root):
            built_from = {}                 # another command raced the build: try again
            continue
        try:
            previous = read_json(os.path.join(root, site.SITE_DIR, site.DATA_DIR,
                                              site.BUILD_NAME), None) or {}
        except NopekitError:
            previous = {}
        site.write_build_json(root, now=_cli.utcnow_iso(), id=str(previous.get("id") or ""),
                              ok=False, error=error, live=True,
                              verdicts=previous.get("verdicts") or {},
                              mixed_age=previous.get("mixed_age"))
        _cli._warn(f"{_cli._tag('warn')} rebuild failed: {error}; the page keeps the last build")


def cmd_site_vendor(args: argparse.Namespace) -> int:
    """Download three.js into `site/vendor/` so the site works offline.

    **All or nothing.** Every file lands in a staging directory first and moves
    into place only once all of them have arrived. A half-written `vendor/`
    shadows the CDN through the import map and then 404s on whatever is missing,
    so an interrupted download would turn a working online site into a broken
    one — and the breakage shows up as "three.js is broken", offline, which is
    the one situation vendoring exists for and the one nobody tests before
    archiving a project.

    A network failure therefore writes nothing, says so, and leaves the CDN path
    exactly as it was. There is no partial success worth keeping.
    """
    root = _cli._root(args)
    site_dir = os.path.join(root, site.SITE_DIR)
    if not os.path.isdir(site_dir):
        raise NopekitError(
            f"no {site.SITE_DIR}/ directory at {root} — `nopekit site init` first")

    urls = site.vendor_urls()
    staging = tempfile.mkdtemp(dir=site_dir, prefix=".nopekit-vendor-")
    fetched: list[dict] = []
    try:
        for relative, url in sorted(urls.items()):
            if not url.startswith("https://"):
                # Guards a future edit to `vendor_urls`, not today's list: these
                # files are executed by the page, and a plaintext fetch of code
                # the site will run is a rewrite waiting for a coffee shop.
                raise NopekitError(f"refusing to vendor {relative} over a non-https URL: {url}")
            payload = _fetch_vendor_file(url)
            target = os.path.join(staging, relative.replace("/", os.sep))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(payload)
            fetched.append({"path": posixpath.join(site.SITE_DIR, relative),
                            "url": url, "bytes": len(payload)})

        moved: list[str] = []
        for relative in sorted(urls):
            source = os.path.join(staging, relative.replace("/", os.sep))
            target = os.path.join(site_dir, relative.replace("/", os.sep))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(source, target)
            moved.append(posixpath.join(site.SITE_DIR, relative))
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    total = sum(row["bytes"] for row in fetched)
    if args.json:
        _cli._dump({"version": site.THREE_VERSION, "vendor": site.VENDOR_DIR,
               "files": fetched, "bytes": total, "wrote": moved})
        return 0
    _cli._say(f"vendored three.js {site.THREE_VERSION} ({human_bytes(total)})")
    for row in fetched:
        _cli._say(f"  {row['path']:<44} {human_bytes(row['bytes']):>10}")
    _cli._say(f"the import map in each page ({site.SITE_DIR}/engineering/, "
         f"{site.SITE_DIR}/marketing/, {site.SITE_DIR}/technical.html) now resolves against "
         f"these files instead of the CDN; delete {site.SITE_DIR}/{site.VENDOR_DIR}/ to go back")
    return 0


def _fetch_vendor_file(url: str) -> bytes:
    """One vendored file's bytes, or an NopekitError that says what to do instead.

    The content sniff is not paranoia. A captive portal or a corporate proxy
    answers 200 with an HTML login page, and an HTML file saved as
    `three.module.js` vendors cleanly, shadows the CDN and then fails at parse
    time in the browser with a syntax error on line 1 of a file the user never
    wrote. Refusing here costs one comparison and turns that into a sentence.
    """
    # Deferred for the same reason as `http.server` in `serve`: no other command
    # opens a socket, and none of them should pay urllib's import to not.
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            status = getattr(response, "status", 200)
            content_type = (response.headers.get("Content-Type") or "").lower()
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raise NopekitError(
            f"{url} returned HTTP {exc.code} ({exc.reason}). Nothing was written; the "
            f"site still loads three.js from the CDN."
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise NopekitError(
            f"cannot reach {url}: {reason}. Nothing was written — the site keeps loading "
            f"three.js from the CDN, which is the working path. Re-run `nopekit site "
            f"vendor` when the network is back."
        ) from exc

    if status != 200 or not payload:
        raise NopekitError(
            f"{url} returned HTTP {status} and {len(payload)} bytes. Nothing was written; "
            f"the CDN path still works.")
    head = payload.lstrip()[:14].lower()
    if "text/html" in content_type or head.startswith((b"<!doctype", b"<html")):
        raise NopekitError(
            f"{url} answered with HTML, not JavaScript — that is a captive portal or a "
            f"proxy interception page, not three.js. Nothing was written; vendoring it "
            f"would have shadowed the working CDN copy with a login screen.")
    return payload


def cmd_site_status(args: argparse.Namespace) -> int:
    """What is built, how stale it is, which locators point at nothing, and
    whether a detached live server runs and where (`_serve_state`, the
    acceptance run after phase 3b).

    Reads `state.json` and the filesystem; it never runs a viewgen and never
    writes. It does load the viewgen modules, with `strict=False`, because the
    question this command exists to answer is usually "why is there no assembly
    view in my site?" and the answer is usually a dependency that is named in
    the registration and missing on this machine.
    """
    root = _cli._root(args)
    ledger = _cli._load(root)
    info = _site_state(root)
    served = _serve_state(root)
    view_registry, problems = _view_registry(root, ledger, strict=False)

    builtin = {row["id"] for row in info["views"]}
    viewgens = []
    for spec in view_registry.specs():
        ok, reason = site.availability(spec)
        viewgens.append({"id": spec.id, "kind": str(spec.kind), "pack": spec.pack,
                         "available": ok, "reason": "" if ok else reason,
                         "in_site": spec.id in builtin})

    if args.json:
        _cli._dump({**info, "root": root, "viewgens": viewgens, "problems": problems,
               "has_dangling_locators": bool(info["locator_problems"]),
               "server": _serve_json(served)})
        return 0

    if not info["present"]:
        _cli._say(f"no {site.SITE_DIR}/index.html — `nopekit site init`")
        return 0
    if info["error"]:
        _cli._say(f"{_cli._tag('FAIL')} {info['state']}: {info['error']}")
        _cli._say(_serve_line(served))
        return 0
    if not info["built"]:
        _cli._say(f"{site.SITE_DIR}/ is scaffolded but never built — `nopekit site build`")
    else:
        _cli._say(f"built {info['built_at'] or '(no timestamp)'}"
             f"{' (' + info['age'] + ')' if info['age'] else ''} — "
             f"{info.get('claims', 0)} claim(s), {info.get('verdicts', 0)} verdict(s), "
             f"{len(info['views'])} view(s)")
        for row in info["views"]:
            _cli._say(f"  {row['id']:<20} {row['kind']:<9} {row['src'] or '(inline)'}")

    for row in viewgens:
        if row["in_site"]:
            continue
        # A viewgen that registered and is not in the built site: either the
        # site predates it, or its dependency is missing here. Both are worth a
        # line, because a view that is absent because trimesh is not installed
        # looks exactly like a view the project never had.
        why = row["reason"] or "registered, but produced nothing in the last build"
        _cli._say(f"{_cli._tag('warn')} viewgen {row['id']}: {why}")

    for edited in info.get("edited") or ():
        _cli._say(f"{_cli._tag('FAIL')} {edited}")
    _cli._say(f"{'STALE' if info['stale'] else 'current'}: {info['stale_reason']}")
    _cli._say(_serve_line(served))
    shape = info.get("map") or {}
    if shape:
        _cli._say(f"map: {shape.get('lines', 0)} lines, {shape.get('boards', 0)} boards, "
             f"{shape.get('zones', 0)} zones, {shape.get('stations', 0)} stations")
    pieces = [row for row in info.get("prose") or () if row.get("subject")]
    if pieces:
        _cli._say(f"prose: {len(pieces)} piece(s): "
             + ", ".join(f"{row['file']} {row['stamp']}" for row in pieces))
    for row in info.get("prose") or ():
        if not row.get("subject"):
            _cli._say(f"{_cli._tag('warn')} {row['file']} names no board: it is not on the page")
    # One sentence each with `site build` and `doctor` (`site.outline_problem`,
    # `site.OLD_LAYOUT_WARNING`): the outline is the engineering page's, and a
    # root page from before the two pages is said apart.
    older = site.outline_problem(root)
    if older:
        _cli._say(f"{_cli._tag('warn')} {older}")
    if info.get("old_layout"):
        _cli._say(f"{_cli._tag('warn')} {site.OLD_LAYOUT_WARNING}")
    if info["verdicts_stale"]:
        _cli._say(f"{_cli._tag('warn')} the verdicts on the page are stale: "
             f"{info['verdicts_stale_reason']} — `{info['verdicts_stale_check']}`"
             # Unseen only: the rebuild after a check run reads the same, so
             # it is not promised (review of issue #15's D1).
             + ("" if info["verdicts_stale_unseen"] else ", then rebuild"))
    if info["locator_problems"]:
        _cli._say(f"{_cli._tag('warn')} {len(info['locator_problems'])} dangling locator(s):")
        for problem in info["locator_problems"][:6]:
            target = f"/{problem.get('target')}" if problem.get("target") else ""
            _cli._say(f"    {problem.get('gate', '?')} -> {problem.get('view', '')}{target}: "
                 f"{problem.get('problem', '')}")
        if len(info["locator_problems"]) > 6:
            _cli._say(f"    (+{len(info['locator_problems']) - 6} more — `--json` for all)")
    _cli._say(f"assets: {info['assets']} file(s), {human_bytes(info['asset_bytes'])}; "
         f"three.js {site.THREE_VERSION} {_vendor_words(info)}")
    for problem in problems:
        _cli._say(f"{_cli._tag('FAIL')} {problem}")
    return 0

