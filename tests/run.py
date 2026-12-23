# SPDX-License-Identifier: Apache-2.0
"""Parallel stdlib-only unittest runner for nopekit.

Runs test modules across worker processes (spawn context, no third-party
dependencies, no subprocess module) so the fast tier finishes in ~15-25 s and
the full 3,650-test suite finishes in ~1-2 min instead of ~20 min.

Usage:
    PYTHONPATH=src python3 -m tests.run                 # full suite in parallel
    PYTHONPATH=src python3 -m tests.run --fast          # fast tier in parallel
    PYTHONPATH=src python3 -m tests.run test_meta ...   # specific modules/targets
    PYTHONPATH=src python3 -m tests.run -j 4 -v         # tune workers / verbose
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import io
import multiprocessing
import os
import sys
import time
import unittest
from collections import defaultdict

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(REPO_DIR, "src")


def _ensure_paths() -> None:
    for path in (SRC_DIR, TESTS_DIR):
        if path not in sys.path:
            sys.path.insert(0, path)


def _run_bucket(args: tuple[str, list[str]]) -> dict:
    """Worker entrypoint: run one module's test targets in an isolated process."""
    bucket, targets = args
    _ensure_paths()
    t0 = time.perf_counter()
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    load_errors: list[tuple[str, str]] = []
    for name in targets:
        try:
            suite.addTests(loader.loadTestsFromName(name))
        except Exception:
            import traceback
            load_errors.append((name, traceback.format_exc()))

    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=1)
    result = runner.run(suite)
    elapsed = time.perf_counter() - t0

    failures = [(str(t), tb) for t, tb in result.failures]
    errors = [(str(t), tb) for t, tb in result.errors] + load_errors
    return {
        "bucket": bucket,
        "ran": result.testsRun,
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "failures": failures,
        "errors": errors,
        "elapsed": elapsed,
        "ok": result.wasSuccessful() and not load_errors,
    }


