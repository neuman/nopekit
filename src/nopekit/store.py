# SPDX-License-Identifier: Apache-2.0
"""nopekit.store — where a project lives on disk, and the rules for touching it.

A project is its RECORD FILES — one file per record, `claims/C1.json`,
`params/<name>.json`, `decisions/<slug>.json`, `needs/<id>.json`,
`inputs/<id>.json`, `results/<claim-id>.json`, `views/<id>.json` — plus
`.nopekit/project.json` for the project's own metadata. The verdict cache,
`.nopekit/verdicts/`, is evidence and is committed too (`verdicts.py` owns it).
`.nopekit/ledger.json` is a GENERATED index of the records: an output, rebuilt
by the commands and never read back for truth. Everything else under
`.nopekit/` is this checkout's: scratch (`out/`), memory (`cache/`), and what
runs cost (`obs/`) — all ignored.

Four decisions are baked in here and are worth the words:

1. **Records are files; the one-file read survives as a generated index.** This
   module used to keep one `ledger.json`, so an agent read the whole project in
   one read, and sharding it was rejected because every diff would be a merge
   conflict. That argument inverts once a branch is a candidate design (PLAN
   D-06): the one file every command rewrote is the file every branch conflicts
   on, and a candidate that moved one number could not be merged beside one that
   moved another. So the records are files — an edit to C1 conflicts only with
   another edit to C1 — and the one-read benefit is kept by `build_index`, whose
   output is `.nopekit/ledger.json`: never hand-edited, ignored by git, and
   rebuilt from the records whenever they move (invariant 8: the index never
   disagrees with them). *Rejected:* keeping `ledger.json` as the source and
   generating the files from it (two homes, and the conflict stays); sharding by
   kind (`claims.json`: the same conflict per kind).

2. **The reader of a record file is strict.** An unknown key is refused with a
   suggestion, never dropped. What slipped through: `Record.from_dict` drops
   unknown keys, so a hand-edited `"rejectd"` vanished on load and the next save
   wrote the ledger back without it — the rejected alternatives erased from disk
   by a command that reads like a query (S-40). `from_dict` stays lenient for
   dicts in memory; a FILE a human edits goes through `read_record`.

3. **`init` refuses to run twice.** The records carry the only copy of *why*
   every number is what it is — the rejected alternatives especially. Clobbering
   them is unrecoverable in a way that losing generated CAD is not. So a second
   `init` is a user error, not an overwrite.

4. **No run history.** There used to be one: every `check` and every `gate
   selftest` appended a tracked `.nopekit/runs/NNNN-<hash>.json`, so the
   verification suite dirtied the tree it verified (S-89), and it filed
   `<gate>#selftest` rows in the same series as the sweep's rows, which no
   latency reader filtered — a median over both is the cost of neither (S-31).
   Git and the verdict cache are the history now: an entry is written once, when
   a gate's inputs are new, and never rewritten. What each run cost is
   `.nopekit/obs/`, gate runs and control runs apart; when the last full check
   ran is `.nopekit/cache/last_check.json`. Both are untracked.

A project `init` made before the records layout keeps everything in a legacy
`.nopekit/ledger.json`. `migrate_legacy` turns it into record files once — a
pure function of that file and of what the model states, resumable after a
crash, refusing anything it does not understand before it writes a byte — and
`load` reads a legacy project through the same function, in memory.

Nothing in this module stamps its own time: `init` gets `meta.created` and the
migration gets `when` from its caller (contract rule 3). A store that reached
for the clock could not be tested, and one that disagreed with the CLI about
*when* would be worse than none. Nor does it take the build lock: only the CLI
edge does (`FileLock` is not re-entrant).
"""
from __future__ import annotations

import dataclasses
import difflib
import enum
import functools
import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import sys
import types
import typing
from typing import Any, Callable, Collection, Mapping, NamedTuple, Sequence

from . import vcs
from .models import (
    ALWAYS_WRITTEN,
    CLAIM_MECHANISM,
    FORBIDDEN_KEYS,
    RECORD_KINDS,
    TERMINALS_BY_KIND,
    ArtifactKind,
    AttributionRecord,
    Claim,
    ClaimKind,
    Decision,
    ExportRecord,
    InputArtifact,
    LATENCY_UNITS,
    Ledger,
    Milestone,
    Need,
    NeedStatus,
    Param,
    PhysicalResult,
    PreferenceRecord,
    ProjectMeta,
    REJECTION_TYPES,
    RETURN_COMPARATORS,
    RETURN_QUANTITIES,
    Rejection,
    Requirement,
    ReturnCondition,
    Terminal,
    View,
)
from .util import (NopekitError, FileDigests, atomic_write_json, atomic_write_text,
                   canonical_json, ensure_dir, printable, seal)

# --------------------------------------------------------------------------- #
# layout constants
# --------------------------------------------------------------------------- #
NOPEKIT_DIR = ".nopekit"
#: The generated index on a records project; the whole project on a legacy one.
LEDGER_NAME = "ledger.json"
OUT_NAME = "out"
PACKS_NAME = "packs"                 # project-local packs, searched first by packs.py
PROJECTION_NAME = "model.json"       # modelio.write_projection lands here

#: The records layout's project file (Phase 1.3), written LAST by `init` and by
#: the legacy migration, as the commit marker. Named here ahead of that layout
#: because `find_root` must recognise a project in either shape from 1.1 on.
PROJECT_NAME = "project.json"

#: `project.json`'s own schema. The legacy ledger is schema 1 by convention (it
#: never said); a `project.json` newer than this spine is refused, never read
#: with its unknown parts dropped. Rejected: no schema (a spine older than a
#: layout would read it half-understood — the S-40 shape for a whole file).
PROJECT_SCHEMA = 2

#: What the legacy ledger becomes when it migrates: renamed, never deleted, and
#: ignored. It is the only copy of the dropped verdicts and `last_run` if anyone
#: ever wants them, and git holds it anyway. Rejected: deleting it (a migration
#: that destroys its input cannot be audited); leaving it as `ledger.json` (the
#: index is written there).
LEGACY_LEDGER_NAME = "ledger.legacy.json"

#: The record directories, each under the project root, in `models.RECORD_KINDS`
#: order (a test holds the two equal). NOT hidden: a human edits these, and
#: burying them in `.nopekit/` guarantees nobody does. P2.5b adds `milestones/`
#: (each a declared spend) and `exports/` (each spend's sealed export records)
#: last: a kind before them keeps its place, and a spine before P2.5b never
#: opens either directory (it walks this tuple), so a project holding them
#: still loads there. Phase 1 (SPEC decision 12) adds `requirements/` last: a
#: spine before it never opens it. Phase 2 (SPEC 14, invariant 13) adds
#: `preferences/` last, for the same reason: each a decision's recorded
#: preferences, sealed and chained like `results/`. Phase 5 (SPEC 17) adds
#: `groups/` last: boards, zones and stations, for the map and the page.
RECORD_DIRS: tuple[str, ...] = (
    "claims", "params", "decisions", "needs", "inputs", "results", "views",
    "milestones", "exports", "requirements", "preferences", "groups",
)

#: The record kinds no legacy ledger had a section for: a legacy project that
#: holds them on disk keeps them through the migration as they are — read, never
#: planned, never refused as a crashed migration's leftovers (a person may
#: declare a milestone before the first `check` migrates the ledger).
_BEYOND_LEGACY: tuple[str, ...] = ("milestones", "exports", "requirements", "preferences",
                                   "groups")

#: Under `.nopekit/`: the tracked verdict cache, and the untracked memory and
#: cost directories (`verdicts.py` writes all three).
VERDICTS_NAME = "verdicts"
CACHE_NAME = "cache"
OBS_NAME = "obs"

#: The index's first key, so whoever opens `.nopekit/ledger.json` — a human in
#: an editor, an agent in one read — is told on line two that editing it does
#: nothing. No timestamp: the index must be a pure function of the records, or
#: every command would rewrite it (and invariant 8 could not compare it).
INDEX_BANNER = (
    "generated by nopekit: an output of claims/ params/ decisions/ needs/ inputs/ "
    "results/ views/ milestones/ exports/ requirements/ preferences/ groups/ "
    ".nopekit/project.json; "
    "edit those, never this"
)

#: `init`'s ignore file at 1e09113. It ALLOWED the ledger (`!ledger.json`) and
#: the run history (`!runs/`), which were the project then. Kept byte for byte:
#: `ensure_ignore_blocks` replaces a file that begins with it by the marked
#: block, and a template that drifted by one byte would read as a user's lines.
_GITIGNORE_1E09113 = """\
# Generated files are outputs, not sources.
#
# out/ is gate scratch and evidence: meshes, plots, solver working directories.
# All of it is rebuildable from the model plus inputs/, and committing it turns
# every check run into a thousand-line diff.
out/
*.tmp
*.lock

# ...but the ledger and the run history ARE the project. They carry the rejected
# alternatives and the proof that a gate once passed; neither can be regenerated.
# These lines are redundant against the patterns above and deliberately so —
# they state the intent where the next person will look for it.
!ledger.json
!runs/
"""

#: `init`'s ignore file at checkpoint 1.2: `cache/` and `obs/` added (cli:H2,
#: S-76 — 1.2 began writing both and nothing ignored them, so the first `check`
#: in a clean clone dirtied `git status`), `!runs/` gone with the run history.
_GITIGNORE_1_2 = """\
# Generated files are outputs, not sources.
#
# out/ is gate scratch and evidence: meshes, plots, solver working directories.
# All of it is rebuildable from the model plus inputs/, and committing it turns
# every check run into a thousand-line diff.
out/
*.tmp
*.lock

# cache/ and obs/ are this checkout's memory, not the project's: file digests,
# the last check's summary, remembered crashes, what each run cost. The verdict
# cache (verdicts/) is evidence and stays tracked.
cache/
obs/

# ...but the ledger IS the project. It carries the rejected alternatives, which
# cannot be regenerated. This line is redundant against the patterns above and
# deliberately so — it states the intent where the next person will look for it.
!ledger.json
"""

#: The two texts an earlier `init` wrote to `.nopekit/.gitignore`, oldest first.
#: A file that BEGINS with one is `init`'s, not the user's, and the prefix is
#: replaced by the block; whatever follows is the user's and is kept. Both allow
#: `ledger.json`, which is the generated index now: left in place, `!ledger.json`
#: re-adds it on the next `git add -A`, undoing D-06. Rejected: recognising any
#: file that merely contains `!ledger.json` as a template (a user's lines around
#: it would be replaced as if they were ours).
LEGACY_GITIGNORE_TEMPLATES: tuple[str, ...] = (_GITIGNORE_1E09113, _GITIGNORE_1_2)

INPUTS_NAME = "inputs"
DOCS_NAME = "docs"
MODEL_NAME = "model"

#: The readiness report `report --write` renders (P2.5b-D17, PLAN D-14): at the
#: project root, beside README, where a person looks first — and ignored, an
#: output like the index. What slipped through while it was the tracked
#: `docs/readiness.md` (S-41): it drifted from its ledger, and every candidate
#: branch that ran `report --write` rewrote it. *Rejected:* committing it with a
#: re-render test (one more file every candidate branch mutates); keeping
#: `docs/readiness.md` beside it (two answers to one question, Q2.5).
REPORT_NAME = "REPORT.md"

#: Where `export` writes each milestone's package, `out/<milestone>/` at the
#: project root (P2.5b-D10): the print files a person must find, ignored by the
#: root block. *Rejected:* `.nopekit/out/<m>/` (hidden in the scratch every
#: clean empties); a path per export (nobody can say which is "the" package).
PACKAGES_NAME = "out"


#: What makes a directory a project: one of these FILES under `.nopekit/`, never
#: the directory itself. What slipped through (S-64): the marker was any
#: `.nopekit/` directory, and `~/.nopekit/` is where user packs live
#: (`packs.search_paths`). On a pack author's machine every directory under `~`
#: was an empty, unnamed project — `status` in a scratch directory reported
#: "(unnamed) v0.1" — so pack mode, the Stop hook's fast exit and `/start`'s
#: `init` never saw "no project". `ledger.json` stays a marker for every project
#: `init` made before `project.json` existed. Rejected: keeping the directory and
#: special-casing `~` (a project's `.nopekit/packs/` checked out on its own is
#: the same bug in another place); `.nopekit/.gitignore` (`init` writes it
#: before the ledger, so a crashed `init` would count as a project); any
#: non-empty `.nopekit/` (`packs/` is what makes the user-pack home non-empty).
_MARKERS: tuple[str, ...] = (PROJECT_NAME, LEDGER_NAME)

#: The repository boundary: the walk up stops at the first directory holding a
#: `.git` entry — a directory in a clone, a `gitdir:` FILE in a worktree or a
#: submodule. What slipped through (S-64): with no boundary, a worktree nested
#: inside a project resolved to the TRUNK's `.nopekit/`, so a command run in the
#: worktree read and wrote the trunk's ledger. The marker is checked FIRST at
#: each level (cli:H9): a project that is its own git root — the fresh-clone copy
#: of the bracket, any standalone project — must still find itself. Rejected:
#: stopping before the marker check (the case just named); asking git
#: (`git rev-parse --show-toplevel` is a subprocess on every command, and a
#: machine without git would have no projects); `.hg`/`.svn` as boundaries too
#: (Subversion before 1.7 put `.svn/` in EVERY directory, so a project in such a
#: checkout could not be found from its own `model/`).
_GIT_ENTRY = ".git"

#: The buckets under `inputs/`. These directory names are load-bearing: they are
#: also the directory HINT that `artifacts.kind_for` uses when an extension is
#: ambiguous (a .png in `references/` is a teardown photo, not a sketch).
INPUT_BUCKETS: tuple[str, ...] = (
    "sketches",
    "references",
    "cad",
    "screenshots",
    "datasheets",
    "specs",
    "measurements",
    "data",
)

#: Where each ingested artifact kind gets copied. STANDARD shares `specs/`
#: (a published code IS a requirements document) and OTHER falls into `data/`
#: rather than inventing a `misc/` bucket nobody would ever look in. LINK has no
#: file at all, so it has no bucket.
BUCKET_FOR_KIND: dict[ArtifactKind, str] = {
    ArtifactKind.SKETCH: "sketches",
    ArtifactKind.REFERENCE: "references",
    ArtifactKind.CAD: "cad",
    ArtifactKind.SCREENSHOT: "screenshots",
    ArtifactKind.DATASHEET: "datasheets",
    ArtifactKind.SPEC: "specs",
    ArtifactKind.STANDARD: "specs",
    ArtifactKind.MEASUREMENT: "measurements",
    ArtifactKind.DATA: "data",
    ArtifactKind.OTHER: "data",
    ArtifactKind.LINK: "",
}


_INPUTS_README = """\
# inputs/ — the evidence this design is built on

Put real files here. Hand sketches, photos of the thing you'd buy instead, CAD
you already have, datasheet PDFs, caliper readings, log files. Intake is not only
a conversation: the numbers that matter usually arrive as a photo of a napkin.

Use `nopekit ingest <path>` rather than copying by hand — it files the bytes in
the right bucket, hashes them, and writes the artifact's record,
`inputs/<id>.json`, pinning that hash so an edited input shows up as drift. Then
use `nopekit extract` to record what you actually read out of it:

    nopekit ingest inputs/sketches/hull.png --desc "midship section, dimensioned"
    nopekit extract hull-png --what "hull beam at midship reads 148 mm" \\
                              --grounds beam_mm

**An artifact nobody extracted from is decoration.** A file sitting in this
directory grounds nothing, proves nothing, and will not stop anyone from
re-litigating a number two months from now. `nopekit inputs --unextracted`
lists the decorations.

## Records here, bytes in the buckets

Every top-level `inputs/*.json` is a **record** — one ingested artifact: where
its bytes are, their pinned sha256, and what was read out of them. It is read
strictly, so a stray evidence file saved as `inputs/loads.json` is refused
rather than mistaken for one. **Evidence bytes live in the bucket
subdirectories below**, never at the top level: a JSON log is evidence and goes
in `data/` or `measurements/`.

## Buckets

- `sketches/`      hand drawings, napkin diagrams, whiteboard photos
- `references/`    photos of existing products, teardowns, prior art
- `cad/`           STL, STEP, 3MF, f3d, KiCad, gerbers
- `screenshots/`   a UI, a config screen, a vendor page, another tool's output
- `datasheets/`    component and material datasheets (usually PDF)
- `specs/`         written specs, briefs, RFQs, requirements — and published
                   standards (IPC, ASTM, NEC); a standard is a requirements doc
- `measurements/`  calipers, scales, meters: numbers off the real world
- `data/`          CSV, logs, test results, and anything that fits nowhere else

The directory an artifact sits in is a hint the pipeline reads, so a photo in
`references/` is treated as prior art and the same photo in `sketches/` is
treated as your own drawing. File accordingly.

Empty buckets do not survive a `git clone` (git does not track empty
directories). `nopekit ingest` recreates whichever one it needs.
"""


# --------------------------------------------------------------------------- #
# locating a project
# --------------------------------------------------------------------------- #
def _marker_in(directory: str) -> str | None:
    """The marker file that makes `directory` a project, or None.

    `isfile`, not `exists`: a `.nopekit` that is a regular file, or a
    `project.json` that is a directory, marks nothing, because the alternative is
    a confusing failure three calls later in `load`.
    """
    dot = os.path.join(directory, NOPEKIT_DIR)
    for name in _MARKERS:
        path = os.path.join(dot, name)
        if os.path.isfile(path):
            return path
    return None


def _walk_up(start: str | None) -> tuple[str | None, str | None]:
    """`(root, boundary)`: the project found walking up from `start`, else None
    and the git root the walk stopped at (None when it reached the filesystem
    root). One walk for both callers, so the message `require_root` prints can
    never describe a different search from the one `find_root` ran."""
    cur = os.path.abspath(start or os.getcwd())
    if os.path.isfile(cur):            # tolerate being handed a file path
        cur = os.path.dirname(cur)
    while True:
        if _marker_in(cur) is not None:                       # the marker FIRST ...
            return cur, None
        if os.path.lexists(os.path.join(cur, _GIT_ENTRY)):    # ... then the boundary
            return None, cur
        parent = os.path.dirname(cur)
        if parent == cur:              # hit "/" (or a drive root)
            return None, None
        cur = parent


def find_root(start: str | None = None) -> str | None:
    """Walk UP from `start` (default: cwd) to the directory holding a project marker.

    Same contract as git's discovery of `.git`: you can run `nopekit check` from
    `model/` or from a deep `inputs/cad/` subdirectory and hit the same project.
    A project is a directory holding `.nopekit/project.json`, or a legacy
    `.nopekit/ledger.json` — never merely a `.nopekit/` directory, which is
    also what the user-pack home `~/.nopekit/packs/` looks like (S-64).

    At each level the marker is checked first; then a `.git` entry there (a
    clone's directory, or a worktree's or submodule's `gitdir:` file) ends the
    search with None. A project is found only at or below the root of the
    repository it sits in, so a worktree nested inside a project is its own
    world, not the trunk's. Returns the directory CONTAINING `.nopekit/`, or
    None if there is no project between `start` and that boundary (or the
    filesystem root).
    """
    return _walk_up(start)[0]


def require_root(start: str | None = None) -> str:
    """`find_root` or a message the user can act on.

    Every CLI command except `init` goes through here, so this is the one place
    that has to explain what is missing. "no such file or directory: ledger.json"
    is not that explanation, and neither is "run `nopekit init`" to a user
    standing in a worktree whose trunk IS a project: the message names both
    markers and the git root the search stopped at, which is the reason the
    trunk above did not count.
    """
    root, boundary = _walk_up(start)
    if root is None:
        where = os.path.abspath(start or os.getcwd())
        stopped = (f"here at {boundary}" if boundary is not None
                   else "and none was found on the way up")
        raise NopekitError(
            f"no nopekit project found in {where} or above it (looking for "
            f"{NOPEKIT_DIR}/{PROJECT_NAME}, or a legacy {NOPEKIT_DIR}/{LEDGER_NAME}; "
            f"the search stops at the first directory holding {_GIT_ENTRY}, "
            f"{stopped}) — run `nopekit init` first"
        )
    return root


# --------------------------------------------------------------------------- #
# well-known paths
# --------------------------------------------------------------------------- #
def nopekit_dir(root: str) -> str:
    """`<root>/.nopekit` — the machine's half of the project."""
    return os.path.join(root, NOPEKIT_DIR)


def ledger_path(root: str) -> str:
    """`<root>/.nopekit/ledger.json` — the GENERATED index on a records project
    (an output: `write_index` writes it, nothing reads it for truth); the whole
    project on a legacy one, until it migrates."""
    return os.path.join(nopekit_dir(root), LEDGER_NAME)


def out_dir(root: str) -> str:
    """`<root>/.nopekit/out/` — gate scratch and evidence. Git-ignored by `init`.

    Gates write meshes, plots and solver working directories here. It is a build
    artifact: deleting it must never lose anything a verdict depends on for its
    *truth*, only for its *illustration*.
    """
    return os.path.join(nopekit_dir(root), OUT_NAME)


def inputs_dir(root: str) -> str:
    """`<root>/inputs/` — NOT hidden, because humans drop files in here by hand.

    Everything else the pipeline owns lives under the dot-directory; this one is
    the user's. Burying evidence intake in `.nopekit/` guarantees nobody uses it.
    """
    return os.path.join(root, INPUTS_NAME)


def docs_dir(root: str) -> str:
    """`<root>/docs/` — generated readiness report and decision log land here."""
    return os.path.join(root, DOCS_NAME)


def model_dir(root: str) -> str:
    """`<root>/model/` — the parametric model, the single source of truth."""
    return os.path.join(root, MODEL_NAME)


def project_paths(root: str) -> dict[str, str]:
    """Every well-known path in one call, so no other module hardcodes a join.

    The layout is this module's responsibility alone. When `report.py` wants
    `REPORT.md` it asks here; that way moving the layout is one edit
    instead of a grep across the spine. Paths are returned whether or not they
    exist yet — this is the map, not an inventory.
    """
    dot = nopekit_dir(root)
    paths = {
        "root": root,
        "nopekit": dot,
        "ledger": ledger_path(root),
        "project": os.path.join(dot, PROJECT_NAME),
        "legacy_ledger": os.path.join(dot, LEGACY_LEDGER_NAME),
        "out": out_dir(root),
        "packs": os.path.join(dot, PACKS_NAME),
        "projection": os.path.join(dot, PROJECTION_NAME),
        "gitignore": os.path.join(dot, ".gitignore"),
        "inputs": inputs_dir(root),
        "inputs_readme": os.path.join(inputs_dir(root), "README.md"),
        "docs": docs_dir(root),
        "model": model_dir(root),
        # Where `report --write` wrote before P2.5b: kept so `doctor` can name a
        # leftover one (D17). Nothing writes it.
        "readiness": os.path.join(docs_dir(root), "readiness.md"),
        "decisions": os.path.join(docs_dir(root), "decisions.md"),
        # P2.5b: the readiness report, an ignored output at the root (D-14,
        # D17), and the packages `export` writes, one directory per milestone.
        "report": os.path.join(root, REPORT_NAME),
        "packages": os.path.join(root, PACKAGES_NAME),
        "milestones": os.path.join(root, "milestones"),
        "exports": os.path.join(root, "exports"),
    }
    for bucket in INPUT_BUCKETS:
        paths[f"inputs_{bucket}"] = os.path.join(inputs_dir(root), bucket)
    return paths


# --------------------------------------------------------------------------- #
# records: shared pieces
# --------------------------------------------------------------------------- #
#: The one record kind that names itself by something other than `id`.
_PARAM_ID = "name"

#: Paths the migration and `init` write, relative to the root, in posix form.
_PROJECT_REL = f"{NOPEKIT_DIR}/{PROJECT_NAME}"
_LEDGER_REL = f"{NOPEKIT_DIR}/{LEDGER_NAME}"
_LEGACY_REL = f"{NOPEKIT_DIR}/{LEGACY_LEDGER_NAME}"

#: The stat cache `verdicts` keeps for file digests; the index reads it (never
#: writes it) so a large CAD input is not re-hashed by every command.
_DIGESTS_NAME = "digests.json"

