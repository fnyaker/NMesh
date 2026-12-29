"""
App store — the shared catalog of published apps, and the local installed set.

Two pieces, both deliberately small and defensive:

  - :class:`AppCatalog` — a bounded, network-wide directory of *published* apps.
    Each entry is a **signed release descriptor** (see :mod:`src.app_package`):
    self-verifying, bound to its author's ML-DSA key, and carrying a signed
    publish time (``ts``). Nodes gossip these descriptors to each other; a node
    keeps the highest ``ts`` per app id, so a relay can neither forge an entry
    (signature) nor roll a node back to a stale one (``ts`` never goes down).
    This is what lets one node publish an app and every node discover it.

  - :class:`InstalledApps` — the local, persisted record of which apps *this*
    node has installed (fetched + written to disk), separate from what merely
    exists on the network. Install / uninstall / update act here.

Everything is bounded (entry counts) and every parse rejects by default: a bad
descriptor, a wrong signature, a stale ``ts``, or a corrupt registry file is
dropped without effect and never crashes the node.
"""
from __future__ import annotations

import json
import os
import shutil

from .app_package import parse_release, content_key, AppPackageError
from .app_channel import APP_ID_LEN
from .state_file import StateFile

MAX_APPS = 1024          # catalog entries (distinct app ids)
MAX_INSTALLED = 256      # locally installed apps
# Authors the catalogue guarantees room for. One key must not be able to own
# the table: publishing is free (a release is signed by the key it names, and
# any node can sign its own), so "first come, held for ever" is a catalogue a
# single peer fills and nobody else can ever appear in.
MIN_AUTHORS = 16


