"""
The signing keys an operator added to this installation: ``<prefix>/keys.json``.

Who may write that file is who may write the program: the node itself in a
personal install, root in a system one. So this is used by the node
(``src/update_service.py``) and, **by path**, by ``nmeshctl`` run as root; it
imports nothing that needs liboqs.
"""
from __future__ import annotations

import hashlib
import json
import os

try:
    from . import release_package, safe_file
except ImportError:                         # loaded by path
    import importlib.util

    def _beside(name: str):
        spec = importlib.util.spec_from_file_location(
            "nmesh_" + name, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                          name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    release_package, safe_file = _beside("release_package"), _beside("safe_file")


class KeyFileError(Exception):
    """This cannot be done to the keys. The text is for a person."""


def key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:40]


def parse_key(text: str) -> bytes:
    text = "".join(str(text).split()).lower()
    if len(text) != 2 * release_package.KEY_LEN or set(text) - set("0123456789abcdef"):
        raise KeyFileError("this is not an ML-DSA-65 public key in hex")
    return bytes.fromhex(text)


def _load(path: str) -> dict:
    keys = release_package.load_keys(path)
    if not keys and os.path.lexists(path):
        # Accepting nobody is right for a file that cannot be read; writing
        # over it is not.
        try:
            with open(path, encoding="utf-8") as handle:
                empty = json.load(handle)["keys"] == []
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            empty = False
        if not empty:
            raise KeyFileError(f"{path} cannot be read: repair it or move it away")
    return keys


def _save(path: str, keys: dict) -> None:
    listed = [{"name": name, "key": key.hex()} for key, name in keys.items()]
    try:
        safe_file.write_atomic(path, json.dumps({"keys": listed}, indent=1,
                                                ensure_ascii=False), mode=0o644)
    except OSError as exc:
        raise KeyFileError(f"{path} could not be written ({exc.strerror or exc})") from None


def add(path: str, key: bytes, name: str) -> str:
    """Accept ``key`` from now on, and return its id."""
    keys = _load(path)
    if key not in keys and len(keys) >= release_package.MAX_KEYS:
        raise KeyFileError(f"there are {release_package.MAX_KEYS} keys here already")
    keys[key] = " ".join(str(name).split())[:64]
    _save(path, keys)
    return key_id(key)


def remove(path: str, wanted: str) -> str:
    """Stop accepting the key with this id, and return its name."""
    keys = _load(path)
    found = [key for key in keys if key_id(key) == wanted]
    if not found:
        raise KeyFileError("no key with that id was added here")
    name = keys.pop(found[0])
    _save(path, keys)
    return name