#: Characters a record id may not hold, because the id IS a file name: a path
#: separator would write outside the record directory, `:` is not a file-name
#: character on Windows, and a control character is invisible in every listing.
_BAD_ID = re.compile(r'[/\\:\x00-\x1f]')

#: Appended to a refusal of a top-level `inputs/*.json` (Q1.9). A stray evidence
#: file there is the likeliest cause of such a refusal, and "unknown key" alone
#: sends the user to fix a file that was never meant to be a record.
_INPUTS_HINT = (
    " — every top-level inputs/*.json is a record (one ingested artifact); if this "
    "file is evidence, move it into a bucket (inputs/data/, inputs/measurements/, …) "
    "and register it with `nopekit ingest`"
)

#: Appended to a refusal of a top-level `requirements/*.json` (SPEC decision 12),
#: as `_INPUTS_HINT` is: a project that kept its own requirements documents there
#: before the directory was a record kind is told where a document goes.
_REQUIREMENTS_HINT = (" — every top-level requirements/*.json is a record (the person's words); "
                      "if this file is a document of your own, move it into inputs/specs/ and "
                      "register it with `nopekit ingest`")


def _id_field(cls: type) -> str:
    return _PARAM_ID if cls is Param else "id"


def _kind_class(kind: str) -> type:
    """The record class for a record directory name; a bug if it is not one."""
    try:
        return RECORD_KINDS[kind]
    except KeyError:
        raise ValueError(f"not a record kind: {kind!r} (one of {', '.join(RECORD_DIRS)})") from None


def _natural(text: str) -> tuple:
    """Sort key: C2 before C10, and G2 before G10 — the order a person numbered
    them in, which is the order the legacy ledger kept. Ties break on the raw
    text, so the order is total and never depends on a directory listing."""
    parts = re.split(r"(\d+)", text)
    return tuple(int(p) if i % 2 else p for i, p in enumerate(parts)), text


def _check_id(rid: Any, label: str) -> str:
    """`rid` if it can name a file in a record directory, else refuse."""
    if (not isinstance(rid, str) or not rid.strip() or rid != rid.strip()
            or rid.startswith(".") or _BAD_ID.search(rid)):
        raise NopekitError(
            f"{label}: {rid!r} cannot be a record id — the id is the file name, so it "
            f"must be non-empty, must not start with '.', and must not contain '/', "
            f"'\\', ':' or surrounding spaces")
    return rid


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _write_if_changed(path: str, data: bytes) -> bool:
    """Write `data` to `path` atomically unless the file already holds exactly it.

    Byte-for-byte, so a second migration, a second `init` step or an unchanged
    index touches nothing — not even an mtime a stat cache would notice."""
    try:
        if _read_bytes(path) == data:
            return False
    except OSError:
        pass
    atomic_write_text(path, data.decode("utf-8"))
    return True


def _dumps(obj: Any, label: str) -> bytes:
    """A record file's bytes: indent 2, UTF-8 as itself, strict JSON, one newline.

    `ensure_ascii=False` because a human edits these: `Ø 5 mm` must read as
    itself, not `\\u00d8`. No `sort_keys`: the writer's order is the dataclass
    order, which is the order a person reads a claim in (statement first)."""
    try:
        text = json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise NopekitError(
            f"{label}: refusing to write NaN or Infinity; a number that could not be "
            f"measured is not a number ({exc})") from None
    except TypeError as exc:
        raise NopekitError(f"{label}: not JSON ({exc})") from None
    try:
        return (text + "\n").encode("utf-8")
    except UnicodeEncodeError as exc:
        # A lone surrogate: Python decodes an argument or a file name that is
        # not UTF-8 with `surrogateescape`, and it cannot be written back as
        # text. What slipped through (review of P2.5a): `claim physical
        # --detail $'bad\xffbyte'` printed a traceback and exited 1 — the code
        # that says a gate-level verdict says stop — with nothing written.
        shown = printable(repr(exc.object[max(0, exc.start - 16):exc.end + 16]))
        raise NopekitError(
            f"{label}: refusing to write text that is not UTF-8 — a value holds bytes "
            f"that are not text ({shown}); type it again as text. Nothing was "
            f"written.") from None


# --------------------------------------------------------------------------- #
# the writer
# --------------------------------------------------------------------------- #
def _at_default(f: dataclasses.Field, value: Any) -> bool:
    if f.default is not dataclasses.MISSING:
        return value == f.default
    if f.default_factory is not dataclasses.MISSING:          # type: ignore[misc]
        default = f.default_factory()                          # type: ignore[misc]
        return value == default or (isinstance(default, list)
                                    and isinstance(value, tuple) and not value)
    return False                                               # required: always written


def _encode_value(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _encode(value)
    if isinstance(value, dict):
        return {k: _encode_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode_value(v) for v in value]
    return value


def _encode(obj: Any, *, drop: str | None = None) -> dict[str, Any]:
    """`obj` as its record file holds it: dataclass field order, `drop` (the
    id: the stem is the id) omitted, every field at its default omitted except
    `ALWAYS_WRITTEN`, every forbidden key omitted. A nested record equal to its
    whole default is omitted entirely, because it is a field at its default.

    Omitting defaults is what makes a record say only what was decided, and it
    is also what makes the bytes stable: a spine that adds a field with a
    default does not rewrite every record on disk (R-2)."""
    name = type(obj).__name__
    forbidden = FORBIDDEN_KEYS.get(name, {})
    out: dict[str, Any] = {}
    for f in dataclasses.fields(obj):
        if f.name == drop or f.name in forbidden:
            continue
        value = getattr(obj, f.name)
        if (name, f.name) not in ALWAYS_WRITTEN and _at_default(f, value):
            continue
        out[f.name] = _encode_value(value)
    if name == "Claim":
        out = _fold_mechanism(out)
    return out


def _fold_mechanism(out: dict[str, Any]) -> dict[str, Any]:
    """A claim's encoded fields with `terminal`, `note` and `evaluators` folded
    into one `"mechanism": {"by", "how", "evaluators"}` (SPEC decision 13), at
    `note`'s slot — after `physical_result`, before `owner` — members in
    `models.CLAIM_MECHANISM` order, and only those not at their default. A claim
    with no mechanism writes exactly the bytes it wrote before phase 1; one read
    from the older keys is written in the new form, by whichever command was
    asked to write it (no command rewrites a claim file it was not asked to)."""
    attrs = {attr: member for member, attr in CLAIM_MECHANISM}
    mechanism = {member: out[attr] for member, attr in CLAIM_MECHANISM if attr in out}
    if not mechanism:
        return out
    folded: dict[str, Any] = {}
    order = [f.name for f in dataclasses.fields(Claim)]
    after = frozenset(order[order.index("note"):])
    for key, value in out.items():
        if key in attrs:
            continue
        if "mechanism" not in folded and key in after:
            folded["mechanism"] = mechanism
        folded[key] = value
    folded.setdefault("mechanism", mechanism)
    return folded


def _record_bytes(kind: str, record: Any, label: str) -> bytes:
    if kind == "results":
        return _dumps({"results": [_encode(r) for r in record]}, label)
    return _dumps(_encode(record, drop=_id_field(type(record))), label)


def _refuse_case_variant(directory: str, rid: str, label: str) -> None:
    """Two ids that differ only in case are ONE file on a case-insensitive
    filesystem (macOS, Windows): writing the second would overwrite the first
    there and create a sibling here, and the two checkouts would disagree about
    how many claims the project has."""
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if (name.endswith(".json") and name[:-5] != rid
                and name[:-5].casefold() == rid.casefold()):
            raise NopekitError(
                f"{label}: {os.path.basename(directory)}/{name} already holds that id in "
                f"another case — two ids differing only in case are one file on a "
                f"case-insensitive filesystem; use {name[:-5]!r} or another id")


#: The record kinds of one sealed, chained list per file, whose one writer is
#: `append_sealed` (`write_record` refuses them): an export's record, and — from
#: phase 2 — a decision's preferences.
SEALED_KINDS: tuple[str, ...] = ("exports", "preferences")


def write_record(root: str, kind: str, record: Any, *, record_id: str | None = None
                 ) -> str | None:
    """Write one record to `<root>/<kind>/<id>.json`; the path, or None if unchanged.

    `kind` is a record directory (`RECORD_DIRS`). The bytes are the dataclass
    fields in order, the id omitted (the stem is the id), every default omitted
    but `ALWAYS_WRITTEN`, every `FORBIDDEN_KEYS` key omitted, indent 2, UTF-8,
    one trailing newline — so the same record always writes the same bytes, and
    the file is rewritten (atomically) only when they differ.

    `results` is the one kind whose record is a LIST: pass the claim's
    `PhysicalResult`s, oldest first, with `record_id=<claim id>`; the file is
    `{"results": [...]}`. Every other kind takes its record and reads the id off
    it (`name` for a `Param`). `exports` and `preferences` are sealed and
    chained, and `append_sealed` is their one writer.

    A decision is held to the strict reader's rejection rules before a byte is
    written (`_check_rejections`), so `decide` cannot write a file every command
    then refuses. *Rejected:* a read-back of every kind (each kind's messages
    would need review in phase 2, for a guard only decisions needed).
    """
    cls = _kind_class(kind)
    if kind in SEALED_KINDS:
        raise ValueError(f"{kind}/ entries are sealed and chained: store.append_sealed "
                         f"is their one writer")
    if kind == "results":
        if record_id is None:
            raise ValueError("write_record(root, 'results', ...) needs record_id=<the claim id>")
        record = list(record)
        for item in record:
            if not isinstance(item, PhysicalResult):
                raise TypeError(f"results hold PhysicalResult, not {type(item).__name__}")
            # A sealed or channel-recorded entry is `append_signed`'s alone: this
            # writer re-encodes through the dataclass, dropping defaults, which
            # changes the keys a seal covers (P2.5a-D6).
            if item.digest or item.prev or item.channel:
                raise ValueError("a sealed or channel-recorded result is written by "
                                 "store.append_signed only")
        rid = record_id
        existing = os.path.join(root, kind, f"{rid}.json") if isinstance(rid, str) else ""
        if existing and os.path.isfile(existing):
            found = read_record(existing, kind)
            if _holds_sealed(found):
                raise NopekitError(
                    f"results/{rid}.json holds sealed entries — a whole-file write would "
                    f"drop or re-encode them; only `nopekit claim physical` appends to it")
    else:
        if not isinstance(record, cls):
            raise TypeError(f"write_record({kind!r}) takes a {cls.__name__}, "
                            f"not {type(record).__name__}")
        rid = getattr(record, _id_field(cls))
        if record_id is not None and record_id != rid:
            raise ValueError(f"record_id {record_id!r} is not the record's own id {rid!r}")
    label = f"{kind}/{rid}.json" if isinstance(rid, str) else kind
    _check_id(rid, label)
    directory = os.path.join(root, kind)
    _refuse_case_variant(directory, rid, label)
    path = os.path.join(directory, rid + ".json")
    data = _record_bytes(kind, record, label)
    if kind == "decisions":
        _check_rejections(label, rid, json.loads(data.decode("utf-8")))
    return path if _write_if_changed(path, data) else None


# --------------------------------------------------------------------------- #
# the strict reader
# --------------------------------------------------------------------------- #
class _NonFinite:
    """A NaN or ±Infinity the JSON held, kept as a marker until its path is known,
    so the refusal can say WHICH value could not be measured."""

    __slots__ = ("token",)

    def __init__(self, token: str) -> None:
        self.token = token


def _loads_strict(text: str, label: str) -> Any:
    """`json.loads` that refuses a key written twice in one object — json keeps
    the LAST silently, so whichever copy a human edited might be the one lost —
    and marks every non-finite number (including a float literal like 1e999
    that overflows to infinity)."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise NopekitError(
                    f'{label}: the key "{key}" appears twice in one object — JSON keeps '
                    f"only the last one silently; keep the one you mean and delete the other")
            out[key] = value
        return out

    def number(token: str) -> Any:
        value = float(token)
        return value if math.isfinite(value) else _NonFinite(token)

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=_NonFinite,
                          parse_float=number)
    except json.JSONDecodeError as exc:
        raise NopekitError(f"{label}: not valid JSON ({exc.msg} at line {exc.lineno} "
                            f"column {exc.colno})") from None


def _join(path: str, key: Any) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else str(key)


def _find_nonfinite(value: Any, path: str = "") -> tuple[str, str] | None:
    if isinstance(value, _NonFinite):
        return path, value.token
    if isinstance(value, dict):
        items: Any = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return None
    for key, item in items:
        found = _find_nonfinite(item, _join(path, key))
        if found is not None:
            return found
    return None


def _refuse_nonfinite(value: Any, label: str, prefix: str = "") -> None:
    found = _find_nonfinite(value)
    if found is not None:
        where, token = found
        raise NopekitError(
            f"{label}: {prefix}{where or 'the value'} is {token} — a number that could not "
            f"be measured is not a number; write a finite value, or null")


@functools.lru_cache(maxsize=None)
def _nested_fields(cls: type) -> dict[str, tuple[type | None, bool]]:
    """Field name -> `(record class it nests, is a list of them)`, read off the
    annotations, so the reader follows `models.py` and never keeps its own copy
    of which field holds which record (rule 2)."""
    hints = typing.get_type_hints(cls)
    return {f.name: _nested_type(hints.get(f.name)) for f in dataclasses.fields(cls)}


def _nested_type(tp: Any) -> tuple[type | None, bool]:
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        return tp, False
    origin = typing.get_origin(tp)
    if origin is list:
        args = typing.get_args(tp)
        if args and isinstance(args[0], type) and dataclasses.is_dataclass(args[0]):
            return args[0], True
        return None, False
    if origin is typing.Union or origin is getattr(types, "UnionType", None):
        for arg in typing.get_args(tp):
            if arg is not type(None):
                found = _nested_type(arg)
                if found[0] is not None:
                    return found
    return None, False


def _refuse_anywhere(value: Any, label: str, where: str, prefix: str) -> None:
    """The `FORBIDDEN_KEYS["*"]` keys at any depth of a free-form value (a
    view's `data`, a result's `evidence`)."""
    if isinstance(value, dict):
        for key, item in value.items():
            here = _join(where, key)
            if key in FORBIDDEN_KEYS["*"]:
                raise NopekitError(
                    f'{label}: {prefix}"{key}" at {here} — {key} is '
                    f'{FORBIDDEN_KEYS["*"][key]}; delete the key')
            _refuse_anywhere(item, label, here, prefix)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _refuse_anywhere(item, label, _join(where, i), prefix)


def _check_keys(data: dict, cls: type, label: str, path: str = "", *, legacy: bool = False,
                model_entry: str = "", prefix: str = "", hint: str = "",
                suggest: Sequence[str] = ()) -> None:
    """Refuse every key of `data` (a `cls` record, at `path`) the reader does not
    know, recursing into nested records.

    `legacy` reads a legacy ledger's record, where the derived fields were fields
    (`Claim.gates`, `Param.value`, …) and are dropped by the migration rather
    than refused. `prefix` names the record inside a file that holds several.
    `suggest` adds names difflib may offer for an unknown key and nothing else
    (a claim's `mechanism`, unfolded before this runs: `mechansim` is told
    `did you mean "mechanism"`); a name in `_NOT_SUGGESTED` is never offered."""
    names = [f.name for f in dataclasses.fields(cls)]
    forbidden = {} if legacy else FORBIDDEN_KEYS.get(cls.__name__, {})
    nested = _nested_fields(cls)
    for key, value in data.items():
        where = _join(path, key)
        at = "" if where == key else f" at {where}"
        if key in FORBIDDEN_KEYS["*"]:
            raise NopekitError(
                f'{label}: {prefix}"{key}"{at} — {key} is {FORBIDDEN_KEYS["*"][key]}; '
                f"delete the key")
        if key in forbidden:
            owner = forbidden[key].format(model=model_entry or "meta.model_entry")
            raise NopekitError(
                f'{label}: {prefix}"{key}"{at} does not belong in this record — {owner}; '
                f"delete the key")
        if key not in names:
            hidden = _NOT_SUGGESTED.get(cls.__name__, ())
            allowed = [n for n in names if n not in forbidden and n not in hidden]
            allowed += [n for n in suggest if n not in allowed]
            close = difflib.get_close_matches(key, allowed, n=1, cutoff=0.6)
            guess = f' (did you mean "{close[0]}"?)' if close else ""
            raise NopekitError(
                f'{label}: {prefix}unknown key "{key}"{at}{guess} — a key the reader does '
                f"not know is refused, never dropped: a dropped key is erased by the next "
                f"write (S-40){hint}")
        sub, many = nested.get(key, (None, False))
        if sub is None:
            _refuse_anywhere(value, label, where, prefix)
            continue
        if value is None:
            continue
        if many:
            if not isinstance(value, list):
                raise NopekitError(f"{label}: {prefix}{where} must be a list of objects")
            for i, item in enumerate(value):
                if not isinstance(item, dict):
                    raise NopekitError(f"{label}: {prefix}{_join(where, i)} must be an object")
                _check_keys(item, sub, label, _join(where, i), legacy=legacy,
                            model_entry=model_entry, prefix=prefix,
                            hint=hint if legacy else "")
        else:
            if not isinstance(value, dict):
                raise NopekitError(f"{label}: {prefix}{where} must be an object")
            _check_keys(value, sub, label, where, legacy=legacy, model_entry=model_entry,
                        prefix=prefix, hint=hint if legacy else "")


def _parse_record(label: str, kind: str, stem: str, raw: bytes, *, model_entry: str = ""
                  ) -> Any:
    """The strict reader, over bytes: `read_record`'s body, and the migration's
    read-back of its own plan (so a plan and the files it writes cannot load
    differently)."""
    cls = _kind_class(kind)
    hint = (_INPUTS_HINT if kind == "inputs"
            else _REQUIREMENTS_HINT if kind == "requirements" else "")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NopekitError(f"{label}: not UTF-8 text ({exc.reason}){hint}") from None
    if not text.strip():
        raise NopekitError(f"{label}: the file is empty — a record is a JSON object; "
                            f"restore it from git, or delete the file")
    data = _loads_strict(text, label)
    _refuse_nonfinite(data, label)
    if not isinstance(data, dict):
        raise NopekitError(f"{label}: expected a JSON object, found "
                            f"{type(data).__name__}{hint}")
    _check_id(stem, label)

    if kind == "results":
        return _parse_results(label, stem, data)
    if kind == "exports":
        return _parse_exports(label, stem, data)
    if kind == "preferences":
        return _parse_preferences(label, stem, data)

    spelled = "terminal"
    if kind == "claims":
        data, spelled = _unfold_mechanism(label, data)
    if kind == "params":
        _check_param_rejections(label, data)
    if kind == "decisions" and isinstance(data.get("rejected"), list):
        # A non-object return condition is named as one before `_check_keys`
        # calls it a bare "must be an object" (SPEC §0.2's two shapes).
        for i, item in enumerate(data["rejected"]):
            if isinstance(item, dict) and item.get("returns_if") is not None \
                    and not isinstance(item["returns_if"], dict):
                raise NopekitError(f"{label}: rejected[{i}]"
                                    f"{return_condition_problem(item['returns_if'])}")
    _check_keys(data, cls, label, model_entry=model_entry, hint=hint,
                suggest=("mechanism",) if kind == "claims" else ())
    if kind == "milestones":
        _check_milestone(label, stem, data)
    if kind == "requirements":
        _check_requirement(label, stem, data)
    if kind == "groups":
        _check_group(label, stem, data)
    if kind == "decisions":
        _check_rejections(label, stem, data)
    if kind == "inputs" and data.get("proposer", "") != "" and not (
            isinstance(data["proposer"], str) and PROPOSER_ID.match(data["proposer"])):
        raise NopekitError(
            f'{label}: "proposer" {data["proposer"]!r} is not a proposer id (a dotted id a '
            f"pack declares in provides_proposers)")
    # A claim's `critical` is a statement — required, or not — so it is a bool
    # or absent (required), as a result's `passed` is. What slipped through
    # (review of P2.1): `"critical": null` (or 0, or "") was copied as-is and
    # read by truthiness, so a FAILING claim left every required list, and
    # `check` printed `ready: every required claim is checked`, exit 0. A JSON
    # null is a value nobody set, never "not required". *Rejected:* coercing
    # null to true (degrade-closed, but it silently rewrites what the file says;
    # the strict reader refuses and names the key, as for every other mistake).
    if kind == "claims" and "critical" in data and not isinstance(data["critical"], bool):
        raise NopekitError(
            f'{label}: "critical" must be true or false, not {json.dumps(data["critical"])} '
            f"— a claim is required (true, the default when the key is absent) or not "
            f"(false); a value nobody wrote as a bool never makes a claim not required")
    # A claim's limits are numbers or absent, named against the file. What
    # slipped through (review of P2.4): `"limit_hi": "0.8"` read, and from P2.4
    # the comparison judges a value against it — `holds` raised TypeError and
    # `check`, `status` and `report` printed a traceback in place of the claim.
    # Measured before it refused (R-4): zero hits over the bracket's claims.
    # *Rejected:* coercing "0.8" to 0.8 (it rewrites what the file says, as the
    # `critical` rule above refuses to); reading the claim with no limit (a
    # typed limit silently ignored compares the value with nothing).
    if kind == "claims":
        _check_terminal(label, data, spelled=spelled)
        _check_latency(label, data)
        if "requirements" in data:
            _check_id_list(label, "requirements", data["requirements"],
                           pattern=REQUIREMENT_ID,
                           noun="requirement id (R1, R2, …, the stem of a file in "
                                "requirements/)")
        # Architecture phase 3a (SPEC 19): the assumptions a physical test
        # replaces. Bound only when present (R-10). A pointer to no claim, or to
        # a claim of another kind, is read and named by the index (the
        # milestone precedent); what can never be right is refused here.
        if "resolves" in data:
            from .claims import _PLAIN_ID      # a reader's rule, at read time: no cycle
            _check_id_list(label, "resolves", data["resolves"], pattern=_PLAIN_ID,
                           noun="claim id (the stem of a file in claims/)")
            # Its own name: `kind` is the record kind the limit check below
            # reads. What slipped through (review of phase 3a): this line
            # reassigned it, so a physical claim with `resolves` skipped the
            # text-limit refusal and `claim physical --measured` passed a value
            # the typed limit refuted.
            claim_kind = data.get("kind") or ClaimKind.MEASURABLE.value
            if claim_kind != ClaimKind.PHYSICAL.value:
                raise NopekitError(f'{label}: "resolves" is a physical claim\'s field — a '
                                   f"physical test is what replaces an assumption, and "
                                   f"{stem} is {claim_kind}")
            if stem in data["resolves"]:
                raise NopekitError(f'{label}: "resolves" names {stem} itself — a test '
                                   f"resolves an assumption, never itself")
    acceptance = data.get("acceptance") if kind == "claims" else None
    if isinstance(acceptance, dict):
        for key in ("limit", "limit_hi"):
            value = acceptance.get(key)
            if value is not None and (isinstance(value, bool)
                                      or not isinstance(value, (int, float))):
                raise NopekitError(
                    f'{label}: "acceptance.{key}" must be a number or null, not '
                    f"{json.dumps(value)} — a limit typed as text is compared with nothing")
    idf = _id_field(cls)
    if idf in data and data[idf] != stem:
        raise NopekitError(
            f'{label}: "{idf}" says {data[idf]!r} but the file is named for {stem!r} — the '
            f"file name is the {idf}; rename the file, or delete the key")
    body = dict(data)
    body[idf] = stem
    # A field a record file may never hold but the dataclass requires (`Param.value`:
    # the model owns it) reads as None — unknown here, filled by whoever owns it.
    for f in dataclasses.fields(cls):
        if (f.name in FORBIDDEN_KEYS.get(cls.__name__, {}) and f.default is dataclasses.MISSING
                and f.default_factory is dataclasses.MISSING):          # type: ignore[misc]
            body[f.name] = None
    try:
        record = cls.from_dict(body)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise NopekitError(f"{label}: not a valid {kind} record ({exc})") from None
    # An input whose `path` is a record file pins bytes `load` reads as a record.
    # What slipped through: a legacy input ingested in place at inputs/loads.json
    # migrated to a record AT inputs/loads.json naming itself as its evidence —
    # DRIFT on every read, and a re-ingest re-pinned the record's own bytes,
    # which the write then moved again. Rejected: skipping such a row in the
    # index (the record would still claim evidence it does not have).
    slot = _record_slot(record.path) if kind == INPUTS_NAME else ""
    if slot:
        raise NopekitError(
            f'{label}: "path" names {slot}, which is where a record goes, not evidence — '
            f"every top-level {slot.split('/', 1)[0]}/*.json is read as a record; move the "
            f"bytes into a bucket (inputs/data/, inputs/measurements/, …) and set "
            f'"path" to where they are')
    return record


# --------------------------------------------------------------------------- #
# a claim's terminal and authority (P2.5a-D1, D2)
# --------------------------------------------------------------------------- #
#: A display word typed as a terminal value -> the value it names. The words
#: are GLOSSARY §1's and never values (P2.5a-D1): "simulation" is how `solver`
#: prints, once P2.5b judges the declaration.
_TERMINAL_WORDS = {"simulation": "solver", "closed-form calculation": "closed_form",
                   "closed form": "closed_form", "expert judgment": "human",
                   "physical": "measurement"}


#: The members a claim's `"mechanism"` may hold, in the order the writer writes
#: them (`models.CLAIM_MECHANISM`).
_MECHANISM_MEMBERS: tuple[str, ...] = tuple(member for member, _attr in CLAIM_MECHANISM)

#: Fields a record file never spells at its top level, so difflib never offers
#: them for an unknown key: a claim's `evaluators` lives inside `"mechanism"`.
_NOT_SUGGESTED: dict[str, tuple[str, ...]] = {"Claim": ("evaluators",)}


def _unfold_mechanism(label: str, data: dict) -> tuple[dict, str]:
    """A claim file's `"mechanism": {"by", "how", "evaluators"}` (SPEC decision
    13) unfolded into the flat fields every reader reads — `terminal`, `note`,
    `evaluators` (`models.CLAIM_MECHANISM`) — and how `by` was spelled
    (`"mechanism.by"`, else `"terminal"`), for `_check_terminal`'s words. Each
    rule binds only when its key is present (R-10: no claim file before phase 1
    holds any of them, so nothing on disk is refused):

    * a top-level `"evaluators"` is refused — it lives in the mechanism, where it
      is a cross-check and never coverage (S-37: a claim file holding coverage
      was rewritten by `check` on every run);
    * a mechanism that is not an object, or holds a key it does not know (with a
      suggestion: never dropped, S-40), is refused;
    * one home per member: `"terminal"` beside `mechanism.by`, or `"note"` beside
      `mechanism.how`, is refused even when the two agree — the dropped one would
      be erased by the next write (S-40). Different members in different
      spellings read: a P2.5a edit that adds `terminal` beside a mechanism's
      `how` is one spelling per member;
    * `how` is text; `evaluators` a list of distinct evaluator ids;
    * `"mechanism": {}` reads as absent.

    `by` is then held to `TERMINALS_BY_KIND` exactly as `terminal` is: a
    mechanism can never lower the bar. *Rejected:* refusing a file that mixes
    the two spellings across members (every P2.5a edit beside a phase-1 file);
    rewriting the older keys on read (no command rewrites a claim file)."""
    if "evaluators" in data:
        raise NopekitError(
            f'{label}: "evaluators" belongs inside "mechanism" — write "mechanism": '
            f'{{"evaluators": [...]}}; the evaluators a claim names there are a cross-check '
            f"and never settle it")
    if "mechanism" not in data:
        return data, "terminal"
    mechanism = data["mechanism"]
    if not isinstance(mechanism, dict):
        raise NopekitError(
            f'{label}: "mechanism" must be an object — {{"by": …, "how": …, "evaluators": '
            f"[...]}} — not {json.dumps(mechanism)}")
    for key in mechanism:
        if key not in _MECHANISM_MEMBERS:
            close = difflib.get_close_matches(str(key), _MECHANISM_MEMBERS, n=1, cutoff=0.6)
            guess = f' (did you mean "{close[0]}"?)' if close else ""
            raise NopekitError(
                f'{label}: unknown key "{key}" at mechanism{guess} — a mechanism holds "by", '
                f'"how" and "evaluators"; a key the reader does not know is refused, never '
                f"dropped (S-40)")
    if "by" in mechanism and "terminal" in data:
        raise NopekitError(
            f'{label}: "terminal" and "mechanism.by" both say how this claim\'s evidence '
            f'bottoms out — keep "mechanism": {{"by": …}} and delete "terminal" (the older '
            f"key reads the same)")
    if "how" in mechanism and "note" in data:
        raise NopekitError(
            f'{label}: "note" and "mechanism.how" both say what would settle this claim — '
            f'keep "mechanism": {{"how": …}} and delete "note" (the older key reads the same)')
    if "how" in mechanism and not isinstance(mechanism["how"], str):
        raise NopekitError(
            f'{label}: "mechanism.how" must be text — in words, what would settle this '
            f"claim, not {json.dumps(mechanism['how'])}")
    if "evaluators" in mechanism:
        named = mechanism["evaluators"]
        if not isinstance(named, list):
            raise NopekitError(f'{label}: "mechanism.evaluators" must be a list of evaluator '
                                f"ids, not {json.dumps(named)}")
        seen: set[str] = set()
        for i, gate in enumerate(named):
            if not isinstance(gate, str) or not gate.strip() or gate != gate.strip():
                raise NopekitError(f'{label}: "mechanism.evaluators"[{i}] {json.dumps(gate)} '
                                    f"is not an evaluator id")
            if gate in seen:
                raise NopekitError(f'{label}: "mechanism.evaluators" names {gate} twice')
            seen.add(gate)
    flat = {key: value for key, value in data.items() if key != "mechanism"}
    for member, attr in CLAIM_MECHANISM:
        if member in mechanism:
            flat[attr] = mechanism[member]
    return flat, ("mechanism.by" if "by" in mechanism else "terminal")


def _check_id_list(label: str, key: str, value: Any, *, pattern: re.Pattern,
                   noun: str) -> None:
    """Refuse a list of record ids that is not a list, holds an item that is not
    a `noun` (`pattern`, whole), or names one twice — a claim's `requirements`
    (SPEC decision 12). An id no file holds is NOT refused here (the milestone
    precedent, P2.5b-D3: a renamed record must not refuse every command); the
    index and `doctor` name it."""
    if not isinstance(value, list):
        raise NopekitError(f'{label}: "{key}" must be a list, each item a {noun} — not '
                            f"{json.dumps(value)}")
    seen: set[str] = set()
    for i, item in enumerate(value):
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise NopekitError(f'{label}: "{key}"[{i}] {json.dumps(item)} is not a {noun}')
        if item in seen:
            raise NopekitError(f'{label}: "{key}" names {item} twice')
        seen.add(item)


def _check_terminal(label: str, data: dict, *, spelled: str = "terminal") -> None:
    """Refuse a declared ``terminal`` outside ``Terminal`` or outside its kind's
    set (``TERMINALS_BY_KIND``), an ``authority`` on a claim whose terminal is
    not ``human``, and an ``owner`` on one whose terminal is — each only when
    the field is PRESENT (R-10: a new refusal binds the new declaration; zero
    bundled claim files declare either, measured before it landed).

    What a refusal stops (P2.5a-D1): a terminal typed to lower the bar — an
    agent writing ``"terminal": "human"`` on a measurable claim to leave its
    evaluator — and a display word typed as a value (``"simulation"``), which
    would otherwise print over evidence nobody judged to be one. *Rejected:*
    lower-casing and accepting (``"Simulation"`` would read as nothing it
    names); refusing a physical claim with no terminal (every existing project:
    the kind says measurement)."""
    try:
        kind = ClaimKind(data.get("kind") or ClaimKind.MEASURABLE)
    except ValueError:
        return                                   # `from_dict` names the kind
    allowed = TERMINALS_BY_KIND[kind]
    order = ("closed_form", "solver", "datasheet", "measurement", "none", "human")
    terminal = ""
    if "terminal" in data:
        terminal = data["terminal"]
        values = [t.value for t in Terminal]
        if not isinstance(terminal, str) or terminal not in values:
            shown = json.dumps(terminal)
            named = _TERMINAL_WORDS.get(str(terminal).strip().lower()) \
                if isinstance(terminal, str) else None
            close = named or (difflib.get_close_matches(terminal, values, n=1, cutoff=0.6)
                              or [None])[0] if isinstance(terminal, str) else None
            guess = f' (did you mean "{close}"? — a display word is never a value)' \
                if close else ""
            raise NopekitError(
                f'{label}: "{spelled}" {shown} is not a terminal{guess} — one of '
                f"{', '.join(values)}; a {kind.value} claim takes "
                f"{', '.join(sorted(allowed, key=order.index))}")
        if terminal not in allowed:
            raise NopekitError(
                f'{label}: "{spelled}": "{terminal}" is not one a {kind.value} claim can end in '
                f"— it takes {', '.join(sorted(allowed, key=order.index))}; a declared "
                f"terminal can raise the bar a claim is held to, never lower it")
    effective = terminal or {ClaimKind.PHYSICAL: "measurement",
                             ClaimKind.ASSUMPTION: "none"}.get(kind, "")
    if "authority" in data:
        if not isinstance(data["authority"], str):
            raise NopekitError(f'{label}: "authority" must be a name, not '
                                f'{json.dumps(data["authority"])}')
        if effective != "human" and data["authority"].strip():
            declared = ('"mechanism": {"by": "human"}' if spelled == "mechanism.by"
                        else '"terminal": "human"')
            raise NopekitError(
                f'{label}: "authority" names who an expert-judgment claim stays with, and '
                f'this claim does not end in one ({declared}) — delete the key, or '
                f'declare the terminal')
    if effective == "human" and str(data.get("owner") or "").strip():
        raise NopekitError(
            f'{label}: "owner" is an assumption\'s, and this claim ends in expert judgment — '
            f'the person or institution it stays with is its "authority"; one name per role')


# --------------------------------------------------------------------------- #
# a claim's expected latency (P2.5b-D4)
# --------------------------------------------------------------------------- #
def _check_latency(label: str, data: dict) -> None:
    """Refuse an ``expected_latency`` that is not ``{"value": <finite number >
    0>, "units": <LATENCY_UNITS key>}``, or one on a claim whose terminal is not
    a measurement — only when the key is PRESENT (R-10: zero claim files carry
    it before P2.5b). An empty object reads as absent (it is what the writer
    leaves out). What a refusal stops: a schedule nobody can measure — a
    judgment has no article (critique 16 of the P2.5b design), an automated
    claim's latency is measured on every run — and a number in no unit two
    readers share. *Rejected:* refusing an empty object (a hand edit that
    cleared the value would refuse every command for nothing)."""
    if "expected_latency" not in data:
        return
    value = data["expected_latency"]
    if value == {}:
        return
    units = ", ".join(LATENCY_UNITS)
    try:
        kind = ClaimKind(data.get("kind") or ClaimKind.MEASURABLE)
    except ValueError:
        return                                   # `from_dict` names the kind
    terminal = data.get("terminal") or ""
    if kind is not ClaimKind.PHYSICAL or terminal not in ("", "measurement"):
        raise NopekitError(
            f'{label}: "expected_latency" belongs to a claim that ends in a measurement — '
            f"how long an article takes to settle it — and this claim does not: no article "
            f"measures it. Delete the key")
    if not isinstance(value, dict):
        raise NopekitError(f'{label}: "expected_latency" must be {{"value": <number>, '
                            f'"units": one of {units}}}, not {json.dumps(value)}')
    unknown = [key for key in value if key not in ("value", "units")]
    if unknown:
        raise NopekitError(f'{label}: "expected_latency" has unknown key "{unknown[0]}" — it '
                            f'holds "value" and "units" ({units}) and nothing else')
    number = value.get("value")
    if (isinstance(number, bool) or not isinstance(number, (int, float))
            or not math.isfinite(float(number)) or float(number) <= 0):
        raise NopekitError(f'{label}: "expected_latency.value" must be a number above 0, not '
                            f"{json.dumps(number)}")
    if value.get("units") not in LATENCY_UNITS:
        raise NopekitError(
            f'{label}: "expected_latency.units" {json.dumps(value.get("units"))} is not one '
            f"of {units} — a month is 28 to 31 days, so it is none of them")


# --------------------------------------------------------------------------- #
# milestones/<name>.json — a declared spend (P2.5b-D1)
# --------------------------------------------------------------------------- #
#: A milestone's name: its file's stem, and a directory under `out/` — so
#: lower-case letters, digits, `.`, `_` and `-`, starting with a letter or a
#: digit, at most 64. Why 64: a name a person types after `export`, and a
#: directory on every filesystem a project is shared on. *Rejected:* any stem
#: (`Print V1` would be a directory a shell must quote, and two names differing
#: in case one directory on a case-insensitive disk); 255 (a path segment's
#: limit, never a name anyone types).
MILESTONE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

#: A requirement's id and its file's stem: R and a number from 1, no leading
#: zero (SPEC decision 12: "Ids R1, R2, ..."). *Rejected:* any plain id (a
#: requirement named C1 beside claim C1 makes `why C1` a guess); leading zeros
#: (R01 and R1 would sort apart and read as one).
REQUIREMENT_ID = re.compile(r"^R[1-9][0-9]*$")

#: A generator reference: a project-relative `.py` path, a colon, a function.
_GENERATOR_REF = re.compile(r"^(?P<path>[^:]+\.py):(?P<fn>[A-Za-z_][A-Za-z0-9_]*)$")


def generator_parts(ref: str) -> tuple[str, str]:
    """``(path, function)`` of a milestone's ``generator``, or an NopekitError
    naming what is wrong — the strict reader's rule, and `doctor`'s and
    `export`'s, one function."""
    found = _GENERATOR_REF.match(ref or "")
    path = found.group("path").replace("\\", "/") if found else ""
    if (not found or path.startswith("/") or re.match(r"[A-Za-z]:", path)
            or ".." in path.split("/")):
        raise NopekitError(
            f'"generator" {json.dumps(ref)} is not "<path>.py:<function>" — a .py file under '
            f"the project, by a path with no `..`, then a colon and the function's name")
    return path, found.group("fn")


