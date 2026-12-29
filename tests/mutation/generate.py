"""Mutants of the lines a change touched, made from the syntax tree.

The catalogue guards mechanisms somebody thought of. This finds the ones nobody
did: every condition, comparison, returned value and bare call on a changed line
is altered in turn, and a mutant no test notices is a line no test needs.
A survivor is a question, not a verdict: some mutants change nothing observable.
"""
from __future__ import annotations

import ast
import pathlib
import re
import subprocess

from .catalogue import Mutation

_COMPARE = {ast.Eq: "!=", ast.NotEq: "==", ast.Lt: "<=", ast.LtE: "<",
            ast.Gt: ">=", ast.GtE: ">", ast.In: "not in", ast.NotIn: "in",
            ast.Is: "is not", ast.IsNot: "is"}
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
# A line that only writes a log or a comment for people is not worth a mutant.
_QUIET = ("faults.", "print", "log.", "logger.", "self._log")


def changed_lines(root: pathlib.Path, base: str) -> dict[str, set[int]]:
    """Lines of `src/` and `scripts/` that differ from the merge base with *base*."""
    diff = subprocess.run(
        ["git", "diff", "--unified=0", "--no-color", "--no-ext-diff", "--merge-base",
         base, "--", "src/*.py", "scripts/*.py"],
        cwd=root, check=True, capture_output=True, text=True).stdout
    lines: dict[str, set[int]] = {}
    current: set[int] = set()
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = lines.setdefault(line[6:], set()) if line != "+++ /dev/null" else set()
        elif match := _HUNK.match(line):
            start, count = int(match[1]), int(match[2] or 1)
            current.update(range(start, start + count))
    return {name: found for name, found in lines.items() if found}


def _span(source: bytes, starts: list[int], node: ast.AST) -> tuple[int, int]:
    return (starts[node.lineno - 1] + node.col_offset,
            starts[node.end_lineno - 1] + node.end_col_offset)


def _edits(tree: ast.AST, text):
    """(node to replace, replacement, what it says) for each thing worth altering."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.While, ast.IfExp)):
            yield node.test, f"not ({text(node.test)})", "condition reversed"
            if isinstance(node, ast.If):
                yield node.test, "False", "condition never true"
        elif isinstance(node, ast.BoolOp):
            for index, value in enumerate(node.values):
                neutral = "True" if isinstance(node.op, ast.And) else "False"
                yield value, neutral, f"operand {index + 1} ignored"
        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            swapped = _COMPARE[type(node.ops[0])]
            yield (node, f"{text(node.left)} {swapped} {text(node.comparators[0])}",
                   f"comparison became `{swapped}`")
        elif isinstance(node, ast.Return) and node.value is not None:
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, bool):
                yield node.value, str(not node.value.value), "returned value reversed"
            elif not (isinstance(node.value, ast.Constant) and node.value.value is None):
                yield node.value, "None", "returns None"
        elif isinstance(node, ast.Expr) and isinstance(node.value, (ast.Call, ast.Await)):
            if not text(node.value).removeprefix("await ").startswith(_QUIET):
                yield node, "pass", "call removed"
        elif isinstance(node, ast.Raise):
            yield node, "pass", "raise removed"


def mutants(root: pathlib.Path, base: str, tests: tuple[str, ...]) -> list[Mutation]:
    """One mutation per alteration of a changed line. `old` is the whole
    file: a snippet as short as `x > 0` is rarely unique."""
    out = []
    for name, lines in sorted(changed_lines(root, base).items()):
        path = root / name
        if not path.exists():
            continue
        source = path.read_bytes()
        starts = [0]
        for line in source.splitlines(keepends=True):
            starts.append(starts[-1] + len(line))
        tree = ast.parse(source)

        def text(node):
            begin, end = _span(source, starts, node)
            return source[begin:end].decode()

        seen = set()
        for node, new, what in _edits(tree, text):
            if node.lineno not in lines:
                continue
            begin, end = _span(source, starts, node)
            if (begin, end, new) in seen:
                continue
            seen.add((begin, end, new))
            changed = (source[:begin] + new.encode() + source[end:]).decode()
            try:
                ast.parse(changed)
            except SyntaxError:
                continue
            snippet = " ".join(text(node).split())[:70]
            out.append(Mutation(f"{name}:{node.lineno}:{node.col_offset}:{new[:12]}",
                                f"{what}: {snippet}", name, source.decode(), changed, tests))
    return out
