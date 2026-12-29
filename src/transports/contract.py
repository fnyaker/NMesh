import errno as _errno
from abc import ABC, abstractmethod
from collections.abc import Callable, Coroutine
from typing import Any, TYPE_CHECKING

from ..packet import Packet, SealedFrame

if TYPE_CHECKING:
    pass


# ---------------------------------------------------------------------------
# Transport settings — one shape, so every medium is configurable for free
# ---------------------------------------------------------------------------
# A transport declares what it takes; the coercion, the bounds, the refusal
# messages and the rendering are written once, here and in the console. Adding a
# setting to a transport is one line in its ``OPTIONS``; adding a *transport*
# costs the console nothing at all.

KINDS = ("bool", "int", "float", "text", "choice", "multi")

MAX_TEXT = 255
MAX_MULTI = 16
MAX_OPTIONS = 24          # per transport, so a declaration cannot be a payload


class OptionError(Exception):
    """A value a transport will not take, phrased for whoever typed it."""


class LinkBusy(Exception):
    """A send that could not be queued in time: the link is full, not gone.

    Two failures used to share one exception, and the core cannot tell them
    apart unless the medium does. A link that died has to be torn down; a link
    that is carrying all it can is the opposite case — it is working, and
    tearing it down throws away every packet already in flight and pays a
    handshake to get back where it was. Under load, that confusion turned a
    congested UDP queue into a dropped link, a reconnect, a ~400 kB catch-up
    burst, and a queue congested again.

    So a medium raises this when it refused the packet for lack of room, and
    only then — nothing of the packet went out. It is deliberately **not** a
    ``ConnectionError``: every place that reads one as "the link is dead" must
    not read this one that way."""


class ListenError(OSError):
    """A listener that could not open, said so a person can act on it.

    What every built-in ``BaseServer.listen`` raises when the address cannot be
    had: a port in use, a port that needs privileges, an address that is not
    this machine's, a name that does not resolve. ``errno`` is the system's
    (``EADDRINUSE``…) or None, ``address`` what was asked for. The server holds
    nothing afterwards, and ``listen`` can be called on it again."""

    def __init__(self, address: str, reason: str, errno: int | None = None) -> None:
        super().__init__(errno, f"cannot listen on {address}: {reason}")
        self.address = address

    def __str__(self) -> str:
        return self.strerror


def listen_error(address: str, exc: OSError) -> ListenError:
    """``exc``, from opening a listener, as a :class:`ListenError`."""
    if isinstance(exc, ListenError):
        return exc
    code = exc.errno if isinstance(exc.errno, int) else None
    reason = {_errno.EADDRINUSE: "the port is already in use",
              _errno.EACCES: "this port needs privileges this node does not have",
              _errno.EADDRNOTAVAIL: "that is not an address of this machine",
              _errno.EAFNOSUPPORT: "this machine has no such address family",
              }.get(code) or exc.strerror or str(exc) or type(exc).__name__
    return ListenError(address, reason, code)


def option(name: str, kind: str, default, help: str, *, label: str = "",
           choices=None, minimum=None, maximum=None, unit: str = "",
           placeholder: str = "", restart: bool = False) -> dict:
    """Declare one setting.

    ``restart`` marks a value the running process cannot pick up — it is stored
    and applied at the next start. Saying so is the difference between a setting
    that looks broken and one that is simply not live yet."""
    if kind not in KINDS:
        raise OptionError(f"unknown kind {kind!r}")
    return {
        "name": name, "kind": kind, "default": default, "help": help,
        "label": label or name.replace("_", " "),
        "choices": [dict(entry) for entry in (choices or [])],
        "min": minimum, "max": maximum, "unit": unit,
        "placeholder": placeholder, "restart": bool(restart),
    }