def _check_milestone(label: str, stem: str, data: dict) -> None:
    """The strict reader's milestone rules (P2.5b-D1): the stem a name
    (``MILESTONE_NAME``); ``requires`` a list of distinct, non-empty plain claim
    ids (``claims._PLAIN_ID``); ``description`` text; ``generator`` a
    project-relative ``.py`` path and a function. Each refusal names the file.
    An id no claim file holds is NOT refused here — it reads unresolved and
    `missing` (D3; P2.5a-R2's lesson: a claim renamed away must not refuse every
    command) — and `doctor` names it."""
    if not MILESTONE_NAME.match(stem):
        raise NopekitError(
            f"{label}: a milestone's name is its file's stem and a directory under out/ — "
            f"lower-case letters, digits, '.', '_' and '-', starting with a letter or a "
            f"digit, at most 64 (e.g. milestones/print-v1.json)")
    from .claims import _PLAIN_ID              # a reader's rule, at read time: no cycle
    requires = data.get("requires", [])
    if not isinstance(requires, list):
        raise NopekitError(f'{label}: "requires" must be a list of claim ids, not '
                            f"{json.dumps(requires)}")
    seen: set[str] = set()
    for i, cid in enumerate(requires):
        if not isinstance(cid, str) or not cid.strip() or not _PLAIN_ID.fullmatch(cid):
            raise NopekitError(f'{label}: "requires"[{i}] {json.dumps(cid)} is not a claim id')
        if cid in seen:
            raise NopekitError(f'{label}: "requires" names {cid} twice')
        seen.add(cid)
    for key in ("description", "generator"):
        if key in data and not isinstance(data[key], str):
            raise NopekitError(f'{label}: "{key}" must be text, not {json.dumps(data[key])}')
    if str(data.get("generator") or "").strip():
        try:
            generator_parts(data["generator"])
        except NopekitError as exc:
            raise NopekitError(f"{label}: {exc}") from None


# --------------------------------------------------------------------------- #
# requirements/<id>.json — the person's words (SPEC decision 12)
# --------------------------------------------------------------------------- #
def _check_requirement(label: str, stem: str, data: dict) -> None:
    """The strict reader's requirement rules: the stem an id (`REQUIREMENT_ID`),
    `statement` the person's words as non-blank text, `source` text. `status`
    and `claims` are `FORBIDDEN_KEYS`', each naming its home. *Rejected:* a
    requirement with no words (a status over nothing anyone asked for)."""
    if not REQUIREMENT_ID.fullmatch(stem):
        raise NopekitError(
            f"{label}: a requirement's id is its file's stem, R and a number (R1, R2, …) — "
            f"rename the file (e.g. requirements/R1.json)")
    statement = data.get("statement")
    if not isinstance(statement, str) or not statement.strip():
        raise NopekitError(
            f'{label}: "statement" must be the person\'s words, as text — what they asked '
            f'for, e.g. "statement": "It holds a potted plant without sagging"')
    if "source" in data and not isinstance(data["source"], str):
        raise NopekitError(
            f'{label}: "source" must be text — where the words came from: "interview", or '
            f"an input id — not {json.dumps(data['source'])}")


# --------------------------------------------------------------------------- #
# groups/<id>.json — boards, zones and stations (SPEC decision 17)
# --------------------------------------------------------------------------- #
#: A group's id: its file's stem, the name of site/content/<id>.md, the argument
#: of `nopekit site stamp` and an anchor on the page. Lower case, so it never
#: equals a claim or requirement id; the milestone pattern, for the same
#: reasons (a shell need not quote it, and two ids never differ by case alone).
GROUP_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

#: The page owns these names: site/content/intro.md, next.md, story.md (the
#: marketing page's story, from the two pages: `page.PROSE_SUBJECTS`), and the
#: board of claims on no board. Refused for every kind, so `site stamp <id>` and
#: an anchor are never a guess. *Rejected:* reserving them for boards only (a
#: zone named `intro` would still take the prose file's name in `why`).
RESERVED_GROUP_IDS: dict[str, str] = {
    "intro": "the page's description (site/content/intro.md)",
    "next": "the page's next steps (site/content/next.md)",
    "story": "the marketing page's story (site/content/story.md)",
    "other": "the board for claims on no board",
}

#: What a group's members are, by kind: the words the strict reader and the
#: index say.
_GROUP_MEMBER_NOUN = {"board": "claim ids", "zone": "choice names",
                      "station": "derived-value names"}


def _check_group(label: str, stem: str, data: dict) -> None:
    """The strict reader's group rules (SPEC 17): the stem an id (`GROUP_ID`)
    and not one the page owns (`RESERVED_GROUP_IDS`); ``kind`` one of
    `models.GROUP_KINDS`; ``title`` non-blank text; ``line`` text; ``members``
    distinct names (claim ids on a board); ``order`` a whole number. A member
    that names no record is NOT refused here — it is read and named by the
    index (`group_problems`), as a milestone's missing claim is (P2.5b-D3): a
    renamed claim must not refuse every command. Whether a zone member is a
    choice, or a station member a derived value, needs the model; doctor and
    `site build` judge that, never the reader."""
    from .models import GROUP_KINDS            # the record's own tuple
    if not GROUP_ID.match(stem):
        raise NopekitError(
            f"{label}: a group's id is its file's stem and names site/content/<id>.md: "
            f"lower-case letters, digits, '.', '_' and '-', starting with a letter or digit, "
            f"at most 64 (e.g. groups/strength.json)")
    if stem in RESERVED_GROUP_IDS:
        raise NopekitError(f'{label}: "{stem}" is reserved: it is {RESERVED_GROUP_IDS[stem]}; '
                           f"name the group otherwise")
    kind = data.get("kind")
    if kind not in GROUP_KINDS:
        raise NopekitError(f'{label}: "kind" must be "board", "zone" or "station", not '
                           f"{json.dumps(kind)}")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise NopekitError(f'{label}: "title" must be text: the words the page shows for '
                           f"this {kind}")
    if "line" in data and not isinstance(data["line"], str):
        raise NopekitError(f'{label}: "line" must be text: one short sentence under the title')
    members = data.get("members", [])
    if not isinstance(members, list) or any(
            not isinstance(m, str) or not m.strip() or m != m.strip() or "/" in m
            or any(ch.isspace() for ch in m) for m in members):
        raise NopekitError(f'{label}: "members" must be a list of names (claim ids on a '
                           f"board, choice names in a zone, derived-value names on a station)")
    if kind == "board":
        from .claims import _PLAIN_ID          # a reader's rule, at read time: no cycle
        for m in members:
            if not _PLAIN_ID.fullmatch(m):
                raise NopekitError(f"{label}: a board's members are claim ids; {m!r} is not one")
    seen: set[str] = set()
    for m in members:
        if m in seen:
            raise NopekitError(f'{label}: "members" names {m!r} twice')
        seen.add(m)
    if "order" in data and (isinstance(data["order"], bool)
                            or not isinstance(data["order"], int)):
        raise NopekitError(f'{label}: "order" must be a whole number (groups of one kind sort '
                           f"by it, then by id), not {json.dumps(data['order'])}")


def groups_in_order(groups: Any, kind: str) -> list:
    """The groups of ``kind``, sorted by ``(order, natural id)`` — the one order
    the index, doctor, `why` and the page read."""
    return sorted((g for g in groups or () if getattr(g, "kind", "") == kind),
                  key=lambda g: (int(getattr(g, "order", 0) or 0), _natural(g.id)))


def group_problems(ledger: Ledger) -> list[str]:
    """What the records alone can say is wrong with the groups (SPEC 17), as
    sentences: a board member no claim file holds; a claim on two boards (the
    map draws it on the first, by `groups_in_order`); a name in two zones or on
    two stations; a name in a zone and on a station. Pure: the index
    (`build_index`) and doctor's `groups` row both ask this. Whether a zone
    member is a choice, or a station member a derived value, needs the model,
    so doctor and `site build` judge it, never this."""
    claim_ids = {c.id for c in ledger.claims}
    problems: list[str] = []
    boards = groups_in_order(ledger.groups, "board")
    for board in boards:
        for cid in board.members:
            if cid not in claim_ids:
                problems.append(f"groups/{board.id}.json: members names {cid!r}, which has no "
                                f"claims/{cid}.json")
    on: dict[str, list[str]] = {}
    for board in boards:
        for cid in board.members:
            on.setdefault(cid, []).append(board.id)
    for cid in sorted(on, key=_natural):
        found = on[cid]
        if len(found) > 1:
            files = ", ".join(f"groups/{b}.json" for b in found)
            problems.append(f"claims/{cid}.json: {cid} sits on {len(found)} boards ({files}): a "
                            f"claim sits on at most one board; the map puts it on {found[0]}")
    first_of: dict[str, tuple[str, str]] = {}
    for kind in ("zone", "station"):
        for group in groups_in_order(ledger.groups, kind):
            for name in group.members:
                held = first_of.get(name)
                if held is None:
                    first_of[name] = (kind, group.id)
                elif held[0] == kind:
                    problems.append(f"groups/{group.id}.json: {name!r} is also in "
                                    f"groups/{held[1]}.json: a value sits in at most one {kind}")
                else:
                    problems.append(f"groups/{held[1]}.json and groups/{group.id}.json: {name!r} "
                                    f"is in a zone and on a station: a zone holds choices, a "
                                    f"station derived values")
    return problems


# --------------------------------------------------------------------------- #
# decisions/<id>.json — typed rejections and return conditions (SPEC 14, §0.2)
# --------------------------------------------------------------------------- #
#: The keys a decision's rejection gained in phase 2 — refused on a param
#: record's (and the model's PARAMS) rejection, whose losers stay text.
REJECTION_KEYS: tuple[str, ...] = ("type", "by", "returns_if", "input")

#: The four members of a structured return condition, in the order a message
#: names them.
_CONDITION_MEMBERS: tuple[str, ...] = ("claim", "quantity", "comparator", "value")

