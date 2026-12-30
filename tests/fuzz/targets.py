"""
What the fuzzer aims at: every parser a peer's bytes reach, with its contract.

``allowed`` is the contract as the code states it — "raises ``TicketError``,
never anything else", "``None`` for anything that does not check out". A target
whose contract is ``None`` allows nothing. A signature check is answered "yes"
(``_trust_all``) so the fuzzer gets past it to what follows: that is the input
an authenticated adversary, who can sign whatever it likes, gets to send.

Seeds are valid encodings built by the tree's own encoders, so mutation starts
inside the format rather than at its first length check.
"""
from __future__ import annotations

import asyncio
import functools
import gzip
import hmac
import ipaddress
import json
import socket
import struct
import zlib

from src import (app_auth, app_package, app_perms, boot, console_feed,
                 dht, features, own_addresses, pkg_dir, pseudo_dir, publication,
                 release_package, release_review, release_transfer, revocation, stun,
                 update_service)
from src.apps import (call, chat, fleet, fleet_host, fleet_provision,
                      fleet_report)
from src.cert import Certificate
from src.control import frame
from src.crypto import CryptoIdentity
from src.ip_utils import gossip_address_ok
from src.mesh import catchup
from src.mesh import codecs
from src.node_id import NodeID
from src.packet import Packet, PacketError
from src.proto2.wire import H, L, Refused
from src.transports import bundle, resolve, spool, udp, veil

from . import (v2_documents, v2_exchange, v2_invitations, v2_meeting, v2_node,
               v2_proofs)
from .engine import Target


def _trust_all(*_args, **_kwargs) -> bool:
    return True


@functools.lru_cache(maxsize=1)
def _identity() -> CryptoIdentity:
    return CryptoIdentity()


def _sign(message: bytes) -> bytes:
    return _identity().sign(message)


def _pub() -> bytes:
    return _identity().dsa_public_key


def _node() -> NodeID:
    return NodeID.from_public_key(_pub())


def _seeds(builder):
    """Each builder run once. One that fails raises: a seed that silently stops
    building is a target silently fuzzed from nothing."""
    return lambda: [build() for build in builder()]


# -- the core's wire formats ------------------------------------------------

def _packet_seeds():
    src, dst = b"\x01" * 20, b"\x02" * 20
    return [lambda t=t: Packet(1, t, 8, src, dst, None, b"\x00" * 12, b"\x00" * 16,
                               b"payload").pack() for t in (1, 2, 3, 7, 9)]


def _cert():
    return _identity().self_signed_cert()


def _handshake_seeds():
    return [lambda: codecs._encode_handshake(b"k" * 1184, _pub(), [], b"s" * 64),
            lambda: codecs._encode_handshake(b"k" * 1184, _pub(), [_cert()], b"s" * 64)]


def _ack_seeds():
    return [lambda: codecs._encode_handshake_ack(b"c" * 64, _pub(), [_cert()], _cert(),
                                                 b"s" * 64)]


def _cert_seeds():
    return [lambda: _cert().serialize()]


def _chain_seeds():
    return [lambda: codecs._encode_chain([_cert(), _cert()])]


def _addresses_seeds():
    return [lambda: codecs._encode_addresses(["tcp://192.0.2.1:9000",
                                              "udp://[2001:db8::1]:9001"])]


def _entries_seeds():
    return [lambda: codecs._encode_entries([])]


def _hints_seeds():
    return [lambda: codecs._encode_cert_hints([b"p" * 32, b"q" * 32])]


def _decode_hints(data: bytes):
    codecs._decode_cert_hints(data)


def _decode_entries(data: bytes):
    codecs._decode_entries(data, resolve=lambda _fingerprint: None)


def _decode_ping_tail(data: bytes):
    codecs._decode_ping_tail(data, 0)


def _features_seeds():
    return [lambda: features.encode(["mlo", "speedtest", "x_custom"])]