def coerce(field: dict, raw):
    """Turn one submitted value into the type the field declares.

    Raises :class:`OptionError` with a sentence a human can act on. Every
    transport gets this for free — a medium that had to validate its own fields
    would be a medium that validates them slightly differently."""
    kind = field["kind"]
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        raise OptionError("expected yes or no")
    if kind in ("int", "float"):
        try:
            value = int(raw) if kind == "int" else float(raw)
        except (TypeError, ValueError):
            raise OptionError("expected a number") from None
        if value != value or value in (float("inf"), float("-inf")):
            raise OptionError("expected a number")
        low, high = field.get("min"), field.get("max")
        if low is not None and value < low:
            raise OptionError(f"must be at least {low}")
        if high is not None and value > high:
            raise OptionError(f"must be at most {high}")
        return value
    if kind == "text":
        text = "" if raw is None else str(raw).strip()
        if len(text) > MAX_TEXT:
            raise OptionError(f"longer than {MAX_TEXT} characters")
        if "\n" in text or "\r" in text:
            raise OptionError("must be a single line")
        return text
    if kind == "choice":
        allowed = [entry["value"] for entry in field.get("choices") or []]
        if raw not in allowed:
            raise OptionError("not one of the offered values")
        return raw
    if kind == "multi":
        if isinstance(raw, str):
            raw = [part.strip() for part in raw.split(",") if part.strip()]
        if not isinstance(raw, (list, tuple)):
            raise OptionError("expected a list")
        if len(raw) > MAX_MULTI:
            raise OptionError(f"more than {MAX_MULTI} entries")
        allowed = [entry["value"] for entry in field.get("choices") or []]
        chosen = []
        for entry in raw:
            if entry not in allowed:
                raise OptionError("not one of the offered values")
            if entry not in chosen:
                chosen.append(entry)
        return chosen
    raise OptionError("unsupported setting")


def as_text(field: dict, value) -> str:
    """One value, written the way the configuration file spells it."""
    if field["kind"] == "bool":
        return "true" if value else "false"
    if field["kind"] == "multi":
        return ",".join(str(entry) for entry in (value or []))
    return "" if value is None else str(value)