#: A proposer's id (SPEC 22, 25): dotted like a gate id, lower-case — a pack
#: namespace and a name. *Rejected:* a pack-qualified `pack:proposer` form (the
#: dotted id already names the pack's namespace, as a gate id does).
PROPOSER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)+$")


def _plain_id(value: Any) -> bool:
    """Whether ``value`` could name a record file (``_check_id``'s rule), as a
    predicate: a pointer to a claim or an input."""
    return (isinstance(value, str) and bool(value.strip()) and value == value.strip()
            and not value.startswith(".") and not _BAD_ID.search(value))


def return_condition_problem(cond: Any) -> str:
    """Why ``cond`` (a ``returns_if`` as a file holds it) is no return
    condition, as the tail after ``.returns_if``-less text, or ``""`` — pure and
    public, so ``decide`` and phase 4's candidates refuse with the reader's
    words. ``{}`` and ``None`` read as absent. Two shapes, exactly one:
    ``{"claim", "quantity", "comparator", "value"}``, which `check` evaluates,
    or ``{"text": "..."}``, which it shows and never evaluates."""
    if cond is None:
        return ""
    if not isinstance(cond, dict):
        return ('.returns_if must be an object — {"claim", "quantity", "comparator", '
                '"value"}, or {"text": "..."}')
    if not cond:
        return ""
    if "text" in cond:
        others = [m for m in cond if m != "text"]
        if others:
            return (f'.returns_if holds "text" beside "{others[0]}" — a return condition is '
                    f'{{"claim", "quantity", "comparator", "value"}}, which check evaluates, '
                    f'or {{"text": "..."}}, which it shows and never evaluates')
        if not isinstance(cond["text"], str) or not cond["text"].strip():
            return (".returns_if.text is empty — say what would bring it back, or leave "
                    "returns_if out")
        return ""
    for member in _CONDITION_MEMBERS:
        if cond.get(member) is None:
            return (f'.returns_if has no "{member}" — a structured return condition names '
                    f"the claim, the quantity (margin, value or limit), the comparator (<, "
                    f"<=, > or >=) and the value")
    if not _plain_id(cond["claim"]):
        return f".returns_if.claim must be a claim id, not {json.dumps(cond['claim'])}"
    if cond["quantity"] not in RETURN_QUANTITIES:
        return (f'.returns_if.quantity "{cond["quantity"]}" is not one check reads — margin '
                f"(the claim's margin, a fraction of its limit), value (its value, in its "
                f"acceptance units) or limit (its acceptance limit)")
    if cond["comparator"] not in RETURN_COMPARATORS:
        return (f'.returns_if.comparator "{cond["comparator"]}" is not a return comparator '
                f"— one of <, <=, >, >= (an equality on a measured number never holds)")
    value = cond["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(
            float(value)):
        return f".returns_if.value must be a number, not {json.dumps(value, default=str)}"
    return ""


def rejection_problem(item: Any, stem: str = "<decision id>") -> str:
    """Why ``item`` (one entry of a decision's ``rejected``, as a file holds it)
    breaks the phase-2 rules, as the tail after ``rejected[i]``, or ``""`` —
    pure and public: the strict reader, ``decide`` and phase 4 share it. Keys it
    does not know are ``_check_keys``' to refuse. A legacy ``{value, why,
    evidence}`` entry reads untyped. A ``returns_if.claim`` or ``input`` that
    names no record is never refused here (R-10, the milestone precedent): it is
    an index problem and a ``doctor`` warning."""
    if not isinstance(item, dict):
        return ""
    kind = item.get("type", "")
    if "type" in item and kind not in REJECTION_TYPES:
        close = difflib.get_close_matches(str(kind), REJECTION_TYPES, n=1, cutoff=0.6)
        guess = f' (did you mean "{close[0]}"?)' if close else ""
        return (f'.type "{kind}" is not a rejection type{guess} — one of infeasible, '
                f"dominated, preferred_against, unevaluated")
    if "by" in item:
        if kind != "preferred_against":
            return (f'.by is for a preferred_against rejection, and this one is "{kind}" — '
                    f'"by" names the person whose preference it is')
        if not isinstance(item["by"], str) or not item["by"].strip():
            return ".by must name a person"
    elif kind == "preferred_against":
        return (f' is preferred_against and names no one — a preference is a person\'s: '
                f'name them in "by", and they record it with nopekit prefer {stem}')
    problem = return_condition_problem(item.get("returns_if"))
    if problem:
        return problem
    if "input" in item and not _plain_id(item["input"]):
        return (f".input must be an input id (the stem of a file in inputs/), not "
                f"{json.dumps(item['input'])}")
    return ""


def _check_rejections(label: str, stem: str, data: dict) -> None:
    """The strict reader's rules over a decision's ``rejected`` (SPEC 14): each
    entry's ``rejection_problem``, refused naming the file and the entry."""
    items = data.get("rejected") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return
    for i, item in enumerate(items):
        problem = rejection_problem(item, stem)
        if problem:
            raise NopekitError(f"{label}: rejected[{i}]{problem}")


def _check_param_rejections(label: str, data: dict) -> None:
    """A param record's losers stay text (SPEC 14): a typed key there is a
    decision's, named with where it goes — before ``_check_keys`` would call it
    merely unknown."""
    items = data.get("rejected")
    if not isinstance(items, list):
        return
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        for key in REJECTION_KEYS:
            if key in item:
                raise NopekitError(
                    f'{label}: "{key}" at rejected[{i}] belongs to a decision\'s rejection — '
                    f"type, by, returns_if and input are written with nopekit decide, in "
                    f"decisions/<id>.json; a param record's losers stay text")


# --------------------------------------------------------------------------- #
# exports/<milestone>.json — sealed, chained, append-only (P2.5b-D9)
# --------------------------------------------------------------------------- #
#: The keys an article a result or an export records may hold (P2.5b §5.2): a
#: superset of every key P2.5a wrote (`source`, `hash`, `built_from`,
#: `revision`, `dirty`), so nothing on disk is refused (R-10), plus an exported
#: article's own.
ARTICLE_KEYS: tuple[str, ...] = ("source", "hash", "built_from", "traced", "milestone",
                                 "when", "revision", "dirty")

#: The text-valued keys of an export entry.
_EXPORT_TEXT = ("milestone", "when", "who", "channel", "revision", "prev", "digest")


class ExportsFile(list):
    """``read_record(path, "exports")``: a milestone's export records, oldest
    first, carrying ``raw`` — each entry exactly as the file stores it (the
    writer re-seals nothing and appends to these)."""

    def __init__(self, items: Any = (), *, raw: list[dict] | None = None) -> None:
        super().__init__(items)
        self.raw: list[dict] = raw if raw is not None else []


def _seal_form_for(kind: str, stem: str, list_name: str, entry: dict) -> dict:
    """What a sealed entry of record ``kind`` is sealed over. ``results``:
    ``_seal_form``, byte for byte P2.5a's (C-1). ``exports``: the entry with the
    seal's schema, the record KIND and the MILESTONE — so an export entry copied
    into another milestone's file, or into a results file, never verifies (V-6).
    *Rejected:* one form for both (a results seal names a claim id, and an
    export entry pasted into ``results/<id>.json`` with the id put in would
    verify)."""
    if kind == "results":
        return _seal_form(stem, list_name, entry)
    if kind == "exports":
        # The file's milestone under a key no entry holds (`file`): an entry's
        # own `milestone` spread over it would put the copied entry's milestone
        # where the file's belongs (found by V-6's planted reader).
        return {"schema": SEAL_SCHEMA, "kind": "exports", "file": stem, "list": list_name,
                **{k: v for k, v in entry.items() if k not in ("digest", "file")}}
    if kind == "preferences":
        # Phase 2 (invariant 13): the exports form with its own kind, so an
        # entry copied from another decision's file, from `exports/` or from
        # `results/` never verifies here.
        return {"schema": SEAL_SCHEMA, "kind": "preferences", "file": stem, "list": list_name,
                **{k: v for k, v in entry.items() if k not in ("digest", "file")}}
    raise ValueError(f"not a sealed record kind: {kind!r}")


def _broken_export(label: str, where: str, what: str, stem: str, data: dict) -> None:
    """Refuse a broken `exports/<m>.json`, with the restore that works
    (`_export_restore_advice`). What slipped through (review of P2.5b, finding
    19): the advice was `git checkout -- <file>` — HEAD alone, which P2.5a-R1
    rejected for sealed files — so a committed tamper stayed refused after the
    checkout, and a file never committed was called "tracked"."""
    if _ADVISING:
        raise NopekitError(f"{label}: {where} — {what}")
    raise NopekitError(
        f"{label}: {where} — {what}. Every command refuses this file until it is restored: "
        f"{_export_restore_advice(stem, data)}")


def _export_restore_advice(stem: str, data: dict) -> str:
    """The restore a refused export record needs, and what it would drop: the
    newest commit whose version verifies (`_restore_source`, the walk
    `results/` takes), then each entry of the working file that version does
    not hold — an export whose record a restore removes, after which a pass on
    its article counts again only once an export records that article again
    (P2.5b-D15); a fail on it counts regardless (R-3)."""
    rel = f"exports/{stem}.json"
    how, source = _restore_source(stem, rel, kind="exports")
    if how == "head":
        fix = f"git checkout -- {rel}, then export again what it discards"
        holder = "the last commit"
    elif how == "broken":
        fix = (f"no commit among the last {_RESTORE_WALK} that changed {rel} holds a version "
               f"whose seals hold, so a checkout restores nothing — `git log -p -- {rel}` shows "
               f"each version: restore the newest that `nopekit export` wrote")
        holder = "git"
    elif how == "none":
        fix = (f"no commit holds {rel}, so nothing can verify it as it is — restore it from "
               f"where it was copied, or move it aside: the next `nopekit export {stem}` "
               f"starts its record again")
        holder = "git"
    else:
        fix = (f"the last commit holds {rel} broken too, so `git checkout -- {rel}` changes "
               f"nothing — the newest commit whose {rel} has its seals whole is {how[:12]}: git "
               f"checkout {how[:12]} -- {rel}")
        holder = f"commit {how[:12]}"
    held = {canonical_json(e) for e in ((source or {}).get("exports") or ())
            if isinstance(e, dict)}
    named: list[str] = []
    entries = data.get("exports") if isinstance(data.get("exports"), list) else []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or canonical_json(entry) in held:
            continue
        try:
            holds = seal(_seal_form_for("exports", stem, "exports", entry)) == entry.get("digest")
        except (TypeError, ValueError):
            holds = False
        article = entry.get("article") if isinstance(entry.get("article"), dict) else {}
        said = (f"exports[{i}], an export {_entry_words(entry)} of article "
                f"{printable(str(article.get('hash') or '')[:12]) or 'unnamed'}")
        named.append(said + (" — its seal does not hold, so what it said cannot be read back"
                             if not holds else ""))
    if not named:
        return fix
    return (f"{fix}. A restore drops each export {holder} does not hold: " + "; ".join(named)
            + f" — a pass recorded on such an article counts again once `nopekit export "
              f"{stem}` records it again; a fail on it counts regardless")


def _export_milestone_problem(item: dict, stem: str) -> str:
    """Why an export entry is not this file's milestone's, or ``""``: its own
    ``milestone`` must be the file's. One of two guards against an entry copied
    to another milestone's file; the other is the seal, which names the
    milestone (``_seal_form_for``) — each holds without the other (V-6)."""
    if item.get("milestone") != stem:
        return f"is an export of {json.dumps(item.get('milestone'))}, not {stem}"
    return ""


def _parse_exports(label: str, stem: str, data: dict) -> ExportsFile:
    """The strict reader for ``exports/<milestone>.json`` (P2.5b-D9):
    ``{"exports": [...]}``, each entry's keys closed (``ExportRecord``'s, with a
    suggestion), its milestone the file's, its article's keys ``ARTICLE_KEYS``,
    and the chain verified — every entry sealed (`_seal_form_for`), each linked
    to the one before. A broken seal or link refuses the file on every command,
    naming it, the entry and the restore."""
    if not MILESTONE_NAME.match(stem):
        raise NopekitError(f"{label}: an export record is named for its milestone, and "
                            f"{stem!r} is no milestone's name")
    for key in data:
        if key in FORBIDDEN_KEYS["*"]:
            _refuse_anywhere(data, label, "", "")
        if key != "exports":
            close = difflib.get_close_matches(key, ["exports"], n=1, cutoff=0.6)
            raise NopekitError(
                f'{label}: unknown key "{key}"' + (f' (did you mean "{close[0]}"?)' if close
                                                    else "")
                + ' — an export record is {"exports": [...]}, oldest first')
    entries = data.get("exports")
    if not isinstance(entries, list):
        raise NopekitError(f'{label}: expected {{"exports": [...]}} — "exports" must be a list')
    prev = ""
    for i, item in enumerate(entries):
        where = _join("exports", i)
        if not isinstance(item, dict):
            raise NopekitError(f"{label}: {where} must be an object")
        _check_keys(item, ExportRecord, label, where)
        for key in _EXPORT_TEXT:
            if key in item and not isinstance(item[key], str):
                raise NopekitError(f"{label}: {where}.{key} must be text, not "
                                    f"{json.dumps(item[key])}")
        problem = _export_milestone_problem(item, stem)
        if problem:
            raise NopekitError(f"{label}: {where} {problem}")
        for key, kind in (("requires", list), ("claims", dict), ("reran", list),
                          ("counted", dict), ("article", dict), ("package", dict)):
            if key in item and not isinstance(item[key], kind):
                raise NopekitError(f"{label}: {where}.{key} must be a "
                                    f"{'list' if kind is list else 'object'}")
        unknown = [key for key in (item.get("article") or {}) if key not in ARTICLE_KEYS]
        if unknown:
            raise NopekitError(f'{label}: {where}.article has unknown key "{unknown[0]}"')
        proceed = item.get("proceed")
        if proceed is not None and not (isinstance(proceed, dict)
                                        and isinstance(proceed.get("claims", []), list)
                                        and isinstance(proceed.get("why", ""), str)):
            raise NopekitError(f"{label}: {where}.proceed must be null or "
                                f'{{"claims": [...], "why": "..."}}')
        if "digest" not in item:
            _broken_export(label, where, "an entry with no seal — only `nopekit export` "
                                         "writes this file, and it seals what it writes",
                           stem, data)
        if item.get("prev", None) != prev:
            _broken_export(label, where, "its link to the entry before it does not hold — an "
                                         "entry before it was removed, edited, reordered or "
                                         "inserted", stem, data)
        if seal(_seal_form_for("exports", stem, "exports", item)) != item.get("digest"):
            _broken_export(label, where, "its seal does not match what it says — it was "
                                         "edited after it was recorded, or copied here from "
                                         "another file", stem, data)
        prev = item["digest"]
    return ExportsFile([ExportRecord.from_dict(item) for item in entries],
                       raw=[dict(item) for item in entries])


# --------------------------------------------------------------------------- #
# preferences/<decision id>.json — sealed, chained, append-only (SPEC 14, inv. 13)
# --------------------------------------------------------------------------- #
#: The text-valued keys of a preference entry.
_PREFERENCE_TEXT = ("decision", "value", "name", "rejection_digest", "who", "when",
                    "channel", "prev", "digest")


class PreferencesFile(list):
    """``read_record(path, "preferences")``: a decision's recorded preferences,
    oldest first, carrying ``raw`` — each entry exactly as the file stores it
    (the writer re-seals nothing and appends to these)."""

    def __init__(self, items: Any = (), *, raw: list[dict] | None = None) -> None:
        super().__init__(items)
        self.raw: list[dict] = raw if raw is not None else []


def _broken_preferences(label: str, where: str, what: str, stem: str, data: dict) -> None:
    """Refuse a broken ``preferences/<id>.json``, with the restore that works
    (``_preference_restore_advice``) — ``_broken_export``'s twin."""
    if _ADVISING:
        raise NopekitError(f"{label}: {where} — {what}")
    raise NopekitError(
        f"{label}: {where} — {what}. Every command refuses this file until it is restored: "
        f"{_preference_restore_advice(stem, data)}")


def _preference_restore_advice(stem: str, data: dict) -> str:
    """The restore a refused preference file needs — the newest commit whose
    version verifies (``_restore_source``, the walk ``results/`` and
    ``exports/`` take) — and each entry of the working file that version does
    not hold, named with the command its person runs again in their own shell."""
    rel = f"preferences/{stem}.json"
    how, source = _restore_source(stem, rel, kind="preferences")
    if how == "head":
        fix = f"git checkout -- {rel}"
        holder = "the last commit"
    elif how == "broken":
        fix = (f"no commit among the last {_RESTORE_WALK} that changed {rel} holds a version "
               f"whose seals hold, so a checkout restores nothing — `git log -p -- {rel}` shows "
               f"each version: restore the newest that `nopekit prefer` wrote")
        holder = "git"
    elif how == "none":
        fix = (f"no commit holds {rel}, so nothing can verify it as it is — restore it from "
               f"where it was copied, or move it aside: each person records their "
               f"preference again")
        holder = "git"
    else:
        fix = (f"the last commit holds {rel} broken too, so `git checkout -- {rel}` changes "
               f"nothing — the newest commit whose {rel} has its seals whole is {how[:12]}: git "
               f"checkout {how[:12]} -- {rel}")
        holder = f"commit {how[:12]}"
    held = {canonical_json(e) for e in ((source or {}).get("preferences") or ())
            if isinstance(e, dict)}
    named: list[str] = []
    entries = data.get("preferences") if isinstance(data.get("preferences"), list) else []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or canonical_json(entry) in held:
            continue
        name = printable(str(entry.get("name") or "") or "someone")
        value = printable(str(entry.get("value") or ""))
        when = printable(str(entry.get("when") or "on an unknown date"))
        named.append(f"preferences[{i}], {name}'s preference against {value!r} recorded "
                     f"{when} — they record it again in their own shell: nopekit prefer "
                     f"{stem} --value {shlex.quote(value)}")
    if not named:
        return fix
    return f"{fix}. A restore drops each preference {holder} does not hold: " + "; ".join(named)


def _parse_preferences(label: str, stem: str, data: dict) -> PreferencesFile:
    """The strict reader for ``preferences/<decision id>.json`` (invariant 13):
    ``{"preferences": [...]}``, each entry's keys closed (``PreferenceRecord``'s,
    with a suggestion), its text keys text, its channel a channel, its decision
    the file's, and the chain verified — every entry sealed
    (``_seal_form_for``), each linked to the one before. A broken seal or link
    refuses the file on every command, naming it, the entry and the restore.
    ``_parse_exports``' twin, not a refactor of it: its strings are pinned."""
    _check_id(stem, label)
    for key in data:
        if key in FORBIDDEN_KEYS["*"]:
            _refuse_anywhere(data, label, "", "")
        if key != "preferences":
            close = difflib.get_close_matches(key, ["preferences"], n=1, cutoff=0.6)
            raise NopekitError(
                f'{label}: unknown key "{key}"' + (f' (did you mean "{close[0]}"?)' if close
                                                    else "")
                + ' — a preference file is {"preferences": [...]}, oldest first')
    entries = data.get("preferences")
    if not isinstance(entries, list):
        raise NopekitError(f'{label}: expected {{"preferences": [...]}} — "preferences" must '
                            f"be a list")
    prev = ""
    for i, item in enumerate(entries):
        where = _join("preferences", i)
        if not isinstance(item, dict):
            raise NopekitError(f"{label}: {where} must be an object")
        _check_keys(item, PreferenceRecord, label, where)
        for key in _PREFERENCE_TEXT:
            if key in item and not isinstance(item[key], str):
                raise NopekitError(f"{label}: {where}.{key} must be text, not "
                                    f"{json.dumps(item[key])}")
        if "channel" in item and not _CHANNEL.match(item["channel"]):
            raise NopekitError(
                f'{label}: {where}.channel "{item["channel"]}" is not a channel — '
                f"interactive, non-interactive or agent-session <id>")
        if item.get("decision") != stem:
            raise NopekitError(f"{label}: {where} is a preference on "
                                f"{json.dumps(item.get('decision'))}, not {stem}")
        if "digest" not in item:
            _broken_preferences(label, where, "an entry with no seal — only `nopekit prefer` "
                                              "writes this file, and it seals what it writes",
                                stem, data)
        if item.get("prev", None) != prev:
            _broken_preferences(label, where, "its link to the entry before it does not hold "
                                              "— an entry before it was removed, edited, "
                                              "reordered or inserted", stem, data)
        if seal(_seal_form_for("preferences", stem, "preferences", item)) != item.get("digest"):
            _broken_preferences(label, where, "its seal does not match what it says — it was "
                                              "edited after it was recorded, or copied here "
                                              "from another file", stem, data)
        prev = item["digest"]
    return PreferencesFile([PreferenceRecord.from_dict(item) for item in entries],
                           raw=[dict(item) for item in entries])


# --------------------------------------------------------------------------- #
# results/<id>.json — two sealed, chained, append-only lists (P2.5a-D6, D7)
# --------------------------------------------------------------------------- #
#: The two lists a results file holds, in file order: physical results, and the
#: owners' and authorities' attributions. `attributions` is absent when empty,
#: so every file written before P2.5a is byte-identical (D6). *Rejected:* one
#: list with a kind discriminator (a reader not taught the discriminator reads
#: an attribution as a result — `_counting_result` reads every entry as
#: passed-or-not); a file of their own (a second channel-written path for P3's
#: permission rule).
RESULTS_LISTS: tuple[str, ...] = ("results", "attributions")

#: The seal's schema: part of every sealed form, so a change to what a seal
#: covers is a new number, never a silent re-reading of an old seal.
SEAL_SCHEMA = 1

#: An attribution's roles (`AttributionRecord.role`).
ROLES: tuple[str, ...] = ("owner", "authority")

#: The closed keys of one `contradicts` item (P2.5a-D14): what a contradiction
#: names — the evaluator, its code digest and read-set hash, the value it gave,
#: its units, and whether its pass lay inside its operating context.
CONTRADICTS_KEYS: tuple[str, ...] = ("gate", "code", "rho", "value", "units", "inside")

#: What a `channel` may hold (`cli._channel`): a person's own shell, a pipe or a
#: script, or an agent session with its id; "" is a legacy entry.
_CHANNEL = re.compile(r"^(?:|interactive|non-interactive|agent-session \S+)$")

#: The text-valued keys of each list's entries: a non-string there is refused.
_TEXT_KEYS = {"results": ("when", "who", "detail", "channel", "authority", "units",
                          "claim_digest", "rho", "contradiction_check", "prev", "digest"),
              "attributions": ("role", "name", "reason", "claim_digest", "who", "when",
                               "channel", "prev", "digest")}


class ResultsFile(list):
    """``read_record(path, "results")``: a claim's physical results, oldest
    first — a list, so every reader that took one before P2.5a reads it as
    before — carrying ``attributions`` (every verified ``AttributionRecord``,
    oldest first) and ``raw`` (each list's entries exactly as the file stores
    them: the writer re-seals nothing, and appends to these)."""

    def __init__(self, items: Any = (), *, attributions: Any = (),
                 raw: dict[str, list[dict]] | None = None) -> None:
        super().__init__(items)
        self.attributions: list[AttributionRecord] = list(attributions)
        self.raw: dict[str, list[dict]] = raw if raw is not None else {
            "results": [], "attributions": []}


def _holds_sealed(found: Any) -> bool:
    raw = getattr(found, "raw", None) or {}
    return bool(raw.get("attributions")) or any("digest" in entry
                                                  for entry in raw.get("results") or ())


def _seal_form(claim_id: str, list_name: str, entry: dict) -> dict:
    """What a sealed entry's digest is taken over: the entry's stored keys but
    its digest, with the seal's schema, the CLAIM ID and the LIST NAME — so an
    entry copied into another claim's file, or from one list to the other, does
    not verify there (critique of the invariants-first design: without the id,
    a pass copied from C5's file into C1's read as C1's)."""
    return {"schema": SEAL_SCHEMA, "claim_id": claim_id, "list": list_name,
            **{key: value for key, value in entry.items() if key != "digest"}}


