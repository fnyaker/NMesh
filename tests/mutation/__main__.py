"""Take a check out, and see the suite notice.

    python -m tests.mutation                      # the whole catalogue (what CI runs)
    python -m tests.mutation cert-signature M09   # some entries
    python -m tests.mutation --file src/cert.py   # the entries about one file
    python -m tests.mutation --list
    python -m tests.mutation --diff origin/version-1 tests/test_x.py tests/test_y.py

The last form makes its own mutants from the lines changed since the given
revision and runs the tests named after it. Every run happens in copies of the
tree: the working tree is never written to. Exit status is 0 only when every
mutant was noticed, and the tests were green before anything was altered.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import time

from .catalogue import ROOT, CatalogueError, Mutation, load
from .generate import mutants

_IGNORED = shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", "data",
                                  ".pytest_cache", "node_modules", ".claude")
_LIMIT = 300.0


def _pytest(tree: pathlib.Path, tests, extra=()) -> subprocess.CompletedProcess:
    # No bytecode: a .pyc is trusted on its source's size and mtime in seconds,
    # so two mutants of equal length written in one second would run as one.
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n0", "-p", "no:cacheprovider",
         "--tb=no", "--timeout=60", "--timeout-method=signal", *extra, *tests],
        cwd=tree, env=env, capture_output=True, text=True, timeout=_LIMIT)


def judge(tree: pathlib.Path, mutation: Mutation) -> str:
    """'' if every listed test file noticed, else what went wrong."""
    before = mutation.apply(tree)
    try:
        for test in mutation.tests:
            try:
                run = _pytest(tree, [test], ("-x",))
            except subprocess.TimeoutExpired:
                continue                       # the mutant hung: noticed
            if run.returncode == 0:
                return f"SURVIVED {test}"
            if run.returncode != 1:            # collection error, no such test
                return f"BROKEN {test}: {run.stdout.strip().splitlines()[-1:]}"
        return ""
    finally:
        (tree / mutation.file).write_text(before, encoding="utf-8")


def judge_any(tree: pathlib.Path, mutation: Mutation) -> str:
    """For a generated mutant: one red test among all of them is enough."""
    before = mutation.apply(tree)
    try:
        run = _pytest(tree, mutation.tests, ("-x",))
        return "" if run.returncode in (1, 2) else "SURVIVED"
    except subprocess.TimeoutExpired:
        return ""
    finally:
        (tree / mutation.file).write_text(before, encoding="utf-8")


def _not_green(trees: queue.Queue, tests) -> list[str]:
    """What fails before anything is altered. One run per test file, a tree each:
    the catalogue names more tests than one process can run within the limit."""
    files: dict[str, list[str]] = {}
    for test in tests:
        files.setdefault(test.partition("::")[0], []).append(test)

    def one(named) -> str:
        tree = trees.get()
        try:
            run = _pytest(tree, named)
            return run.stdout[-1500:] or f"exit {run.returncode}" if run.returncode else ""
        except subprocess.TimeoutExpired:
            return f"over {_LIMIT:.0f} s: {named[0].partition('::')[0]}"
        finally:
            trees.put(tree)

    with concurrent.futures.ThreadPoolExecutor(trees.qsize()) as pool:
        return [said for said in pool.map(one, files.values()) if said]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tests.mutation", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="entry ids, or test files with --diff")
    ap.add_argument("--file", help="only the entries about this source file")
    ap.add_argument("--diff", metavar="REV", help="mutate the lines changed since REV")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1)
    args = ap.parse_args(argv)

    if args.diff:
        if not args.names:
            ap.error("--diff needs the test files that should notice")
        chosen, judged = mutants(ROOT, args.diff, tuple(args.names)), judge_any
    else:
        chosen, judged = load(), judge
        if unknown := set(args.names) - {m.id for m in chosen}:
            ap.error(f"no such entry: {', '.join(sorted(unknown))}")
        chosen = [m for m in chosen if (not args.names or m.id in args.names)
                  and (not args.file or m.file == args.file)]
    if args.list:
        for m in chosen:
            print(f"{m.id:38} {m.file:30} {m.what}")
        return 0
    if not chosen:
        print("nothing to mutate")
        return 0 if args.diff else 2

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="nmesh-mutation-") as scratch:
        trees: queue.Queue = queue.Queue()
        for index in range(max(1, min(args.jobs, len(chosen)))):
            tree = pathlib.Path(scratch) / f"tree{index}"
            shutil.copytree(ROOT, tree, ignore=_IGNORED, symlinks=True)
            trees.put(tree)

        if red := _not_green(trees, sorted({t for m in chosen for t in m.tests})):
            print("\n".join(red))
            print("the tests are not green on the unaltered tree: nothing to conclude")
            return 2

        def one(mutation: Mutation) -> tuple[Mutation, str]:
            tree = trees.get()
            try:
                return mutation, judged(tree, mutation)
            except CatalogueError as exc:
                return mutation, f"STALE {exc}"
            finally:
                trees.put(tree)

        bad = []
        with concurrent.futures.ThreadPoolExecutor(trees.qsize()) as pool:
            for done in concurrent.futures.as_completed([pool.submit(one, m) for m in chosen]):
                mutation, verdict = done.result()
                print(f"{verdict or 'noticed':12} {mutation.id}  {mutation.what}", flush=True)
                if verdict:
                    bad.append(mutation.id)
    print(f"{len(chosen) - len(bad)} of {len(chosen)} mutants noticed "
          f"in {time.monotonic() - started:.0f} s")
    if bad:
        print("not noticed: " + ", ".join(sorted(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
