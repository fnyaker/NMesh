"""
Template for writing your own NMesh transport. It runs as it is:

    python Docs/Transports/template.py

Two nodes join and talk over a medium that is only a pair of queues in this
process. Copy the file, rename the classes, and put your own medium where a
comment starts with REPLACE; the rest is what every transport has to do.

The contract is `src/transports/contract.py` (`BaseTransport`, `BaseServer`):
its docstrings are the specification. `Docs/Transports/guide` restates it.
"""
import asyncio
import os
import sys

# Only for running this file from the repository. Drop it in your own project.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from src.packet import Packet, SealedFrame, read_frame
from src.transports.contract import BaseServer, BaseTransport, LinkBusy, ListenError

SEND_TIMEOUT = 5.0      # seconds a send may wait for room
ROOM = 256              # frames one side may have waiting to be read


# ---------------------------------------------------------------------------
# 1. The link: one connection, one instance
# ---------------------------------------------------------------------------

class MyTransport(BaseTransport):
    SCHEME = "mine"

    # Everything sent arrives, once and in order: true of these queues and of a
    # stream. Leave it False for anything that can lose or reorder a frame.
    ORDERED = True

    # Say False when your addresses name something on the machine itself, a path
    # or a device: a peer must not be able to make this node open it.
    # DIAL_FROM_GOSSIP = False

    def __init__(self) -> None:
        super().__init__()
        self._inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._room = asyncio.Semaphore(ROOM)
        self._other: "MyTransport | None" = None
        self._closed = False
        self._why = ""

    @classmethod
    def make_pair(cls) -> "tuple[MyTransport, MyTransport]":
        """Two ends of one link, already connected. Handy in a unit test."""
        a, b = cls(), cls()
        a._other, b._other = b, a
        return a, b

    async def connect(self, address: str) -> None:
        # REPLACE: open the connection to `address`, what follows "mine://".
        # Raise ConnectionError when nobody answers there, and never wait for ever.
        server = _LISTENING.get(address)
        if server is None:
            raise ConnectionError(f"nobody listens at {address}")
        far_end = type(self)()
        self._other, far_end._other = far_end, self
        server.accepted(far_end)

    async def listen(self, address: str) -> None:
        """Wait for one connection, without a server. The node never calls it."""
        raise NotImplementedError("use MyServer")

    async def send(self, packet: Packet) -> None:
        # Wait for room first, and not for long: a peer that stops reading must
        # not hold whoever writes to it. LinkBusy says the link is full and that
        # nothing went out; ConnectionError says that it is gone.
        if self._closed or self._other is None:
            raise ConnectionError("the link is closed")
        try:
            await asyncio.wait_for(self._room.acquire(), SEND_TIMEOUT)
        except asyncio.TimeoutError:
            raise LinkBusy("no room for this frame") from None
        if self._closed:
            raise ConnectionError("the link is closed")
        # Once, here, when the bytes are about to go: on a sealed link this call
        # numbers the frame.
        data = packet.pack()
        # REPLACE: write `data`. On a stream, put its length in front, or the
        # other side cannot tell where it ends:
        #     writer.write(struct.pack("!H", len(data)) + data)
        # On a medium that keeps messages apart, send it as one message.
        self._other._inbox.put_nowait(data)

    async def receive(self) -> Packet | SealedFrame:
        # REPLACE: wait for one frame. On a stream:
        #     length, = struct.unpack("!H", await reader.readexactly(2))
        #     data = await reader.readexactly(length)
        data = await self._inbox.get()
        if data is None:
            raise ConnectionError(self._why)
        if self._other is not None:
            self._other._room.release()
        # Not Packet.unpack: a sealed frame is not a Packet.
        return read_frame(data)

    async def close(self) -> None:
        # REPLACE: close the socket or the device. It may be called twice.
        self._end("closed here")
        if self._other is not None:
            self._other._end("the peer closed it")

    def _end(self, why: str) -> None:
        if self._closed:
            return
        self._closed, self._why = True, why
        self._inbox.put_nowait(None)

    def is_closed(self) -> bool:
        return self._closed

    def end_reason(self) -> str:
        return self._why


# ---------------------------------------------------------------------------
# 2. The server: one listening address, one MyTransport per client
# ---------------------------------------------------------------------------

_LISTENING: "dict[str, MyServer]" = {}      # REPLACE: your medium knows who listens


class MyServer(BaseServer):
    def __init__(self) -> None:
        super().__init__()
        self._address: str | None = None
        self._tasks: set[asyncio.Task] = set()

    async def listen(self, address: str) -> None:
        # REPLACE: open the address and accept in the background; return at once.
        # When it cannot be had, keep nothing and raise ListenError.
        if address in _LISTENING:
            raise ListenError(address, "the address is already in use")
        _LISTENING[address] = self
        self._address = address

    def accepted(self, transport: MyTransport) -> None:
        """A client came: hand its link to the node, which takes it from there."""
        if self.on_new_connection is None:
            return
        task = asyncio.ensure_future(self.on_new_connection(transport))
        self._tasks.add(task)               # or it may be collected half way
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        # REPLACE: stop accepting. Links already open are the node's.
        if self._address is not None:
            _LISTENING.pop(self._address, None)
            self._address = None


# ---------------------------------------------------------------------------
# 3. Two nodes over it
# ---------------------------------------------------------------------------

async def demo() -> None:
    from src import MeshNode
    from src.transports.manager import TransportManager

    def make_node() -> MeshNode:
        manager = TransportManager()
        manager.register("mine", MyTransport, MyServer)
        return MeshNode(manager)

    host, guest = make_node(), make_node()
    try:
        await host.start(["mine://first"])
        await host.create_network("demo")
        invitation = await host.create_invitation("long", addresses=["mine://first"])

        joined = await guest.join_and_wait(invitation["text"])
        if not joined["ok"]:
            raise SystemExit(f"could not join: {joined['why']}")

        await guest.send_data(host.id, b"hello over my transport")
        sender, data = await asyncio.wait_for(host.receive_data(), 30)
        print(f"received from {sender.raw.hex()[:16]}: {data.decode()}")
    finally:
        await guest.stop()
        await host.stop()


if __name__ == "__main__":
    asyncio.run(demo())