def _virtual_digest(claim_id: str, list_name: str, entry: dict, prev: str) -> str:
    """A legacy (unsealed) entry's place in the chain: the seal of its stored
    form and the previous link. The first sealed entry's ``prev`` is the last of
    these, so it covers the WHOLE legacy prefix — an edit to any legacy entry
    before a sealed one breaks the chain (D6). *Rejected:* chaining from the
    last legacy entry only (a fail flipped to a pass earlier in the prefix
    would move Failing to Pending build unseen)."""
    return seal({"schema": SEAL_SCHEMA, "claim_id": claim_id, "list": list_name,
                 "legacy": entry, "prev": prev})


def _chain_tip(claim_id: str, list_name: str, entries: list[dict]) -> str:
    """The ``prev`` the next entry of ``entries`` must carry."""
    prev = ""
    for entry in entries:
        prev = entry["digest"] if "digest" in entry else _virtual_digest(
            claim_id, list_name, entry, prev)
    return prev


def _verify_chain(label: str, entries: list[dict], claim_id: str, list_name: str,
                  data: dict) -> None:
    """Refuse ``entries`` unless every sealed entry's seal and link hold, no
    unsealed entry follows a sealed one, and (for ``attributions``) every entry
    is sealed — naming the file, the list, the entry and the fix (D7). Tail
    truncation is not detectable by a chain; git is (the file is tracked)."""
    prev = ""
    sealed = False
    for i, entry in enumerate(entries):
        where = f"{list_name}[{i}]"
        if "digest" not in entry:
            if list_name == "attributions":
                _broken(label, where, "an attribution with no seal — an owner or an "
                        "authority is recorded only by `nopekit claim physical "
                        f"{claim_id} assume`, typed in their own shell", claim_id, data)
            if sealed:
                _broken(label, where, "an entry with no seal after a sealed one — only "
                        "`nopekit claim physical` appends to this file, and it seals what "
                        "it writes", claim_id, data)
            if entry.get("channel") or entry.get("prev"):
                _broken(label, where, "an entry that names a channel but carries no seal",
                        claim_id, data)
            prev = _virtual_digest(claim_id, list_name, entry, prev)
            continue
        sealed = True
        if entry.get("prev", None) != prev:
            _broken(label, where, "its link to the entry before it does not hold — an "
                    "entry before it was removed, edited, reordered or inserted",
                    claim_id, data)
        if seal(_seal_form(claim_id, list_name, entry)) != entry.get("digest"):
            _broken(label, where, "its seal does not match what it says — it was edited "
                    "after it was recorded, or copied here from another file or list",
                    claim_id, data)
        prev = entry["digest"]


def _entry_words(entry: dict) -> str:
    """`recorded <when> by <who> ("<detail>")` — every value as one printable
    line (`util.printable`): a refusal prints what the file says, and the file
    is exactly what nobody can vouch for."""
    when = printable(entry.get("when") or "on an unknown date")
    who = printable(entry.get("who") or "nobody named")
    detail = printable(entry.get("detail") or "")
    return f"recorded {when} by {who}" + (f' ("{detail}")' if detail else "")


def _again(claim_id: str, entry: dict) -> str:
    """The command that records a sealed fail again after a restore, with every
    value the seal vouches for: its measured value, its evidence, its authority
    and its detail. What slipped through (review of P2.5a): the advice carried
    the detail alone, taken from the TAMPERED copy, so following it re-sealed
    the edited text and dropped `--measured`, and a contradiction's row lost
    its number."""
    argv = ["nopekit", "claim", "physical", claim_id, "fail"]
    measured = entry.get("measured")
    if (isinstance(measured, (int, float)) and not isinstance(measured, bool)
            and math.isfinite(measured)):
        argv += ["--measured", repr(float(measured))]
    for path in entry.get("evidence") or ():
        argv += ["--evidence", printable(path)]
    if str(entry.get("authority") or "").strip():
        argv += ["--authority", printable(entry["authority"])]
    argv += ["--detail", printable(entry.get("detail") or "...")]
    return " ".join(shlex.quote(arg) for arg in argv)


#: How many commits that changed a results file `_restore_advice` walks back,
#: newest first, for a version the strict reader verifies (review of P2.5a). Why
#: 50: a results file changes once per result or attribution recorded — a
#: handful per article — so fifty commits is months of recording on one claim;
#: past them the advice names `git log -p` instead of walking on. It runs only
#: on a refusal, one `git show` a step. *Rejected:* HEAD alone (what slipped
#: through: a COMMITTED hand edit left HEAD holding the same broken bytes, and
#: the advice was a checkout that changed nothing, refused again on every
#: command); the whole history (a long-lived claim's refusal would cost one git
#: call per commit on every command until it is fixed).
_RESTORE_WALK = 50

#: Set while `_restore_advice` reads a commit's version through the strict
#: reader: that version's own refusal is a yes or a no, never advice of its own
#: (a refusal inside the advice would walk git again, once per broken commit).
_ADVISING: list[bool] = []


def _commit_version(root: str, rel: str, claim_id: str, rev: str = "HEAD", *,
                    kind: str = "results") -> tuple[bool, dict | None]:
    """``(held, data)`` for ``rel`` at commit ``rev``: ``held`` — the commit
    holds the file; ``data`` — its content when the strict reader verifies it
    (every seal and link), else ``None``. ``kind``: ``results``, ``exports``
    (the stem is then the milestone's name) or ``preferences`` (the decision's
    id)."""
    raw = vcs.show(root, rel, rev)
    if raw is None:
        return False, None
    _ADVISING.append(True)
    try:
        _parse_record(rel, kind, claim_id, raw)
        data = json.loads(raw.decode("utf-8"))
    except (NopekitError, UnicodeDecodeError, ValueError):
        return True, None
    finally:
        _ADVISING.pop()
    return True, data if isinstance(data, dict) else None


def _restore_source(claim_id: str, rel: str, *, kind: str = "results"
                    ) -> tuple[str, dict | None]:
    """What a restore brings back: ``("head", data)`` when the last commit's
    version verifies; ``("<sha>", data)`` for the newest commit whose version
    does when HEAD's does not, or no longer holds the file; ``("broken", None)``
    when git holds versions and none in the walk verifies; ``("none", None)``
    when git holds none — no repository, or never committed."""
    root = _CURRENT_ROOT[-1] if _CURRENT_ROOT else None
    if root is None:
        return "none", None
    held, data = _commit_version(root, rel, claim_id, kind=kind)
    if data is not None:
        return "head", data
    walked = vcs.history(root, rel, _RESTORE_WALK)
    for sha in walked:
        older_held, older = _commit_version(root, rel, claim_id, sha, kind=kind)
        held = held or older_held
        if older is not None:
            return sha, older
    return ("broken" if held else "none"), None


def _seal_holds(claim_id: str, list_name: str, entry: dict) -> bool | None:
    """Whether a sealed entry's seal holds; ``None`` for an unsealed (legacy) one."""
    if "digest" not in entry:
        return None
    try:
        return seal(_seal_form(claim_id, list_name, entry)) == entry.get("digest")
    except (TypeError, ValueError):
        return False


def _chain_digests(claim_id: str, list_name: str, entries: list) -> set[str]:
    """Every link value ``entries`` can be followed by: each sealed entry's
    digest and each legacy entry's virtual digest, in their order."""
    out: set[str] = set()
    prev = ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        prev = str(entry.get("digest") or "") if "digest" in entry else _virtual_digest(
            claim_id, list_name, entry, prev)
        out.add(prev)
    return out


def _discarded(claim_id: str, data: dict, source: dict | None, holder: str) -> list[str]:
    """What a restore to ``source`` throws away of ``data``, in words: each
    entry ``source`` does not hold — WHATEVER its `passed` says (review of
    P2.5a: a fail flipped to a pass was left out, read as a pass, and the
    checkout the advice printed erased the fail with nothing said) — a sealed
    fail with the command that records it again, an entry whose seal does not
    hold as unverifiable, and an entry removed from the file that the source
    does not hold either."""
    held = {name: {canonical_json(e) for e in ((source or {}).get(name) or ())
                   if isinstance(e, dict)} for name in RESULTS_LISTS}
    named: list[str] = []
    passes, people, gone = 0, 0, ""
    for name in RESULTS_LISTS:
        entries = [e for e in (data.get(name) or ()) if isinstance(e, dict)] \
            if isinstance(data.get(name), list) else []
        links = {""} | _chain_digests(claim_id, name, entries) | _chain_digests(
            claim_id, name, list((source or {}).get(name) or ()))
        for i, entry in enumerate(entries):
            where = f"{name}[{i}]"
            holds = _seal_holds(claim_id, name, entry)
            if holds and not gone and str(entry.get("prev") or "") not in links:
                gone = (f"The entries before {where} are not as they were recorded — one "
                        f"was removed, or an unsealed one edited — and {holder} does not "
                        f"hold what it said: it cannot be read back, and if it was a fail, "
                        f"the person who recorded it records it again")
            if canonical_json(entry) in held[name]:
                continue
            if holds is False:
                reads = ("an attribution" if name == "attributions" else
                         "a pass" if entry.get("passed") is True else "a fail")
                named.append(f"{where}, whose seal does not hold — it reads as {reads} now, "
                             f"and what it said when it was recorded cannot be read back: if "
                             f"it was a fail, the person who recorded it records it again")
            elif name == "attributions":
                people += 1
            elif entry.get("passed") is True:
                passes += 1
            else:
                named.append(f"{where}, a fail {_entry_words(entry)} — record it again "
                             f"after the restore: {_again(claim_id, entry)}")
    out = [f"A restore discards each entry {holder} does not hold: " + "; ".join(named)] \
        if named else []
    if passes:
        out.append(f"It also discards {passes} pass(es) {holder} does not hold, which the "
                   f"person who tested each records again in their own shell")
    if people:
        out.append(f"It also discards {people} owner or authority attribution(s), which "
                   f"each records again in their own shell: nopekit claim physical "
                   f"{claim_id} assume")
    if gone:
        out.append(gone)
    return out


def _restore_advice(label: str, claim_id: str, data: dict) -> str:
    """The fix a refused results file needs, and everything that fix would
    discard (critique 6 of the P2.5a design: "git checkout" alone undid an
    uncommitted fail, and the claim read Checked again with nothing saying so).

    The version to restore is the last commit's when it verifies, else the
    newest commit's that does (``_restore_source``: a committed hand edit makes
    HEAD's checkout a no-op). Against it, every entry of the working file it
    does not hold is named — an entry is untrusted once any seal or link of the
    file is broken, whatever its `passed` says, so a flipped fail is named as
    unverifiable rather than skipped as a pass; a sealed fail comes with the
    command that records it again, carrying what the seal vouches for."""
    rel = f"results/{claim_id}.json"
    how, source = _restore_source(claim_id, rel)
    if how == "head":
        fix = f"git checkout -- {rel}, then record again what it discards"
        holder = "the last commit"
    elif how == "broken":
        fix = (f"no commit among the last {_RESTORE_WALK} that changed {rel} holds a version "
               f"whose seals hold, so a checkout restores nothing — `git log -p -- {rel}` shows "
               f"each version: restore the newest that `nopekit claim physical` wrote, or "
               f"the file from where it was copied")
        holder = "git"
    elif how == "none":
        fix = (f"restore {rel} from where it was copied, or from git if it was ever "
               f"committed — nothing can verify it as it is")
        holder = "git"
    else:
        fix = (f"the last commit holds {rel} broken too, so `git checkout -- {rel}` changes "
               f"nothing — the newest commit whose {rel} has its seals whole is {how[:12]}: git "
               f"checkout {how[:12]} -- {rel}")
        holder = f"commit {how[:12]}"
    return ". ".join([fix, *_discarded(claim_id, data, source, holder)])


#: The project root a results file is being read under, for `_restore_advice`
#: (`read_record` pushes it; a parse with no file — the migration's plan — has
#: none, and the advice then says nothing git holds).
_CURRENT_ROOT: list[str] = []


def _broken(label: str, where: str, what: str, claim_id: str, data: dict) -> None:
    if _ADVISING:
        raise NopekitError(f"{label}: {where} — {what}")
    raise NopekitError(
        f"{label}: {where} — {what}. Every command refuses this file until it is "
        f"restored: {_restore_advice(label, claim_id, data)}")


def _refuse_entry_values(label: str, list_name: str, where: str, item: dict) -> None:
    for key in _TEXT_KEYS[list_name]:
        if key in item and not isinstance(item[key], str):
            raise NopekitError(f"{label}: {where}.{key} must be text, not "
                                f"{json.dumps(item[key])}")
    if "channel" in item and not _CHANNEL.match(item["channel"]):
        raise NopekitError(
            f'{label}: {where}.channel "{item["channel"]}" is not a channel — interactive, '
            f"non-interactive or agent-session <id>")
    if list_name == "attributions":
        if item.get("role") not in ROLES:
            raise NopekitError(f"{label}: {where}.role must be one of {', '.join(ROLES)}, "
                                f"not {json.dumps(item.get('role'))}")
        if not str(item.get("name") or "").strip():
            raise NopekitError(f"{label}: {where}.name is empty — an attribution names who")
        return
    if not isinstance(item.get("passed"), bool):
        raise NopekitError(
            f"{label}: {where}.passed must be true or false — a result nobody wrote as a "
            f"bool is not a pass")
    measured = item.get("measured")
    if measured is not None and (isinstance(measured, bool)
                                 or not isinstance(measured, (int, float))):
        raise NopekitError(f"{label}: {where}.measured must be a number or null")
    for key, kind in (("evidence", list), ("contradicts", list), ("article", dict),
                      ("evidence_sha256", dict)):
        if key in item and not isinstance(item[key], kind):
            raise NopekitError(f"{label}: {where}.{key} must be a "
                                f"{'list' if kind is list else 'object'}")
    unknown = [key for key in (item.get("article") or {}) if key not in ARTICLE_KEYS]
    if unknown:
        raise NopekitError(f'{label}: {where}.article has unknown key "{unknown[0]}" — an '
                            f"article holds {', '.join(ARTICLE_KEYS)}")
    for j, contra in enumerate(item.get("contradicts") or ()):
        if not isinstance(contra, dict):
            raise NopekitError(f"{label}: {where}.contradicts[{j}] must be an object")
        unknown = [key for key in contra if key not in CONTRADICTS_KEYS]
        if unknown:
            raise NopekitError(
                f'{label}: {where}.contradicts[{j}] has unknown key "{unknown[0]}" — a '
                f"contradiction names {', '.join(CONTRADICTS_KEYS)} and nothing else")


def _parse_results(label: str, stem: str, data: dict) -> ResultsFile:
    """The strict reader for ``results/<id>.json`` (``_parse_record``'s branch):
    ``{"results": [...], "attributions": [...]}``, each entry's keys closed
    (``PhysicalResult``'s, ``AttributionRecord``'s, with a suggestion), each
    chain verified (``_verify_chain``)."""
    for key in data:
        if key in FORBIDDEN_KEYS["*"]:
            _refuse_anywhere(data, label, "", "")
        if key not in RESULTS_LISTS:
            close = difflib.get_close_matches(key, RESULTS_LISTS, n=1, cutoff=0.6)
            raise NopekitError(
                f'{label}: unknown key "{key}"'
                + (f' (did you mean "{close[0]}"?)' if close else "")
                + ' — a results file is {"results": [...], "attributions": [...]}, oldest '
                  'first')
    items = data.get("results")
    if not isinstance(items, list):
        raise NopekitError(f'{label}: expected {{"results": [...]}} — "results" must '
                            f"be a list of physical results")
    attributions = data.get("attributions", [])
    if not isinstance(attributions, list):
        raise NopekitError(f'{label}: "attributions" must be a list')
    for name, entries, cls in (("results", items, PhysicalResult),
                               ("attributions", attributions, AttributionRecord)):
        for i, item in enumerate(entries):
            where = _join(name, i)
            if not isinstance(item, dict):
                raise NopekitError(f"{label}: {where} must be an object")
            _check_keys(item, cls, label, where)
            _refuse_entry_values(label, name, where, item)
    for name, entries in (("results", items), ("attributions", attributions)):
        _verify_chain(label, entries, stem, name, data)
    return ResultsFile([PhysicalResult.from_dict(item) for item in items],
                       attributions=[AttributionRecord.from_dict(item)
                                     for item in attributions],
                       raw={"results": [dict(item) for item in items],
                            "attributions": [dict(item) for item in attributions]})


def append_signed(root: str, claim_id: str, list_name: str, entry: dict) -> dict:
    """``append_sealed(root, "results", claim_id, list_name, entry)`` — P2.5a's
    name for the one sealed writer, kept for its callers; byte for byte what it
    wrote (C-1 of the P2.5b design)."""
    return append_sealed(root, "results", claim_id, list_name, entry)


def append_sealed(root: str, kind: str, stem: str, list_name: str, entry: dict) -> dict:
    """Append ``entry`` to ``<kind>/<stem>.json``'s ``list_name``, sealed and
    chained; return it as stored. THE one writer of a sealed entry, with three
    callers under the CLI's lock: ``claim physical`` (``results``, P2.5a-D6),
    ``export`` (``exports``, P2.5b-D9) and ``prefer`` (``preferences``, SPEC 14,
    invariant 13). Generalised by record kind in P2.5b: the seal form names the
    kind (``_seal_form_for``), and the results form is unmoved; ``exports`` and
    ``preferences`` share one list writer (``_append_list``).

    It re-reads the file's stored entries (the strict reader verifies every seal
    and link — a broken file is refused, never appended to), sets ``prev`` to
    the chain's tip and ``digest`` to the seal (``_seal_form``), and writes the
    file with every earlier entry exactly as it was stored: never re-encoded
    through the dataclass, whose defaults would change the keys a seal covers.
    The bytes it writes are read back through the strict reader before they
    are written, so it never writes a file its own reader refuses.

    What a seal does NOT stop (D-13's stated limit; SPINE_CONTRACT's limits): a
    process that recomputes a seal, calls this function in process, or opens a
    pty with the agent markers unset mints an entry indistinguishable from a
    person's. The seal catches drift and a helpful agent's shortcut — a hand
    edit of a recorded result, a fail flipped, an entry removed — and P3's
    permission rule on ``results/`` is the lock (W9)."""
    if kind == "exports":
        if list_name != "exports":
            raise ValueError(f"not an exports list: {list_name!r}")
        label = f"exports/{stem}.json"
        if not MILESTONE_NAME.match(stem):
            raise NopekitError(f"{label}: {stem!r} is no milestone's name")
        return _append_list(root, kind, stem, list_name, entry, label=label)
    if kind == "preferences":
        if list_name != "preferences":
            raise ValueError(f"not a preferences list: {list_name!r}")
        label = f"preferences/{stem}.json"
        _check_id(stem, label)
        return _append_list(root, kind, stem, list_name, entry, label=label)
    if kind != "results":
        raise ValueError(f"not a sealed record kind: {kind!r}")
    claim_id = stem
    if list_name not in RESULTS_LISTS:
        raise ValueError(f"not a results list: {list_name!r}")
    label = f"results/{claim_id}.json"
    _check_id(claim_id, label)
    directory = os.path.join(root, "results")
    _refuse_case_variant(directory, claim_id, label)
    path = os.path.join(directory, claim_id + ".json")
    if os.path.isfile(path):
        found = read_record(path, "results")
        raw = {name: [dict(item) for item in found.raw.get(name) or ()]
               for name in RESULTS_LISTS}
    else:
        raw = {name: [] for name in RESULTS_LISTS}
    chain = raw[list_name]
    stored = {key: value for key, value in entry.items() if key not in ("prev", "digest")}
    stored["prev"] = _chain_tip(claim_id, list_name, chain)
    stored["digest"] = seal(_seal_form(claim_id, list_name, stored))
    chain.append(stored)
    body: dict[str, Any] = {"results": raw["results"]}
    if raw["attributions"]:
        body["attributions"] = raw["attributions"]
    data = _dumps(body, label)
    _parse_record(label, "results", claim_id, data)
    atomic_write_text(path, data.decode("utf-8"))
    return stored


def _append_list(root: str, kind: str, stem: str, list_name: str, entry: dict, *,
                 label: str) -> dict:
    """``append_sealed``'s body for a file of ONE sealed list, ``{list_name:
    [...]}`` — ``exports`` and ``preferences``: the case variant refused, the
    chain re-read through the strict reader, the entry linked and sealed by its
    kind's form, the bytes read back through the strict reader before they are
    written. Extracted from the exports branch unchanged (phase 2)."""
    directory = os.path.join(root, kind)
    _refuse_case_variant(directory, stem, label)
    path = os.path.join(directory, stem + ".json")
    chain = ([dict(item) for item in read_record(path, kind).raw]
             if os.path.isfile(path) else [])
    stored = {key: value for key, value in entry.items() if key not in ("prev", "digest")}
    stored["prev"] = chain[-1]["digest"] if chain else ""
    stored["digest"] = seal(_seal_form_for(kind, stem, list_name, stored))
    chain.append(stored)
    data = _dumps({list_name: chain}, label)
    _parse_record(label, kind, stem, data)
    ensure_dir(directory)
    atomic_write_text(path, data.decode("utf-8"))
    return stored


def _label(path: str) -> str:
    """`claims/C1.json`: the record's name inside the project, which is what a
    person looks for — never a temp-dir path three screens wide."""
    full = os.path.abspath(path)
    return f"{os.path.basename(os.path.dirname(full))}/{os.path.basename(full)}"


def read_record(path: str, kind: str, *, model_entry: str = "") -> Any:
    """Read one record file STRICTLY; the record (for `results`, its list).

    Refused, each with a message naming the file, the key and — where there is
    one — the suggestion: an unknown key at any depth (`difflib`); a key written
    twice; NaN or ±Infinity; an empty file; anything but an object; an `id`
    (`name` for a param) that disagrees with the file's stem; a `FORBIDDEN_KEYS`
    key, naming the home that owns the fact (`model_entry` fills the model's
    name); `independence` anywhere; an input whose `path` names a record file
    (`_record_slot`). A top-level `inputs/*.json` that fails is most likely
    stray evidence, and the message says where evidence goes.

    `Record.from_dict` stays lenient; this is the reader for FILES a human edits,
    where a dropped key is a lost fact (S-40).
    """
    stem = os.path.basename(path)
    stem = stem[:-5] if stem.endswith(".json") else stem
    label = _label(path)
    try:
        raw = _read_bytes(path)
    except OSError as exc:
        raise NopekitError(f"{label}: cannot be read ({exc.strerror or exc})") from None
    if kind not in ("results", "exports", "preferences"):
        return _parse_record(label, kind, stem, raw, model_entry=model_entry)
    _CURRENT_ROOT.append(os.path.dirname(os.path.dirname(os.path.abspath(path))))
    try:
        return _parse_record(label, kind, stem, raw, model_entry=model_entry)
    finally:
        _CURRENT_ROOT.pop()


def _record_files(root: str, kind: str) -> list[tuple[str, str]]:
    """`(stem, path)` for every record file of `kind`, in natural order.

    A record file is a top-level `<stem>.json` that is not a dot-file (an
    editor's swap file, `atomic_write_text`'s temp file). `views/*.py` are
    viewgens and never records; `inputs/<bucket>/` holds evidence bytes. Two
    stems differing only in case are refused, naming both (see
    `_refuse_case_variant`)."""
    directory = os.path.join(root, kind)
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    except NotADirectoryError:
        raise NopekitError(f"{kind}: expected a directory of {kind} records, found a "
                            f"file") from None
    stems = [name[:-5] for name in names
             if name.endswith(".json") and not name.startswith(".")
             and os.path.isfile(os.path.join(directory, name))]
    seen: dict[str, str] = {}
    for stem in sorted(stems):
        key = stem.casefold()
        if key in seen:
            raise NopekitError(
                f"{kind}/{seen[key]}.json and {kind}/{stem}.json name ids that differ only "
                f"in case — they are one file on a case-insensitive filesystem; rename one")
        seen[key] = stem
    return [(stem, os.path.join(directory, stem + ".json"))
            for stem in sorted(stems, key=_natural)]


