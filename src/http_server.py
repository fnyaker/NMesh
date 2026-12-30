"""
The HTTP server the console, the chat page and the MCP app each run.

``ThreadingHTTPServer`` accepts in one thread and serves each connection in its
own, and nothing in it assumes the other end is hostile. Three things follow,
each of which an unauthenticated client can use:

* **The TLS handshake belongs to the connection, not to the accept loop.** A
  listening socket wrapped for TLS handshakes inside ``accept()``, so one client
  that connects and says nothing holds the only accepting thread, and nobody
  else is served until it hangs up. The wrap here is lazy: ``accept()`` returns
  at once and the handshake runs in the connection's own thread.
* **A connection that says nothing is let go.** ``timeout`` is the handler's to
  set (it becomes the socket's); without one a silent client keeps its thread
  for ever.
* **The number of connections is bounded, in total and per address.** A thread
  each is fine for a console one person uses and a way to run a machine out of
  memory for one anybody can reach; past `MAX_CONNECTIONS` a new connection is
  closed before it costs one. The total alone is not enough: one client holding
  open requests it never finishes takes every slot, and the bound that was meant
  to protect the machine becomes the way to stop the console. So one address is
  held to `MAX_PER_ADDRESS` of them.
* **A request has a time to arrive, not only a silence to keep under.** A
  timeout on the socket starts again at every byte, so a byte every twenty
  seconds held a connection for ever, and thirty-two of them held an address —
  which behind a proxy, or for anything running on this machine, is everybody.
  The head of a request has `CONNECTION_TIMEOUT` in all; its body, and an
  answer on its way out, have that plus what they take at `MIN_RATE`. And
  where the connections are full, the one that has waited longest without
  asking for anything makes room for the new one.

And a client that hangs up mid-request is not a fault of ours: the default
``handle_error`` writes a traceback of it to stderr, about 1.4 kB per connection,
for as long as anybody cares to reset connections.
"""
from __future__ import annotations

import io
import socket
import ssl
import sys
import threading
import time
from http.server import ThreadingHTTPServer

# How long a connection may stay silent before it is closed: a request line, the
# rest of its headers, or the next request on a connection kept open.
CONNECTION_TIMEOUT = 30.0
# Connections served at once. A console has a handful of people and a page's few
# parallel requests; this is generous for that and a bound for the rest.
MAX_CONNECTIONS = 256
# …of which one address may hold this many. A browser opens a handful, a page's
# event stream and its parallel requests included.
MAX_PER_ADDRESS = 32
# Bytes a second under which a body or an answer is no longer a slow link.
MIN_RATE = 2 * 1024
# The most a declared length may stretch that, whatever a request claims.
_LONGEST_BODY = 128 * 1024 * 1024
# A connection that has asked for nothing this long gives its place to a new
# one, where there is no other place left.
IDLE_BEFORE_YIELD = 2.0
# How long what is left of a refused body is read and thrown away. Answering
# and closing at once resets the connection, and the client, still writing,
# hears that instead of the answer.
DISCARD_SECONDS = 10.0
_CHUNK = 64 * 1024


class _PacedReader(io.RawIOBase):
    """The socket, read under the handler's deadline as well as its timeout."""

    def __init__(self, handler) -> None:
        self._handler = handler

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        handler = self._handler
        sock, patience, deadline = handler.connection, handler.timeout, handler.deadline
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("the request took too long to arrive")
            patience = left if patience is None else min(patience, left)
        sock.settimeout(patience)
        try:
            return sock.recv_into(buffer)
        finally:
            sock.settimeout(handler.timeout)


class _PacedWriter(io.BufferedIOBase):
    """The socket, written piece by piece so that a big answer may take its
    time and a client that sips at one may not."""

    def __init__(self, handler) -> None:
        self._handler = handler

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        handler, started = self._handler, time.monotonic()
        view = memoryview(data).cast("B")
        for sent in range(0, len(view), _CHUNK):
            if (handler.timeout is not None and time.monotonic() - started
                    > handler.timeout + sent / MIN_RATE):
                raise TimeoutError("the client reads too slowly")
            handler.connection.sendall(view[sent:sent + _CHUNK])
        return len(view)