def _bundle_seeds():
    return [lambda: bundle.Bundle.pack([b"one", b"two" * 30])]


def _bundle_unpack(data: bytes):
    """What it takes is exactly what `pack` writes, and nothing else is."""
    assert bundle.Bundle.pack(bundle.Bundle.unpack(data)) == data


def _spool_seeds():
    def record(payload: bytes) -> bytes:
        return spool._REC.pack(spool._REC_MAGIC, len(payload), zlib.crc32(payload)) + payload
    return [lambda: record(b"hello") + record(b"world" * 10)]


def _spool_parse(data: bytes):
    """Only a record whose checksum holds comes out, in order, and what is left
    unread is less than one."""
    records, consumed = spool._parse_records(data)
    assert 0 <= consumed <= len(data)
    at = 0
    for record in records:
        framed = spool._REC.pack(spool._REC_MAGIC, len(record),
                                 zlib.crc32(record)) + record
        at = data.index(framed, at) + len(framed)
    assert at <= consumed
    assert len(data) - consumed < spool._REC.size + spool._MAX_REC


class _NoWire:
    sent = 0

    def sendto(self, *_a) -> None:
        self.sent += 1

    def get_extra_info(self, *_a):
        return None

    def close(self) -> None: ...


_CURSOR, _PEER, _BESIDE = 1000, ("192.0.2.7", 9001), ("192.0.2.7", 9002)


def _udp_seeds():
    def frame(seq, flags, payload=b"", ack=0xFFFFFFFF, sack=0):
        return udp._MAGIC + udp._FRAME.pack(seq, ack, sack, flags, len(payload)) + payload
    packet = Packet.create(1, bytes(20), bytes(20), b"x").pack()
    return [lambda: frame(_CURSOR, udp.FLAG_DATA, packet),
            lambda: frame(_CURSOR + 1, udp.FLAG_DATA | udp.FLAG_MORE, packet),
            lambda: frame(_CURSOR, udp.FLAG_FIN),
            lambda: frame(_CURSOR, udp.FLAG_ACK_ONLY, ack=4, sack=6),
            lambda: frame(1 << 31, udp.FLAG_KEEPALIVE, ack=4)]


def _udp_frame(data: bytes):
    """A datagram to a listener holding one link gone quiet: from its address,
    from another port of it, and from a stranger. What is not a frame does
    nothing at all; and nothing whose sequence is not the link's ends it, unless
    it answers what the link sent."""
    server, wire = udp.UDPServer(), _NoWire()
    server._sock = wire
    link = udp.UDPTransport._from_server(wire, _PEER, server)
    server._transports[_PEER] = link
    link._link._send_seq = 0
    link._take_frame(_CURSOR, 0xFFFFFFFF, 0, udp.FLAG_KEEPALIVE, b"")
    for _ in range(5):
        link._link.build_segment(b"payload", more=False)
    link._link.opened = True
    quiet = link._link._last_recv_time = link._link._last_recv_time - 10
    opened = []

    def accept(addr, table):            # what `_accept` does, without a loop
        opened.append(addr)
        table[addr] = udp.UDPTransport._from_server(wire, addr, server)
        return table[addr]
    server._accept = accept
    frame = udp._parse_frame(data)
    for source in (_PEER, _BESIDE, ("198.51.100.9", 1)):
        server._dispatch_datagram(data, source)
    if frame is None:
        assert not (opened or wire.sent or link._closed or link._decoded)
        assert link._link._last_recv_time == quiet
        return
    seq, ack, _sack, flags, _payload = frame
    ours = udp._near(seq, _CURSOR, udp._WINDOW)
    if not ours and not link._link.answers(ack):
        assert not link._closed and not link._decoded
        assert link._link._last_recv_time == quiet
        assert server._transports[_PEER] is link
    if flags & udp.FLAG_FIN:
        assert not opened
    assert len(server._successors) <= 1