def _group_targets(targets: list[str]) -> list[tuple[str, list[str]]]:
    """Group dotted test targets by module.ClassName (or module) for finer parallelism."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for target in targets:
        parts = target.split(".")
        key = ".".join(parts[:2]) if len(parts) >= 2 else parts[0]
        grouped[key].append(target)
    # Schedule historically heavy buckets first to minimize tail latency.
    heavy = (
        "test_packs.NegativeControlsFire",
        "test_packs.ControlsAreSealed",
        "test_admission",
        "test_pcb_kicad",
        "test_records",
        "test_staleness",
        "test_firmware_ci",
        "test_mutation",
        "test_physical",
        "test_receive",
        "test_site_truth",
        "test_packs",
        "test_prerequisites",
        "test_cfd_views",
        "test_aero_openfoam",
        "test_export",
    )
    rank = {name: i for i, name in enumerate(heavy)}
    items = list(grouped.items())
    items.sort(key=lambda kv: (rank.get(kv[0], rank.get(kv[0].split(".")[0], len(heavy))), kv[0]))
    return items


def run_targets(
    targets: list[str],
    *,
    jobs: int = 0,
    verbose: bool = False,
) -> int:
    """Run ``targets`` across ``jobs`` worker processes; return 0 on success."""
    _ensure_paths()
    buckets = _group_targets(targets)
    if not buckets:
        sys.stderr.write("No tests selected.\n")
        return 1

    workers = jobs if jobs > 0 else min(os.cpu_count() or 4, 12, len(buckets))
    t0 = time.perf_counter()

    results: list[dict] = []
    if workers <= 1 or len(buckets) == 1:
        for bucket in buckets:
            res = _run_bucket(bucket)
            results.append(res)
            _print_progress(res, verbose)
    else:
        ctx = multiprocessing.get_context("spawn")
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
            futs = [ex.submit(_run_bucket, b) for b in buckets]
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                results.append(res)
                _print_progress(res, verbose)

    total_wall = time.perf_counter() - t0
    total_ran = sum(r["ran"] for r in results)
    total_skip = sum(r["skipped"] for r in results)
    total_fail = sum(len(r["failures"]) for r in results)
    total_err = sum(len(r["errors"]) for r in results)

    for r in results:
        for test_id, tb in r["errors"]:
            sys.stderr.write(f"\n{'=' * 70}\nERROR: {test_id} ({r['bucket']})\n{'-' * 70}\n{tb}\n")
        for test_id, tb in r["failures"]:
            sys.stderr.write(f"\n{'=' * 70}\nFAIL: {test_id} ({r['bucket']})\n{'-' * 70}\n{tb}\n")

    parts = [f"Ran {total_ran} tests in {total_wall:.2f}s ({workers} workers)"]
    status = "OK" if (total_fail == 0 and total_err == 0) else "FAILED"
    detail = []
    if total_fail:
        detail.append(f"failures={total_fail}")
    if total_err:
        detail.append(f"errors={total_err}")
    if total_skip:
        detail.append(f"skipped={total_skip}")
    suffix = f" ({', '.join(detail)})" if detail else ""
    sys.stderr.write(f"\n{'-' * 70}\n{parts[0]}\n\n{status}{suffix}\n")
    return 0 if (total_fail == 0 and total_err == 0) else 1


def _print_progress(res: dict, verbose: bool) -> None:
    if verbose or not res["ok"]:
        tag = "ok" if res["ok"] else "FAIL"
        skip = f", {res['skipped']} skipped" if res["skipped"] else ""
        sys.stderr.write(
            f"  [{tag:4s}] {res['bucket']:<34} {res['ran']:>4} tests ({res['elapsed']:5.2f}s{skip})\n"
        )
        sys.stderr.flush()


#: Heavy modules sharded by TestCase class during full discovery so long
#: single-module tail runs (e.g. test_mutation, test_admission, test_pcb_kicad)
#: fan out across all worker cores.
_CLASS_SHARD_MODULES = frozenset({
    "test_admission",
    "test_aero_openfoam",
    "test_cfd_views",
    "test_doctor",
    "test_export",
    "test_firmware_ci",
    "test_mutation",
    "test_packs",
    "test_pcb_kicad",
    "test_physical",
    "test_prerequisites",
    "test_receive",
    "test_records",
    "test_site_truth",
    "test_staleness",
})


def _test_classes_in(module_name: str) -> list[str]:
    """Top-level TestCase subclasses in ``tests/<module_name>.py`` via AST (no import)."""
    path = os.path.join(TESTS_DIR, f"{module_name}.py")
    try:
        tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    except (OSError, SyntaxError):
        return []
    classes: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        has_test = any(
            isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) and ch.name.startswith("test_")
            for ch in node.body
        )
        if has_test:
            classes.append(f"{module_name}.{node.name}")
    return classes


def discover_modules() -> list[str]:
    """Every ``test_*.py`` module under ``tests/``, sharding heavy modules by class."""
    out: list[str] = []
    for fn in sorted(os.listdir(TESTS_DIR)):
        if not (fn.startswith("test_") and fn.endswith(".py")):
            continue
        mod = fn[:-3]
        if mod in _CLASS_SHARD_MODULES:
            sharded = _test_classes_in(mod)
            if sharded:
                out.extend(sharded)
                continue
        out.append(mod)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run nopekit tests in parallel (stdlib only).")
    ap.add_argument("targets", nargs="*", help="Test modules or dotted names (default: all test_*.py)")
    ap.add_argument("--fast", action="store_true", help="Run the fast invariant tier (tests.fast)")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="Worker processes (default: auto, up to 12)")
    ap.add_argument("--serial", action="store_true", help="Run in a single process (-j 1)")
    ap.add_argument("-v", "--verbose", action="store_true", help="Print per-module timing")
    args = ap.parse_args(argv)

    _ensure_paths()
    if args.fast:
        import fast as fast_mod
        targets = ["fast.FastTierHoldsEveryInvariant", *fast_mod.FAST]
    elif args.targets:
        targets = [t[6:] if t.startswith("tests.") else t for t in args.targets]
    else:
        targets = discover_modules()

    jobs = 1 if args.serial else args.jobs
    return run_targets(targets, jobs=jobs, verbose=args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
