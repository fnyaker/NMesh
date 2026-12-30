"""
The core is medium-agnostic — stated as an invariant rather than as a hope.

`AGENTS.md` §3 is the specification: anyone implements `BaseTransport` +
`BaseServer` and registers it by URL scheme, and the core is supposed not to
know what any of them are. It used to say the core knows **no** concrete
transport, full stop, and that sentence was false: `src/node.py` names
`UDPTransport` for its NAT traversal.
`Docs/Architecture/transports.md` admitted as much in a heading — "NAT hole
punching (in `node.py`)" — so the two documents disagreed, and nothing held
either of them to anything.

These tests hold the *corrected* claim, which is narrower and true:

* no module of `src/` outside the transports names a concrete transport, under
  any spelling, except the one `MEDIUM_SITES` declares;
* that exception is exactly one medium. NAT traversal cannot be written without
  knowing it is speaking datagrams; a *second* concrete transport appearing in
  the core would be something else entirely, and this makes it visible on the
  day it is written rather than on the day somebody reads the file.
"""
import ast
import pathlib
import re

import pytest

from src.transports.registry import BUILT_IN

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# The modules that *are* a medium, plus the ones that describe the abstraction
# and declare which media exist. These are allowed to name themselves.
#
# The transports live in `src/transports/` as a package, so a basename no longer
# identifies one: `src/transports/tcp.py` is a medium and `src/tcp_transport.py`
# is its old address (`ALIASES` below). Paths are relative to `src/`.
IMPLEMENTATIONS = {
    # the media themselves
    "transports/tcp.py", "transports/udp.py", "transports/spool.py", "transports/veil.py",
    # the abstraction: the contract, the registry, and the checked accessor
    "transports/contract.py", "transports/manager.py", "transports/medium.py",
    # store-and-forward primitives — the container the spool medium reads and
    # writes. Not a transport, but it exists only to be one's file format.
    "transports/bundle.py",
    # the registry names every scheme there is by definition — that is its job,
    # and it is the single place a medium is declared (`registry.py`). It loads
    # them lazily, so naming a scheme here does not pull the module in.
    "transports/registry.py",
    # `__init__.py` is the package's prose. It imports no medium.
    "transports/__init__.py",
}

# The only modules that may know a medium, and the medium each may know. The
# permission is per module on purpose: the node does the datagram work, and
# splitting the core must not quietly spread the exception. Everything else in
# `src/` is medium-agnostic until somebody says otherwise here.
#
#   udp      — NAT traversal. A hole is punched through a *stateful datagram*
#              NAT by sending from the same socket the listener owns; there is
#              no medium-agnostic spelling of that, and a transport interface
#              general enough to express it would be a UDP interface with
#              another name.
MEDIUM_SITES = {"src/node.py": {"udp"}}


def _naming(module, *classes):
    """What names one medium: its classes, its module by either address, and
    `from .transports import <it>`, whatever it is imported as."""
    return re.compile(
        rf"\b(?:{'|'.join(classes)}|{module}_transport|transports\.{module}|"
        rf"transports import [^\n]*\b{module})\b")


# Read off the registry, so a medium added there is watched from that day on.
# The list used to be written here, and had never heard of `veil`.
MEDIA = {scheme: _naming(module, transport, server)
         for scheme, module, transport, server in BUILT_IN}

# The old flat paths, kept so `Docs/Transports/guide` keeps working: each is one
# medium's other address, and re-exports that one.
ALIASES = {f"{module}_transport.py" for _scheme, module, _t, _s in BUILT_IN}


def _in_src(path):
    """A module's address below `src/`, which is how IMPLEMENTATIONS names one.
    A basename stopped being an identity when the transports became a package:
    `udp_transport.py` and `transports/udp.py` are two different things now, and
    only one of them is the medium."""
    return str(path.relative_to(SRC))


def _modules():
    for path in sorted(SRC.rglob("*.py")):
        if _in_src(path) not in IMPLEMENTATIONS | ALIASES:
            yield path, path.read_text()


def _rel(path):
    """Where a file is, from the repo root — the only stable name for a module
    now that the core is a package and a basename no longer identifies one."""
    return str(path.relative_to(ROOT))