_VEIL_KEY = b"a phrase the fuzzer does not know"


def _veil_seeds():
    def hello(marked):
        salt = veil._new_salt(_VEIL_KEY) if marked else bytes(range(veil.SALT))
        return (salt + veil._tag(_VEIL_KEY, salt, veil._minute())
                + veil._stream(_VEIL_KEY, salt, b"c2s").update(veil._padding())
                + bytes(40))
    return [lambda: hello(False), lambda: hello(True), lambda: b"GET / HTTP/1.1"]


class _VeilWriter:
    transport = None

    def __init__(self) -> None:
        self.said = b""

    def write(self, data) -> None:
        self.said += data

    async def drain(self) -> None: ...


@functools.lru_cache(maxsize=1)
def _loop():
    return asyncio.new_event_loop()


def _veil_hello(data: bytes):
    """A listener says nothing to who has not proved the key, and hands over
    nothing on a hello that asks for its salt and does not answer it."""
    async def hear():
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        return await veil.VeilServer()._hello(reader, writer)

    writer, before = _VeilWriter(), veil.VeilTransport.SETTINGS
    veil.VeilTransport.SETTINGS = {"key": _VEIL_KEY.decode()}
    try:
        link = _loop().run_until_complete(hear())
    finally:
        veil.VeilTransport.SETTINGS = before
    salt, tag = data[:veil.SALT], data[veil.SALT:veil.SALT + veil.TAG]
    now = veil._minute()
    if not any(hmac.compare_digest(tag, veil._tag(_VEIL_KEY, salt, now + off))
               for off in range(-veil.CLOCK_WINDOW - 1, veil.CLOCK_WINDOW + 1)):
        assert link is None and not writer.said
        return
    if veil._expects_answer(_VEIL_KEY, salt):
        assert link is None


# -- the signed planes ------------------------------------------------------

def _claim_seeds():
    return [lambda: pseudo_dir.build_claim("alice", _pub(), _sign),
            lambda: pseudo_dir.encode_claims([pseudo_dir.build_claim("bob", _pub(), _sign)])]


def _parse_claim(data: bytes):
    pseudo_dir.parse_claim(data, _trust_all)
    for claim in pseudo_dir.decode_claims(data):
        pseudo_dir.parse_claim(claim, _trust_all)


def _revocation_seeds():
    return [lambda: revocation.build(NodeID(b"\x05" * 20), _pub(), _sign)]


def _assertion_seeds():
    return [lambda: app_auth.make_assertion(_identity(), b"\x07" * 8, audience=b"\x08" * 20,
                                            purpose="fleet.enrol").serialize()]


def _pkg_record_seeds():
    return [lambda: pkg_dir.build_record(1, "demo", "1.0.0", b"r" * pkg_dir.RELEASE_KEY_LEN, b"s" * pkg_dir.SRC_LEN,
                                         _pub(), _sign)]


def _boot_state_seeds():
    one, two = "0.5.0-" + "a" * 12, "0.4.120-legacy"
    trial = {"id": one, "from": two, "boots": 1, "needs_link": True, "at": 5}
    last = {"action": "install", "version": "0.5.0", "outcome": "trial",
            "reason": "", "at": 5}
    return [lambda doc=doc: json.dumps({"format": 1, "refused": [], **doc}).encode()
            for doc in ({}, {"trial": trial, "last": last,
                             "refused": [{"id": one, "reason": "x", "at": 5}],
                             "switch": {"current": one, "previous": two}})]


def _boot_request(data: bytes):
    """What a node's account leaves for the step, which may be root."""
    for parse in (boot.parse_request, boot.parse_note):
        try:
            parse(data)
        except boot.StateError:
            pass


def _boot_request_seeds():
    return [lambda doc=doc: json.dumps({"format": 1, **doc}).encode() for doc in (
        {"action": "install", "version": "0.5.0", "person": True, "unsigned": False,
         "needs_link": True}, {"action": "rollback"},
        {"id": "0.5.0-" + "a" * 12, "reason": "it never got back on the mesh"})]


def _app_release_seeds():
    return [lambda: app_package.build_release(b"k" * 32, "a" * 64, "demo", "1.0.0",
                                              _pub(), _sign)[0]]


def _pkg_record(data: bytes):
    pkg_dir.parse_record(data, _trust_all)
    for record in pkg_dir.decode_records(data):
        pkg_dir.parse_record(record, _trust_all)


def _directory_answer_seeds():
    return [lambda: pseudo_dir.encode_claims([
                pseudo_dir.build_claim("bob", _pub(), _sign, ts) for ts in (1, 2)]),
            lambda: pkg_dir.encode_records([
                pkg_dir.build_record(1, "bob", version, b"r" * 20, b"s" * 32,
                                     _pub(), _sign, ts=1) for version in "12"])]


def _directory_answer(data: bytes):
    """A whole reply to a lookup, from the wire to the book and back out."""
    for key, decode, parse, ident, book in (
            (pseudo_dir.dir_key("bob"), pseudo_dir.decode_claims,
             pseudo_dir.parse_claim, lambda claim: claim["node_id"],
             pseudo_dir.PseudoBook()),
            (pkg_dir.name_key("bob"), pkg_dir.decode_records,
             pkg_dir.parse_record, pkg_dir.entry_key, pkg_dir.PackageBook())):
        merged = dht.Merge(key, decode, lambda raw: parse(raw, _trust_all), ident,
                           lambda record, raw, source: book.offer(
                               record, raw, source, asked=True))
        merged.add(b"a" * 20, data)
        merged.add(b"b" * 20, data)
        assert len(merged.results()) == len(book.get(key))


def _app_release(data: bytes):
    app_package.parse_release(data, _trust_all)


def _app_manifest(data: bytes):
    app_package.parse_manifest(data)


def _app_package_seeds():
    return [lambda: app_package.build("demo", "1.0.0", {"main.py": b"print(1)\n"})[1]]


def _app_root(data: bytes):
    app_package.parse_root(data)


def _app_root_seeds():
    return [lambda: app_package.pack_root(_app_package_seeds()[0]())[0],
            lambda: app_package.pack_root(b"")[0]]


# -- the control plane and the edges ----------------------------------------

def _frame_seeds():
    return [lambda: frame.encode({"op": "node.state", "params": {"full": True}, "id": "1"}),
            lambda: frame.encode({"ok": True, "result": {"a": [1, 2]}, "id": "1"})]


def _frame_decode(data: bytes):
    for decode in (frame.decode_request, frame.decode_reply):
        try:
            decode(data)
        except frame.FrameError:
            pass


def _preauth(data: bytes):
    try:
        document = json.loads(data)
    except ValueError:
        return
    fleet_provision.parse_preauth(document)


def _preauth_seeds():
    def build():
        document, _token = fleet_provision.make_preauth(
            _node().raw, _pub(), capabilities=["full"], invitation="nmesh2:AAAA;",
            label="box")
        return json.dumps(document).encode()
    return [build]


def _fleet_report(data: bytes):
    """What a managed node says about itself, read as each thing it can be. What
    comes out goes into a page's JSON, so it has to be JSON a browser reads."""
    document = fleet._load_json(data)
    if document is None:
        return
    kept = [fleet_report.clean_status(document.get("status")),
            fleet_report.clean_scan_hosts(document.get("hosts")),
            fleet_report.clean_networks(document.get("networks")),
            fleet_report.clean_results(document.get("results")),
            fleet_report.clean_code(document.get("code"))]
    kept += [fleet_report.clean_docker(op, document) for op in fleet._DOCKER_OPS]
    json.dumps(kept, allow_nan=False)


