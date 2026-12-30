"""
The ``updates`` module: which version of the program this machine runs.

The work is ``src/update_service.py``'s, which the launcher gives this node;
the format of ``status`` is in ``Docs/Architecture/updates.md``. Installing
takes minutes and ends in a restart, so ``install`` and ``rollback`` answer that
they have begun, and ``status`` says how it goes: no call is held open for it.

Reading travels with ``manage``. What program a machine becomes, and whose word
decides that, needs ``govern``.
"""
from __future__ import annotations

from ... import update_service
from ...config import UPDATE_MODES
from .. import said
from ..context import on_loop
from ..errors import ControlError
from ..params import MAX_ID_HEX, param
from ..plane import operation
from ..transfer import UP_CHUNK_B64
from .settings import write_settings

_QUICK = 10.0
_CHECK = 60.0               # several sources, each a network round trip
_KEY_HEX = 8192
# What the plane calls each refusal; the service's own code goes in `detail`.
_CODES = {"source": "unavailable", "envelope": "bad_request", "upload": "bad_request",
          "keys": "bad_request"}


class UpdatesModule:
    """Installing a signed version, and going back."""

    NAME = "updates"

    OPERATIONS = (
        operation("status", "The version here, the one on offer, and how an "
                            "installation is going", remote=True, timeout=_QUICK),
        operation("check", "Ask every source for a newer version",
                  changes=True, remote=True, background=True, timeout=_CHECK),
        operation("versions", "Every version known here, who signed each and who runs it",
                  remote=True, timeout=_QUICK),
        operation("review", "Fetch the version named without installing it, and compare",
                  [param("version", "text")],
                  changes=True, remote=True, timeout=_QUICK),
        operation("changes", "What the version being read changes, file by file",
                  [param("at", "count", required=False, default=0, limit=1 << 20)],
                  remote=True, timeout=_QUICK),
        operation("differences", "The differences of one of those files",
                  [param("path", "line")], remote=True, timeout=_QUICK),
        operation("install", "Install the version named, then restart. `accept`: this "
                             "very one, whoever signed it",
                  [param("version", "text"), param("confirm", "flag"),
                   param("accept", "flag", required=False, default=False)],
                  changes=True, govern=True, timeout=_QUICK),
        operation("publish", "Offer the version that runs here, or a package sent, to "
                             "the network",
                  [param("version", "text", required=False, default=""),
                   param("notes", "text", required=False, default=""),
                   param("sign", "flag", required=False, default=True),
                   param("confirm", "flag")],
                  changes=True, govern=True, timeout=_QUICK),
        operation("unpublish", "Stop offering it: who took it has it",
                  [param("confirm", "flag")], changes=True, govern=True, timeout=_QUICK),
        operation("rollback", "Go back to the previous version, then restart",
                  [param("confirm", "flag")],
                  changes=True, govern=True, timeout=_QUICK),
        operation("send", "One slice of a package from a file: envelope, then artifact",
                  [param("part", "choice", choices=("envelope", "artifact")),
                   param("at", "count", limit=1 << 40),
                   param("data", "blob", limit=UP_CHUNK_B64),
                   param("last", "flag", required=False, default=False)],
                  changes=True, govern=True, timeout=_QUICK),
        operation("mode", "Install on its own what accepted keys signed, or not",
                  [param("mode", "choice", choices=UPDATE_MODES)],
                  changes=True, govern=True, timeout=_QUICK),
        operation("keys", "Whose signature counts here", remote=True, timeout=_QUICK),
        operation("trust", "Accept one more signing key",
                  [param("key", "hex", limit=_KEY_HEX), param("name", "text"),
                   param("confirm", "flag")],
                  changes=True, govern=True, timeout=_QUICK),
        operation("untrust", "Stop accepting a key added here",
                  [param("key_id", "hex", limit=MAX_ID_HEX), param("confirm", "flag")],
                  changes=True, govern=True, timeout=_QUICK),
    )

    def __init__(self, context) -> None:
        self._context = context

    def _ask(self, name: str, *args, timeout: float = _QUICK):
        service = self._context.provided("updates")
        if service is None:
            raise ControlError("unavailable", "nothing installs versions on this node")
        call = getattr(service, name)
        try:
            return self._context.ask(
                call() if name == "check" else on_loop(call, *args), timeout)
        except update_service.UpdateProblem as exc:
            raise ControlError(_CODES.get(exc.code, "conflict"), str(exc),
                               {"why": exc.code}) from None

    @staticmethod
    def _confirmed(confirm) -> None:
        if confirm is not True:
            raise ControlError("bad_request", "confirmation required")

    def op_status(self) -> dict:
        """The service's own document, with what each of its sentences is
        (`said`, `src/control/said.py`) for a page in another language."""
        found = said.beside(self._ask("status"), "reason", "blocked_reason")
        found["available"] = said.beside(found["available"], "reason")
        found["error"] = said.beside(found["error"], "reason")
        found["refused"] = said.rows(found["refused"], "reason")
        return found

    def op_check(self) -> dict:
        self._ask("check", timeout=_CHECK)
        return self.op_status()

    def op_versions(self) -> dict:
        found = self._ask("list_versions")
        return {**found, "versions": said.rows(found["versions"], "reason")}

    def op_publish(self, version: str, notes: str, sign: bool, confirm: bool) -> dict:
        self._confirmed(confirm)
        self._ask("publish", version, notes, sign)
        return {"ok": True}

    def op_unpublish(self, confirm: bool) -> dict:
        self._confirmed(confirm)
        self._ask("unpublish")
        return {"ok": True}

    def op_install(self, version: str, confirm: bool, accept: bool) -> dict:
        self._confirmed(confirm)
        if not version:
            raise ControlError("bad_request", "a version is required")
        self._ask("install", version, accept)
        return {"ok": True, "installing": version}

    def op_review(self, version: str) -> dict:
        if not version:
            raise ControlError("bad_request", "a version is required")
        self._ask("review", version)
        return {"ok": True, "reading": version}

    def op_changes(self, at: int) -> dict:
        return self._ask("changes", at)

    def op_differences(self, path: str) -> dict:
        return self._ask("differences", path)

    def op_rollback(self, confirm: bool) -> dict:
        self._confirmed(confirm)
        return {"ok": True, "version": self._ask("rollback")}

    def op_send(self, part: str, at: int, data: bytes, last: bool) -> dict:
        return self._ask("receive", part, at, data, last)

    def op_mode(self, mode: str) -> dict:
        saved, problem = write_settings(self._context.config_path, {"updates": mode})
        if not saved:
            raise ControlError("conflict", problem)
        self._ask("poke")
        return {"ok": True, "mode": mode}

    def op_keys(self) -> dict:
        return {"keys": self._ask("keys")}

    def op_trust(self, key: str, name: str, confirm: bool) -> dict:
        self._confirmed(confirm)
        return {"ok": True, "key_id": self._ask("trust", key, name)}

    def op_untrust(self, key_id: str, confirm: bool) -> dict:
        self._confirmed(confirm)
        return {"ok": True, "name": self._ask("untrust", key_id)}
