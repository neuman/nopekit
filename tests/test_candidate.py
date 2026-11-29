# SPDX-License-Identifier: Apache-2.0
"""Standalone lint: `nopekit candidate`, the local hook, and the linter's name.

The promise these hold: nopekit, with no server anywhere, writes a ``cand/*``
line only as linted commits — by construction where it makes the commit itself,
and by a git hook where someone makes one by hand — and says which linter it
ran. And the limit, pinned beside it: a hook is a file in the repository, so
what it cannot prevent a reader still finds with its own `nopekit validate`.

* `ACandidateLandsOnlyLinted` — `candidate` runs the round, builds the commit,
  has `receive.validate_push` judge it and only then moves the line and the
  checked-out branch, in one transaction. A refusal (a name used twice, E23)
  moves no ref and leaves the branch where it was; a file staged beside the
  project, an unlisted identity and a detached HEAD each stop it before any
  commit is made. An evidence commit follows a candidate.
* `TheLocalHookJudgesEveryMove` — `init` installs the hook in a repository it
  starts; with it, `update-ref` and `commit` onto a line with a working commit
  are refused and the line stays; another's hook and a configured
  ``core.hooksPath`` are never written over; a shim whose script is gone refuses
  a line's move, says the command that fixes it, and lets every other ref move.
* `WhatTheHookCannotStopAReaderFinds` — the limit: with hooks switched off a
  hand-made commit moves the line, and `validate` on that repository refuses it.
* `TheLinterSaysWhichItIs` — the fingerprint is written into the commit and
  printed by ``validate --json``; a comment in the linter does not move it and a
  line of code does.

What these were written against: a `candidate` that committed and then judged
left a refused candidate on the branch, where every later candidate above it
was refused for its ancestor; a hook that trusted git's ``<old>`` read a
rewritten line as a new one (git gives zeros when the caller names no old
value); and a tree written from the whole index carried a file staged beside
the project into a candidate nobody listed it in.

Every child process goes through ``_env`` (`test_meta.NoSubprocessOutsideRun`).
Not an invariant class: ``skipTest`` where git is absent or too old for the
hook is allowed, as in `test_receive`.

Run:  PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_candidate.py'
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import unittest
from typing import Any

import _env
import _projects
from nopekit import cli, receive

PERSON = {"name": _env.IDENTITY["GIT_AUTHOR_NAME"], "email": _env.IDENTITY["GIT_AUTHOR_EMAIL"]}
LINE = "refs/heads/cand/bracket"
MAIN = "refs/heads/main"


def _git_version() -> tuple[int, ...]:
    proc = _env.git(["--version"], cwd=os.path.dirname(os.path.abspath(__file__)))
    words = proc.stdout.split()
    try:
        return tuple(int(part) for part in words[2].split(".")[:2])
    except (IndexError, ValueError):
        return (0, 0)


class _Project(_env.EnvCase):
    """The committed bracket as its own repository on ``main``, one person
    listed, that person's identity on every command."""

    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not on PATH")

    def project(self, *, people: Any = (PERSON,)) -> str:
        work = _projects.bracket_copy(os.path.join(self.tmp(), "bracket"), git=True,
                                      migrated=True)
        self.git(work, "branch", "-M", "main")
        path = os.path.join(work, ".nopekit", "project.json")
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["people"] = list(people)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
        self.git(work, "commit", "-q", "--allow-empty", "-am", "the people")
        return work

    def git(self, work: str, *args: str, code: int | None = 0) -> Any:
        proc = _env.git(list(args), cwd=work, identity=True)
        if code is not None:
            self.assertEqual(proc.returncode, code, f"git {' '.join(args)}: {proc.stderr}")
        return proc

    def nopekit(self, work: str, *args: str, code: int | None = None,
                identity: bool = True) -> Any:
        proc = _env.nopekit(list(args), cwd=work, identity=identity)
        if code is not None:
            self.assertEqual(proc.returncode, code,
                             f"nopekit {' '.join(args)}: {proc.stdout[-2000:]}{proc.stderr[-2000:]}")
        return proc

    def candidate(self, work: str, name: str, *, code: int | None = None,
                  subject: str = "a candidate", extra: tuple[str, ...] = ()) -> Any:
        return self.nopekit(work, "candidate", name, "--line", "bracket", "--model",
                            "test-model", "-m", subject, *extra, code=code)

    def tip(self, work: str, ref: str) -> str:
        proc = _env.git(["rev-parse", "--verify", "--quiet", ref], cwd=work)
        return proc.stdout.strip()

    def judged(self, work: str, ref: str = LINE) -> Any:
        """What a reader's own validator says of the line as it stands."""
        new = self.tip(work, ref)
        return receive.validate_push(work, [("0" * len(new), new, ref)])


