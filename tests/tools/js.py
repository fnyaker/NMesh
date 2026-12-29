"""Run a page's script under node, from a test.

A check that needs `node` is skipped on a machine without it — and must never be
skipped in CI: the suite went on reporting success for months while nothing had
parsed a page's script. So where the environment says `CI`, a missing `node` is
a failure.

    @needs_node
    def test_it(...):
        run_node(suite, argument)
"""
import os
import shutil
import subprocess

import pytest

NODE = shutil.which("node")
IN_CI = os.environ.get("CI", "").lower() not in ("", "0", "false")

needs_node = pytest.mark.skipif(NODE is None and not IN_CI,
                                reason="node is needed to run the pages' scripts")


def run_node(*arguments, script: str | None = None, timeout: float = 100) -> str:
    """Run ``node`` with these arguments, or ``script`` from its standard input;
    fail with what it printed, or return its standard output."""
    if NODE is None:
        pytest.fail("node is not installed, and in CI the pages' scripts are "
                    "checked, not skipped: install node in the test image")
    result = subprocess.run([NODE, *map(str, arguments)], input=script or "",
                            capture_output=True, text=True, encoding="utf-8",
                            timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout
