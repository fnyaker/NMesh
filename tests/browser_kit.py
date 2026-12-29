"""Where the tests that run a page find a browser, asked in one place.

Playwright is either node's own package or the one the Python package carries
(what CI installs, from `docker/requirements-test.lock`); the browser is
`NMESH_CHROMIUM` where the system provides it, else the one Playwright brought."""

import functools
import importlib.util
import os
import pathlib
import shutil
import subprocess

import pytest

NODE = shutil.which("node")
_PROBE = ("const {chromium} = require(process.env.NMESH_PLAYWRIGHT);"
          "process.exit(require('fs').existsSync("
          "process.env.NMESH_CHROMIUM || chromium.executablePath()) ? 0 : 1)")


def _candidates():
    env = dict(os.environ)
    npm = shutil.which("npm")
    if npm:
        found = subprocess.run([npm, "root", "-g"], capture_output=True, text=True,
                               timeout=60).stdout.strip()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), found]))
    yield {**env, "NMESH_PLAYWRIGHT": "playwright"}
    spec = importlib.util.find_spec("playwright")
    if spec is not None and spec.origin:
        driver = pathlib.Path(spec.origin).with_name("driver") / "package"
        yield {**env, "NMESH_PLAYWRIGHT": str(driver)}


@functools.lru_cache(maxsize=1)
def _found():
    if NODE is None:
        return None
    return next((env for env in _candidates() if subprocess.run(
        [NODE, "-e", _PROBE], capture_output=True, env=env,
        timeout=60).returncode == 0), None)


def browser_env() -> dict:
    """The environment a page suite runs in. Without a browser the test is
    skipped on somebody's machine and fails in CI, where nobody reads skips."""
    env = _found()
    if env is None:
        said = "node with playwright and chromium is needed to run the pages"
        if os.environ.get("CI"):
            pytest.fail(said)
        pytest.skip(said)
    return dict(env)