class ACandidateLandsOnlyLinted(_Project):
    def test_it_lands_linted_on_the_line_and_the_branch(self):
        work = self.project()
        before = self.tip(work, MAIN)
        proc = self.candidate(work, "v1", code=0, subject="The bracket as a first candidate")
        new = self.tip(work, LINE)
        self.assertTrue(new and new != before)
        self.assertEqual(self.tip(work, MAIN), new, "the checked-out branch moved with the line")
        self.assertIn(f"candidate v1 on cand/bracket at {new[:12]}", proc.stdout)
        # Its parent is where the branch stood: nothing was rewritten.
        self.assertEqual(self.tip(work, f"{new}^"), before)
        # The work tree is that commit: nothing left staged or modified.
        self.assertEqual(self.git(work, "status", "--porcelain").stdout.strip(), "")
        message = self.git(work, "log", "-1", "--format=%B", new).stdout
        paragraphs = [p for p in message.strip().split("\n\n") if p.strip()]
        self.assertEqual(paragraphs[0], "The bracket as a first candidate")
        self.assertEqual(paragraphs[-1].splitlines(),
                         ["Nope-Schema: 1", "Nope-Kind: candidate", "Nope-Name: v1",
                          "Nope-Agent: designer", "Nope-Model: test-model"])
        # A reader's own copy of the validator accepts the line.
        found = self.judged(work)
        self.assertTrue(found.accepted, [receive.format_line(r) for one in found.refs
                                         for r in one.refusals])
        kinds = [(c.kind, c.name) for c in found.refs[0].commits]
        self.assertIn(("candidate", "v1"), kinds)

    def test_a_refusal_moves_no_ref(self):
        work = self.project()
        self.candidate(work, "v1", code=0)
        line, main = self.tip(work, LINE), self.tip(work, MAIN)
        # The same name again on the same line: E23.
        proc = self.candidate(work, "v1", code=1, subject="the same name again")
        self.assertIn("E23 ", proc.stdout)
        self.assertIn("no ref moved", proc.stdout)
        self.assertEqual(self.tip(work, LINE), line)
        self.assertEqual(self.tip(work, MAIN), main, "the branch did not take the refused commit")
        self.assertEqual(self.tip(work, "HEAD"), main)
        # And the next name lands on the same parent: the refused commit is on no ref.
        self.candidate(work, "v2", code=0, subject="the next name")
        self.assertEqual(self.tip(work, f"{self.tip(work, LINE)}^"), line)
        self.assertTrue(self.judged(work).accepted)

    def test_json_says_what_happened(self):
        work = self.project()
        doc = json.loads(self.candidate(work, "v1", code=0, extra=("--json",)).stdout)
        self.assertIs(doc["ok"], True)
        self.assertEqual((doc["candidate"], doc["kind"], doc["line"], doc["ref"]),
                         ("v1", "candidate", "bracket", LINE))
        self.assertEqual(doc["oid"], self.tip(work, LINE))
        self.assertEqual(doc["refusals"], [])
        self.assertEqual(doc["linter"]["digest"], receive.fingerprint())
        doc = json.loads(self.candidate(work, "v1", code=1, extra=("--json",)).stdout)
        self.assertIs(doc["ok"], False)
        self.assertIsNone(doc["oid"])
        self.assertEqual([r["rule"] for r in doc["refusals"]], ["E23"])

    def test_an_evidence_commit_follows_a_candidate(self):
        work = self.project()
        self.candidate(work, "v1", code=0)
        first = self.tip(work, LINE)
        proc = self.nopekit(work, "candidate", "--evidence", "--line", "bracket", "--model",
                            "test-model", "-m", "nothing new: an evidence commit", code=0)
        new = self.tip(work, LINE)
        self.assertIn(f"evidence on cand/bracket at {new[:12]}", proc.stdout)
        self.assertEqual(self.tip(work, f"{new}^"), first)
        self.assertNotIn("Nope-Name", self.git(work, "log", "-1", "--format=%B", new).stdout)
        self.assertTrue(self.judged(work).accepted)
        # An evidence commit takes no name.
        proc = self.nopekit(work, "candidate", "v9", "--evidence", "--line", "bracket",
                            "--model", "test-model", "-m", "named", code=2)
        self.assertIn("an evidence commit has no name", proc.stderr)

    def test_only_a_listed_person_and_only_on_a_branch(self):
        work = self.project(people=[])
        main = self.tip(work, MAIN)
        proc = self.candidate(work, "v1", code=2)
        self.assertIn("is not in `people`", proc.stderr)
        self.assertEqual((self.tip(work, MAIN), self.tip(work, LINE)), (main, ""))
        work = self.project()
        self.git(work, "checkout", "-q", "--detach")
        proc = self.candidate(work, "v1", code=2)
        self.assertIn("HEAD names no branch", proc.stderr)
        self.assertEqual(self.tip(work, LINE), "")

    def test_nothing_staged_beside_the_project_enters_a_candidate(self):
        repo = self.tmp()
        project = _projects.bracket_copy(os.path.join(repo, "sub", "proj"), migrated=True)
        path = os.path.join(project, ".nopekit", "project.json")
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["people"] = [PERSON]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        self.git(repo, "init", "-q", "-b", "main")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "base")
        with open(os.path.join(repo, "beside.txt"), "w", encoding="utf-8") as fh:
            fh.write("not the project's\n")
        self.git(repo, "add", "beside.txt")
        main = self.tip(repo, MAIN)
        proc = self.candidate(project, "v1", code=2)
        self.assertIn("staged, and not this candidate's to commit: /beside.txt", proc.stderr)
        self.assertEqual((self.tip(repo, MAIN), self.tip(repo, LINE)), (main, ""))

    def test_bad_names_are_refused_before_anything_runs(self):
        work = self.project()
        for args, said in ((("candidate", "has space", "--line", "bracket", "--model", "m",
                             "-m", "s"), "is not a candidate name"),
                           (("candidate", "v1", "--line", "a/b", "--model", "m", "-m", "s"),
                            "is not a line name"),
                           (("candidate", "v1", "--line", "bracket", "--model", "m", "-m", " "),
                            "-m takes the subject")):
            with self.subTest(args=args):
                proc = self.nopekit(work, *args, code=2)
                self.assertIn(said, proc.stderr)
        self.assertEqual(self.tip(work, LINE), "")


