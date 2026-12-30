"""
The node's side of an update: look, download, check, ask the step, restart.

Which version runs is decided by ``src/boot.py`` before the node starts; the
design is ``Docs/Architecture/updates.md``. This file proves the running
version or gives up on it, asks its *sources* what there is, and leaves a
request. It is made by the launcher and reached through the ``updates`` module
of the control plane.

A **source** is ``name``, ``every`` (the least seconds between two looks nobody
asked for), ``async latest() -> envelope | None`` and
``async artifact(release, info, dest_path, progress)``, which may find the start
of an earlier download at ``dest_path``. Nothing a source says is believed: the
envelope's signatures and the artifact's digest are checked here, and again by
the step.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import random
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import NamedTuple

from . import boot, boot_guard, release_keys, release_review, safe_file, updater
from . import release_package as package
from .version import __version__

LINK_AGAIN = 15.0           # between two looks for a link, during a trial
FIRST_LOOK = (20.0, 90.0)   # after a start, when nobody asks
SPREAD = 900.0              # a fleet does not restart together
LOOK_TIMEOUT = 60.0
DOWNLOAD_TIMEOUT = 3600.0
INSTALL_TIMEOUT = 2 * boot.BUILD_TIMEOUT
READ_TIMEOUT = 30.0
CHANGES_PAGE = 200          # files of a review in one answer
MAX_ATTEMPTS = 5            # at one download, each going on from the last
_BLOCK = 1 << 16
_TAG = re.compile(r"v?(" + package._VERSION.pattern + r")")

# Why nothing can be installed here, or why this version cannot.
REASONS = {
    updater.CONTAINER: "this node runs from a container image: replace the image",
    updater.CHECKOUT: "this node runs from a git checkout: update it with git, or "
                      "run ./install.sh to make an installation of it",
    updater.LOOSE: "this copy was not installed: run its install.sh",
    "old_layout": "this installation has the older layout: one restart converts it",
    "no_data": "this node keeps no state (--data), so it cannot ask for an update",
    "data_elsewhere": "start.sh looks for requests in another directory: start this "
                      "node with NMESH_DATA instead of --data",
    "by_hand": "root installs versions when the service starts, and this node was "
               "started by hand",
    "no_key": "no key this node accepts has signed this release",
    "unsigned": "nobody this node could check has signed this release: only a "
                "person installs it, and says so (unsigned)",
    "unsigned_system": "where root owns the program, only a signed release is installed",
    "platform": "this release has nothing for this kind of machine",
    "python": "this release needs a newer Python than this machine has",
    "refused": "this version was tried here and did not prove itself",
    "nothing": "there is no newer version to install",
    "changed": "that is not the version on offer: look again",
    "busy": "an update is already under way",
    "not_read": "no version was opened for reading: ask for it first",
}


class UpdateProblem(Exception):
    """This cannot be done. ``code`` is stable, the text is for a person."""

    def __init__(self, code: str, text: str = "") -> None:
        self.code = code
        super().__init__((text or REASONS.get(code, code))[:300])


class Offer(NamedTuple):
    source: object
    version: str
    notes: str
    release: object = None      # None: a tree nobody signed
    envelope: bytes = b""


# -- sources -------------------------------------------------------------------

class FileSource:
    """A package already on this machine's disk."""
    name, every = "file", 0.0

    def __init__(self, envelope: str, artifact: str) -> None:
        self._envelope, self._artifact = envelope, artifact

    async def latest(self) -> bytes | None:
        return boot._read_at(None, self._envelope, package.MAX_ENVELOPE)

    async def artifact(self, _release, info, dest_path: str, progress) -> None:
        def copy() -> None:
            source = boot._open_regular(self._artifact)
            if source is None:
                raise UpdateProblem("download", "the package's file cannot be read")
            with contextlib.suppress(FileNotFoundError):
                os.unlink(dest_path)
            progress(boot._copy_file(source, dest_path, 0o600, info.size), info.size)
        await updater._bounded(copy, DOWNLOAD_TIMEOUT, "copying the package")