def _core():
    """The node, and the package it is assembled from."""
    return [SRC / "node.py", *sorted((SRC / "mesh").rglob("*.py"))]


def _media_named(text):
    return {scheme for scheme, naming in MEDIA.items() if naming.search(text)}


def test_only_the_module_the_charter_names_knows_a_medium_and_only_one():
    """This is not a style rule. A core that knows a medium cannot be ported to
    one it has never seen, which is the whole third principle — so the list is
    short, written down in `AGENTS.md`, and checked."""
    found = {_rel(path): named for path, text in _modules()
             if (named := _media_named(text))}
    assert found == MEDIUM_SITES, (
        f"the modules that name a concrete medium are {found}, and may only be "
        f"{MEDIUM_SITES} — see AGENTS.md §3. A second one belongs behind "
        "BaseTransport; if it is genuinely unavoidable, say so there first.")


@pytest.mark.parametrize("scheme,module,transport,server", BUILT_IN)
def test_every_way_of_naming_a_medium_is_seen(scheme, module, transport, server):
    for line in (f"x = {transport}()", f"isinstance(s, {server})",
                 f"from .transports.{module} import {transport} as Link",
                 f"from .transports.{module} import *",
                 f"from ..transports import medium, {module} as m",
                 f"from . import {module}_transport"):
        assert _media_named(line) == {scheme}, line


def test_the_charter_and_the_transports_document_say_the_same_thing():
    """They did not. The charter said the core knows *no* concrete transport;
    `transports.md` had a section headed "NAT hole punching (in `node.py`)".
    Documentation that contradicts documentation is worse than either."""
    charter = (ROOT / "AGENTS.md").read_text()
    transports = (ROOT / "Docs" / "Architecture" / "transports.md").read_text()
    # The charter must name the exception rather than deny it.
    assert "NAT traversal" in charter, \
        "AGENTS.md §3 must name the one exception it allows"
    assert "knows **no** concrete transport" not in charter, \
        "that absolute is false — the core names UDPTransport"
    # And the document that describes the exception must point back at it.
    assert "AGENTS.md" in transports, \
        "transports.md must cite the charter clause that permits this"


def test_every_declared_medium_is_reached_only_through_the_interface():
    """The core never reaches into a transport's privates.

    The exception in the test above is about *naming* a class. This is the
    stronger claim the code makes now: the punch path asks the medium for what
    it needs (`BaseServer.bound_endpoint` / `holds` / `adopt` / `send_raw`, and
    `BaseTransport.scheme` / `is_closed` / `keepalive`) rather than reading
    `_sock`, `_transports` or calling the private `_from_server`.

    It used to allow three such reaches and record them, because the punch path
    needed a socket and there was no door to ask through. There is one now, so
    the allowance is gone and the set is empty — which is what makes this a
    regression test rather than a ledger. If a future change wants a reach
    back, `BaseServer` is where it goes.

    Keyed on the *name being read*, not on the owner: the reaches that survived
    the first sweep did so as `transport._closed` and `transport._link` inside
    a `_kick_punched_link` whose parameter happened to be an unannotated local,
    so an owner-name check walked straight past them. A transport-typed
    variable is spelled `transport`/`server` here, and that is what is watched.
    """
    reaching = set()
    owners = ("_udp_server", "UDPTransport", "transport", "server")
    for path in _core():
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Attribute) or not node.attr.startswith("_"):
                continue
            owner = node.value
            name = getattr(owner, "attr", None) or getattr(owner, "id", None)
            if name in owners:
                reaching.add(f"{_rel(path)}: {name}.{node.attr}")
    assert not reaching, (
        f"the core reaches into {sorted(reaching)}. A transport's privates "
        "are its own: ask the medium through `BaseServer`/`BaseTransport` "
        "instead (see AGENTS.md §3), and add the capability there rather than "
        "the reach here."
    )