class AppCatalog:
    """Bounded, signature-verified directory of published apps, keyed by app id.

    Kept in memory (it is reconstructed from gossip); the source of truth for a
    given app is the highest-``ts`` signed release the node has seen.
    """

    def __init__(self, max_apps: int = MAX_APPS) -> None:
        self._max = max_apps
        # Insertion-ordered, and re-ordered on every announce that changes our
        # view, so the front of the dict is the app nobody has mentioned for
        # longest. That is what makes the eviction below mean something.
        self._apps: dict[bytes, dict] = {}   # app_id -> entry

    def offer(self, release_bytes: bytes, verify) -> str | None:
        """Consider a signed release for the catalog.

        Returns ``"new"`` / ``"updated"`` if it changed our view (the caller
        should then re-gossip it), or ``None`` if it was invalid, a duplicate, or
        older than what we hold (in which case it must NOT be re-gossiped — that
        is what terminates the epidemic)."""
        try:
            doc = parse_release(release_bytes, verify)
        except AppPackageError:
            return None
        app_id = doc["app_id"]
        existing = self._apps.get(app_id)
        if existing is not None:
            if doc["ts"] <= existing["ts"]:
                return None            # older or same — ignore (anti-rollback)
            outcome = "updated"
        else:
            if len(self._apps) >= self._max and not self._make_room(doc["author"]):
                return None
            outcome = "new"
        self._apps[app_id] = {
            "app_id": app_id,
            "release": bytes(release_bytes),
            "release_id": content_key(release_bytes),
            "name": doc["name"],
            "version": doc["version"],
            "author": doc["author"],
            "root_key": doc["root_key"],
            "ts": doc["ts"],
        }
        # Freshly heard of, so it goes to the back of the queue for eviction.
        # An app nobody announces any more is the one we should forget first.
        self._touch(app_id)
        return outcome

    # -- making room ------------------------------------------------------
    # Publishing costs nothing an adversary does not already have: a release is
    # signed by the key it names, and any node can sign its own. So a full
    # catalogue that simply refuses newcomers is a catalogue one peer can fill
    # and hold for the life of the process, after which no app on the network is
    # discoverable here. It has to make room instead — but not in a way one key
    # can drive, hence the per-author share.

    def _touch(self, app_id: bytes) -> None:
        entry = self._apps.pop(app_id, None)
        if entry is not None:
            self._apps[app_id] = entry

    def _author_share(self) -> int:
        """Entries one author may hold before it is evicting only itself."""
        return max(1, self._max // MIN_AUTHORS)

    def _make_room(self, author: bytes) -> bool:
        """Evict one entry so ``author`` can be filed. False if none may go."""
        counts: dict[bytes, int] = {}
        for entry in self._apps.values():
            counts[entry["author"]] = counts.get(entry["author"], 0) + 1
        # An author already over its share pays for its own newcomer; otherwise
        # whoever is over theirs does, oldest first. Only when nobody is over
        # does the plain oldest entry go.
        mine = counts.get(author, 0)
        if mine >= self._author_share():
            victim = next((aid for aid, e in self._apps.items()
                           if e["author"] == author), None)
        else:
            share = self._author_share()
            victim = next((aid for aid, e in self._apps.items()
                           if counts.get(e["author"], 0) > share), None)
            if victim is None:
                victim = next(iter(self._apps), None)
        if victim is None:
            return False
        del self._apps[victim]
        return True

    def get(self, app_id: bytes) -> dict | None:
        return self._apps.get(app_id)

    def releases(self) -> list[bytes]:
        """Every stored release blob — for syncing our whole view to a peer."""
        return [e["release"] for e in self._apps.values()]

    def list(self) -> list[dict]:
        """UI-facing metadata (no raw bytes), newest first."""
        out = [{
            "app_id": e["app_id"].hex(),
            "name": e["name"],
            "version": e["version"],
            "author": e["author"].hex(),
            "release_id": e["release_id"].hex(),
            "ts": e["ts"],
        } for e in self._apps.values()]
        out.sort(key=lambda d: d["ts"], reverse=True)
        return out

    def __len__(self) -> int:
        return len(self._apps)


_MAX_FILE = 16 * 1024 * 1024


class InstalledApps:
    """Local record of installed apps, persisted as plain JSON (metadata only —
    no secrets). Any corruption yields an empty registry, never a crash."""

    def __init__(self, path: str | None, apps_dir: str | None = None,
                 max_installed: int = MAX_INSTALLED) -> None:
        self._file = StateFile(path, _MAX_FILE) if path else None
        self._apps_dir = apps_dir
        self._max = max_installed
        self._apps: dict[str, dict] = self._load()
        for app_id in self._apps if apps_dir else ():
            try:
                self._put_back(os.path.join(apps_dir, app_id))
            except OSError:
                pass

    def _load(self) -> dict[str, dict]:
        doc = self._file.read_json() if self._file is not None else None
        if doc is None:
            return {}
        out: dict[str, dict] = {}
        for k, v in doc.items():
            if (isinstance(k, str) and len(k) == APP_ID_LEN * 2
                    and isinstance(v, dict) and len(out) < self._max):
                out[k] = v
        return out

    def _save(self) -> None:
        if self._file is not None:
            self._file.write(json.dumps(self._apps))

    def app_dir(self, app_id_hex: str) -> str | None:
        if not self._apps_dir:
            return None
        return os.path.join(self._apps_dir, app_id_hex)

    def is_installed(self, app_id_hex: str) -> bool:
        return app_id_hex in self._apps

    def record(self, meta: dict) -> bool:
        """Insert/replace an installed-app record. Refuses a *new* app once the
        cap is reached (an update to an existing one always goes through)."""
        app_id = meta["app_id"]
        if app_id not in self._apps and len(self._apps) >= self._max:
            return False
        self._apps[app_id] = meta
        self._save()
        return True

    def remove(self, app_id_hex: str) -> bool:
        if app_id_hex not in self._apps:
            return False
        del self._apps[app_id_hex]
        self._save()
        d = self.app_dir(app_id_hex)
        if d and os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
        return True

    def get(self, app_id_hex: str) -> dict | None:
        return self._apps.get(app_id_hex)

    def list(self) -> list[dict]:
        return sorted(self._apps.values(), key=lambda m: m.get("name", ""))

    def write_files(self, app_id_hex: str, files: dict[str, bytes]) -> None:
        """Persist an installed app's verified files under its own directory.
        Path components are sanitised so a manifest path can't escape the dir."""
        d = self.app_dir(app_id_hex)
        if not d:
            return
        # Whole or not at all: the new files are written beside the old ones and
        # change places with them once the last is there.
        staged, old = d + ".new", d + ".old"
        shutil.rmtree(staged, ignore_errors=True)
        try:
            os.makedirs(staged)
            for path, content in files.items():
                safe = _safe_rel(path)
                if safe is None:
                    continue
                dest = os.path.join(staged, safe)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(content)
            self._put_back(d)
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(d):
                os.replace(d, old)
            os.replace(staged, d)
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            self._put_back(d)
            raise
        shutil.rmtree(old, ignore_errors=True)

    @staticmethod
    def _put_back(d: str) -> None:
        """The version set aside, when an update stopped between the two."""
        if not os.path.isdir(d) and os.path.isdir(d + ".old"):
            os.replace(d + ".old", d)


def _safe_rel(path: str) -> str | None:
    """A relative path with no absolute root, no ``..`` escape, no NUL. Anything
    else is dropped (reject by default) — a hostile manifest can't write outside
    its app directory."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    norm = os.path.normpath(path)
    if os.path.isabs(norm) or norm.startswith("..") or norm == ".":
        return None
    parts = norm.split(os.sep)
    if ".." in parts:
        return None
    return norm