def _record_slot(path: str) -> str:
    """The record file a root-relative `path` lands on (`inputs/loads.json`), or
    "" when it lands on none: a top-level `<kind>/<stem>.json`, not a dot-file,
    in a record directory — `_record_files`' rule, so `load` reads whatever
    sits there as a record, whatever it was meant to be.

    The one question behind three refusals: a legacy input whose bytes sit
    there (`_plan_files`), an input record whose `path` names one
    (`_parse_record`), and `artifacts.ingest` recording a file in place there.
    Spellings a `path` arrives in are normalised first (`inputs\\x.json`,
    `./inputs/x.json`, `inputs/./x.json`); an absolute path names no slot —
    `ingest` records a file inside the project relative, and one outside it
    (`--no-copy`) is outside every record directory."""
    rel = (path or "").replace("\\", "/")
    if not rel or rel.startswith("/") or re.match(r"[A-Za-z]:", rel):
        return ""
    rel = posixpath.normpath(rel)
    kind, sep, name = rel.partition("/")
    if (sep and kind in RECORD_DIRS and "/" not in name and name.endswith(".json")
            and not name.startswith(".")):
        return rel
    return ""


def _input_size(root: str, path: str) -> int:
    """`InputArtifact.bytes`, computed from the file: its size now, 0 if absent."""
    if not path:
        return 0
    full = path if os.path.isabs(path) else os.path.join(root, *path.split("/"))
    try:
        return os.path.getsize(full) if os.path.isfile(full) else 0
    except OSError:
        return 0


def _counting_result(items: list[PhysicalResult]) -> PhysicalResult | None:
    """The one of a claim's results (oldest first) that counts: the LATEST FAIL
    when any result failed, otherwise the latest — R-3, a result never loses its
    power to fail. What slipped through (review of P2.1): the latest result
    counted, so a pass typed one second after a fail — `claim physical C5
    --pass` — read Checked and `check` exited 0 with the fail still in
    `results/C5.json`. No later pass outranks an earlier fail, and neither does
    any edit: the fail counts whatever the claim's kind (`claims.compose`, rung
    1). *Rejected:* the latest result (that slip); a fail only until a later
    pass names it (nothing records who may overrule a physical fail — that is
    the signing channel's, and article binding's, to decide); the first fail (a
    second fail is newer evidence of the same thing, and its detail is the one
    a reader wants)."""
    for item in reversed(items):
        if item.passed is not True:
            return item
    return items[-1] if items else None


def _assemble(root: str, meta: ProjectMeta, parsed: dict[str, list[tuple[str, Any]]]
              ) -> Ledger:
    """The in-memory Ledger from parsed records: each kind in natural id order,
    decisions newest first, each claim's `physical_result` the result that
    counts (`_counting_result`), each input's `bytes` measured, `verdicts` empty
    (they live in the verdict cache). One assembler for files on disk and for a
    migration's plan, so the two cannot disagree about what a record means."""
    ordered = {kind: [rec for _stem, rec in sorted(parsed.get(kind, []),
                                                    key=lambda pair: _natural(pair[0]))]
               for kind in RECORD_DIRS if kind not in ("exports", "preferences")}
    results = dict(parsed.get("results", []))
    claims = ordered["claims"]
    for claim in claims:
        found = results.get(claim.id)
        if found is None:
            # Never `or []`: a file holding only attributions is an EMPTY list of
            # results, and `or` would drop its attributions with it.
            found = ResultsFile()
        claim.physical_result = _counting_result(found)
        claim.results = tuple(found)
        # Only an attribution a person typed in their own shell counts, and the
        # strict reader has verified its seal (P2.5a-D11). Assembled HERE, so a
        # raw `store.load` reader sees the same owners as the judged view.
        claim.attributions = tuple(reversed([
            record for record in getattr(found, "attributions", ()) or ()
            if record.channel == "interactive"]))
    for artifact in ordered["inputs"]:
        artifact.bytes = _input_size(root, artifact.path)
    # Newest first, as `decisions.render_log` prints storage order and `add` used
    # to prepend. The legacy ledger's order was the only order; a directory has
    # none, so `when` gives it, then the id. Rejected: file-name order (a log
    # sorted by slug is in no order anyone reads).
    decisions = sorted(ordered["decisions"], key=lambda d: _natural(d.id))
    decisions.sort(key=lambda d: d.when or "", reverse=True)
    # Phase 2 (invariant 13): each decision's preferences as their people
    # recorded them — sealed (the strict reader verified every seal) and typed
    # in their own shell — newest first, as a claim's attributions are. A file
    # no decision holds is attached nowhere: the index names it.
    preferences = dict(parsed.get("preferences", []))
    for decision in decisions:
        decision.preferences = tuple(reversed([
            record for record in preferences.get(decision.id, ()) or ()
            if record.channel == "interactive"]))
    # A results file no claim file holds (review of P2.5a): its fails still
    # count — R-3 across every edit, a claim file renamed or deleted included —
    # so it is kept, as a claim with no statement, for the view to compose.
    held = {claim.id for claim in claims}
    removed = tuple(
        Claim(id=cid, statement=f"(no claims/{cid}.json holds this claim; "
                                f"results/{cid}.json does)",
              kind=ClaimKind.PHYSICAL, critical=True,
              physical_result=_counting_result(found), results=tuple(found),
              attributions=tuple(record for record in getattr(found, "attributions", ())
                                 or () if record.channel == "interactive"))
        for cid, found in sorted(results.items(), key=lambda pair: _natural(pair[0]))
        if cid not in held)
    # P2.5b: the milestones in natural order, and every export record flat —
    # each milestone's entries oldest first, milestones in natural order.
    exports = [record for _stem, found in sorted(parsed.get("exports", []),
                                                 key=lambda pair: _natural(pair[0]))
               for record in found]
    return Ledger(meta=meta, claims=claims, params=ordered["params"],
                  inputs=ordered["inputs"], needs=ordered["needs"], decisions=decisions,
                  verdicts=[], views=ordered["views"], removed=removed,
                  milestones=ordered["milestones"], exports=exports,
                  requirements=ordered["requirements"], groups=ordered["groups"])


# --------------------------------------------------------------------------- #
# project.json
# --------------------------------------------------------------------------- #
def _project_path(root: str) -> str:
    return os.path.join(nopekit_dir(root), PROJECT_NAME)


def _project_bytes(meta: ProjectMeta) -> bytes:
    """`{"schema": 2, ...every ProjectMeta field...}`. Every field, defaults too:
    it is one small file whose `model_entry` a human looks for, and an absent key
    there reads as a project with no model."""
    return _dumps({"schema": PROJECT_SCHEMA, **meta.to_dict()}, _PROJECT_REL)