def github_release(document) -> tuple[str, str, str, bool]:
    """``(tag, version, notes, signed)`` out of GitHub's answer."""
    tag = document.get("tag_name") if isinstance(document, dict) else None
    match = _TAG.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        raise UpdateProblem("source", "GitHub's latest release has no usable version")
    assets, version = document.get("assets"), match.group(1)
    names = {asset.get("name") for asset in (assets if isinstance(assets, list) else [])
             if isinstance(asset, dict) and isinstance(asset.get("name"), str)}
    notes = document.get("body")
    notes = package._UNPRINTABLE.sub("", notes)[:package.MAX_NOTES] \
        if isinstance(notes, str) else ""
    return tag, version, notes, f"nmesh-{version}.json" in names


class GitHubSource:
    """The latest release of the pinned repository. ``unsigned`` holds what the
    last look found that nobody signed: a release without an envelope, or the
    branch this node follows."""
    name, every = "github", 3600.0

    def __init__(self, branch=lambda: "") -> None:
        self._branch = branch
        self._tag = ""
        self.unsigned: Offer | None = None

    def _look(self) -> bytes | None:
        self.unsigned, branch = None, self._branch()
        if branch:
            version = updater._source_version(branch)
            if package._VERSION.fullmatch(version):
                self.unsigned = Offer(self, version, f"branch {branch}")
            return None
        tag, version, notes, signed = github_release(updater._latest_release())
        if not package.newer(version, __version__):
            return None
        self._tag = tag
        if not signed:
            self.unsigned = Offer(self, version, notes)
            return None
        return updater._fetch(self._url(f"nmesh-{version}.json"),
                              timeout=updater.API_TIMEOUT, max_bytes=package.MAX_ENVELOPE,
                              accept="application/octet-stream")

    def _url(self, name: str) -> str:
        # Built here: an address taken from the answer could name any host.
        return f"https://github.com/{updater.repo()}/releases/download/{self._tag}/{name}"

    async def latest(self) -> bytes | None:
        return await updater._bounded(self._look, 2 * updater.API_TIMEOUT + 5)

    async def artifact(self, release, info, dest_path: str, progress) -> None:
        url = self._url(f"nmesh-{release.version}-{info.platform}.nmpkg")
        given_up = threading.Event()
        try:
            await updater._bounded(
                lambda: download(url, dest_path, info.size, progress, given_up),
                DOWNLOAD_TIMEOUT, "downloading the package")
        finally:
            given_up.set()

    async def tree(self, offer: Offer, directory: str) -> str:
        """The unsigned program, unpacked in ``directory``."""
        def fetch() -> str:
            branch = self._branch()
            archive = (updater._download_branch(branch) if branch
                       else updater._download(self._tag))
            source = updater._extract(archive, directory)
            updater._tree_version(source, offer.version)
            return source
        return await updater._bounded(fetch, updater.DOWNLOAD_TIMEOUT + 30,
                                      "downloading the program")