class _Paced:
    """What :class:`HardenedServer` adds to the handler it is given, whichever
    one it is: no server here can be the one that forgot."""

    deadline: float | None = None

    def setup(self) -> None:
        super().setup()
        self.rfile = io.BufferedReader(_PacedReader(self), _CHUNK)
        self.wfile = _PacedWriter(self)

    def handle_one_request(self) -> None:
        self.deadline = (None if self.timeout is None
                         else time.monotonic() + self.timeout)
        self.server.waiting(self.connection, self.client_address)
        try:
            super().handle_one_request()
        finally:
            self.server.busy(self.connection)

    def parse_request(self) -> bool:
        understood = super().parse_request()
        self.server.busy(self.connection)
        if understood and self.deadline is not None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            self.deadline = (time.monotonic() + self.timeout
                             + min(max(0, length), _LONGEST_BODY) / MIN_RATE)
        return understood

    def discard_body(self) -> None:
        """After an answer that did not wait for the body: read what is still
        coming, for a bounded time, and keep none of it."""
        self.close_connection = True
        try:
            left = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        self.deadline = time.monotonic() + DISCARD_SECONDS
        self.server.waiting(self.connection, self.client_address)
        try:
            while left > 0:
                piece = self.rfile.read1(min(_CHUNK, left))
                if not piece:
                    return
                left -= len(piece)
        except (OSError, ValueError):
            pass


def _address(client_address) -> str:
    return str(client_address[0]) if client_address else ""


class HardenedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, *, max_connections: int | None = None) -> None:
        self._ceiling = max_connections or MAX_CONNECTIONS
        self._held: dict[str, int] = {}
        # Connections nobody has asked anything on yet: socket -> (address,
        # since when), the one that has waited longest first.
        self._waiting: dict = {}
        self._held_lock = threading.Lock()
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, type(handler.__name__, (_Paced, handler), {}))

    def wrap_tls(self, context: ssl.SSLContext) -> None:
        """Serve TLS, with each connection's handshake left to its own thread."""
        self.socket = context.wrap_socket(self.socket, server_side=True,
                                          do_handshake_on_connect=False)

    def waiting(self, connection, client_address) -> None:
        with self._held_lock:
            self._waiting.pop(connection, None)
            self._waiting[connection] = (_address(client_address), time.monotonic())

    def busy(self, connection) -> None:
        with self._held_lock:
            self._waiting.pop(connection, None)

    def _yielding(self, who: str | None):
        """The connection to close for a new one: the longest silent, from
        ``who`` when it is that address that is full."""
        now = time.monotonic()
        for connection, (address, since) in self._waiting.items():
            if now - since < IDLE_BEFORE_YIELD:
                return None             # in order: nothing after it is older
            if who is None or address == who:
                return connection
        return None

    def _take(self, client_address) -> bool:
        who = _address(client_address)
        with self._held_lock:
            leaving = None
            if self._held.get(who, 0) >= MAX_PER_ADDRESS:
                leaving = self._yielding(who)
                if leaving is None:
                    return False
            elif sum(self._held.values()) >= self._ceiling:
                leaving = self._yielding(None)
                if leaving is None:
                    return False
            if leaving is not None:
                del self._waiting[leaving]
            self._held[who] = self._held.get(who, 0) + 1
        if leaving is not None:
            try:
                # The base class's own: `SSLSocket.shutdown` takes the TLS
                # state away from under the thread that is reading.
                socket.socket.shutdown(leaving, socket.SHUT_RDWR)
            except OSError:
                pass
        return True

    def _give_back(self, client_address) -> None:
        who = _address(client_address)
        with self._held_lock:
            left = self._held.get(who, 0) - 1
            if left > 0:
                self._held[who] = left
            else:
                self._held.pop(who, None)

    def process_request(self, request: socket.socket, client_address) -> None:
        if not self._take(client_address):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._give_back(client_address)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._give_back(client_address)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, ssl.SSLError, EOFError)):
            return                  # the other end left; there is nothing to report
        super().handle_error(request, client_address)
