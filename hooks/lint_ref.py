#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The local lint hook's body: every move of a ``cand/*`` line is judged
before it lands, in the clone, as Eddy's pre-receive hook judges a push.

Git runs a repository's ``reference-transaction`` hook before any ref moves,
whatever moved it (``commit``, ``update-ref``, ``branch -f``, ``rebase``), and
a non-zero exit in its ``prepared`` state aborts the move. ``nopekit hook
install`` writes that hook as a short sh shim, which passes only the
``prepared`` state and only lines naming ``refs/heads/cand/``, and hands them
here on stdin as git gave them: ``<old> <new> <ref>``.

What this script adds before it calls ``nopekit validate``: the ref's tip NOW.
Git's ``<old>`` is what the caller expected, and is all zeros when the caller
named none (``update-ref <ref> <new>``), so a rewrite of a line would read as a
new line and pass E04. In ``prepared`` the ref has not moved, so its tip is
read from the repository and put in ``<old>``'s place.

The exit contract is ``server/pre-receive``'s, not ``stop.py``'s: a crash, an
import that fails or a git that does not answer refuses the move — a crash is
never an acceptance. Only ``cand/*`` moves reach it, so a broken hook stops
no other commit. Run as a script, never ``-m`` (the cwd is a repository whose
files an agent writes); the lines below drop every empty or relative path
entry and put this checkout's ``src`` first.

What it does not hold: a hook is a file in ``.git/hooks``, and whoever can
write the repository can remove it or run git with ``core.hooksPath`` pointed
elsewhere. It stops the hand-made commit, not the determined one; a reader
that runs its own ``nopekit validate`` finds that one (the Eddy contract's
section 15).
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(os.path.dirname(_HERE), "src")
sys.path[:] = [_SRC] + [e for e in sys.path if e and os.path.isabs(e) and e not in (_HERE, _SRC)]

CAND = "refs/heads/cand/"


def run() -> int:
    try:
        given = sys.stdin.read()
        repo = os.getcwd()
        # Hook output reaches the person on stderr; stdout is not shown by
        # every git command that fires this hook.
        sys.stdout = sys.stderr
        from nopekit import vcs
        moves: list[str] = []
        for line in given.splitlines():
            words = line.split()
            if len(words) != 3 or not words[2].startswith(CAND):
                continue
            _expected, new, ref = words
            tips = vcs.ref_tips(repo, ref)
            if tips is None:
                sys.stderr.write(f"nopekit lint hook: git did not say where {ref} is; "
                                 "the move is refused\n")
                return 1
            moves.append(f"{tips.get(ref) or '0' * len(new)} {new} {ref}")
        if not moves:
            return 0
        import io
        sys.stdin = io.StringIO("\n".join(moves) + "\n")
        from nopekit.cli import main
        return main(["validate", repo, "--stdin"])
    except BaseException as exc:  # noqa: BLE001 — a SystemExit from a failed import included
        first = (str(exc).splitlines() or [""])[0]
        sys.stderr.write(f"nopekit lint hook crashed ({type(exc).__name__}: {first}); "
                         "the move is refused — a crash is never an acceptance\n")
        return 1


if __name__ == "__main__":
    sys.exit(run())