def _fleet_report_seeds():
    return [lambda: json.dumps({"status": fleet_host.collect_status()}).encode(),
            lambda: json.dumps({
                "hosts": [{"ip": "192.0.2.5", "port": 22, "banner": "SSH-2.0",
                           "keys": [{"type": "ed25519", "line": "x", "fingerprint": "y"}]}],
                "networks": [{"cidr": "192.0.2.0/24", "scan": "192.0.2.0/24", "hosts": 254}],
                "code": "host_key_changed",
                "results": [{"host": "192.0.2.5", "ok": False, "output": ["x"],
                             "code": "host_key_changed", "steps": ["staged"],
                             "keys": [{"type": "ed25519", "line": "x"}]}],
                "items": [{"name": "bridge", "attached": 2, "tags": ["a:1"], "size": 1.5,
                           "services": [{"service": "web"}], "ports": ["80/tcp"]}],
                "info": {"engine": True, "containers": {"ab": "current"},
                         "portainer": {"server": {"id": "x"}},
                         "steps": [{"service": "web", "result": "updated"}]}}).encode()]


def _app_perms(data: bytes):
    try:
        document = json.loads(data)
    except ValueError:
        return
    app_perms.parse_manifest(document)


def _reach_seeds():
    return [lambda: own_addresses.encode_reach_answer("tcp", True, 9000, "192.0.2.1"),
            lambda: own_addresses.encode_reach_answer("udp", False, 1, "2001:db8::1"),
            lambda: b"\x03\x01tcp"]


def _stun_seeds():
    txn = b"\x11" * 12
    attr = struct.pack("!HHBBH", stun._STUN_ATTR_XOR_MAPPED_ADDR, 8, 0, 1,
                       9000 ^ (stun._STUN_MAGIC_COOKIE >> 16)) + struct.pack(
        "!I", 0xC0000201 ^ stun._STUN_MAGIC_COOKIE)
    return [lambda: struct.pack("!HHI", stun._STUN_BINDING_RESPONSE, len(attr),
                                stun._STUN_MAGIC_COOKIE) + txn + attr]


def _stun_parse(data: bytes):
    stun._parse_binding_response(data, b"\x11" * 12)


def _call_seeds():
    return [lambda: call.encode_header(call.AudioFormat(48000, 1, 2), 960)]


class _NoClient:
    """A chat app's connector that goes nowhere."""

    async def send(self, _target, _payload):
        pass


def _chat_message(data: bytes):
    """One payload from a peer, whatever its type, on an app that already has a
    transfer open and a file sent — with the chunk and the notice that would
    end it."""
    app = chat.ChatApp(_NoClient())
    app._keep_sent((b"\x01" * 20, b"m" * chat.MSG_ID_LEN), chat._Sent(b"data", 1, 1))
    app.state.add_group((b"m" * chat.GROUP_ID_LEN).hex(), "g", ["01" * 20])
    for payload in (_chat_seeds()[0](), data):
        app._dispatch(NodeID(b"\x01" * 20), payload)
    app._sweep_transfers(float("inf"))
    assert not app._transfers


def _chat_seeds():
    mid = b"m" * chat.MSG_ID_LEN
    scope = b"\x00" * chat.GROUP_ID_LEN
    name = b"photo.png"
    return [
        lambda: (bytes([chat._FILE_OFFER]) + mid + scope
                 + chat._OFFER.pack(1, 1, 4, b"\x00" * 32, len(name)) + name),
        lambda: bytes([chat._FILE_CHUNK]) + chat._CHUNK.pack(1, 0) + b"data",
        lambda: (bytes([chat._FILE_OFFER]) + mid + scope
                 + chat._OFFER.pack(1, 1, 4, b"\x00" * 32, len(name)) + name + mid),
        lambda: bytes([chat._FILE_WANT]) + mid + chat._WANT.pack(1, 1) + chat._RUN.pack(0, 1),
        lambda: bytes([chat._FILE_FAILED, 1]) + mid,
        lambda: bytes([chat._TEXT]) + mid + scope + b"hello",
        lambda: bytes([chat._RECEIPT, 1]) + scope + struct.pack("!H", 1) + mid,
        lambda: bytes([chat._PROFILE]) + struct.pack("!H", 3) + b"bio" + b"avatar",
        lambda: (bytes([chat._GROUP_INVITE]) + mid + struct.pack("!H", 4) + b"team"
                 + struct.pack("!H", 1) + b"\x02" * 20),
    ]