def _parse_project(raw: bytes, label: str) -> ProjectMeta:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NopekitError(f"{label}: not UTF-8 text ({exc.reason})") from None
    if not text.strip():
        raise NopekitError(f"{label}: the file is empty — restore it from git")
    data = _loads_strict(text, label)
    _refuse_nonfinite(data, label)
    if not isinstance(data, dict):
        raise NopekitError(f"{label}: expected a JSON object, found {type(data).__name__}")
    if "schema" not in data:
        raise NopekitError(f'{label}: no "schema" — add "schema": {PROJECT_SCHEMA}')
    schema = data["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise NopekitError(f'{label}: "schema" must be an integer, not {schema!r}')
    if schema > PROJECT_SCHEMA:
        raise NopekitError(
            f"{label}: schema {schema} is newer than this nopekit reads (schema "
            f"{PROJECT_SCHEMA}) — upgrade nopekit; a layout read half-understood loses "
            f"whatever this version does not know")
    if schema != PROJECT_SCHEMA:
        raise NopekitError(f"{label}: schema {schema} is not a records layout this "
                            f"nopekit knows (it reads schema {PROJECT_SCHEMA})")
    body = {k: v for k, v in data.items() if k != "schema"}
    _check_keys(body, ProjectMeta, label)
    found = people_problem(body.get("people"), label)
    if found:
        raise NopekitError(found)
    if "score_bar" in body and body["score_bar"] is not None:
        sb = body["score_bar"]
        if isinstance(sb, bool) or not isinstance(sb, int) or not (0 <= sb <= 100):
            raise NopekitError(f'{label}: "score_bar" must be an integer 0..100, not {sb!r}')
    try:
        return ProjectMeta.from_dict(body)
    except (TypeError, ValueError) as exc:
        raise NopekitError(f"{label}: not a valid project file ({exc})") from None


def people_problem(people: Any, label: str) -> str | None:
    """What is wrong with project.json's ``people`` (architecture phase 6, SPEC
    §0.3), as one sentence, or None. Absent or ``null`` reads as ``[]``. Each
    entry is ``{"name", "email"}`` as git prints them: a name with ``<``, ``>``
    or a line break, or an email with whitespace, ``<`` or ``>``, could never
    equal what ``git var GIT_AUTHOR_IDENT`` says, so the person it means could
    never commit a round — refused here, where the file is, rather than read as
    a silent "not listed" on every turn. One entry per email, ignoring case
    (`rounds.listed` compares it so). Pure: `_parse_project` raises it."""
    if people is None:
        return None
    if not isinstance(people, list):
        return (f'{label}: "people" must be a list of {{"name": ..., "email": ...}} objects '
                f"— one per person a round may commit as")
    seen: dict[str, int] = {}
    for i, entry in enumerate(people):
        if not isinstance(entry, Mapping):
            return (f'{label}: "people" must be a list of {{"name": ..., "email": ...}} '
                    f"objects — one per person a round may commit as")
        for key in ("name", "email"):
            if key not in entry:
                return (f'{label}: people[{i}] has no "{key}" — each person is '
                        f'{{"name": ..., "email": ...}}, as git knows them')
        name, email = entry["name"], entry["email"]
        if not isinstance(name, str) or not name.strip() \
                or any(ch in name for ch in "<>\r\n"):
            return (f"{label}: people[{i}].name must be the name as `git config user.name` "
                    f'prints it — a non-empty string without "<", ">" or a line break')
        if not isinstance(email, str) or not email.strip() \
                or any(ch.isspace() or ch in "<>" for ch in email):
            return (f"{label}: people[{i}].email must be the address as `git config "
                    f'user.email` prints it — a non-empty string without spaces, "<" or ">"')
        folded = email.casefold()
        if folded in seen:
            return (f"{label}: people[{i}] repeats {email} (people[{seen[folded]}]) — one "
                    f"entry per person")
        seen[folded] = i
    return None


def read_project(root: str) -> ProjectMeta:
    """`.nopekit/project.json` as a `ProjectMeta`, read strictly.

    Refuses a missing `schema`, a schema newer than `PROJECT_SCHEMA` (a newer
    layout read by an older spine would be read half-understood), and every key
    `read_record` would refuse."""
    path = _project_path(root)
    try:
        raw = _read_bytes(path)
    except OSError as exc:
        raise NopekitError(f"{_PROJECT_REL}: cannot be read ({exc.strerror or exc})") from None
    return _parse_project(raw, _PROJECT_REL)


def write_project(root: str, meta: ProjectMeta) -> str | None:
    """Write `.nopekit/project.json`; the path, or None when the bytes are unchanged."""
    path = _project_path(root)
    return path if _write_if_changed(path, _project_bytes(meta)) else None


def is_legacy(root: str) -> bool:
    """True when the project keeps its records in a legacy `.nopekit/ledger.json`:
    that file exists and `.nopekit/project.json` does not. `project.json` is
    written LAST by the migration, so a migration that crashed half way is still
    legacy — and `migrate_legacy` completes it."""
    dot = nopekit_dir(root)
    return (not os.path.isfile(os.path.join(dot, PROJECT_NAME))
            and os.path.isfile(os.path.join(dot, LEDGER_NAME)))


# --------------------------------------------------------------------------- #
# load and save
# --------------------------------------------------------------------------- #
def _load_records(root: str) -> Ledger:
    meta = read_project(root)
    parsed = {kind: [(stem, read_record(path, kind, model_entry=meta.model_entry))
                     for stem, path in _record_files(root, kind)]
              for kind in RECORD_DIRS}
    return _assemble(root, meta, parsed)


def load(root: str, *,
         model_prose: Callable[[str, str], Any] | None = None) -> Ledger:
    """The project, in memory: its record files, or its legacy ledger migrated IN
    MEMORY (nothing is written). `verdicts` is always empty: they live in the
    verdict cache, and `verdicts.resolve` is what reads them.

    A project with neither `project.json` nor a legacy ledger is an empty
    project, not an error. A record that does not read — a typo'd key, a NaN, a
    half-migrated file that disagrees with its legacy ledger — IS an error and
    is never swallowed: an empty Ledger for a broken file would look like it
    worked, and the next save would write that emptiness over the project.
    `.nopekit/ledger.json` on a records project is the generated index and is
    never read here.

    `model_prose` is `migrate_legacy`'s, and matters only on a legacy project:
    the in-memory plan is the migration's, and the migration's plan depends on
    what the model states (the params rule). A caller that will migrate, or
    whose project `check` will, passes the reader `check` migrates with — the
    spine passes `modelio.static_param_prose` at every call, and
    `tests/test_records.EveryReaderMigratesAsCheckDoes` walks the spine's AST
    for a call that does not. What slipped through: this called
    `migrate_legacy` with none (lossless: every param keeps its rationale)
    while `check` passed the static reader, so the two planned different
    files from the same bytes — on a model stating `D` and `d`, every read
    command refused "params/D.json and params/d.json … rename one" while
    `check` wrote neither file; after a killed migration, every read command
    blamed a `params/thickness.json` byte for byte what `check` would write.
    *Rejected:* a default reader registered by `modelio` at import (the plan
    would depend on which module a process happened to import first); a
    meta-only fast path (the refusals are the point: a reader must refuse
    exactly where `check` refuses, and nowhere else).
    """
    if os.path.isfile(_project_path(root)):
        return _load_records(root)
    if os.path.isfile(ledger_path(root)):
        return migrate_legacy(root, apply=False, when="", model_prose=model_prose).ledger
    return Ledger()


def _param_body(param: Param) -> dict[str, Any]:
    return _encode(param, drop=_PARAM_ID)


def save(root: str, ledger: Ledger) -> None:
    """Write a whole Ledger in the layout the project is in. For tests and the
    migration's callers: from checkpoint 1.3 no command writes a whole ledger
    (a command writes exactly the one record it was asked to, spec §3.15).

    * **A records project** (`project.json` present): `project.json`, then one
      file per record — a record no longer in `ledger` has its file removed, a
      param with nothing to hold writes none — then the index, so it never
      disagrees with what was just written. A claim's `physical_result` is
      APPENDED to `results/<id>.json` when it is not already there (it is the
      result that counts, which may be an earlier fail), and a result is never
      removed: results are append-only (D-11), and a
      whole-ledger save that truncated them would lose a refutation.
    * **A legacy project**: the legacy `ledger.json`, with `verdicts` empty (they
      live in the verdict cache, PD-31) and no `last_run`. It does not migrate:
      migrating is the CLI's decision, made once, under the lock.

    Refuses to write into a directory that was never `init`-ed, because the
    failure mode is silent: a stray `.nopekit/` one level up from where the user
    thinks they are.
    """
    dot = nopekit_dir(root)
    if not os.path.isdir(dot):
        raise NopekitError(
            f"no {NOPEKIT_DIR}/ directory at {os.path.abspath(root)} — "
            f"run `nopekit init` before saving"
        )
    if not os.path.isfile(_project_path(root)):
        atomic_write_json(ledger_path(root), dataclasses.replace(ledger, verdicts=[]).to_dict())
        return

    write_project(root, ledger.meta)
    for kind, records in (("claims", ledger.claims), ("params", ledger.params),
                          ("decisions", ledger.decisions), ("needs", ledger.needs),
                          ("inputs", ledger.inputs), ("views", ledger.views),
                          ("milestones", ledger.milestones),
                          ("requirements", ledger.requirements),
                          ("groups", ledger.groups)):
        keep: set[str] = set()
        for record in records:
            if kind == "params" and not _param_body(record):
                continue
            write_record(root, kind, record)
            keep.add(getattr(record, _id_field(type(record))))
        for stem, path in _record_files(root, kind):
            if stem not in keep:
                os.remove(path)
    for claim in ledger.claims:
        if claim.physical_result is None:
            continue
        path = os.path.join(root, "results", claim.id + ".json")
        existing = read_record(path, "results") if os.path.isfile(path) else []
        # `physical_result` is the result that COUNTS (`_counting_result`) — an
        # earlier fail, when one exists, not the last line: appended only when
        # it is not already there, or a save would write that fail a second time.
        if claim.physical_result not in existing:
            if _holds_sealed(existing):
                raise NopekitError(
                    f"results/{claim.id}.json holds sealed entries — a whole-ledger save "
                    f"never appends an unsealed result after them; record it with "
                    f"`nopekit claim physical`")
            write_record(root, "results", [*existing, claim.physical_result],
                         record_id=claim.id)
    write_index(root)


# --------------------------------------------------------------------------- #
# the index: .nopekit/ledger.json, an output
# --------------------------------------------------------------------------- #
def _walk_files(base: str, rel: str, _seen: frozenset[str] = frozenset()) -> list[str]:
    """Posix paths (relative to the project root) of every file under `base`,
    sorted, skipping dot-entries and `__pycache__`. `os.listdir` and a sort, not
    `os.walk`: the order must never be the filesystem's. A directory symlinked
    back into its own ancestry is walked once, not forever."""
    out: list[str] = []
    real = os.path.realpath(base)
    if real in _seen:
        return out
    seen = _seen | {real}
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        if name.startswith(".") or name == "__pycache__":
            continue
        path = os.path.join(base, name)
        here = f"{rel}/{name}"
        if os.path.isdir(path):
            out.extend(_walk_files(path, here, seen))
        elif os.path.isfile(path):
            out.append(here)
    return out


def _posix_rel(root: str, path: str) -> str:
    if os.path.isabs(path):
        try:
            path = os.path.relpath(path, root)
        except ValueError:                         # another drive: not in the project
            return path.replace("\\", "/")
    path = path.replace("\\", "/")
    return path[2:] if path.startswith("./") else path


def records_digest(root: str, *, exclude: tuple[str, ...] = ()) -> str:
    """sha256 over every record file's path and bytes, plus `project.json` — on a
    legacy project, over its `ledger.json`. It moves when a record moves and
    never when the index is rewritten; the site compares it to say "the page was
    built from other records" (mtimes said so for a ledger nobody changed).
    ``exclude`` leaves record kinds out: an export's manifest names the records
    it was built from without `exports/` (P2.5b), which every export appends to —
    or two exports of one design would never be byte-identical."""
    entries: list[tuple[str, str]] = []
    if os.path.isfile(_project_path(root)):
        entries.append((_PROJECT_REL, _project_path(root)))
        for kind in RECORD_DIRS:
            if kind in exclude:
                continue
            entries.extend((f"{kind}/{stem}.json", path) for stem, path in _record_files(root, kind))
    elif os.path.isfile(ledger_path(root)):
        entries.append((_LEDGER_REL, ledger_path(root)))
    digest = hashlib.sha256(b"nopekit-records-v1\x00")
    for rel, path in sorted(entries):
        digest.update(rel.encode("utf-8") + b"\x00"
                      + hashlib.sha256(_read_bytes(path)).hexdigest().encode("ascii") + b"\n")
    return digest.hexdigest()


def _row(record: Any) -> dict[str, Any]:
    idf = _id_field(type(record))
    return {idf: getattr(record, idf), **_encode(record, drop=idf)}


def grounded_by_problem(where: str, name: str, aid: str, input_ids: Collection[str],
                        claim_kinds: Mapping[str, str]) -> str | None:
    """Why one id in a value's `grounded_by` is not a pointer the graph can follow,
    or ``None`` (architecture phase 3a, SPEC 19). ``where`` is the file that says
    it — `params/<name>.json`, or the model's `PARAMS` home for a value no record
    holds; ``claim_kinds`` maps each claim id to its kind's value.

    An input id is grounding; an assumption claim's id means the value IS that
    assumption (the graph's `sources` edge from the assumption). An id that is
    both reads as the input, and is named: which one was meant is a guess. A
    claim of any other kind grounds nothing, and an id that is neither keeps the
    words this problem always had."""
    is_input = aid in input_ids
    kind = claim_kinds.get(aid)
    if is_input and kind is None:
        return None
    if kind == ClaimKind.ASSUMPTION.value and not is_input:
        return None
    if is_input:
        return (f"{where}: grounded_by names {aid!r}, which is both inputs/{aid}.json and "
                f"claims/{aid}.json — rename one; the graph reads it as the input")
    if kind is not None:
        # GLOSSARY's word for the link (review of phase 3a: this said "a value
        # is grounded by an input", the row's Never-say, split across two
        # pieces so no scan read it whole).
        return (f"{where}: grounded_by names {aid!r}, a {kind} claim — a value is sourced "
                f"from an input (inputs/<id>.json) or is an assumption (a claim of kind "
                f"assumption)")
    return f"{where}: grounded_by names {aid!r}, which has no inputs/{aid}.json"


def pointer_problems(ledger: Ledger) -> list[str]:
    """The graph's record pointers that name nothing it can draw (architecture
    phase 3a, SPEC 19), as sentences, in record order: each `params/<name>.json`
    `grounded_by` id (`grounded_by_problem`), and each physical claim's
    `resolves` id naming no claim or a claim that is not an assumption. Pure:
    the index (`build_index`) and doctor's `graph` row both ask this, so the two
    cannot disagree. A pointer named here makes no edge in `graph.build`; it is
    never refused by the strict reader, so a renamed claim never refuses every
    command (the milestone precedent, P2.5b-D3)."""
    input_ids = {a.id for a in ledger.inputs}
    kinds = {c.id: getattr(c.kind, "value", str(c.kind)) for c in ledger.claims}
    problems: list[str] = []
    for param in ledger.params:
        for aid in param.grounded_by:
            found = grounded_by_problem(f"params/{param.name}.json", param.name, aid,
                                        input_ids, kinds)
            if found:
                problems.append(found)
    for claim in ledger.claims:
        for aid in getattr(claim, "resolves", None) or ():
            kind = kinds.get(aid)
            if kind is None:
                problems.append(f"claims/{claim.id}.json: resolves names {aid!r}, which has "
                                f"no claims/{aid}.json")
            elif kind != ClaimKind.ASSUMPTION.value:
                problems.append(f"claims/{claim.id}.json: resolves names {aid!r}, a {kind} "
                                f"claim — a physical test resolves an assumption (a claim "
                                f"of kind assumption)")
    return problems


def build_index(root: str, *, digests: FileDigests | None = None) -> dict[str, Any]:
    """The index, `.nopekit/ledger.json`'s content: a PURE function of the record
    files and of the bytes of the inputs they name. No clock, no model, no
    registry, no listing order.

    Keys, in this order: `generated` (`INDEX_BANNER`), `schema`,
    `records_digest`, `meta`, `claims`, `params`, `decisions`, `needs`, `inputs`,
    `results`, `attributions` (P2.5a: each results file's attributions, where it
    has any), `views`, `milestones` and `exports` (P2.5b: each milestone's
    entries as the file stores them), `requirements` (SPEC decision 12),
    `preferences` (phase 2: each decision's preference entries as the file
    stores them), `groups` (phase 5, SPEC 17), `unregistered_inputs`,
    `problems`. A results row is the
    entry as the file stores it. Each record row is its
    file's content with its id, as the writer spells it — a claim read from the
    older `terminal` and `note` keys shows them as `mechanism`; each input row adds `sha256` (the digest of the
    bytes NOW), `pinned` (the record's sha256), `drift` (the two differ) and
    `exists` (null for an input with no path). `unregistered_inputs` are evidence
    bytes under `inputs/` that no record names — dropped by hand, never ingested.
    `problems` are missing bytes, drift and dangling links — a claim naming a
    requirement no file holds, a requirement id that is also a claim's, a
    return condition or a rejection's input naming no record, and a preference
    file no decision holds, among them — and, from architecture phase 3a, the
    graph's pointers (`pointer_problems`): a param's `grounded_by` naming a
    claim that is not an assumption, or an id that is both an input and a
    claim, and a physical claim's `resolves` naming no claim or a claim that is
    not an assumption; and, from phase 5, the groups' (`group_problems`): a
    board member no claim file holds, a claim on two boards, a value in two
    zones or on two stations, or in a zone and on a station.

    It never holds a status, a coverage or a verdict: those depend on the
    registry and the verdict cache, live in `.nopekit/cache/last_check.json`,
    and an index that carried them could disagree with them. What slipped
    through without the computed digest (S-45): evidence was hashed at ingest and
    never again, so tampered bytes still read as unchanged.
    """
    if not os.path.isfile(_project_path(root)):
        raise NopekitError(
            f"{os.path.abspath(root)} has no {_PROJECT_REL} — a legacy project has no "
            f"index; its {_LEDGER_REL} is still the records until it migrates")
    meta = read_project(root)
    parsed = {kind: [(stem, read_record(path, kind, model_entry=meta.model_entry))
                     for stem, path in _record_files(root, kind)]
              for kind in RECORD_DIRS}
    results = sorted(parsed["results"], key=lambda pair: _natural(pair[0]))
    exports = sorted(parsed["exports"], key=lambda pair: _natural(pair[0]))
    preferences = sorted(parsed["preferences"], key=lambda pair: _natural(pair[0]))
    ledger = _assemble(root, meta, parsed)
    if digests is None:
        digests = FileDigests(os.path.join(nopekit_dir(root), CACHE_NAME, _DIGESTS_NAME))

    problems: list[str] = []
    inputs: list[dict[str, Any]] = []
    named: set[str] = set()
    for artifact in ledger.inputs:
        row = _row(artifact)
        label = f"inputs/{artifact.id}.json"
        pinned = artifact.sha256 or ""
        if artifact.path:
            rel = _posix_rel(root, artifact.path)
            named.add(rel)
            full = os.path.join(root, *rel.split("/")) if not os.path.isabs(rel) else rel
            computed = digests.digest(full)
            exists: bool | None = computed is not None
            drift = bool(pinned) and computed is not None and computed != pinned
            if computed is None:
                problems.append(f"{label}: {rel} is missing — the record names bytes that "
                                f"are not there")
            elif drift:
                problems.append(f"{label}: {rel} changed since it was ingested (pinned "
                                f"{pinned[:12]}, now {computed[:12]}) — re-ingest it if the "
                                f"change is meant, restore it if not")
        else:
            computed, exists, drift = None, None, False
        row["sha256"] = computed
        row["pinned"] = pinned
        row["drift"] = drift
        row["exists"] = exists
        inputs.append(row)

    claim_ids = {c.id for c in ledger.claims}
    input_ids = {a.id for a in ledger.inputs}
    for claim in ledger.claims:
        for aid in claim.grounded_by:
            if aid not in input_ids:
                problems.append(f"claims/{claim.id}.json: grounded_by names {aid!r}, which "
                                f"has no inputs/{aid}.json")
    problems += pointer_problems(ledger)
    problems += group_problems(ledger)
    for need in ledger.needs:
        for cid in need.claim_ids:
            if cid not in claim_ids:
                problems.append(f"needs/{need.id}.json: names claim {cid!r}, which has no "
                                f"claims/{cid}.json")
    for decision in ledger.decisions:
        for cid in decision.claims_changed:
            if cid not in claim_ids:
                problems.append(f"decisions/{decision.id}.json: claims_changed names {cid!r}, "
                                f"which has no claims/{cid}.json")
    for cid, _items in results:
        if cid not in claim_ids:
            problems.append(f"results/{cid}.json: no claims/{cid}.json holds that claim")
    for milestone in ledger.milestones:
        for cid in milestone.requires:
            if cid not in claim_ids:
                problems.append(f"milestones/{milestone.id}.json: requires {cid!r}, which "
                                f"has no claims/{cid}.json")
    # SPEC decision 12: a pointer to a requirement no file holds is read, never
    # refused (the milestone precedent), and named here; a requirement id that
    # is also a claim's makes `why <id>` a guess.
    requirement_ids = {r.id for r in ledger.requirements}
    for claim in ledger.claims:
        for rid in claim.requirements:
            if rid not in requirement_ids:
                problems.append(f"claims/{claim.id}.json: requirements names {rid!r}, which "
                                f"has no requirements/{rid}.json")
    for requirement in ledger.requirements:
        if requirement.id in claim_ids:
            problems.append(f"requirements/{requirement.id}.json: {requirement.id} is also a "
                            f"claim id (claims/{requirement.id}.json) — rename one; why "
                            f"{requirement.id} would be a guess")
    # Phase 2 (SPEC 14): a return condition's claim and a rejection's input are
    # read when they name no record (R-10) and named here; a preference file no
    # decision holds is attached to nothing.
    decision_ids = {d.id for d in ledger.decisions}
    for stem, _found in preferences:
        if stem not in decision_ids:
            problems.append(f"preferences/{stem}.json: no decisions/{stem}.json holds that "
                            f"decision")
    for decision in ledger.decisions:
        for i, item in enumerate(decision.rejected or ()):
            cond = getattr(item, "returns_if", None)
            cid = getattr(cond, "claim", "") if cond is not None else ""
            if cid and cid not in claim_ids:
                problems.append(f"decisions/{decision.id}.json: rejected[{i}].returns_if names "
                                f"{cid!r}, which has no claims/{cid}.json")
            aid = getattr(item, "input", "") or ""
            if aid and aid not in input_ids:
                problems.append(f"decisions/{decision.id}.json: rejected[{i}].input names "
                                f"{aid!r}, which has no inputs/{aid}.json")

    unregistered = [rel for rel in _walk_files(inputs_dir(root), INPUTS_NAME)
                    if rel != f"{INPUTS_NAME}/README.md"
                    and not (rel.count("/") == 1 and rel.endswith(".json"))
                    and rel not in named]

    return {
        "generated": INDEX_BANNER,
        "schema": PROJECT_SCHEMA,
        "records_digest": records_digest(root),
        "meta": meta.to_dict(),
        "claims": [_row(c) for c in ledger.claims],
        "params": [_row(p) for p in ledger.params],
        "decisions": [_row(d) for d in ledger.decisions],
        "needs": [_row(n) for n in ledger.needs],
        "inputs": inputs,
        "results": {cid: [dict(r) for r in getattr(items, "raw", {}).get("results", ())]
                    if hasattr(items, "raw") else [_encode(r) for r in items]
                    for cid, items in results},
        "attributions": {cid: list(items.raw.get("attributions") or ())
                         for cid, items in results
                         if getattr(items, "raw", {}).get("attributions")},
        "views": [_row(v) for v in ledger.views],
        # P2.5b: each milestone's record, and each milestone's export entries as
        # the file stores them.
        "milestones": [_row(m) for m in ledger.milestones],
        "exports": {stem: list(found.raw) for stem, found in exports},
        "requirements": [_row(r) for r in ledger.requirements],
        # Phase 2 (invariant 13): each decision's preference entries as the
        # file stores them.
        "preferences": {stem: list(found.raw) for stem, found in preferences},
        # Architecture phase 5 (SPEC 17): boards, zones and stations.
        "groups": [_row(g) for g in ledger.groups],
        "unregistered_inputs": unregistered,
        "problems": sorted(problems),
    }


def write_index(root: str) -> bool:
    """Rebuild `.nopekit/ledger.json`; True when its bytes changed.

    Only on a records project: on a legacy one `ledger.json` IS the records, and
    writing an index there would destroy them. Best-effort on the filesystem —
    a read-only checkout warns and returns False, and the records stay the
    truth — but a record that does not read is an error, as it is everywhere."""
    if not os.path.isfile(_project_path(root)):
        return False
    data = _dumps(build_index(root), _LEDGER_REL)
    path = ledger_path(root)
    try:
        if _read_bytes(path) == data:
            return False
    except OSError:
        pass
    try:
        atomic_write_text(path, data.decode("utf-8"))
    except OSError as exc:
        sys.stderr.write(f"nopekit: warning: could not write the index {_LEDGER_REL} "
                         f"({exc.strerror or exc}); the records are unchanged and are "
                         f"still the truth\n")
        return False
    return True


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 60 else text[:57] + "..."


def _keyed(section: Any, idf: str) -> dict[str, Any] | None:
    if not isinstance(section, list) or not all(isinstance(r, dict) for r in section):
        return None
    return {str(row.get(idf)): row for row in section}


def _diff(old: Any, new: Any, where: str, out: list[str]) -> None:
    if isinstance(old, dict) and isinstance(new, dict):
        for key in list(new) + [k for k in old if k not in new]:
            here = _join(where, key)
            if key not in old:
                out.append(f"{here}: in the records, missing from the index")
            elif key not in new:
                out.append(f"{here}: in the index, not in the records")
            else:
                _diff(old[key], new[key], here, out)
    elif old != new or isinstance(old, bool) != isinstance(new, bool):
        out.append(f"{where}: the index says {_short(old)}, the records say {_short(new)}")


def agree(root: str) -> list[str]:
    """Every way `.nopekit/ledger.json` disagrees with the records; [] when it
    agrees, or when there is no index to disagree (a legacy project, whose
    `ledger.json` is the records; a project no command has indexed yet).

    Record sections compare by id, so `claims.C1.acceptance.limit` names the
    field, and an injected `C99` reads as "in the index, not in the records".
    Invariant 8: the index never disagrees with the records — this is how a test
    (and `doctor`) asks."""
    if not os.path.isfile(_project_path(root)):
        return []
    path = ledger_path(root)
    try:
        raw = _read_bytes(path)
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [f"{_LEDGER_REL}: cannot be read ({exc.strerror or exc})"]
    try:
        old = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return [f"{_LEDGER_REL}: not the index — not valid JSON ({exc})"]
    new = build_index(root)
    if not isinstance(old, dict):
        return [f"{_LEDGER_REL}: not the index — expected an object"]
    out: list[str] = []
    for key in list(new) + [k for k in old if k not in new]:
        if key not in old:
            out.append(f"{key}: in the records, missing from the index")
            continue
        if key not in new:
            out.append(f"{key}: in the index, not in the records")
            continue
        idf = _PARAM_ID if key == "params" else "id"
        if key in ("claims", "params", "decisions", "needs", "inputs", "views", "milestones",
                   "requirements"):
            a, b = _keyed(old[key], idf), _keyed(new[key], idf)
            if a is not None and b is not None:
                _diff(a, b, key, out)
                continue
        _diff(old[key], new[key], key, out)
    return out


# --------------------------------------------------------------------------- #
# ignore and attribute blocks
# --------------------------------------------------------------------------- #
_BEGIN = "# nopekit:begin"
_END = "# nopekit:end"

#: `.nopekit/.gitignore`'s block: a DENY-list, never an allow-list —
#: `.nopekit/packs/` is source and `model.json` is reviewed, and a `*` then
#: `!` scheme would make every new kind of evidence arrive ignored. Why each line:
#: the index and the pre-migration ledger are outputs (D-06); `obs/` and `cache/`
#: are this checkout's cost and memory (S-76, cli:H2); `out/` is scratch;
#: `export/` is where P2.5's export writes; `runs/` is the run history that went
#: (a leftover one stays out of `git add -A`); `*.tmp`/`*.lock` are the atomic
#: writer's and the build lock's. `verdicts/` is evidence and stays tracked.
_NOPEKIT_IGNORE_BLOCK = f"""\
{_BEGIN}
# Written by nopekit, which rewrites everything between these two markers.
# Outputs, not sources: ledger.json is the generated index of the records,
# ledger.legacy.json the ledger they migrated from, and the rest this checkout's
# scratch and memory. verdicts/ is evidence and stays tracked.
ledger.json
ledger.legacy.json
obs/
cache/
out/
export/
runs/
*.tmp
*.lock
{_END}
"""

#: The project root's `.gitignore` block. Importing `model/`, `gates/` and
#: `selftest/` writes bytecode beside them, and a project outside this repository
#: has no root ignore file to inherit one from. P2.5b adds `/REPORT.md` — the
#: readiness report `report --write` renders, an output (S-41: committed, it
#: drifted from its ledger) — and `/out/`, the packages `export` writes; each
#: anchored at the root, so a `docs/out/` a person keeps is theirs. A project
#: migrated before P2.5b gains both on its next `report --write` or `export`,
#: which run `ensure_ignore_blocks` first (the marked block is rewritten whole,
#: every user line kept). *Rejected:* unanchored `out/` (it would hide any
#: directory of that name anywhere in the project); a block of its own (two
#: marked blocks in one file, and the second one's markers to keep apart).
#: Architecture phase 6's review adds `/.vscode/launch.json`: `init` writes it
#: (`site.ensure_launch`) with this machine's absolute `src` path; unignored, it
#: was named "not staged" at the end of every round (the closed list left it out)
#: and `git status` never came clean — and since the acceptance run after phase
#: 3b, when a round stages every file git does not ignore, this line is what keeps
#: that path out of every round's commit (`rounds.stage_plan`). A
#: tracked one (the bracket's) is unaffected. *Rejected:* leaving it out of the
#: round's not-staged list alone (`git status` still never clean); a
#: self-ignoring `.vscode/.gitignore` (a second ignore file nobody looks for).
_ROOT_IGNORE_BLOCK = f"""\
{_BEGIN}
# Written by nopekit: bytecode from importing model/, gates/ and selftest/,
# the readiness report `nopekit report --write` renders, the packages
# `nopekit export` writes, and the editor launch entry `nopekit init` writes
# with this machine's paths. Outputs, never sources.
__pycache__/
*.py[cod]
/REPORT.md
/out/
/.vscode/launch.json
{_END}
"""

#: The project root's `.gitattributes` block. Every digest is over BYTES, so a
#: Windows clone with `core.autocrlf=true` would check every source out CRLF,
#: stale every verdict entry and dirty the tree; the binary kinds must never be
#: normalised at all. One pattern per line: gitattributes reads `a b -text` as
#: the pattern `a` with an attribute named `b`.
_ATTRIBUTES_BLOCK = f"""\
{_BEGIN}
# Written by nopekit: digests are over bytes, so line endings must not move.
* text=auto eol=lf
*.stl -text
*.step -text
*.glb -text
*.png -text
*.jpg -text
{_END}
"""

#: Lines outside `.nopekit/.gitignore`'s block that are removed with a notice:
#: each would re-add an output the block ignores — `!ledger.json` the index,
#: undoing D-06 on the next `git add -A`.
_ALLOW_LINES = ("!ledger.json", "!runs/")


def _block_patterns(block: str) -> set[str]:
    return {line.strip() for line in block.splitlines()
            if line.strip() and not line.lstrip().startswith("#")}


def _with_block(text: str, block: str, templates: tuple[str, ...],
                allow_lines: tuple[str, ...]) -> tuple[str, list[str]]:
    """`text` with `block` at the top and the user's lines after it; plus the
    allow lines it removed (for the notice).

    A text that BEGINS with a template loses that prefix. Any earlier block is
    removed wherever it sits (an unterminated one keeps its lines, which are then
    judged as the user's). User lines equal to a block pattern are dropped — the
    block holds them — and so are `allow_lines`. A paragraph left holding only
    comments after that explained only lines the block now owns, and goes with
    them (the bracket's appended `cache/`/`obs/` and the comment above them).
    Every other user line is kept, in order."""
    text = text.replace("\r\n", "\n")
    for template in templates:
        if text.startswith(template):
            text = text[len(template):]
            break
    lines = text.split("\n")
    user: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == _BEGIN:
            end = next((j for j in range(i + 1, len(lines)) if lines[j].strip() == _END), None)
            if end is not None:
                i = end + 1
                continue
            i += 1                   # an unterminated block: its lines are judged as user lines
            continue
        user.append(lines[i])
        i += 1

    patterns = _block_patterns(block)
    removed: list[str] = []
    paragraphs: list[list[str]] = []
    current: list[str] = []
    for line in user + [""]:
        if line.strip():
            current.append(line)        # as written: a gitignore's `\ ` keeps a trailing space
            continue
        if current:
            paragraphs.append(current)
            current = []
    kept: list[list[str]] = []
    for paragraph in paragraphs:
        survivors: list[str] = []
        dropped = False
        for line in paragraph:
            stripped = line.strip()
            if stripped in allow_lines:
                removed.append(stripped)
                dropped = True
            elif stripped in patterns:
                dropped = True
            else:
                survivors.append(line)
        if dropped and all(line.lstrip().startswith("#") for line in survivors):
            continue
        if survivors:
            kept.append(survivors)
    tail = "\n\n".join("\n".join(p) for p in kept)
    return block + ("\n" + tail + "\n" if tail else ""), removed


#: The README's badge block (SPEC 36): HTML comments, because a `#` line is a
#: heading in Markdown (the reason `_with_block`, whose markers are `#` lines
#: at the top of an ignore file, is not reused). The image is an absolute URL so
#: the badge shows on a README read anywhere, before `site init` and on a fork.
README_BADGE_BEGIN = "<!-- nopekit:begin badge -->"
README_BADGE_END = "<!-- nopekit:end badge -->"
README_BADGE_BLOCK = (
    f"{README_BADGE_BEGIN}\n"
    '<a href="https://github.com/neuman/nopekit"><img src="https://raw.githubusercontent.com/'
    'neuman/nopekit/main/docs/img/made-with-nopekit.png" width="160" alt="Made with nopekit">'
    "</a>\n"
    f"{README_BADGE_END}\n"
)


#: At most this many lines between the badge markers for them to be a block:
#: the badge is one line, and a later badge may be a few. More is a person's
#: text that a marker quoted or a deleted end marker left between them.
_BADGE_INNER_MAX = 4


def _badge_block_span(lines: list[str]) -> tuple[int, int] | None:
    """``(first, last)`` line indexes of the LAST badge block in ``lines`` (no
    line endings): a line that is exactly the begin marker, then at most
    `_BADGE_INNER_MAX` lines that are blank or HTML and hold no marker, then a
    line that is exactly the end marker. A marker quoted inside a line, or a
    begin with no end before the person's own text, is no block. None when
    there is none."""
    found = None
    for i, line in enumerate(lines):
        if line.strip() != README_BADGE_BEGIN:
            continue
        for j in range(i + 1, min(len(lines), i + 2 + _BADGE_INNER_MAX)):
            inner = lines[j].strip()
            if inner == README_BADGE_END:
                found = (i, j)
                break
            if README_BADGE_BEGIN in inner or README_BADGE_END in inner or (
                    inner and not inner.startswith("<")):
                break
    return found


def readme_has_badge(text: str) -> bool:
    """Whether ``text`` (a README) holds the badge block as `ensure_readme_badge`
    matches it: doctor's `readme` row asks this, never a substring test."""
    return _badge_block_span(text.splitlines()) is not None


def ensure_readme_badge(root: str, name: str = "", summary: str = "") -> bool:
    """Put the Made-with-nopekit block at the bottom of ``README.md`` (SPEC 36);
    True when it wrote. With no ``README.md``: ``# <name>``, the summary, the
    block. With a block present (whole marker lines with only the badge
    between them, `_badge_block_span`; the last one): that block is replaced
    in place, only when its lines differ. Otherwise the block is appended after
    exactly one blank line. The file's own line ending (CRLF or LF) is kept.
    Every other byte stays as it was, so a second call changes nothing. Writes
    no record (invariant 8: `init` and `site badge` write only this block).

    What slipped through (review of phase 5): the block was found with a
    substring search, so a README that quoted the begin marker lost every line
    from the quote down to the appended block on the next run; and a CRLF
    README gained LF lines and had its block rewritten on every run."""
    path = os.path.join(root, "README.md")
    try:
        raw = _read_bytes(path)
    except FileNotFoundError:
        raw = None
    if raw is None:
        head = f"# {name or os.path.basename(os.path.abspath(root))}\n\n"
        if summary.strip():
            head += f"{summary.strip()}\n\n"
        atomic_write_text(path, head + README_BADGE_BLOCK)
        return True
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise NopekitError("README.md is not UTF-8 text, so the Made-with-nopekit block was "
                           "not written; add it by hand or save the file as UTF-8") from None
    newline = "\r\n" if "\r\n" in text else "\n"
    block_lines = README_BADGE_BLOCK.rstrip("\n").split("\n")
    lines = text.splitlines(keepends=True)
    span = _badge_block_span([line.rstrip("\r\n") for line in lines])
    if span is not None:
        first, last = span
        if [line.rstrip("\r\n") for line in lines[first:last + 1]] == block_lines:
            return False
        ending = lines[last][len(lines[last].rstrip("\r\n")):]
        wanted = newline.join(block_lines) + ending
        new = "".join(lines[:first]) + wanted + "".join(lines[last + 1:])
    else:
        body = text.rstrip("\r\n")
        new = (body + newline + newline if body else "") + newline.join(block_lines) + newline
    if new == text:
        return False
    return _write_if_changed(path, new.encode("utf-8"))


def ensure_ignore_blocks(root: str) -> list[str]:
    """Make sure the three marked blocks are in place; the files changed, as
    root-relative posix paths. Idempotent: a second call changes nothing.

    * `.nopekit/.gitignore`: the deny-list block. A file that begins with a
      `LEGACY_GITIGNORE_TEMPLATES` text has that prefix replaced by the block; a
      line elsewhere equal to `!ledger.json` or `!runs/` is removed with a notice
      on stderr (it would re-add the index, undoing D-06); a line duplicating the
      block goes; every other user line is kept, in order, after the block.
    * the project root's `.gitignore`: `__pycache__/`, `*.py[cod]`.
    * the project root's `.gitattributes`: `* text=auto eol=lf` and the binary
      kinds `-text`.

    What slipped through (S-76): `init` wrote an ignore file that allowed the
    ledger, and nothing ignored `cache/`, so a check in a clean clone dirtied
    `git status`; a hand-kept list there would have to be re-merged by every
    user on every upgrade, which is why the spine owns a marked block instead.
    """
    changed: list[str] = []
    for rel, block, templates, allow in (
            (f"{NOPEKIT_DIR}/.gitignore", _NOPEKIT_IGNORE_BLOCK,
             LEGACY_GITIGNORE_TEMPLATES, _ALLOW_LINES),
            (".gitignore", _ROOT_IGNORE_BLOCK, (), ()),
            (".gitattributes", _ATTRIBUTES_BLOCK, (), ())):
        path = os.path.join(root, *rel.split("/"))
        try:
            raw = _read_bytes(path)
        except FileNotFoundError:
            raw = b""
        except OSError as exc:
            raise NopekitError(f"{rel}: cannot be read ({exc.strerror or exc})") from None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise NopekitError(f"{rel}: not UTF-8 text ({exc.reason})") from None
        new, removed = _with_block(text, block, templates, allow)
        for line in removed:
            sys.stderr.write(
                f"nopekit: removed `{line}` from {rel} — it would re-add an output the "
                f"block ignores ({line[1:]} is generated now, never a source)\n")
        if _write_if_changed(path, new.encode("utf-8")):
            changed.append(rel)
    return changed


# --------------------------------------------------------------------------- #
# the legacy migration
# --------------------------------------------------------------------------- #
class MigrationPlan(NamedTuple):
    """What `migrate_legacy` did, or would do.

    `ledger` is the project as the migrated records read (verdicts empty) — the
    same Ledger `load` returns before and after, so a command answers the same
    whether or not it could write. `files` maps each root-relative posix path
    the migration writes to its bytes, `.nopekit/project.json` included; empty
    for a project already migrated. `notice` is the one stderr paragraph the CLI
    prints ("" when there is nothing to say)."""

    ledger: Ledger
    files: dict[str, bytes]
    notice: str


#: The sections of a legacy ledger that hold records, with the kind each becomes
#: and the singular a refusal names a record by.
_LEGACY_SECTIONS: tuple[tuple[str, str, type], ...] = (
    ("claims", "claim", Claim),
    ("params", "param", Param),
    ("decisions", "decision", Decision),
    ("needs", "need", Need),
    ("inputs", "input", InputArtifact),
    ("views", "view", View),
)

#: Top-level legacy keys that are dropped whole, unread (D-09): verdicts live in
#: the cache now and are re-earned by the first check; `last_run` went with the
#: run history. Their CONTENTS are not checked — a misspelled key inside a record
#: that is dropped anyway loses nothing, and refusing a migration over it would
#: be friction with no fact to save.
_LEGACY_DROPPED = ("verdicts", "last_run")


def _read_legacy(root: str) -> dict[str, Any]:
    """The legacy ledger's JSON, every key checked before anything reads it."""
    label = _LEDGER_REL
    try:
        raw = _read_bytes(ledger_path(root))
    except OSError as exc:
        raise NopekitError(f"{label}: cannot be read ({exc.strerror or exc})") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NopekitError(f"{label}: not UTF-8 text ({exc.reason})") from None
    if not text.strip():
        raise NopekitError(
            f"{label}: exists but is empty — refusing to treat it as a new project. "
            f"Restore it from git, or delete it if you truly want to start over.")
    data = _loads_strict(text, label)
    if not isinstance(data, dict):
        raise NopekitError(f"{label}: expected a JSON object at the top level, got "
                            f"{type(data).__name__}")
    if "generated" in data:
        raise NopekitError(
            f"{label} is the generated index, but {_PROJECT_REL} is missing — restore it "
            f"(`git checkout -- {_PROJECT_REL}`); the index is an output and is never "
            f"read back as the records")
    known = [f.name for f in dataclasses.fields(Ledger)] + list(_LEGACY_DROPPED)
    for key in data:
        if key in FORBIDDEN_KEYS["*"]:
            raise NopekitError(f'{label}: "{key}" — {key} is {FORBIDDEN_KEYS["*"][key]}; '
                                f"delete the key — nothing was written")
        if key not in known:
            close = difflib.get_close_matches(key, known, n=1, cutoff=0.6)
            guess = f' (did you mean "{close[0]}"?)' if close else ""
            raise NopekitError(
                f'{label}: unknown top-level key "{key}"{guess} — today\'s spine would '
                f"drop it on load and erase it on the next save (S-40); fix it in the "
                f"file and run the command again — nothing was written")
    for key in _LEGACY_DROPPED:
        if key in data and data[key] is not None and not isinstance(
                data[key], list if key == "verdicts" else dict):
            raise NopekitError(f"{label}: {key} is not a {'list' if key == 'verdicts' else 'object'}")

    meta = data.get("meta")
    if meta is not None:
        if not isinstance(meta, dict):
            raise NopekitError(f"{label}: meta must be an object")
        _refuse_nonfinite(meta, label, "meta.")
        _check_keys(meta, ProjectMeta, label, legacy=True, prefix="meta: ",
                    hint=" — fix it in the file and run the command again; nothing was written")
    for section, singular, cls in _LEGACY_SECTIONS:
        items = data.get(section)
        if items is None:
            continue
        if not isinstance(items, list):
            raise NopekitError(f"{label}: {section} must be a list of records")
        idf = _id_field(cls)
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                raise NopekitError(f"{label}: {section}[{i}] must be an object")
            name = item.get(idf)
            prefix = (f'{singular} "{name}": ' if isinstance(name, str) and name
                      else f"{section}[{i}]: ")
            _refuse_nonfinite(item, label, prefix)
            _check_keys(item, cls, label, legacy=True, prefix=prefix,
                        hint=" — fix it in the file and run the command again; nothing "
                             "was written")
    return data


def _ids_problems(ledger: Ledger) -> None:
    """Refuse ids that cannot be file names, and ids that repeat, before any file
    is planned: two claims named C1 would be one file, and which one survived
    would depend on the write order. Ids that differ only in CASE are refused
    once the files are planned (`_case_collisions`): a param `D` beside a param
    `d` is two model fields, and only matters if both hold something to write."""
    label = _LEDGER_REL
    for section, singular, cls in _LEGACY_SECTIONS:
        idf = _id_field(cls)
        seen: set[str] = set()
        for record in getattr(ledger, section):
            rid = getattr(record, idf)
            _check_id(rid, f"{label}: {singular} {rid!r}")
            if rid in seen:
                raise NopekitError(
                    f"{label}: {section} names {rid!r} twice — one record per id, because "
                    f"the id is the file name; rename one and run the command again")
            seen.add(rid)


def _case_collisions(files: dict[str, bytes]) -> None:
    """Two planned files whose names differ only in case are one file on a
    case-insensitive filesystem; refuse before either is written."""
    seen: dict[str, str] = {}
    for rel in sorted(files):
        key = rel.casefold()
        if key in seen:
            raise NopekitError(
                f"{_LEDGER_REL}: {seen[key]} and {rel} would name ids that differ only in "
                f"case — one file on a case-insensitive filesystem; rename one and run the "
                f"command again — nothing was written")
        seen[key] = rel


def _need_is_derived(need: Need, claims: dict[str, Claim]) -> bool:
    """True when `need` holds nothing `gap` would not derive again by itself: one
    claim, OPEN, no class, no candidates, nothing chosen, no note, and the
    quantity `gap` names (the claim's acceptance quantity, else its statement).

    Such a need is not a record (needs/ is SPARSE: only an enriched Need). This
    repeats `claims._gap_quantity`'s rule because the store cannot import
    `claims`; if the two ever drift, the need reads as enriched and is KEPT —
    the direction that loses nothing."""
    if (need.claim_class or need.candidates or need.chosen or need.note
            or need.status != NeedStatus.OPEN or len(need.claim_ids) != 1):
        return False
    claim = claims.get(need.claim_ids[0])
    if claim is None:
        return False
    derived = (claim.acceptance.quantity or "").strip() or (claim.statement or "").strip()
    return (need.quantity or "").strip() in ("", derived)


def _stated(root: str, entry: str, model_prose: Callable[[str, str], Any] | None
            ) -> dict[str, dict[str, str]]:
    """What the model states per param, or {} — lossless — when there is no
    reader, no entry, or the reader cannot parse it."""
    if model_prose is None or not entry:
        return {}
    try:
        stated = model_prose(root, entry)
    except (NopekitError, OSError, SyntaxError, ValueError, UnicodeDecodeError):
        return {}
    return stated if isinstance(stated, dict) else {}


def _plan_files(root: str, data: dict[str, Any],
                model_prose: Callable[[str, str], Any] | None) -> dict[str, bytes]:
    """The record files a legacy ledger migrates to: a pure function of the
    checked legacy JSON and of what the model states."""
    label = _LEDGER_REL
    body = {k: v for k, v in data.items() if k not in _LEGACY_DROPPED}
    try:
        ledger = Ledger.from_dict(body)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise NopekitError(f"{label}: not a valid nopekit ledger ({exc}) — nothing was "
                            f"written") from None
    _ids_problems(ledger)

    files: dict[str, bytes] = {}
    for claim in ledger.claims:
        files[f"claims/{claim.id}.json"] = _record_bytes("claims", claim, label)
        if claim.physical_result is not None:
            files[f"results/{claim.id}.json"] = _record_bytes(
                "results", [claim.physical_result], label)

    # The params rule (spec §3.15). The model owns value, derived_from, units and
    # rationale; a param record keeps `source`, `grounded_by`, `tags`, `rejected`,
    # and `rationale`/`units` only where the model states none. It loses nothing:
    # the legacy `sync_params` already overwrote a record's rationale with the
    # model's whenever the model stated one, so a hand-written rationale survives
    # in a legacy ledger only where the model is silent — and those are kept.
    # Rejected: dropping units/rationale whenever `meta.model_entry` is set
    # (erases a hand-written rationale the model lacks); keeping everything and
    # hand-deleting the duplicates (a generated output edited by hand, and one
    # duplicate per param in every user project).
    stated = _stated(root, ledger.meta.model_entry, model_prose)
    for param in ledger.params:
        said = stated.get(param.name) or {}
        drop: dict[str, str] = {}
        if isinstance(said, dict) and str(said.get("rationale") or "").strip():
            drop["rationale"] = ""
        if isinstance(said, dict) and str(said.get("units") or "").strip():
            drop["units"] = ""
        sparse = dataclasses.replace(param, **drop)
        if _param_body(sparse):
            files[f"params/{param.name}.json"] = _record_bytes("params", sparse, label)

    by_id = {c.id: c for c in ledger.claims}
    for need in ledger.needs:
        if not _need_is_derived(need, by_id):
            files[f"needs/{need.id}.json"] = _record_bytes("needs", need, label)
    for kind, records in (("decisions", ledger.decisions), ("inputs", ledger.inputs),
                          ("views", ledger.views)):
        for record in records:
            files[f"{kind}/{record.id}.json"] = _record_bytes(kind, record, label)
    files[_PROJECT_REL] = _project_bytes(ledger.meta)
    _evidence_on_record_slots(ledger, files)
    _case_collisions(files)
    return files


#: The noun for one record of each kind, in the words a refusal uses.
_RECORD_NOUN: dict[str, str] = {
    **{section: singular for section, singular, _cls in _LEGACY_SECTIONS},
    "results": "results",
    "preferences": "preferences",
}


def _whose(rel: str) -> str:
    """`input 'loads''s record`: what the plan writes at `rel`, in words."""
    kind, name = rel.split("/", 1)
    if kind == "results":
        return f"claim {name[:-5]!r}'s results record"
    return f"{_RECORD_NOUN[kind]} {name[:-5]!r}'s record"


def _evidence_on_record_slots(ledger: Ledger, files: dict[str, bytes]) -> None:
    """Refuse a legacy input whose bytes sit where a record goes, before a byte
    is written, naming the one move and the one edit that migrate it.

    What slipped through: the 1e09113 `ingest` recorded a file already inside
    the project in place, so a bench log dropped at `inputs/loads.json` became
    input `loads` with that path — the file its own record goes in now. The
    plan wrote the record there, `_refuse_disagreeing_records` then called the
    bench log a half-written record ("differs from what .nopekit/ledger.json
    migrates to … Move those files aside"), and moving it aside let the
    migration write a record naming itself as its evidence (`_parse_record`
    refuses that now). A slot the plan does not fill (`inputs/Bench Loads.json`,
    input `bench-loads`) was refused as "not in .nopekit/ledger.json", and its
    hint — into a bucket, then `nopekit ingest` — migrated a record naming
    bytes that were no longer there.

    Refused on the path, not on the file being there: with the bytes moved, the
    record would still name a record slot. Rejected: moving the bytes into
    their bucket during the migration — it stays a function of the ledger and
    the model, never of the evidence, and a model that opens
    `inputs/loads.json` by path would break without a word; rewriting only the
    path — a record naming bytes that are not at its `path` reads MISSING."""
    problems: list[str] = []
    for artifact in ledger.inputs:
        slot = _record_slot(artifact.path)
        if not slot:
            continue
        name = slot.split("/", 1)[1]
        home = f"{INPUTS_NAME}/{BUCKET_FOR_KIND.get(artifact.kind) or 'data'}/{name}"
        whose = ("its own record" if slot == f"{INPUTS_NAME}/{artifact.id}.json"
                 else _whose(slot) if slot in files else "a record")
        problems.append(f"input {artifact.id!r} keeps its bytes at {slot}, where {whose} "
                        f'goes — move them to {home} and set its "path" to "{home}"')
    if problems:
        raise NopekitError(
            f"{_LEDGER_REL} cannot migrate: {'; '.join(problems)}. Every top-level "
            f"<record dir>/*.json is read as a record now, so evidence lives in a bucket "
            f"under {INPUTS_NAME}/; edit the path in {_LEDGER_REL} (and wherever model/ "
            f"opens the file), then run the command again — nothing was written.")


def _ledger_from_files(root: str, files: dict[str, bytes]) -> Ledger:
    """The plan read back through the strict reader: the Ledger `load` will
    return once the files are on disk."""
    meta = _parse_project(files[_PROJECT_REL], _PROJECT_REL)
    parsed: dict[str, list[tuple[str, Any]]] = {kind: [] for kind in RECORD_DIRS}
    for rel, raw in files.items():
        if rel == _PROJECT_REL:
            continue
        kind, name = rel.split("/", 1)
        parsed[kind].append((name[:-5], _parse_record(rel, kind, name[:-5], raw,
                                                      model_entry=meta.model_entry)))
    # The kinds no legacy ledger had (P2.5b): read from disk as they are, so a
    # milestone declared before the first `check` is the same milestone after.
    for kind in _BEYOND_LEGACY:
        parsed[kind] = [(stem, read_record(path, kind, model_entry=meta.model_entry))
                        for stem, path in _record_files(root, kind)]
    return _assemble(root, meta, parsed)


def _refuse_disagreeing_records(root: str, files: dict[str, bytes]) -> None:
    """A migration that crashed left record files and no `project.json`. Each is
    re-derived; identical ones are completed, and anything else — a record
    edited since, a record the ledger does not hold — is refused, naming both
    sides, because completing the migration would silently pick one. A file
    there that does not read as a record is no crash's: it is named as what it
    is, and as what the plan would write over it."""
    problems: list[str] = []
    records = False                # a record-shaped file disagrees: what a crash leaves
    for kind in RECORD_DIRS:
        if kind in _BEYOND_LEGACY:
            continue                   # no migration writes one: never a crash's leftover
        for stem, path in _record_files(root, kind):
            rel = f"{kind}/{stem}.json"
            want = files.get(rel)
            try:
                raw = _read_bytes(path)
            except OSError as exc:
                problems.append(f"{rel} cannot be read ({exc.strerror or exc})")
                continue
            if raw == want:
                continue
            hint = _INPUTS_HINT if kind == INPUTS_NAME else ""
            try:
                _parse_record(rel, kind, stem, raw)
            except NopekitError:
                # Not a record at all, so no migration left it: a bench log
                # dropped at inputs/loads.json was called a half-written record
                # ("differs from what … migrates to"), and "make the ledger say
                # the same" is a remedy only a record can take.
                noun = _RECORD_NOUN[kind]
                article = "an" if noun[0] in "aeiou" else "a"
                problems.append(f"{rel} does not read as {article} {noun} record, so no "
                                f"migration left it"
                                + (f", and {_whose(rel)} goes there" if want is not None
                                   else "") + hint)
                continue
            records = True
            if want is None:
                problems.append(f"{rel} is not in {_LEDGER_REL}" + hint)
            else:
                problems.append(f"{rel} differs from what {_LEDGER_REL} migrates to")
    if problems and records:
        raise NopekitError(
            f"{_LEDGER_REL} has not finished migrating (there is no {_PROJECT_REL} yet), "
            f"and record files already here disagree with it: {'; '.join(problems)}. "
            f"Move those files aside, or make {_LEDGER_REL} say the same, then run the "
            f"command again — nothing was written.")
    if problems:
        raise NopekitError(
            f"{_LEDGER_REL} cannot migrate: files that are not records sit where records "
            f"go: {'; '.join(problems)}. Move those files aside, then run the command "
            f"again — nothing was written.")


def _finish_rename(root: str) -> None:
    """Complete a migration that committed (`project.json` written) but crashed
    before renaming the legacy ledger: a `ledger.json` that is not an index and
    no `ledger.legacy.json` yet. The rename is what keeps the legacy file from
    being overwritten by the first index — never deleted, as the table says."""
    legacy, kept = ledger_path(root), os.path.join(nopekit_dir(root), LEGACY_LEDGER_NAME)
    if not os.path.isfile(legacy) or os.path.lexists(kept):
        return
    try:
        data = json.loads(_read_bytes(legacy).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return
    if isinstance(data, dict) and "generated" not in data:
        os.replace(legacy, kept)


def _counts(files: dict[str, bytes]) -> str:
    counts: dict[str, int] = {}
    for rel in files:
        if rel != _PROJECT_REL:
            kind = rel.split("/", 1)[0]
            counts[kind] = counts.get(kind, 0) + 1
    return ", ".join(f"{counts[k]} {k}/" for k in RECORD_DIRS if counts.get(k)) or "no records"


def migrate_legacy(root: str, *, apply: bool, when: str,
                   model_prose: Callable[[str, str], Any] | None = None) -> MigrationPlan:
    """Turn a legacy `.nopekit/ledger.json` into record files — or, with
    `apply=False`, say what it would write and write nothing.

    A pure function of the legacy file and of `model_prose(root, entry)`'s
    output (`{param: {"rationale", "units"}}`, what the model STATES, read
    statically — the CLI passes `modelio.static_param_prose`; the store never
    imports or runs a model). With `model_prose=None`, no entry, or an entry
    that does not parse, nothing is dropped. Every plan of one project — `load`'s
    in memory, `doctor`'s, `check --no-record`'s and `check`'s own — must be made
    with the same reader, or the refusals below fire on one path and not the
    other (see `load`).

    Before a byte is written it refuses: an unknown key at any level (`rejectd`,
    with a suggestion — S-40: today's spine drops it and the next save erases
    it), `independence` anywhere, a NaN in a record, an id that cannot be a file
    name or collides, a generated index with no `project.json`, an input whose
    bytes sit where a record goes (`inputs/loads.json`, ingested in place by the
    old spine — `_evidence_on_record_slots`), and files where records go that
    disagree with this plan: a crashed migration's, or not records at all. Then, with
    `apply`: the record files, then `ensure_ignore_blocks`, then `project.json`
    LAST (the commit marker: a crash before it leaves a legacy project that the
    next run completes), then `ledger.json` renamed to `ledger.legacy.json`,
    never deleted. `physical_result` moves to `results/<id>.json`; verdicts
    and `last_run` are dropped (D-09; claims read PENDING until the first
    check); `Claim.gates`, `Param.value`/`derived_from`/`gates`/`changed_in` and
    `InputArtifact.bytes` are derived and written nowhere; a need `gap` would
    derive by itself, and a param left with nothing, write no file.

    On a project already migrated it returns the loaded records, no files, no
    notice, and changes no byte. It never takes the build lock (§0.6), and
    `when` — the CLI's one clock stamp — appears only in the notice.
    """
    if os.path.isfile(_project_path(root)):
        ledger = _load_records(root)
        if apply:
            _finish_rename(root)
        return MigrationPlan(ledger, {}, "")
    if not os.path.isfile(ledger_path(root)):
        return MigrationPlan(Ledger(), {}, "")

    files = _plan_files(root, _read_legacy(root), model_prose)
    try:
        ledger = _ledger_from_files(root, files)
    except NopekitError as exc:
        # A value the legacy reader let through that no record file may hold (a
        # result whose `passed` is not a bool): name the file the user must edit.
        raise NopekitError(f"{_LEDGER_REL} cannot migrate — the record it would write "
                            f"does not read back: {exc} — fix it in {_LEDGER_REL}; "
                            f"nothing was written") from None
    _refuse_disagreeing_records(root, files)
    if not apply:
        return MigrationPlan(ledger, files, (
            f"nopekit: this project keeps its records in the legacy {_LEDGER_REL}; it is "
            f"read in memory and will migrate to record files ({_counts(files)}) on the "
            f"next check"))

    legacy = ledger_path(root)
    kept = os.path.join(nopekit_dir(root), LEGACY_LEDGER_NAME)
    if os.path.lexists(kept) and (not os.path.isfile(kept)
                                  or _read_bytes(kept) != _read_bytes(legacy)):
        raise NopekitError(
            f"{_LEGACY_REL} already exists and is not {_LEDGER_REL} — the migration keeps "
            f"the legacy ledger under that name; move the old copy aside and run the "
            f"command again — nothing was written")
    for rel in sorted(files, key=lambda r: (r.split("/", 1)[0] != "claims", r)):
        if rel != _PROJECT_REL:
            _write_if_changed(os.path.join(root, *rel.split("/")), files[rel])
    for kind in RECORD_DIRS:                  # a migrated project has init's layout
        ensure_dir(os.path.join(root, kind))
    ensure_ignore_blocks(root)
    _write_if_changed(_project_path(root), files[_PROJECT_REL])
    os.replace(legacy, kept)
    at = f" ({when})" if when else ""
    return MigrationPlan(ledger, files, (
        f"nopekit: migrated {_LEDGER_REL} to record files{at}: {_counts(files)}. The old "
        f"file is kept, ignored, as {_LEGACY_REL}; {_LEDGER_REL} is now a generated index "
        f"of the records — edit the records, never it. If git tracks the old file, stop "
        f"tracking it:\n  git rm --cached {_LEDGER_REL}"))


# --------------------------------------------------------------------------- #
# init
# --------------------------------------------------------------------------- #
def init(root: str, meta: ProjectMeta) -> Ledger:
    """Create the records layout. Refuses to clobber; never writes a `ledger.json`.

    Writes the empty record directories, the input buckets and their README,
    `docs/` and `model/`, the three marked blocks (`ensure_ignore_blocks`), and
    `.nopekit/project.json` LAST — the marker `find_root` looks for, so an
    `init` that crashed half way is not a project. No `ledger.json`: that name
    is the generated index, and a new project written in the legacy layout was
    born needing a migration, with a spurious `git rm` notice on its first
    command.

    Refusal is the point. The records hold provenance that exists nowhere else —
    `the wider trace was tried first and the router could not close that net` is
    not recoverable from the CAD, the git history, or anyone's memory. So a
    second `init` on a live project raises instead of "re-initialising" it.

    `meta` arrives fully formed (including `created`, which the CLI stamps) —
    see contract rule 3 on why this function does not look at the clock.

    It refuses when a MARKER exists, not when `.nopekit/` does: a directory
    holding only `.nopekit/packs/` is not a project (S-64, cli:H9), and `init`
    there used to be refused as if it were one. Its packs are left in place.
    """
    dot = nopekit_dir(root)
    for name in _MARKERS:
        marker = os.path.join(dot, name)
        # `lexists`, not `find_root`'s `isfile`: a `ledger.json` that is a
        # directory marks no project, but writing over it would still crash or
        # clobber, and refusing is never the direction that loses a ledger.
        if os.path.lexists(marker):
            raise NopekitError(
                f"{marker} already exists — this directory is already an nopekit "
                f"project. Refusing to overwrite its records; the rejected "
                f"alternatives they hold cannot be regenerated."
            )
    if os.path.lexists(dot) and not os.path.isdir(dot):
        raise NopekitError(
            f"{dot} exists and is not a directory — move it aside before "
            f"`nopekit init`; nothing was written"
        )

    ensure_dir(root)
    ensure_dir(dot)
    ensure_dir(out_dir(root))
    for kind in RECORD_DIRS:
        ensure_dir(os.path.join(root, kind))
    for bucket in INPUT_BUCKETS:
        ensure_dir(os.path.join(inputs_dir(root), bucket))
    ensure_dir(docs_dir(root))
    ensure_dir(model_dir(root))

    readme = project_paths(root)["inputs_readme"]
    if not os.path.exists(readme):
        # Only when missing: a directory that was not a project may still hold
        # a README a person wrote, and init refuses to clobber what it did not make.
        atomic_write_text(readme, _INPUTS_README)
    ensure_ignore_blocks(root)
    # SPEC 36: every project nopekit creates shows the badge, at the bottom of
    # its README, before any site exists.
    ensure_readme_badge(root, meta.name, meta.summary)
    write_project(root, meta)
    return Ledger(meta=meta)


__all__ = [
    "NOPEKIT_DIR", "LEDGER_NAME", "PROJECT_NAME", "LEGACY_LEDGER_NAME", "PROJECT_SCHEMA",
    "RECORD_DIRS", "VERDICTS_NAME", "CACHE_NAME", "OBS_NAME", "INDEX_BANNER",
    "LEGACY_GITIGNORE_TEMPLATES", "INPUT_BUCKETS", "BUCKET_FOR_KIND",
    "find_root", "require_root",
    "nopekit_dir", "ledger_path", "out_dir", "inputs_dir",
    "docs_dir", "model_dir", "project_paths",
    "read_project", "write_project", "read_record", "write_record",
    # architecture phase 6: the people a round may commit as
    "people_problem",
    "load", "save", "is_legacy",
    "build_index", "write_index", "agree", "records_digest",
    # architecture phase 3a: the graph's record pointers
    "pointer_problems", "grounded_by_problem",
    # architecture phase 5: groups, and the README's badge block
    "GROUP_ID", "RESERVED_GROUP_IDS", "group_problems", "groups_in_order",
    "README_BADGE_BEGIN", "README_BADGE_END", "README_BADGE_BLOCK", "ensure_readme_badge",
    "readme_has_badge",
    "MigrationPlan", "migrate_legacy", "ensure_ignore_blocks", "init",
    "append_sealed", "ExportsFile", "MILESTONE_NAME", "ARTICLE_KEYS", "REPORT_NAME",
    "PACKAGES_NAME", "generator_parts",
    # P2.5a: the sealed results file
    "RESULTS_LISTS", "SEAL_SCHEMA", "ROLES", "CONTRADICTS_KEYS", "ResultsFile", "append_signed",
]
