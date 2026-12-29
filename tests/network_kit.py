"""Nodes that belong to one network, for the tests that need one and are not
about how it is made."""
from __future__ import annotations

import asyncio
import time

from src.proto2 import codes
from src.proto2 import documents as docs
from src.proto2 import invitations as inv
from src.proto2.wire import key_hash


async def until(ready, timeout: float = 10.0, what: str = "the condition"):
    """Wait on what is observable, never on a fixed time."""
    deadline = time.monotonic() + timeout
    while not (found := ready()):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{what} did not come")
        await asyncio.sleep(0.01)
    return found


async def found(node, name: str = "test network") -> None:
    """Make ``node`` the root of a network, unless it is in one."""
    if node._registry.authority is None:
        await node.create_network(name)


async def invitation(host, *uris) -> str:
    """A long invitation hosted by ``host`` alone at ``uris``: no witness and no
    choice, which have tests of their own."""
    await found(host)
    kh = host._registry.own
    addresses = list(uris) or [u for u in host.advertised_uris()] or list(host._addresses)
    made = await host._make_long([(kh, addresses[:codes.HOST_ADDRESSES], True)],
                                 "", 3600, True)
    return made["text"]


async def join(guest, host, uri: str | None = None, *, wait: bool = True) -> dict:
    """``guest`` enters the network of ``host`` through ``uri``."""
    text = await invitation(host, *([uri] if uri else []))
    status = await guest.join_and_wait(text, timeout=30)
    assert status["ok"], status
    if wait:
        await until(lambda: linked(guest, host) and linked(host, guest),
                    what="the link both ways")
    return status


def linked(a, b) -> bool:
    return any(p.authenticated_id == b.id and p.session is not None
               for p in a._peers)


async def designate(root, *nodes) -> None:
    """Let ``nodes`` invite and ban."""
    await root.change_authority(designate=[
        key_hash(n._identity.dsa_public_key).hex() for n in nodes])
    for node in nodes:
        await until(lambda n=node: n._registry.authority is not None
                    and n._registry.authority.in_office(n._registry.own),
                    what="the designation")


def enrol(root, *nodes) -> None:
    """Put ``nodes`` in the network of ``root`` with no link and no exchange:
    the documents are signed and handed over directly."""
    now = int(time.time())
    if root._registry.authority is None:
        root._registry.sign_authority(root._identity, now,
                                      network_name="test network",
                                      legacy_allowed=False)
    authority = root._registry.authority
    for node in nodes:
        member = root._registry.sign_member(
            root._identity, key_hash(node._identity.dsa_public_key), now)
        if node._registry.authority is None:
            node._registry.adopt_first(authority)
        node._registry.absorb(docs.MEMBER, member.raw, now)
    for node in nodes:                      # and they know one another
        for m in root._registry.members(now):
            node._registry.absorb(docs.MEMBER, m.raw, now)


def used(node) -> list[inv.Issued]:
    return list(node._issued.entries(int(time.time()))) if node._issued else []