def _have_seeds():
    return [lambda: b"managed:1a2b3c4d,jobs:00ff00ff,log:deadbeef"]


def _permission_seeds():
    return [lambda: json.dumps({"name": "demo", "permissions": ["node.state", "chat.send"],
                                "remote": ["node.state"]}).encode()]


def _ping_tail_seeds():
    return [lambda: codecs._encode_ping_tail(1500, 42)]


def _console_have(data: bytes):
    console_feed.parse_have(data.decode("utf-8", "replace"))


def _address_seeds():
    return [lambda: b"192.0.2.1:9000", lambda: b"[2001:db8::1]:9001",
            lambda: b"[fe80::1%2]:9001", lambda: b"[::ffff:192.0.2.1]:80",
            lambda: b"node.example:443"]


_DOCUMENTATION = [ipaddress.ip_network(net) for net in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")]


def _address(data: bytes):
    """An address a peer names, up to the point where a datagram is sent to it:
    whatever `numeric` lets through, the socket call must be able to encode."""
    text = data.decode("utf-8", "surrogateescape")
    host, _, port = text.rpartition(":")
    number = int(port) if port.lstrip("-").isdecimal() and len(port) < 40 else port
    known = resolve.numeric(host.strip("[]"), number)
    if known is not None:
        family, sockaddr = known
        socket.inet_pton(family, sockaddr[0])
        struct.pack("!H", sockaddr[1])
        resolve.source_key(resolve.canonical(sockaddr)[0])
    resolve.host_port(text)
    if gossip_address_ok("tcp://" + text, ()):
        # Dialled on a peer's word: never this machine nor a private network.
        if known is not None:
            there = ipaddress.ip_address(sockaddr[0])
            assert there.is_global or any(there in net for net in _DOCUMENTATION)
            assert not there.is_multicast and sockaddr[1] not in range(1, 80)


def _catch_up_seeds() -> list[bytes]:
    return [lambda: catchup.encode_have([(0x18, [b"a", b"b"]), (0x24, [])]),
            lambda: catchup.encode_have([(n, [b"%d" % n]) for n in range(5)]),
            bytes]


# -- a release ---------------------------------------------------------------

def _release_tar(tar: bytes):
    """Past the compression, whose own checksum would stop every mutant."""
    for _entry in release_package._entries(gzip.compress(tar, 1)):
        pass


def _release_tar_seeds():
    def tar(*files):
        return b"".join(release_package._header(path, len(body), False) + body
                        + bytes(-len(body) % 512) for path, body in files) + bytes(1024)
    return [lambda: tar(("src/version.py", b'__version__ = "1.2.3"\n')),
            lambda: tar(("a/b", b""), ("a/c", b"x"))]


def _publication_seeds():
    def record():
        body = publication.program_body("1.2.3", bytes(32), bytes(32), [bytes(32)])
        said = publication._signed(bytes(32), _pub(), publication.PROGRAM, 20_000, 0, body)
        return said + _identity().sign_as(publication.CONTEXT, H(L + b"publication" + said))
    return [record]


def _reviewed(data: bytes):
    """One file of a version laid open: whatever it holds, a line and its lines,
    with nothing in them that does not show."""
    before, _sep, after = data.partition(b"\0\0")
    change, text = release_review.compare("a.py", (before, False), (after, True))
    assert release_review.visible(text) == text
    return change


def _github_release(data: bytes):
    try:
        document = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return update_service.github_release(document)


def _github_release_seeds():
    return [lambda: json.dumps({"tag_name": "v1.2.3", "body": "notes", "assets": [
        {"name": "nmesh-1.2.3.json"}]}).encode()]


def _release_envelope_seeds():
    def manifest():
        return release_package.build_manifest(
            "1.2.3", "notes", {"any": gzip.compress(_release_tar_seeds()[0]())}, 1)
    return [lambda: release_package._envelope(manifest(), []),
            lambda: release_package.sign(manifest(), _pub(), _sign)]


def _transfer_seeds(kind):
    number, sha = bytes(range(16)), bytes(range(32))
    seeds = {
        release_transfer.ANNOUNCE: [
            release_transfer.pack_announce("1.2.3", sha, sha),
            release_transfer.pack_announce("1.2.3-rc1", sha, None)],
        release_transfer.ENVELOPE_ASK: [number + sha],
        release_transfer.SLICE_ASK: [release_transfer._SLICE_ASK.pack(number, sha, 0, 32768)],
        release_transfer.ANSWER: [number + b"\0data", number + b"\1\0\0\1\0",
                                  number + b"\2"]}
    return lambda: seeds[kind]


async def _nothing(*_args):
    pass


def _transfer_message(kind):
    """Past the shape too: whatever it is, the source takes it without a word."""
    parse = {release_transfer.ANNOUNCE: release_transfer.parse_announce,
             release_transfer.ENVELOPE_ASK: release_transfer.parse_envelope_ask,
             release_transfer.SLICE_ASK: release_transfer.parse_slice_ask,
             release_transfer.ANSWER: release_transfer.parse_answer}[kind]

    def run(data):
        source = release_transfer.MeshSource(_nothing, lambda: [b"a"], dict, _trust_all)
        source._spawn = lambda coro: coro.close()
        source.on_message(b"a", kind, data)
        parse(data)
    return run


TARGETS = [
    # The core: what any peer, authenticated or not, can put on a link.
    Target("packet", lambda d: Packet.unpack(d), (PacketError,), _seeds(_packet_seeds)),
    Target("handshake", codecs._decode_handshake, (ValueError,), _seeds(_handshake_seeds),
           max_len=16384),
    Target("handshake_ack", codecs._decode_handshake_ack, (ValueError,), _seeds(_ack_seeds),
           max_len=16384),
    Target("certificate", Certificate.deserialize, (ValueError,), _seeds(_cert_seeds)),
    Target("chain", codecs._decode_chain, (ValueError,), _seeds(_chain_seeds),
           max_len=16384),
    Target("addresses", codecs._decode_addresses, (ValueError,), _seeds(_addresses_seeds)),
    Target("transport_address", _address, (ValueError,), _seeds(_address_seeds)),
    Target("entries", _decode_entries, (ValueError,), _seeds(_entries_seeds)),
    Target("cert_hints", _decode_hints, (), _seeds(_hints_seeds)),
    Target("ping_tail", _decode_ping_tail, (ValueError,), _seeds(_ping_tail_seeds)),
    Target("catch_up", catchup.parse_have, (), _seeds(_catch_up_seeds)),
    Target("features", features.decode, (), _seeds(_features_seeds)),
    Target("bundle", _bundle_unpack, (bundle.BundleError,), _seeds(_bundle_seeds)),
    Target("spool", _spool_parse, (), _seeds(_spool_seeds), max_len=8192),
    Target("veil_hello", _veil_hello, (), _seeds(_veil_seeds)),
    Target("udp_frame", _udp_frame, (), _seeds(_udp_seeds)),
    # The signed planes, past their signature: what a peer that signs can send.
    Target("pseudo_claim", _parse_claim, (), _seeds(_claim_seeds)),
    Target("revocation", lambda d: revocation.parse(d, _trust_all), (),
           _seeds(_revocation_seeds)),
    Target("revocation_later", revocation.is_later, (), _seeds(_revocation_seeds)),
    Target("claim_later", pseudo_dir.is_later, (), _seeds(_claim_seeds)),
    Target("pkg_later", pkg_dir.is_later, (), _seeds(_pkg_record_seeds)),
    Target("assertion", app_auth.parse_assertion, (), _seeds(_assertion_seeds)),
    Target("pkg_record", _pkg_record, (), _seeds(_pkg_record_seeds)),
    Target("directory_answer", _directory_answer, (), _seeds(_directory_answer_seeds)),
    Target("boot_state", boot.parse_state, (boot.StateError,), _seeds(_boot_state_seeds)),
    Target("boot_request", _boot_request, (), _seeds(_boot_request_seeds)),
    Target("app_release", _app_release, (app_package.AppPackageError,),
           _seeds(_app_release_seeds), max_len=16384),
    Target("app_manifest", _app_manifest, (app_package.AppPackageError,),
           _seeds(_app_package_seeds)),
    Target("app_root", _app_root, (app_package.AppPackageError,),
           _seeds(_app_root_seeds)),
    Target("release_envelope", lambda d: release_package.parse(d, _trust_all),
           (release_package.PackageError,), _seeds(_release_envelope_seeds),
           max_len=16384),
    Target("github_release", _github_release, (update_service.UpdateProblem,),
           _seeds(_github_release_seeds)),
    Target("publication", publication.parse, (Refused,), _seeds(_publication_seeds),
           max_len=publication.MAX_RECORD),
    Target("publication_program", publication.program, (Refused,), _seeds(lambda: [
        lambda: publication.program_body("1.2.3", bytes(32), bytes(32), [bytes(32)])])),
    Target("release_reviewed", _reviewed, (), _seeds(lambda: [
        lambda: b"a = 1\nb = 2\n\0\0a = 1\nb = 3\n",
        lambda: "x\u202ey\n\0\0\u200b\n".encode()])),
    Target("release_artifact", _release_tar, (release_package.PackageError,),
           _seeds(_release_tar_seeds)),
    *(Target("release_" + name, _transfer_message(kind),
             (release_transfer.MessageError,), _transfer_seeds(kind))
      for name, kind in (
          ("announce", release_transfer.ANNOUNCE),
          ("envelope_ask", release_transfer.ENVELOPE_ASK),
          ("slice_ask", release_transfer.SLICE_ASK),
          ("answer", release_transfer.ANSWER))),
    # The edges: the control plane, a file a provisioner left, a STUN
    # server's answer, a call.
    Target("control_frame", _frame_decode, (), _seeds(_frame_seeds)),
    # `OldPreauth` is what a file of version 1 is answered, and its reader says it.
    Target("preauth", _preauth, (fleet_provision.OldPreauth,), _seeds(_preauth_seeds)),
    Target("fleet_report", _fleet_report, (), _seeds(_fleet_report_seeds),
           max_len=8192),
    Target("app_permissions", _app_perms, (app_perms.ManifestError,),
           _seeds(_permission_seeds)),
    Target("reach_answer", own_addresses.decode_reach_answer, (), _seeds(_reach_seeds)),
    Target("stun", _stun_parse, (), _seeds(_stun_seeds)),
    Target("call_header", call.decode_header, (), _seeds(_call_seeds)),
    Target("chat_message", _chat_message, (), _seeds(_chat_seeds)),
    Target("console_have", _console_have, (), _seeds(_have_seeds)),
    # Protocol v2 (`src/proto2`): each part keeps its targets beside its seeds.
    *v2_documents.TARGETS, *v2_exchange.TARGETS, *v2_invitations.TARGETS,
    *v2_meeting.TARGETS, *v2_node.TARGETS, *v2_proofs.TARGETS,
]

BY_NAME = {target.name: target for target in TARGETS}