class BaseTransport(ABC):
    """
    Represents a single bidirectional connection between two nodes.

    One instance = one link. The transport is responsible for:
    - Framing (delimiting packet boundaries on stream protocols like TCP)
    - Serialisation of Packet objects to bytes and back

    It knows nothing about routing, encryption, or the mesh protocol.
    """

    def __init__(self) -> None:
        self.on_connect: Callable[[], Coroutine[Any, Any, None]] | None = None
        # Who wants to hear what happens to this link, set by the node that
        # owns it. See `note`.
        self.on_event: Callable[..., None] | None = None

    def note(self, message: str, level: str = "info", **fields) -> None:
        """Say what just happened to this link — a retransmit timeout, a peer
        that went silent, a send refused for lack of room.

        The things only the medium sees, and the ones an operator most needs
        when a link misbehaves: the core sees a packet that did not come back,
        the medium knows its window collapsed to the floor two seconds earlier.
        A medium that reports nothing simply never calls this.

        **Never raises**, and costs one attribute test when nobody listens: it
        is called from datagram callbacks and send loops. ``getattr``, because a
        medium written by hand may not call ``super().__init__()``."""
        hook = getattr(self, "on_event", None)
        if hook is None:
            return
        try:
            hook(message, level, fields)
        except Exception:                       # noqa: BLE001 — never the reason
            pass

    #: The scheme this medium is known by, or ``None`` for one that registers
    #: nowhere. The core asks this to name a link's medium — "which medium is
    #: this?" — where a class check used to be the only way to ask.
    #:
    #: Deliberately a fact the *transport* carries, not one the listener
    #: answers: a link dialled straight out (``connect``) has no listener
    #: behind it, and asking the server about it gets the wrong answer.
    SCHEME: str | None = None

    #: Whether an address of this medium may be dialled when it came from the
    #: network — a peer's announcement, a routing answer, a relayed record. An
    #: address is then a choice made by somebody else, so a medium whose
    #: address names something on *this* machine must say no: dialling a spool
    #: directory creates it. Such an address is taken from this node's own
    #: configuration and nowhere else. Asked through
    #: ``TransportManager.dialable_from_gossip``.
    DIAL_FROM_GOSSIP: bool = True

    #: Whether what is sent arrives whole, once and in the order it was sent, or
    #: not at all. On such a medium a sealed frame that is missing or does not
    #: verify can only be an attack and ends the link; on any other it is
    #: dropped. Say yes only of a stream, or an accident will cut links.
    ORDERED: bool = False

    @abstractmethod
    async def connect(self, address: str) -> None:
        """Open an outgoing connection to the given address."""
        ...

    @abstractmethod
    async def listen(self, address: str) -> None:
        """Listen on the given address and accept exactly one incoming connection.
        Blocks until a client connects."""
        ...

    @abstractmethod
    async def send(self, packet: Packet) -> None:
        """Send a packet over this connection.

        All a medium needs of ``packet`` is ``pack()``, the bytes to carry, up to
        ``packet.MAX_FRAME`` of them. **Called once, and only when the bytes are
        about to go**: after any wait for room, in the order they will leave. On
        a sealed link that call is what numbers the frame.

        **Bounded.** A send may wait for room, never for ever: a peer that stops
        reading must not be able to hold every coroutine that writes to it.
        Raise :class:`LinkBusy` when the packet could not be queued in time —
        the link is full, and the packet did not go — and ``ConnectionError``
        only when the link itself is gone."""
        ...

    def offer(self, packet: Packet) -> bool:
        """:meth:`send` if there is room this instant, and True; else False and
        the packet untouched. Raises ``ConnectionError`` as ``send`` does.

        Optional: a medium that leaves it out costs a task per packet passed on."""
        return False

    @abstractmethod
    async def receive(self) -> Packet | SealedFrame:
        """Block until a frame is received: what :func:`src.packet.read_frame`
        makes of the bytes ``pack()`` gave at the other end."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close this connection and release resources."""
        ...

    def remote_ip(self) -> str | None:
        """The peer's source IP as observed locally, if the medium exposes one.

        Lets a node learn its own public address from a peer that accepted its
        connection (mesh-native public-IP discovery). Media without a network
        address (e.g. spool files) return None."""
        return None

    def scheme(self) -> str | None:
        """Which medium this link runs over, or None if it does not say.

        The question "is this UDP?" asked as "what are you?", so the core can
        name and classify a link without a class check — and without asking a
        listener that may not have made the link at all (see ``SCHEME``)."""
        return self.SCHEME

    # -- the link's own state, for the paths that prod it alive -------------
    # A punched link is opened from outside the handshake: the node sends a
    # few keepalives so the responder's accept loop wakes and challenges. That
    # loop needs exactly two facts about the link — is it still there, and put
    # a keepalive on the wire — and both used to be answered by reading
    # ``transport._closed`` and reaching through ``transport._link``. A medium
    # that carries no link-level keepalive says so by leaving these as they
    # are, and the prod is then simply a no-op rather than an error.

    def is_closed(self) -> bool:
        """Whether this link has been torn down.

        Asked so a keepalive burst can stop as soon as the link dies, rather
        than sleeping through the rest of its count on a dead socket."""
        return False

    def keepalive(self) -> bool:
        """Send one link-level keepalive, if the medium has such a thing.

        Not ``send``: this goes out before the link can authenticate, so it
        cannot speak packets and cannot wait for a flush. Returns True if the
        medium wrote something, False for a medium that has no link-level
        liveness of its own — where prodding is meaningless and the caller's
        burst ends instead of retrying for ever."""
        return False

    # -- observability ----------------------------------------------------
    # Two optional hooks, both with the same shape as ``reachability``: the
    # medium describes itself, the core never interprets. A new transport
    # becomes observable in the console without a line of console code.

    def endpoints(self) -> dict:
        """Where this link actually runs: ``{"local": str|None,
        "remote": str|None}``.

        Not the URI that was dialled — the endpoint as the medium sees it now.
        For an *accepted* link that is the only address there is, and it is what
        tells an operator which of a peer's addresses is carrying traffic."""
        return {"local": None, "remote": None}

    def end_reason(self) -> str:
        """Why this link ended, once it has — ``""`` while it has not, or for a
        medium that cannot tell.

        "The peer closed it", "nothing arrived for sixty seconds" and "the
        connection was reset" are three different investigations, and only the
        medium can tell them apart: by the time the receive loop sees an
        exception, the difference is a class name. Asked through
        ``medium.end_reason`` and written on the line that says the link
        dropped."""
        return ""

    def set_profile(self, profile: frozenset) -> None:
        """What the traffic on this link asks of it, as apps declared it
        (`MeshNode.set_traffic_profile`): a set holding ``"realtime"``,
        ``"bulk"``, both or neither.

        ``realtime`` wants a lost packet back fast, at the price of resending
        some that were only late; ``bulk`` wants the most bytes a long path will
        carry. Each medium does what it can with that and nothing it cannot — a
        hint, never a requirement, and the default does nothing, which is the
        right answer for a file on a USB stick."""
        return None

    def idle_timeout(self) -> float | None:
        """Seconds of silence after which *this medium* gives up on the link,
        or ``None`` where it never does.

        The core needs it for one question and interprets it for nothing else:
        two nodes can negotiate a keepalive cadence (see `mlo.py`) slower than
        the wire under them will tolerate, and neither can see that from the
        negotiation — it is a fact about the medium, not about the pair. So the
        medium says how long it waits and the core keeps the cadence to a
        fraction of it (`mlo.IDLE_TIMEOUT_SHARE`), the same three-to-one margin
        the UDP keepalive already holds itself to.

        A medium with no such timeout — a spool directory, a link that only
        ever fails on a write — says so by returning ``None``, and its cadence
        is then bounded by the accord alone."""
        return None

    # -- settings ---------------------------------------------------------

    #: Declared with :func:`option`. Empty means "nothing to configure", which
    #: is a perfectly good answer.
    OPTIONS: tuple = ()
    #: Current values, by name. Class-level: a setting belongs to the medium,
    #: not to one link.
    SETTINGS: dict = {}
    #: Declared defaults, resolved on first use. Per class (``cls.__dict__``),
    #: so a transport never reads another's.
    _DEFAULTS: dict | None = None

    @classmethod
    def options(cls) -> list[dict]:
        """The declaration, with the values in force right now."""
        out = []
        for field in cls.OPTIONS[:MAX_OPTIONS]:
            entry = dict(field)
            entry["value"] = cls.SETTINGS.get(field["name"], field["default"])
            out.append(entry)
        return out

    @classmethod
    def configure(cls, values: dict) -> dict:
        """Apply what is valid, refuse the rest, and say which was which.

        Partial application on purpose: one bad field should not throw away the
        four good ones typed with it."""
        fields = {field["name"]: field for field in cls.OPTIONS}
        applied, rejected = {}, {}
        for name, raw in (values or {}).items():
            field = fields.get(name)
            if field is None:
                rejected[str(name)[:64]] = "unknown setting"
                continue
            try:
                applied[name] = coerce(field, raw)
            except OptionError as exc:
                rejected[name] = str(exc)
        if applied:
            # Replaced, never mutated in place: a class attribute shared by
            # instances is not a place to edit under a live link.
            cls.SETTINGS = dict(cls.SETTINGS, **applied)
        return {"applied": applied, "rejected": rejected}

    @classmethod
    def setting(cls, name: str):
        """The value in force, falling back to the declared default.

        The fallback is a dict, not a scan of ``OPTIONS``. Defaults are the
        normal case — an operator changes few settings — and this is read per
        received frame (`max_reorder`), per read (`read_timeout`) and per
        liveness check (`keepalive_timeout`)."""
        if name in cls.SETTINGS:
            return cls.SETTINGS[name]
        defaults = cls.__dict__.get("_DEFAULTS")
        if defaults is None:
            defaults = {field["name"]: field["default"] for field in cls.OPTIONS}
            cls._DEFAULTS = defaults
        return defaults.get(name)

    def stats(self) -> dict:
        """Live counters this medium can report about *this* link.

        Free-form on purpose: a UDP link has retransmits and a reorder buffer, a
        serial link has a baud rate, a LoRa link has an SNR. Keys are rendered
        as-is, so pick names a human can read.

        Two rules, because this is polled by the console: values must be
        JSON-safe scalars, and reading them must never block or allocate
        anything of significance."""
        return {}


