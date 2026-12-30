"""An installation in a temporary directory, for the tests of `src/boot.py`:
trees of a few lines, packages that are JSON, environments that are a link."""
import json
import os
import signal
import sys

from src import boot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIPPED = ("src/boot.py", "scripts/entry.sh")


def files(version, label=None, **extra):
    """A program's files, each saying which version it is."""
    label = label or version
    out = {"src/version.py": f'__version__ = "{version}"\n', "src/mod.py": f"# {label}\n",
           "scripts/nmesh_node.py": f"# {label}\n", "start.sh": f"# {label}\n",
           "requirements.txt": extra.get("requirements", "same\n"),
           "scripts/liboqs.lock": "same\n"}
    for name in SHIPPED:
        with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
            out[name] = handle.read() + f"\n# {label}\n"
    return out


def write_tree(root, content):
    for name, text in content.items():
        path = os.path.join(str(root), name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, 0o700 if name.endswith(".sh") else 0o600)
    return str(root)


class World(boot.Versions):
    """`Versions` with the two things a unit test has none of: a machine to
    install packages on, and signatures."""
    fails = ""                      # "build" or "try"

    def __init__(self, root, user=""):
        self.said = []
        os.makedirs(os.path.join(str(root), "app"), exist_ok=True)
        super().__init__(os.path.join(str(root), "app"), os.path.join(str(root), "data"),
                         user, self.said.append)
        self.home = str(root)
        self.built = []

    def _python_minor(self):
        return "3.13"

    def _build(self, tree, env_dir):
        self.built.append(os.path.basename(env_dir))
        if self.fails == "build":
            raise boot.UpdateError("no network")
        os.makedirs(os.path.join(env_dir, "venv", "bin"))
        os.symlink(sys.executable, os.path.join(env_dir, "venv", "bin", "python"))

    def _run(self, argv, tree, env, timeout, **_kwargs):
        if self.fails == "try" and "--help" in argv:
            return 1, ["ImportError: no module"]
        if not os.path.exists(argv[0]):
            return 127, ["no such file"]
        return 0, ["ok"]

    def _helper(self, action, **paths):
        with open(paths["artifact"], encoding="utf-8") as handle:
            artifact = handle.read()
        if action == "unpack":
            write_tree(paths["dest"], json.loads(artifact))
            return {}
        with open(paths["envelope"], encoding="utf-8") as handle:
            info = json.load(handle)
        info["sha256"] = boot.hashlib.sha256(artifact.encode()).hexdigest()
        info["newer"] = boot._numbers(info["version"]) > boot._numbers(paths["than"])
        info["same"] = info["version"] == paths["than"]
        return info

    # -- what a test does ------------------------------------------------------

    def package(self, version, accepted=1, release_id="ab" * 32, **extra):
        directory = os.path.join(self.home, "download")
        os.makedirs(directory, exist_ok=True)
        content = files(version, **extra)
        paths = [os.path.join(directory, name) for name in ("e.json", "a.nmpkg")]
        for path, doc in zip(paths, ({"version": version, "accepted": accepted,
                                      "id": release_id}, content)):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(doc, handle)
        return paths

    def install(self, version, needs_link=False, person=True, **extra):
        self.request_install(*self.package(version, **extra), version,
                             person=person, needs_link=needs_link)
        return self.step()

    def fresh(self, version="0.5.0"):
        self.install_tree(write_tree(os.path.join(self.home, "checkout-" + version),
                                     files(version)))
        return self

    def start(self):
        """A start and what it runs: the version whose files are all its own."""
        self.step()
        return self.whole()

    def whole(self):
        """The version in place, after checking that it could be started."""
        with open(self._path("start.sh"), encoding="utf-8") as handle:
            entry = handle.read()
        tree = self._path("current")
        if "nmesh-entry" not in entry:
            tree = self.prefix              # the old layout still starts itself
        else:
            assert self._ready(self.current())
            assert os.path.isfile(os.path.join(tree, ".env", "venv", "bin", "python"))
            assert os.path.isfile(self._path("boot.py"))
        version = boot._read_version(tree)
        for name in ("src/mod.py", "scripts/nmesh_node.py"):
            with open(os.path.join(tree, name), encoding="utf-8") as handle:
                assert handle.read() == f"# {version}\n", name
        return version

    def state(self):
        with open(self._path("state.json"), "rb") as handle:
            return boot.parse_state(handle.read())


# Every call through which `src/boot.py` changes the disk, `shutil` included.
_OPERATIONS = ("mkdir", "rename", "replace", "symlink", "unlink", "rmdir",
               "fsync", "sync", "fchmod")


def killed_at(step, action):
    """Run ``action`` in a child killed just before its ``step``-th change to
    the disk. Returns whether it got that far."""
    pid = os.fork()
    if pid == 0:
        try:
            left = [step]
            for name in _OPERATIONS:
                def dying(*args, _real=getattr(os, name), **kwargs):
                    left[0] -= 1
                    if left[0] < 0:
                        os.kill(os.getpid(), signal.SIGKILL)
                    return _real(*args, **kwargs)
                setattr(os, name, dying)
            action()
            os._exit(0)
        except BaseException:
            os._exit(1)
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert status in (0, -signal.SIGKILL), status
    return status != 0
