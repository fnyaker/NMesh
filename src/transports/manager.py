import asyncio
from collections.abc import Callable, Awaitable
from . import medium
from .contract import BaseTransport, BaseServer
from ..uri import _validate_uri, uri_scheme, _SCHEME_RE


class TransportError(Exception):
    pass


class TransportManager:

    def __init__(self) -> None:
        self._registry: dict[str, tuple[type[BaseTransport], type[BaseServer]]] = {}
        # Active listeners, keyed by their full URI so a node can listen on
        # several addresses of the same scheme (e.g. two spool:// directories).
        self._servers: dict[str, BaseServer] = {}
        self.on_new_connection: Callable[[BaseTransport], Awaitable[None]] | None = None
        # Told which scheme, after a setting was applied. Synchronous and
        # best-effort: it exists so a loop whose schedule a setting decides can
        # be woken instead of rediscovering it on a tick.
        self.on_settings_changed: Callable[[str], None] | None = None

    def register(self, scheme: str, transport_cls: type[BaseTransport],
                 server_cls: type[BaseServer]) -> None:
        if not _SCHEME_RE.match(scheme):
            raise TransportError(f"invalid scheme: {scheme!r}")
        if scheme in self._registry:
            raise TransportError(f"scheme already registered: {scheme!r}")
        if not (isinstance(transport_cls, type) and issubclass(transport_cls, BaseTransport)):
            raise TransportError("transport_cls must be a subclass of BaseTransport")
        if not (isinstance(server_cls, type) and issubclass(server_cls, BaseServer)):
            raise TransportError("server_cls must be a subclass of BaseServer")
        self._registry[scheme] = (transport_cls, server_cls)

    def is_supported(self, scheme: str) -> bool:
        return scheme in self._registry

    def dialable_from_gossip(self, uri: str) -> bool:
        """May this address be dialled when a peer, not our configuration, named
        it? (`BaseTransport.DIAL_FROM_GOSSIP`)

        No for anything that is not a URI of a registered scheme, and for a
        medium that answers with something other than True."""
        scheme = uri_scheme(uri) if isinstance(uri, str) else None
        entry = self._registry.get(scheme) if scheme is not None else None
        return entry is not None and getattr(
            entry[0], "DIAL_FROM_GOSSIP", True) is True

    # -- settings ---------------------------------------------------------
    # Pure pass-through: the manager knows which class answers for a scheme and
    # nothing whatsoever about what it takes.

    def options(self) -> dict:
        """``{scheme: [declared field, …]}`` for every registered transport."""
        out = {}
        for scheme, (transport_cls, _server_cls) in sorted(self._registry.items()):
            try:
                fields = transport_cls.options()
            except Exception:
                fields = []      # a transport that cannot describe itself still runs
            if fields:
                out[scheme] = fields
        return out

    def configure(self, scheme: str, values: dict) -> dict:
        """Apply settings to one transport. ``{"applied": …, "rejected": …}``.

        Anything watching a medium's settings is told afterwards. The node uses
        it for the loops whose whole schedule a setting decides: `retry_interval`
        ships at 0 everywhere, so the address-retry loop has nothing it may ever
        do until somebody turns it on, and a loop asleep on that fact needs to
        hear that the fact changed."""
        entry = self._registry.get(scheme)
        if entry is None:
            raise TransportError(f"scheme not registered: {scheme!r}")
        result = entry[0].configure(values or {})
        callback = self.on_settings_changed
        if callback is not None:
            try:
                callback(scheme)
            except Exception:
                pass      # a watcher must never break the setting being applied
        return result

    def setting(self, scheme: str, name: str):
        """One value in force for one medium, or ``None`` if it has no such
        setting. The caller never has to know which class serves a scheme."""
        entry = self._registry.get(scheme)
        if entry is None:
            return None
        try:
            return entry[0].setting(name)
        except Exception:
            return None

    def settings(self) -> dict:
        """``{scheme: {name: value}}`` for what is not at its default — the
        shape the configuration file stores."""
        out = {}
        for scheme, fields in self.options().items():
            changed = {field["name"]: field["value"] for field in fields
                       if field["value"] != field["default"]}
            if changed:
                out[scheme] = changed
        return out

    async def connect(self, uri: str) -> BaseTransport:
        result = _validate_uri(uri)
        if result is None:
            raise TransportError(f"invalid URI: {uri!r}")
        scheme, opaque = result
        if scheme not in self._registry:
            raise TransportError(f"scheme not registered: {scheme!r}")
        transport_cls, _ = self._registry[scheme]
        transport = transport_cls()
        try:
            await transport.connect(opaque)
        except Exception as exc:
            await medium.close(transport)
            raise TransportError(f"connect failed: {exc}") from exc
        except BaseException:
            # A dial given up on is cancelled, and nobody else holds what it
            # had already opened.
            await medium.close(transport)
            raise
        return transport

    async def listen(self, uri: str) -> None:
        result = _validate_uri(uri)
        if result is None:
            raise TransportError(f"invalid URI: {uri!r}")
        scheme, opaque = result
        if scheme not in self._registry:
            raise TransportError(f"scheme not registered: {scheme!r}")
        # Key by the exact URI. This both allows multiple listeners per scheme
        # and rejects a duplicate address — important for media with no OS-level
        # bind conflict (e.g. two spool servers on the same directory would
        # otherwise both accept the same sessions and double every peer).
        if uri in self._servers:
            raise TransportError(f"already listening on URI: {uri!r}")
        _, server_cls = self._registry[scheme]
        server = server_cls()
        server.on_new_connection = self._dispatch_incoming
        await server.listen(opaque)
        self._servers[uri] = server

    async def _dispatch_incoming(self, transport: BaseTransport) -> None:
        if self.on_new_connection is None:
            await medium.close(transport)
            return
        await self.on_new_connection(transport)

    def schemes(self) -> list[str]:
        """URL schemes with a registered transport."""
        return sorted(self._registry.keys())

    def scheme_of(self, transport: BaseTransport) -> str | None:
        """Registered scheme a transport instance belongs to, if any."""
        # Its own class before the one it is built on: veil is a kind of tcp.
        for cls in type(transport).__mro__:
            for scheme, (transport_cls, _) in self._registry.items():
                if transport_cls is cls:
                    return scheme
        return None

    def listening_uris(self) -> list[str]:
        """URIs this manager is currently listening on."""
        return sorted(self._servers.keys())

    def reachability(self, ctx: dict) -> list[dict]:
        """Aggregate reachability descriptors from every active listener.

        The core stays transport-agnostic: each server classifies its own
        address(es); a server that doesn't implement it contributes nothing."""
        out: list[dict] = []
        for uri, server in self._servers.items():
            out.extend(medium.reachability(server, uri, ctx))
        return out

    async def stop_listen(self, uri: str) -> bool:
        """Stop one active listener. Returns True if it was listening."""
        server = self._servers.pop(uri, None)
        if server is None:
            return False
        await medium.close(server)
        return True

    async def close_all(self) -> None:
        servers = list(self._servers.values())
        self._servers.clear()
        # Together: one that will not close costs its bound, not everybody's.
        await asyncio.gather(*(medium.close(server) for server in servers))