class TheLocalHookJudgesEveryMove(_Project):
    def setUp(self) -> None:
        super().setUp()
        if _git_version() < (2, 28):
            self.skipTest("git is older than 2.28: no reference-transaction hook")

    def hook_path(self, work: str) -> str:
        return os.path.join(work, ".git", "hooks", cli.HOOK_NAME)

    def test_init_installs_it_in_the_repository_it_starts(self):
        root = os.path.join(self.tmp(), "fresh")
        proc = _env.nopekit(["init", "--name", "fresh", "-C", root, "--json"], cwd=self.tmp(),
                            identity=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        path = self.hook_path(root)
        self.assertTrue(os.path.isfile(path), "init started the repository and left no hook")
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)
        with open(path, encoding="utf-8") as fh:
            self.assertIn(cli.HOOK_MARK, fh.read())
        self.assertEqual(self.nopekit(root, "hook", code=0).stdout.strip(),
                         f"lint hook: installed at {path}")
        # A repository that was already there is someone's: init writes no hook in it.
        repo = self.tmp()
        self.git(repo, "init", "-q")
        inner = os.path.join(repo, "proj")
        proc = _env.nopekit(["init", "--name", "inner", "-C", inner], cwd=self.tmp(),
                            identity=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(self.hook_path(repo)))

    def test_a_hand_made_move_is_refused_and_the_line_stays(self):
        work = self.project()
        self.nopekit(work, "hook", "install", code=0)
        self.candidate(work, "v1", code=0)
        line = self.tip(work, LINE)
        # A working commit on main is nobody's business ...
        self.git(work, "commit", "-q", "--allow-empty", "-m", "work by hand")
        hand = self.tip(work, MAIN)
        self.assertNotEqual(hand, line)
        # ... until it is moved onto the line.
        proc = self.git(work, "update-ref", LINE, hand, code=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("E24 ", proc.stderr)
        self.assertEqual(self.tip(work, LINE), line)
        # Standing on the line, `git commit` is the same move.
        self.git(work, "checkout", "-q", "cand/bracket")
        proc = self.git(work, "commit", "-q", "--allow-empty", "-m", "more by hand", code=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.tip(work, LINE), line)
        # A rewrite of the line, given no old value, is not read as a new line:
        # the hook reads the tip itself (git hands it zeros here).
        self.git(work, "checkout", "-q", "main")
        root = self.git(work, "rev-list", "--max-parents=0", "HEAD").stdout.split()[0]
        proc = self.git(work, "update-ref", LINE, root, code=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.tip(work, LINE), line)
        # And `candidate` still lands through the hook.
        self.candidate(work, "v2", code=0)
        self.assertNotEqual(self.tip(work, LINE), line)

    def test_it_never_writes_over_anothers_hook(self):
        work = self.project()
        path = self.hook_path(work)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        theirs = "#!/bin/sh\n# someone's own\nexit 0\n"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(theirs)
        proc = self.nopekit(work, "hook", "install", code=1)
        self.assertIn("exists and is not nopekit's, so nothing was written", proc.stdout)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), theirs)
        os.remove(path)
        # A configured hooks path is someone's arrangement too.
        shared = self.tmp()
        self.git(work, "config", "core.hooksPath", shared)
        proc = self.nopekit(work, "hook", "install", code=1)
        self.assertIn("core.hooksPath is set", proc.stdout)
        self.assertEqual(os.listdir(shared), [])
        self.assertFalse(os.path.exists(path))
        # `candidate` says so, and still judges what it commits.
        proc = self.candidate(work, "v1", code=0)
        self.assertIn("core.hooksPath is set", proc.stdout)
        self.assertTrue(self.judged(work).accepted)

    def test_a_shim_whose_script_is_gone_refuses_the_line_and_nothing_else(self):
        work = self.project()
        self.nopekit(work, "hook", "install", code=0)
        self.candidate(work, "v1", code=0)
        line = self.tip(work, LINE)
        path = self.hook_path(work)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        script = cli._hook_script()
        self.assertIn(script, text)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace(script, os.path.join(self.tmp(), "gone", "lint_ref.py")))
        # Any other ref moves.
        self.git(work, "commit", "-q", "--allow-empty", "-m", "work")
        proc = self.git(work, "update-ref", LINE, self.tip(work, MAIN), code=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("run: nopekit hook install", proc.stderr)
        self.assertEqual(self.tip(work, LINE), line)
        # `hook` sees it is nopekit's own and stale, and `install` repairs it.
        self.assertIn("runs another nopekit checkout's script",
                      self.nopekit(work, "hook", code=1).stdout)
        self.nopekit(work, "hook", "install", code=0)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), text)

    def test_doctor_names_a_line_with_no_hook(self):
        work = self.project()
        self.assertNotIn("lint hook", self.nopekit(work, "doctor").stdout,
                         "a repository with no line has no row")
        self.candidate(work, "v1", code=0)          # installs the hook on its way
        self.assertRegex(self.nopekit(work, "doctor").stdout, r"\[ok\s*\] lint hook")
        os.remove(self.hook_path(work))
        self.assertRegex(self.nopekit(work, "doctor").stdout,
                         r"\[warn\s*\] lint hook\s+not installed")