def download(url: str, dest: str, size: int, progress, given_up) -> None:
    """Fetch exactly ``size`` bytes into ``dest``, going on from what is there."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            with contextlib.suppress(FileNotFoundError):
                if os.path.getsize(dest) > size:
                    os.unlink(dest)
            have = os.path.getsize(dest) if os.path.exists(dest) else 0
            if have == size:
                return
            headers = {"User-Agent": updater._USER_AGENT,
                       "Accept": "application/octet-stream"}
            if have:
                headers["Range"] = f"bytes={have}-"
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                        timeout=READ_TIMEOUT) as answer:
                goes_on = (have > 0 and answer.status == 206 and str(
                    answer.headers.get("Content-Range")).startswith(f"bytes {have}-"))
                have = have if goes_on else 0
                with open(dest, "ab" if goes_on else "wb") as out:
                    while have < size and not given_up.is_set():
                        block = answer.read(min(_BLOCK, size - have))
                        if not block:
                            break
                        out.write(block)
                        have += len(block)
                        progress(have, size)
            if have == size or given_up.is_set():
                return
            why = "the connection ended early"
        except urllib.error.HTTPError as exc:
            why = f"the server answered {exc.code}"
            if exc.code == 416:                 # what is here is not its beginning
                os.unlink(dest)
            elif 400 <= exc.code < 500:
                break
        except OSError as exc:
            why = str(getattr(exc, "reason", None) or exc)
        if given_up.wait(attempt):
            return
    raise UpdateProblem("download", f"the package could not be downloaded: {why}")


# -- the service ----------------------------------------------------------------

async def _off_loop(call, timeout: float, what: str):
    """A blocking call, in a daemon thread nobody joins."""
    return await updater._bounded(call, timeout, what)


class UpdateService:
    """One operation at a time; every failure ends in :attr:`error`.

    ``versions`` is ``boot.Versions.here(data)``, None where there is none.
    ``linked`` says whether this node holds an authenticated link, ``restart``
    leaves so that it comes back, ``settings`` reads the configuration file,
    ``awake`` says whether somebody uses this node, ``tell(level, summary,
    detail)`` is for the operator."""

    def __init__(self, versions, *, data: str | None, linked, restart, sources=(),
                 settings=lambda: {}, awake=lambda: True,
                 tell=lambda level, summary, detail: None,
                 sleep=asyncio.sleep, uniform=random.uniform) -> None:
        self.versions = versions
        self.sources = list(sources)
        self.error: dict | None = None
        self.progress: dict | None = None
        self.busy = ""
        self.checked_at = 0
        # Another start is another value: how a caller sees a restart happen.
        self.run_id = secrets.token_hex(4)
        self._directory = os.path.join(data, "update") if data else ""
        self._data, self._linked, self._restart = data, linked, restart
        self._settings, self._awake, self._tell = settings, awake, tell
        self._sleep, self._uniform = sleep, uniform
        self._offers: dict[str, Offer] = {}
        self._looked: dict[str, float] = {}
        self._review: dict | None = None    # the version laid open to read
        self._installed = ""            # waits for a restart nobody could do
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._known_keys: tuple | None = None
        self._python = (3, 999)         # until it has been looked for
        self.blocked = self._why_blocked()
        if versions is not None and self._directory:
            shutil.rmtree(self._path("upload"), ignore_errors=True)
            shutil.rmtree(self._path("tree"), ignore_errors=True)
            shutil.rmtree(self._path("review"), ignore_errors=True)

    def _path(self, *names: str) -> str:
        return os.path.join(self._directory, *names)

    def _why_blocked(self) -> str:
        if not self._data:
            return "no_data"
        if self.versions is None:
            found = updater.layout()
            return "old_layout" if found in (updater.OLD, updater.VERSIONS) else found
        asked = os.environ.get("NMESH_DATA") or "data"
        if os.path.realpath(os.path.join(self.versions.prefix, asked)) \
                != os.path.realpath(self._data):
            return "data_elsewhere"
        if self.versions.system and not updater.service_managed():
            return "by_hand"
        return ""

    # -- the running version ---------------------------------------------------

    async def run(self) -> None:
        """For as long as the node runs."""
        self._say_how_it_went()
        if self.versions is not None:
            with contextlib.suppress(Exception):
                self._python = await _off_loop(self._newest_python, 60.0,
                                               "looking for Python")
        await asyncio.gather(self._forever(self._settle), self._forever(self._watch))

    async def _forever(self, work) -> None:
        while True:
            try:
                return await work()
            except asyncio.CancelledError:
                raise
            except Exception as exc:            # noqa: BLE001 — this must go on
                self._tell("error", "updates: an unexpected failure", _reason(exc))
                await self._sleep(60.0)

    def _say_how_it_went(self) -> None:
        if self.versions is None:
            return
        status = self.versions.status()
        if status["state"] == "failed":
            self._tell("error", "the last update could not be installed", status["reason"])
        elif status["state"] == "rolled_back" and status["refused"] \
                and status["reason"] != boot.BY_A_PERSON \
                and time.time() - status["refused"][0]["at"] < 86400:
            self._tell("error", f"version {status['refused'][0]['version']} was taken back",
                       status["reason"])

    async def _settle(self) -> None:
        """Confirm the version on trial, or give up on it."""
        if self.versions is None or self.versions.trial() is None:
            return
        needs_link = self.versions.trial()["needs_link"]
        loop = asyncio.get_running_loop()
        began = loop.time()
        await self._sleep(boot.HEALTHY_AFTER)
        while needs_link and not self._linked():
            if loop.time() - began >= boot.LINK_WITHIN:
                reason = "it never got back on the mesh"
                if self.versions.give_up(reason):
                    self._tell("error", "this version is given up on", reason)
                    self._restart()
                    return
                break                           # nothing to go back to
            await self._sleep(LINK_AGAIN)
        while self.versions.trial() is not None and not self.versions.confirm():
            await self._sleep(60.0)             # a full disk; the trial goes on
        self._tell("info", f"version {__version__} has proved itself", "")

    def held(self) -> tuple[str, str] | None:
        """``(envelope, artifact)`` of the version that runs, for the nodes that
        ask for it, when they are here."""
        running = self.versions and self.versions.running()
        paths = self._path("package", "envelope.json"), self._path("package", "artifact.nmpkg")
        if not running or not all(map(os.path.isfile, paths)):
            return None
        try:
            text, _signatures = package._open(
                boot._read_at(None, paths[0], package.MAX_ENVELOPE))
            release = package._parse_manifest(text)
        except package.PackageError:
            return None
        info = release.artifact_for(package.this_platform())
        ours = info and f"{release.version}-{info.sha256[:12]}" == running
        return paths if ours else None

    # -- keys -------------------------------------------------------------------

    def _shipped_keys(self) -> dict:
        return package.load_keys(os.path.join(updater.install_root(), "scripts",
                                              "release-keys.json"))

    def _own_keys(self) -> dict:
        return package.load_keys(self._keys_file()) if self.versions else {}

    def _keys_file(self) -> str:
        return os.path.join(self.versions.prefix, "keys.json")

    def accepted_keys(self) -> dict:
        return {**self._shipped_keys(), **self._own_keys()}

    def known_keys(self) -> dict:
        """:meth:`accepted_keys`, read again only when a file changed: for what
        asks at every message."""
        def mark(path: str):
            with contextlib.suppress(OSError):
                found = os.stat(path)
                return found.st_ino, found.st_mtime_ns, found.st_size
        now = (mark(os.path.join(updater.install_root(), "scripts", "release-keys.json")),
               mark(self._keys_file()) if self.versions else None)
        if self._known_keys is None or self._known_keys[0] != now:
            self._known_keys = now, self.accepted_keys()
        return self._known_keys[1]

    def keys(self) -> list:
        shipped = self._shipped_keys()
        return [{"key_id": release_keys.key_id(key), "name": name,
                 "from": "release" if key in shipped else "operator"}
                for key, name in self.accepted_keys().items()]

    def trust(self, key: str, name: str) -> str:
        try:
            raw = release_keys.parse_key(key)
            self._may_edit_keys(f"add {key} --name NAME")
            return release_keys.add(self._keys_file(), raw, name)
        except release_keys.KeyFileError as exc:
            raise self._keys_problem(exc) from None

    def untrust(self, key_id: str) -> str:
        if any(release_keys.key_id(key) == key_id for key in self._shipped_keys()):
            raise UpdateProblem("shipped", "that key comes with the program itself: "
                                "only another version changes it")
        self._may_edit_keys(f"remove {key_id}")
        try:
            return release_keys.remove(self._keys_file(), key_id)
        except release_keys.KeyFileError as exc:
            raise self._keys_problem(exc) from None

    def _keys_problem(self, exc: Exception) -> UpdateProblem:
        return UpdateProblem("keys", str(exc).replace(self.versions.prefix + os.sep, ""))

    def _may_edit_keys(self, command: str) -> None:
        if self.versions is None:
            raise UpdateProblem(self.blocked or "old_layout")
        if self.versions.system:
            shown = command if len(command) < 80 else command[:20] + "… --name NAME"
            raise UpdateProblem("root", "these keys say what root runs, so root writes "
                                f"them. On that machine: sudo nmeshctl keys {shown}")

    # -- looking ----------------------------------------------------------------

    async def check(self) -> None:
        """Ask every source, now. Raises only when none of them answered."""
        if self.busy and self.busy != "check":
            raise UpdateProblem("busy")
        async with self._lock:
            await self._look()

    async def _look(self, unasked: bool = False) -> None:
        now, self.busy = time.monotonic(), self.busy or "check"
        failed, answered = [], False
        try:
            for source in self.sources:
                last = self._looked.get(source.name)
                if unasked and last is not None and now - last < source.every:
                    answered = True
                    continue
                try:
                    envelope = await asyncio.wait_for(source.latest(), LOOK_TIMEOUT)
                    offer = getattr(source, "unsigned", None)
                    if envelope is not None:
                        release = await _off_loop(
                            lambda raw=envelope: package.parse(raw, package.oqs_verify),
                            LOOK_TIMEOUT, "checking a release")
                        offer = Offer(source, release.version, release.notes,
                                      release, envelope)
                except Exception as exc:        # noqa: BLE001 — one source of several
                    failed.append(f"{source.name}: {_reason(exc)}")
                    continue
                self._looked[source.name], answered = now, True
                self._offers.pop(source.name, None)
                if offer is not None and package.newer(offer.version, __version__):
                    self._offers[source.name] = offer
            if answered:
                self.checked_at = int(time.time())
                self.error = None if self.error and self.error["code"] == "source" \
                    else self.error
            elif failed:
                raise UpdateProblem("source", "; ".join(failed))
        finally:
            if self.busy == "check":            # an installation may be waiting
                self.busy = ""

    def _newest_python(self) -> tuple:
        """The newest Python an environment could be made with here."""
        found = sys.version_info[:2]
        for minor in range(found[1] + 1, found[1] + 12):
            if shutil.which(f"python3.{minor}"):
                found = (3, minor)
        with contextlib.suppress(Exception):
            found = max(found, boot._numbers(self.versions._python_minor())[:2] or found)
        return found

    def _accepted(self, offer: Offer) -> int:
        return len(package.accepted_signers(offer.release, self.accepted_keys())) \
            if offer.release else 0

    def _offer(self, version: str = "") -> Offer | None:
        """What to show a person: signed by somebody who counts, then newest."""
        offers = [offer for offer in self._offers.values()
                  if version in ("", offer.version)]
        return max(offers, default=None, key=lambda offer: (
            self._accepted(offer) > 0, offer.source.name != "mesh",
            package._order(offer.version),
            offer.release is not None, offer.source.name == "file"))

    def _judge(self, offer: Offer) -> str:
        """Why a person cannot install this one: a code, or ``""``. The code
        ``unsigned`` means they can, by saying so."""
        if self.blocked:
            return self.blocked
        if offer.release is not None:
            if offer.release.artifact_for(package.this_platform()) is None:
                return "platform"
            if boot._numbers(offer.release.python) > self._python:
                return "python"
            if self._accepted(offer):
                return ""
        # A neighbour chose what it announces, and can sign it under any version:
        # "unsigned" is for the project's own page, or a file somebody brought.
        if self.accepted_keys() or offer.source.name == "mesh":
            return "no_key"
        return "unsigned_system" if self.versions.system else "unsigned"

    def status(self) -> dict:
        """``updates.status``. Never raises."""
        if self.versions is not None:
            out = self.versions.status()
            out["version"] = out["version"] or __version__
        else:
            trial = boot_guard.trial(updater.install_root())
            out = {"version": __version__, "state": "trial" if trial else "proven",
                   "reason": "", "previous": None, "can_rollback": False,
                   "owner": "node", "refused": []}
        out["can_rollback"] = out["can_rollback"] and not self.blocked
        return {**out, "mode": self._mode(), "can_restart": updater.restart_possible()[0],
                "available": self._available(out["refused"]), "progress": self.progress,
                "busy": self.busy, "error": self.error, "checked_at": self.checked_at,
                "blocked": self.blocked, "blocked_reason": REASONS.get(self.blocked, ""),
                "review": self._review and {key: self._review[key] for key in (
                    "version", "current", "files", "plus", "minus", "flagged")},
                "run": self.run_id}

    def _available(self, refused: list) -> dict | None:
        offer = self._offer()
        if offer is None:
            return None
        why, accepted = self._judge(offer), self.accepted_keys()
        shown = why or ("refused" if any(entry["version"] == offer.version
                                         for entry in refused) else "")
        return {"version": offer.version, "notes": offer.notes,
                "source": offer.source.name,
                "signers": [{"key_id": release_keys.key_id(key),
                             "name": accepted.get(key, ""), "accepted": key in accepted}
                            for key in (offer.release.signers if offer.release else ())],
                "unsigned": why == "unsigned", "can_install": why in ("", "unsigned"),
                "why": shown, "reason": REASONS.get(shown, "")}

    # -- installing ---------------------------------------------------------------

    def install(self, version: str, unsigned: bool = False) -> None:
        """Start installing the version a person confirmed. How it goes is in
        :meth:`status`; it ends in a restart."""
        if self.blocked:
            raise UpdateProblem(self.blocked)
        if self.busy and self.busy != "check":
            raise UpdateProblem("busy")
        offer = self._offer(version)
        if offer is not None:
            self._allow(offer, unsigned)
        elif self._offers:
            raise UpdateProblem("changed")
        self.error, self.busy = None, "download"

        async def work() -> None:
            async with self._lock:
                wanted = offer
                if wanted is None:              # nobody looked since the start
                    await self._look()
                    wanted = self._offer(version)
                    if wanted is None:
                        raise UpdateProblem("changed" if self._offers else "nothing")
                    self._allow(wanted, unsigned)
                await self._install(wanted, person=True)
        self._start(work())

    def _allow(self, offer: Offer, unsigned: bool) -> None:
        why = self._judge(offer)
        if why and not (why == "unsigned" and unsigned):
            raise UpdateProblem(why)

    def rollback(self) -> str:
        """Go back at a restart that starts now; the version that will run."""
        if self.blocked:
            raise UpdateProblem(self.blocked)
        if self.busy and self.busy != "check":
            raise UpdateProblem("busy")
        try:
            previous = self.versions.status()["previous"]
            self.versions.request_rollback()
        except (boot.UpdateError, OSError) as exc:
            raise UpdateProblem("no_previous", _reason(exc)) from None
        self.error = None
        self._leave(previous)
        return previous

    def _start(self, work, failed=None) -> None:
        async def guarded() -> None:
            try:
                await work
            except asyncio.CancelledError:
                raise
            except Exception as exc:            # noqa: BLE001 — said, never lost
                (failed or self._failed)(exc)
        self._task = asyncio.ensure_future(guarded())

    def _failed(self, exc: Exception) -> None:
        self.busy, self.progress = "", None
        self.error = {"code": getattr(exc, "code", "") or "install",
                      "reason": _reason(exc), "at": int(time.time())}
        self._tell("error", "the update was not installed", self.error["reason"])

    async def _install(self, offer: Offer, person: bool) -> None:
        self.busy = "download"
        os.makedirs(self._directory, mode=0o700, exist_ok=True)
        needs_link = bool(self._linked())
        if offer.release is None:
            tree = self._path("tree")
            shutil.rmtree(tree, ignore_errors=True)
            try:
                source = await offer.source.tree(offer, tree)
                self.busy = "install"
                await _off_loop(lambda: self.versions.install_tree(source, needs_link),
                                INSTALL_TIMEOUT, "installing")
            finally:
                shutil.rmtree(tree, ignore_errors=True)
        else:
            envelope, artifact = await self._fetch(offer)
            self.busy, self.progress = "install", None
            await _off_loop(
                lambda: self.versions.request_install(
                    envelope, artifact, offer.version, person=person,
                    unsigned=not self._accepted(offer), needs_link=needs_link),
                INSTALL_TIMEOUT, "installing")
        shutil.rmtree(self._path("upload"), ignore_errors=True)
        self._tell("info", f"version {offer.version} is ready", "restarting")
        self._leave(offer.version)

    def _leave(self, version: str) -> None:
        self._installed, self.busy = version, "restart"
        if not self._restart():
            self.busy = ""
            self.error = {"code": "restart", "at": int(time.time()),
                          "reason": f"{version} is ready, and nothing here can start "
                                    "this node again: restart it"}

    async def _fetch(self, offer: Offer, where: str = "package") -> tuple[str, str]:
        """The two files, checked, where the step looks for them."""
        info = offer.release.artifact_for(package.this_platform())
        directory = self._path(where)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        envelope = os.path.join(directory, "envelope.json")
        artifact = os.path.join(directory, "artifact.nmpkg")
        part = os.path.join(directory, info.sha256[:16] + ".part")
        for name in os.listdir(directory):
            if name.endswith(".part") and name != os.path.basename(part):
                os.unlink(os.path.join(directory, name))

        def good(path: str) -> bool:
            raw = boot._read_at(None, path, info.size)
            try:
                package.check_artifact(info, raw or b"")
                return True
            except package.PackageError:
                return False

        def progress(done: int, total: int) -> None:
            self.progress = {"done": done, "total": total}

        check = lambda path: _off_loop(lambda: good(path), 60.0,  # noqa: E731
                                       "checking the package")
        # What was read is what is installed: the same bytes, not fetched twice.
        read = self._path("review", "artifact.nmpkg")
        if where != "review" and not await check(artifact) and await check(read):
            await _off_loop(lambda: shutil.copyfile(read, part), 60.0,
                            "copying the package")
            os.replace(part, artifact)
        if not await check(artifact):
            for _again in range(2):             # an old start may be a wrong one
                await offer.source.artifact(offer.release, info, part, progress)
                if await check(part):
                    break
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(part)
            else:
                raise UpdateProblem("download", "what was downloaded is not the "
                                                "package that was signed")
            os.replace(part, artifact)
        safe_file.write_atomic(envelope, offer.envelope)
        return envelope, artifact

    # -- reading a version first -------------------------------------------------------

    def review(self, version: str) -> None:
        """Fetch the version named without installing it, and lay it open beside
        the one that runs. Whoever signed it: this is how a person decides."""
        if not self._directory:
            raise UpdateProblem("no_data")
        if self.busy and self.busy != "check":
            raise UpdateProblem("busy")
        offer = self._offer(version)
        if offer is None:
            raise UpdateProblem("changed" if self._offers else "nothing")
        if offer.release and offer.release.artifact_for(package.this_platform()) is None:
            raise UpdateProblem("platform")
        self.error, self._review, self.busy = None, None, "review"

        async def work() -> None:
            async with self._lock:
                await self._compare(offer)
            self.busy, self.progress = "", None

        def failed(exc: Exception) -> None:
            self.busy, self.progress = "", None
            self.error = {"code": "review", "reason": _reason(exc), "at": int(time.time())}
        self._start(work(), failed)

    async def _compare(self, offer: Offer) -> None:
        out, tree = self._path("review", "review.zip"), self._path("tree")
        os.makedirs(self._path("review"), mode=0o700, exist_ok=True)
        about = {"mine": __version__, "theirs": offer.version, "notes": offer.notes}
        try:
            if offer.release is None:
                shutil.rmtree(tree, ignore_errors=True)
                theirs = await offer.source.tree(offer, tree)
            else:
                about["signers"] = [release_keys.key_id(key) for key in offer.release.signers]
                _envelope, theirs = await self._fetch(offer, "review")
            self.progress = None
            await _off_loop(
                lambda: release_review.review(updater.install_root(), theirs, out, about),
                2 * release_review.COMPARE_TIMEOUT + 10, "comparing the two versions")
        finally:
            shutil.rmtree(tree, ignore_errors=True)
        found = await _off_loop(lambda: release_review.changes(out), 60.0,
                                "reading the comparison")
        rows = found["changes"]
        self._review = {"version": offer.version, "current": __version__,
                        "files": len(rows), "plus": sum(row["plus"] for row in rows),
                        "minus": sum(row["minus"] for row in rows),
                        "flagged": sum(bool(row["flags"]) for row in rows), "changes": rows}

    def changes(self, at: int = 0) -> dict:
        """What the version laid open changes, some files at a time."""
        if self._review is None:
            raise UpdateProblem("not_read")
        rows = self._review["changes"]
        return {"version": self._review["version"], "files": len(rows),
                "changes": rows[at:at + CHANGES_PAGE]}

    def differences(self, path: str) -> dict:
        try:
            return {"path": path, **release_review.differences(self.review_file(), path)}
        except (release_review.ReviewError, OSError) as exc:
            raise UpdateProblem("not_changed", str(exc)) from None

    def review_file(self) -> str:
        """The zip, for whoever reads it elsewhere."""
        if self._review is None:
            raise UpdateProblem("not_read")
        return self._path("review", "review.zip")

    # -- a package handed over ------------------------------------------------------

    def receive(self, part: str, at: int, data: bytes, last: bool) -> dict:
        """One slice of a package a person sends: the envelope, then the artifact
        it asks for. It then stands among the offers, checked like any other."""
        if self.blocked:
            raise UpdateProblem(self.blocked)
        if self.busy and self.busy != "check":
            raise UpdateProblem("busy")
        offer = self._offers.get("file")
        info = offer and offer.release.artifact_for(package.this_platform())
        if part == "artifact" and info is None:
            raise UpdateProblem("upload", "the envelope comes first")
        limit = package.MAX_ENVELOPE if part == "envelope" else info.size
        path = self._path("upload", part)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        have = os.path.getsize(path) if at and os.path.exists(path) else 0
        if at != have or at + len(data) > limit:
            raise UpdateProblem("upload", f"this is not the next slice ({have} so far)")
        with open(path, "ab" if at else "wb") as handle:
            handle.write(data)
        if part == "envelope" and last:
            return self._read_envelope(path)
        return {"have": at + len(data)}

    def _read_envelope(self, path: str) -> dict:
        self._offers.pop("file", None)
        raw = boot._read_at(None, path, package.MAX_ENVELOPE) or b""
        try:
            release = package.parse(raw, package.oqs_verify)
        except package.PackageError as exc:
            raise UpdateProblem("envelope", str(exc)) from None
        info = release.artifact_for(package.this_platform())
        if info is None:
            raise UpdateProblem("platform")
        if not package.newer(release.version, __version__):
            raise UpdateProblem("nothing", f"{release.version} is not newer than "
                                           f"{__version__}")
        source = FileSource(path, self._path("upload", "artifact"))
        self._offers["file"] = Offer(source, release.version, release.notes, release, raw)
        return {"version": release.version, "platform": info.platform,
                "size": info.size, "sha256": info.sha256}

    # -- on its own -------------------------------------------------------------------

    def _mode(self) -> str:
        with contextlib.suppress(Exception):
            return "auto" if self._settings().get("updates") == "auto" else "manual"
        return "manual"

    def poke(self) -> None:
        """The settings changed."""
        self._wake.set()

    async def _watch(self) -> None:
        await self._sleep(self._uniform(*FIRST_LOOK))
        while True:
            settings = self._settings()
            minutes = settings.get("update_check_minutes", 5)
            wait = None                         # until the settings change
            if self._mode() == "auto" and minutes > 0 and not self.blocked:
                wait = minutes * 60 * self._uniform(0.9, 1.1)
                if self._awake() or not settings.get("update_when_active"):
                    await self._auto_pass()
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), wait)

    def _auto_offer(self) -> Offer | None:
        """What this node installs on its own, if there is such a thing now."""
        if (self._mode() != "auto" or self.busy or self._installed or self.blocked
                or self.versions.trial() is not None):
            return None
        good = [offer for offer in self._offers.values()
                if self._accepted(offer) >= 2 and not self._judge(offer)
                and not self.versions.is_refused("", offer.version)]
        return max(good, default=None, key=lambda offer: package._order(offer.version))

    async def _auto_pass(self) -> None:
        if self.busy:
            return
        async with self._lock:
            try:
                await self._look(unasked=True)
            except UpdateProblem as exc:
                self.error = {"code": exc.code, "reason": str(exc), "at": int(time.time())}
                return
        if self._auto_offer() is None:
            return
        await self._sleep(self._uniform(0.0, SPREAD))
        async with self._lock:
            offer = self._auto_offer()          # all of it may have changed since
            if offer is None:
                return
            try:
                await self._install(offer, person=False)
            except Exception as exc:            # noqa: BLE001 — said, tried again later
                self._failed(exc)


def _reason(exc: BaseException) -> str:
    return boot._why(exc) if not isinstance(exc, asyncio.TimeoutError) \
        else "it did not answer in time"