def test_a_peer_is_made_by_the_node_and_never_half_wired():
    """A `_Peer` needs three things from its node — where to count bytes, where
    to trace packets, who to tell when the link dies — and ten call sites set
    them by hand, three lines each. Five forgot `trace`, so the relay link and
    every relayed peer were invisible to the one diagnostic an operator turns
    on. Nobody chose that; the shape did.

    So there is one constructor call in the core, and it is the factory's. The
    core is now several modules, so this counts across all of them rather than
    letting a new module add a second site out of sight."""
    built = sum(getattr(call.func, "id", None) == "_Peer"
                for path in _core() for call in ast.walk(ast.parse(path.read_text()))
                if isinstance(call, ast.Call))
    assert built == 1, (
        f"{built} places build a `_Peer`. The node builds its own peers "
        "(`_new_peer`) so a half-wired one cannot exist — see AGENTS.md, "
        '"Name the thing, then count the thing".')


@pytest.mark.asyncio
async def test_every_peer_the_node_makes_can_be_traced():
    """The property the missing line cost, asserted on the node rather than on
    the number of assignments."""
    from src.node import MeshNode
    from tests.conftest import FakeTransport, make_manager

    node = MeshNode(transport_manager=make_manager())
    try:
        peer = node._new_peer(FakeTransport(), is_client_side=True)
        assert peer.trace is node.trace
        assert peer.total is node._metrics.total
        # `==`, not `is`: a bound method is a fresh object on every
        # attribute access, so identity is never true here.
        assert peer.on_dead == node._reap_peer
    finally:
        await node.stop()


def test_no_page_decides_anything_from_the_name_of_a_medium():
    """The console renders one block per transport scheme, from what the node
    says about each. It had one exception — `if(scheme !== "udp") return;`
    around the hole-punching panel — which is the same breach as the core's,
    one layer up, and it was *redundant*: the snapshot already carries
    `hole_punch` on whichever scheme can punch, so the page was deciding for
    itself something the node had already answered.

    A page that compares a scheme to a literal cannot render a medium nobody
    has written yet, which is the whole third principle seen from the browser.
    """
    from src import webassets

    # A decision about a **transport scheme**, which is what the rule is about.
    # Deliberately not every occurrence of the word: fleet's docker panel reads
    # `proto === "udp"` off a published port (`-p 8080:80/udp`), which is a
    # container's protocol and has nothing to do with how this node moves bytes.
    # A test that cannot tell those apart is a test somebody will switch off.
    bad = re.compile(r'\b(scheme|transport|medium)\w*\s*(===|!==|==|!=)\s*'
                     r'["\'](tcp|udp|spool|ble|lora|usb)["\']'
                     r'|["\'](tcp|udp|spool|ble|lora|usb)["\']\s*(===|!==|==|!=)\s*'
                     r'\b(scheme|transport|medium)\w*')
    offenders = []
    for name in ("APP_JS", "CHAT_JS", "FLEET_JS", "NODE_JS", "PKG_JS", "TERM_JS"):
        for number, line in enumerate(getattr(webassets, name).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue            # a comment may name what it is explaining
            if bad.search(stripped):
                offenders.append(f"{name}:{number}  {stripped[:70]}")
    assert offenders == [], (
        "these decide from the name of a medium rather than from what the node "
        f"declared about it: {offenders}")


@pytest.mark.parametrize("module", ["tcp_transport", "udp_transport"])
def test_a_socket_over_ip_bundles_by_default(module):
    """Written from the decision, not from the constant: on TCP and on UDP a
    probe every hundred milliseconds is cheap, so multi-link operation is on
    and an operator turns it *off* for a metered or battery-powered link. The
    document that describes it has to agree — it said "off by default" in a
    heading for as long as that was true, and a heading is where somebody
    looks."""
    import importlib

    mod = importlib.import_module(f"src.{module}")
    cls = getattr(mod, "UDPTransport", None) or getattr(mod, "TCPTransport")
    mlo = next(o for o in cls.options() if o["name"] == "mlo")
    assert mlo["default"] is True, f"{module}: mlo should be on for a socket"

    doc = (ROOT / "Docs" / "Architecture" / "transports.md").read_text()
    assert "`mlo.py`, off by default" not in doc
    assert "**on by default**" in doc


def test_a_store_and_forward_medium_is_never_bundled():
    """The other half of the same decision, and the reason the default is a
    *per-medium* option rather than a node-wide switch: a spool is a directory
    somebody carries on a USB stick. It declares no `mlo` option at all, and
    that absence is the answer rather than a gap."""
    from src.spool_transport import SpoolTransport

    assert not any(o["name"] == "mlo" for o in SpoolTransport.options())