class WhatTheHookCannotStopAReaderFinds(_Project):
    def test_hooks_switched_off_move_the_line_and_validate_refuses_it(self):
        """The limit, pinned: the hook is a file whoever writes the repository
        can step around. What nopekit holds then is that the line no longer
        validates, for any reader with its own copy."""
        work = self.project()
        self.nopekit(work, "hook", "install", code=0)
        self.candidate(work, "v1", code=0)
        self.assertTrue(self.judged(work).accepted)
        self.git(work, "commit", "-q", "--allow-empty", "-m", "work by hand")
        hand = self.tip(work, MAIN)
        self.git(work, "-c", "core.hooksPath=/dev/null", "update-ref", LINE, hand)
        self.assertEqual(self.tip(work, LINE), hand, "the move went through unjudged")
        found = self.judged(work)
        self.assertFalse(found.accepted)
        self.assertIn("E24", [r.rule for one in found.refs for r in one.refusals])
        proc = self.nopekit(work, "validate", ".", LINE, "0", hand, code=1)
        self.assertIn("E24 ", proc.stdout)


class TheLinterSaysWhichItIs(_Project):
    def test_the_candidate_and_validate_name_the_same_linter(self):
        mark = receive.fingerprint()
        self.assertRegex(mark, r"^[0-9a-f]{64}$")
        work = self.project()
        self.candidate(work, "v1", code=0)
        new = self.tip(work, LINE)
        message = self.git(work, "log", "-1", "--format=%B", new).stdout
        self.assertIn(f"Linted before the line moved: nopekit {cli.__version__}, "
                      f"linter {mark[:12]}.", message)
        doc = json.loads(self.nopekit(work, "validate", ".", LINE, "0", new, "--json",
                                      code=0).stdout)
        self.assertEqual(doc["linter"], {"nopekit": cli.__version__, "digest": mark})

    def test_a_comment_does_not_move_it_and_code_does(self):
        def fingerprint_of(edit: str) -> str:
            src = os.path.join(self.tmp(), "src")
            shutil.copytree(os.path.join(_env.SRC, "nopekit"), os.path.join(src, "nopekit"),
                            ignore=shutil.ignore_patterns("__pycache__", "site_template"))
            if edit:
                with open(os.path.join(src, "nopekit", "receive.py"), "a",
                          encoding="utf-8") as fh:
                    fh.write(edit)
            proc = _env.run([sys.executable, "-c",
                             "from nopekit import receive; print(receive.fingerprint())"],
                            cwd=self.tmp(), env={"PYTHONPATH": src})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()

        base = fingerprint_of("")
        self.assertEqual(base, receive.fingerprint())
        self.assertEqual(fingerprint_of("\n# a comment changes no rule\n"), base)
        self.assertNotEqual(fingerprint_of("\nMAX_BLOB_BYTES = 1\n"), base)


if __name__ == "__main__":
    unittest.main()
