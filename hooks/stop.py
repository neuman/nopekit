# SPDX-License-Identifier: Apache-2.0
"""The plugin's Stop hook: ``nopekit round --hook`` with the session's working
directory kept off the import path.

``hooks.json`` runs this file as a script. What slipped through (review of
architecture phase 6): the hook ran ``python3 -m nopekit round --hook``, and
``-m`` puts the current directory FIRST on ``sys.path``, ahead of PYTHONPATH and
the standard library. The hook fires at the end of every turn in every
repository the plugin is installed for, so a ``difflib.py`` in the session's
cwd ran as code — and one that raised ``SystemExit(2)`` blocked the turn, before
the hook's catch-all could run; an innocent ``types.py``, ``queue.py`` or
``select.py``, or a ``nopekit/`` directory, crashed the hook with a traceback
and no message, or ran the wrong nopekit.

Run as a script, Python puts this file's directory first, never the cwd. The
lines below then drop any empty or relative entry an environment left (each
means "the cwd"), put the plugin's own ``src`` first, and turn a failure to
import nopekit into the one-line ``systemMessage`` the hook promises, exit 0.

*Rejected:* ``PYTHONSAFEPATH=1`` / ``python3 -P`` (Python 3.11+; nopekit
supports 3.10); ``python3 -I`` (it drops user site-packages, so a mesh pack's
``trimesh`` installed with ``pip --user`` would read SKIPPED in the hook and
checked in the shell, flipping every round); the same lines as a ``-c``
one-liner inside ``hooks.json`` (untestable, and unreadable in a JSON string).

Nothing but builtins and modules already loaded at startup is imported before
``sys.path`` is set.

One script for the plugin's four hosts. Claude Code and Codex run it from
``hooks/hooks.json`` with no argument: Codex reads Claude Code's hook format, sets
``CLAUDE_PLUGIN_ROOT`` for a plugin's hook, and takes the same one JSON object
(it refuses any key outside Claude Code's set). Cursor runs it from
``hooks/cursor-hooks.json`` with ``--cursor``: Cursor's stop hook has no message key —
its one key, ``followup_message``, is submitted as the next prompt, so a round
said there would start another turn, and another round, up to its loop limit.
Antigravity runs it from root ``hooks.json`` with ``--antigravity``: Antigravity's
``Stop`` hook runs in the plugin root with the project directory in stdin JSON
(``cwd`` / ``workspacePaths``) and parses stdout strictly as protojson (``decision``
/ ``reason``, where ``"continue"`` loops). Under ``--cursor`` or ``--antigravity``
the paragraph goes to stderr and stdout is ``{}``.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(os.path.dirname(_HERE), "src")
sys.path[:] = [_SRC] + [entry for entry in sys.path
                        if entry and os.path.isabs(entry) and entry not in (_HERE, _SRC)]


def _say(message: dict) -> None:
    import json
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _read_stdin() -> str:
    stream = sys.stdin
    try:
        if stream is None or stream.isatty():
            return ""
    except (AttributeError, ValueError, OSError):
        return ""
    try:
        return stream.read(1 << 20) or ""
    except (OSError, ValueError):
        return ""


def _stdin_dirs(raw_stdin: str) -> list[str]:
    if not raw_stdin or not raw_stdin.strip():
        return []
    import json
    try:
        data = json.loads(raw_stdin)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for key in ("cwd",):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val)
    for key in ("workspacePaths", "workspace_roots"):
        vals = data.get(key)
        if isinstance(vals, list):
            for val in vals:
                if isinstance(val, str) and val.strip():
                    out.append(val)
    return out


def _project_venv_python(cwd: str) -> str | None:
    """Return the project's ``.venv/bin/python`` (or ``venv/bin/python``) when
    ``cwd`` is inside a nopekit project that has one, else ``None``."""
    cur = os.path.abspath(cwd)
    while True:
        if os.path.isfile(os.path.join(cur, ".nopekit", "project.json")):
            for name in (".venv", "venv"):
                for sub in (("bin", "python"), ("bin", "python3"), ("Scripts", "python.exe")):
                    cand = os.path.join(cur, name, *sub)
                    if os.path.isfile(cand) and os.access(cand, os.X_OK):
                        return cand
            return None
        if os.path.exists(os.path.join(cur, ".git")):
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _find_venv(candidates: list[str]) -> str | None:
    for start in candidates:
        if start and os.path.isdir(start):
            found = _project_venv_python(start)
            if found:
                return found
    return None


def run(argv: list | None = None) -> int:
    """`cli.main(["round", "--hook"])`, which prints its one JSON object and
    returns 0; anything that escapes it, or stops nopekit importing, becomes
    one ``systemMessage`` line. Always 0: Claude Code and Codex read exit 2 as
    "block". With ``--cursor`` or ``--antigravity``, that object's message goes
    to stderr and stdout is ``{}``."""
    import io
    argv = sys.argv[1:] if argv is None else argv
    raw_stdin = _read_stdin()
    if os.environ.get("NOPEKIT_STOP_REEXEC") != "1":
        dirs = _stdin_dirs(raw_stdin)
        try:
            dirs.append(os.getcwd())
        except OSError:
            pass
        venv_py = _find_venv(dirs)
        if venv_py and os.path.realpath(venv_py) != os.path.realpath(sys.executable):
            import subprocess
            env = dict(os.environ)
            env["NOPEKIT_STOP_REEXEC"] = "1"
            try:
                subprocess.run([venv_py, os.path.abspath(__file__), *argv],
                               input=raw_stdin, text=True, env=env, check=False)
                return 0
            except OSError:
                pass
    sys.stdin = io.StringIO(raw_stdin)
    if "--cursor" not in argv and "--antigravity" not in argv:
        return _round()
    real, caught = sys.stdout, io.StringIO()
    sys.stdout = caught
    try:
        _round()
    finally:
        sys.stdout = real
    import json
    for line in caught.getvalue().splitlines():
        try:
            said = json.loads(line).get("systemMessage")
        except (ValueError, AttributeError):
            said = line
        if said:
            sys.stderr.write(str(said) + "\n")
    _say({})
    return 0


def _round() -> int:
    """The hook's body, saying its one JSON object on ``sys.stdout``."""
    try:
        from nopekit.cli import main
    except BaseException as exc:  # noqa: BLE001 — the hook never fails the turn
        line = (str(exc).strip().splitlines() or ["no message"])[0]
        _say({"systemMessage": f"nopekit round could not start ({type(exc).__name__}: "
                               f"{line}); nothing was committed."})
        return 0
    try:
        main(["round", "--hook"])
    except BaseException as exc:  # noqa: BLE001
        line = (str(exc).strip().splitlines() or ["no message"])[0]
        _say({"systemMessage": f"nopekit round crashed ({type(exc).__name__}: {line}); "
                               f"the round may be incomplete."})
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