class BaseServer(ABC):
    """
    Server-side transport: listens and accepts multiple incoming connections.

    One instance = one listening endpoint that spawns a new BaseTransport
    per accepted client. The server calls on_new_connection(transport) for
    each incoming connection.

    Implement this alongside BaseTransport to make your protocol fully
    pluggable with MeshNode.
    """

    def __init__(self) -> None:
        self.on_new_connection: (
            Callable[['BaseTransport'], Coroutine[Any, Any, None]] | None
        ) = None

    @abstractmethod
    async def listen(self, address: str) -> None:
        """Bind to the given address and start accepting connections.
        Returns immediately after binding (non-blocking).

        Raises :class:`ListenError` when the address cannot be had, and holds
        nothing then: calling it again, once the port is free, must work.
        ``ValueError`` is for an address that is not one."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Stop accepting connections and release resources."""
        ...

    def reachability(self, uri: str, ctx: dict) -> list[dict]:
        """Describe how this server can be reached, and by which audience.

        Transport-agnostic: the core never classifies addresses itself — each
        transport reports its own reachability descriptors. A descriptor is::

            {"transport": scheme, "scope": "world"|"lan"|"broadcast"|"none",
             "anchor": str, "address": uri|None, "confirmed": bool}

        ``scope`` is the audience breadth; ``anchor`` distinguishes two audiences
        of the same breadth (e.g. a LAN ``192.168.0.0/24`` is anchored by the
        public IP it sits behind, so it is not the neighbour's identical range).
        ``uri`` is this listener's URI; ``ctx`` carries node-level discovered
        facts (see ``MeshNode._reachability_ctx``). Default: nothing known."""
        return []

    async def broadcast(self, data: bytes) -> bool:
        """Send *data* to every reachable peer on this medium at once, if the
        transport supports it (LAN UDP, BLE advertising, LoRa…). Used for
        opportunistic discovery when no relay is configured. Returns True if
        the transport actually broadcast. Default: not broadcast-capable."""
        return False

    # -- the datagram capabilities the punch path asks for ------------------
    # NAT traversal needs four things no stream medium can give, and they are
    # declared here rather than reached for, so the core can ask a medium what
    # it can do instead of asking whether it is UDP. See AGENTS.md §3: this is
    # the exception, written down as an interface rather than as a private
    # member somebody had to know about.
    #
    # Every default is the safe, lawful answer for a medium that cannot punch
    # (a stream, a file): the traversal simply does not happen, which is the
    # honest outcome for a medium where a hole in a NAT is not a thing. A
    # transport that *can* punch overrides these.

    def bound_endpoint(self) -> tuple[str, int] | None:
        """Where this listener is bound — ``(host, port)`` — or None.

        The address a peer must reach to arrive at this very listener, which is
        the address worth advertising and the one a punch has to aim at. A
        medium that is not a socket (a spool directory, a stream) has no such
        address and says so."""
        return None

    def holds(self, remote: tuple[str, int]) -> bool:
        """Is there already a live link to *remote* on this listener?

        Asked so that the traversal path can stop opening a hole the moment a
        real link exists — the question "is the connection happening yet?", for
        which the alternative was reading the dispatch table directly."""
        return False

    def adopt(self, remote: tuple[str, int]) -> BaseTransport | None:
        """A transport to *remote* carried by this listener's own socket.

        The whole point of punching: the frames must leave from the socket whose
        NAT mapping was opened, so a fresh socket would traverse nothing. The
        core can ask for that link here instead of building one out of the
        class's private constructor and a table it does not own.

        **Idempotent.** A live link to *remote* is returned as it is, never
        replaced: a second transport for one source address would race the first
        for the same datagrams, and the loser is a link that never authenticates.
        Returns None when this medium cannot carry such a link.
        """
        return None

    async def dial(self, address: str) -> BaseTransport | None:
        """`adopt`, for an address as a person writes it: ``host:port``, where
        the host may be a name.

        Resolved here because only the medium knows which of a name's addresses
        its socket can reach, and because datagrams come back from a number: a
        link filed under the name would never be handed its own answers. None
        when this listener cannot carry the link — no such capability, a full
        table, another address family — and the caller dials an ordinary one.
        Raises ``OSError`` when the name does not resolve, ``ValueError`` when
        the address is not one."""
        return None

    def send_raw(self, data: bytes, remote: tuple[str, int]) -> bool:
        """Send one datagram straight out of this listener's socket.

        For the signals that have no link yet — a punch probe, its ack, a STUN
        keepalive — and therefore cannot go through ``BaseTransport.send``,
        which speaks packets on an established link. Best-effort on purpose: a
        punch that does not land is a punch that did not work, not an error
        worth raising. Returns True if the datagram left."""
        return False
