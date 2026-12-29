"""The mechanisms this suite promises to notice losing.

Each `*.json` beside this file lists mutations: one check taken out of the
source, and the smallest set of tests that must go red without it. A file per
domain, so two people adding entries do not meet in the same one.
"""
from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
_FIELDS = {"id", "what", "file", "old", "new", "tests"}


class CatalogueError(ValueError):
    """An entry that no longer describes the tree."""


@dataclass(frozen=True)
class Mutation:
    id: str
    what: str
    file: str
    old: str
    new: str
    tests: tuple[str, ...]

    def apply(self, root: pathlib.Path) -> str:
        """Write the mutated file under *root*; return what was there."""
        path = root / self.file
        source = path.read_text(encoding="utf-8")
        count = source.count(self.old)
        if count != 1:
            raise CatalogueError(
                f"{self.id}: `old` occurs {count} times in {self.file}, not once; "
                "the code moved, so move the entry with it")
        path.write_text(source.replace(self.old, self.new), encoding="utf-8")
        return source


def load(directory: pathlib.Path = HERE) -> list[Mutation]:
    found: dict[str, Mutation] = {}
    for path in sorted(directory.glob("*.json")):
        for raw in json.loads(path.read_text(encoding="utf-8")):
            if set(raw) != _FIELDS:
                raise CatalogueError(f"{path.name}: {raw.get('id')}: fields must be "
                                     f"{sorted(_FIELDS)}")
            entry = Mutation(**{**raw, "tests": tuple(raw["tests"])})
            if entry.id in found:
                raise CatalogueError(f"{path.name}: {entry.id} is listed twice")
            if not entry.tests or entry.old == entry.new:
                raise CatalogueError(f"{path.name}: {entry.id} mutates or tests nothing")
            found[entry.id] = entry
    return list(found.values())
