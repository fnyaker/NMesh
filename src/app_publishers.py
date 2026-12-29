"""
Whose apps this operator chose: the signing keys pinned from an app's record.

A pin says "I know this party". It installs nothing by itself, and says nothing
about the node's own program, whose keys are the updates' (``release_keys.py``,
``Docs/Architecture/updates.md``). What it changes: this key's records come
before a stranger's, and its signature counts in the quorum of a watched app.

Only an operator acting locally writes here, never a packet. A file that cannot
be read gives **no** pin rather than a guess.
"""
from __future__ import annotations

import json
import time

from .pkg_dir import ID_LEN, PackageDirError, identity_id
from .state_file import StateFile

MAX_PUBLISHERS = 32
MAX_NAME_LEN = 64
_MAX_FILE = 512 * 1024


class AppPublishers:
    """Persisted as plain JSON: public keys, a label, one flag. And `code`,
    which only `boot.py` reads, when it takes over an older layout: this file
    then named the program's keys too, and a pin made here must never become
    one."""

    def __init__(self, path: str | None = None,
                 max_publishers: int = MAX_PUBLISHERS) -> None:
        self._file = StateFile(path, _MAX_FILE) if path else None
        self._max = max_publishers
        self._entries: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        doc = self._file.read_json() if self._file is not None else None
        out: dict[str, dict] = {}
        for key, value in (doc or {}).items():
            entry = self._clean(key, value) if isinstance(value, dict) else None
            if entry is not None and len(out) < self._max:
                out[key] = entry
        return out

    @staticmethod
    def _clean(key: str, value: dict) -> dict | None:
        """A stored entry is derived again: the id must follow from the key."""
        raw = value.get("key")
        if len(key) != ID_LEN * 2 or not isinstance(raw, str):
            return None
        try:
            public = bytes.fromhex(raw)
        except ValueError:
            return None
        if not public or identity_id(public).hex() != key:
            return None
        name, added = value.get("name"), value.get("added")
        return {"id": key, "key": public.hex(),
                "name": (name if isinstance(name, str) else "")[:MAX_NAME_LEN],
                "endorsed": value.get("endorsed") is True,
                "code": value.get("code") is not False,
                "added": added if type(added) is int else 0}

    def _save(self) -> None:
        if self._file is not None:
            self._file.write(json.dumps(self._entries))

    def add(self, public_key: bytes, name: str = "", endorsed: bool = False) -> dict:
        """Pin a key, or change the label and flag of one already pinned."""
        if not isinstance(public_key, (bytes, bytearray)) or not public_key:
            raise PackageDirError("publisher key invalid")
        key_id = identity_id(bytes(public_key)).hex()
        if key_id not in self._entries and len(self._entries) >= self._max:
            raise PackageDirError("too many pinned publishers")
        before = self._entries.get(key_id, {})
        self._entries[key_id] = {
            "id": key_id, "key": bytes(public_key).hex(),
            "name": str(name or before.get("name", ""))[:MAX_NAME_LEN],
            "endorsed": bool(endorsed),
            "code": before.get("code", False),
            "added": before.get("added") or int(time.time())}
        self._save()
        return dict(self._entries[key_id])

    def remove(self, key_id_hex: str) -> bool:
        if self._entries.pop(key_id_hex, None) is None:
            return False
        self._save()
        return True

    def set_endorsed(self, key_id_hex: str, endorsed: bool) -> bool:
        """Whether this key's signature counts in a quorum. One key at a time,
        and that is the defence: a quorum of keys a person chose is not reached
        by making identities."""
        entry = self._entries.get(key_id_hex)
        if entry is None:
            return False
        entry["endorsed"] = bool(endorsed)
        self._save()
        return True

    def endorsed_among(self, public_keys) -> list[str]:
        """Which of these keys are endorsed, by id, each once: the same key
        twice is one party."""
        found = {identity_id(bytes(key)).hex() for key in public_keys}
        return [key_id for key_id in sorted(found)
                if self._entries.get(key_id, {}).get("endorsed")]

    def pinned(self, public_key: bytes) -> bool:
        return identity_id(public_key).hex() in self._entries

    def list(self) -> list[dict]:
        return sorted((dict(e) for e in self._entries.values()),
                      key=lambda e: (e["name"].lower(), e["id"]))

    def __len__(self) -> int:
        return len(self._entries)
