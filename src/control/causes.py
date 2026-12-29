"""
What a system error means, said once: the cause, and what to do about it.

An operator used to read ``OSError`` where the port they had just typed was
taken, and nothing at all where a call ran out of time, because the text of a
``TimeoutError`` is empty. Every door that answers a person goes through
:func:`refusal` (or :func:`phrase`, for the older routes) instead of spelling
the exception itself.

A sentence from here never carries the exception's own text: that describes
this machine (a path, an address), and the reader may be a peer. What was
raised goes to the node's log (:mod:`src.faults`). The ``cause`` beside the
sentence is a stable word a page can translate from.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import errno
import socket
import ssl

from .. import faults
from .errors import ControlError

UNEXPECTED = "unexpected"

# cause -> the sentence. A cause, then a gesture.
SENTENCES = {
    "port_taken": "another program already uses that port — choose another "
                  "port, or stop that program",
    "address_not_here": "this machine does not have that address — choose one "
                        "it has, or 0.0.0.0 for all of them",
    "not_permitted": "this machine does not let the node do that — check the "
                     "rights of the account it runs under (a port below 1024 "
                     "needs an administrator)",
    "disk_full": "the disk is full — free some space on this machine and try "
                 "again",
    "disk_read_only": "that place on the disk is read-only — nothing can be "
                      "saved there until it is not",
    "disk_error": "the disk did not answer properly — try again, and check it "
                  "if it goes on",
    "too_many_files": "this node has too many files and connections open — "
                      "close some, or restart it",
    "no_memory": "this machine has no memory left for that — close something "
                 "and try again",
    "busy": "another program is using that just now — wait a moment and try "
            "again",
    "missing": "a file or a program this needs is not on this machine — check "
               "its path, or install it",
    "nobody_answers": "nothing answers at that address — check the address, "
                      "and that the other machine is on",
    "no_route": "this machine has no way to that address — check its network "
                "connection",
    "name_unknown": "that name is not known on the network — check how it is "
                    "written, or give an address",
    "cut": "the connection was cut before the end — try again",
    "insecure": "the secure connection could not be set up — check that the "
                "address is the right one",
    "too_slow": "there was no answer in time — it may still be going on: look "
                "at the result before trying again",
    "unreadable": "this node cannot read that — check that all of it was "
                  "copied, and nothing else with it",
    UNEXPECTED: "that did not work, for a reason nothing here expected — this "
                "node's log says what happened",
}

_BY_ERRNO = {
    errno.EADDRINUSE: "port_taken",
    errno.EADDRNOTAVAIL: "address_not_here", errno.EAFNOSUPPORT: "address_not_here",
    errno.EACCES: "not_permitted", errno.EPERM: "not_permitted",
    errno.ENOSPC: "disk_full", errno.EDQUOT: "disk_full",
    errno.EROFS: "disk_read_only",
    errno.EIO: "disk_error",
    errno.EMFILE: "too_many_files", errno.ENFILE: "too_many_files",
    errno.ENOMEM: "no_memory",
    errno.EBUSY: "busy",
    errno.ENOENT: "missing",
    errno.ECONNREFUSED: "nobody_answers", errno.EHOSTDOWN: "nobody_answers",
    errno.EHOSTUNREACH: "no_route", errno.ENETUNREACH: "no_route",
    errno.ENETDOWN: "no_route",
    errno.ECONNRESET: "cut", errno.ECONNABORTED: "cut", errno.EPIPE: "cut",
    errno.ETIMEDOUT: "too_slow",
}
_TIMEOUTS = (TimeoutError, asyncio.TimeoutError, concurrent.futures.TimeoutError)


def cause_of(exc: BaseException) -> str:
    """One of :data:`SENTENCES`, from what was raised or what it came from."""
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, socket.gaierror):
            return "name_unknown"
        if isinstance(exc, OSError) and exc.errno in _BY_ERRNO \
                and not isinstance(exc, ssl.SSLError):
            return _BY_ERRNO[exc.errno]
        if isinstance(exc, _TIMEOUTS):
            return "too_slow"
        if isinstance(exc, ssl.SSLError):
            return "insecure"
        if isinstance(exc, (ConnectionError, EOFError)):
            return "cut"
        if isinstance(exc, MemoryError):
            return "no_memory"
        exc, seen = exc.__cause__, seen + 1
    return UNEXPECTED


def explain(exc: BaseException) -> str:
    return SENTENCES[cause_of(exc)]


def refusal(exc: BaseException, where: str) -> ControlError:
    """``exc`` as something to raise at a caller, and written down here.

    Out of time is ``unavailable`` — the page keeps what it has — and the rest
    is ``failed``."""
    cause = cause_of(exc)
    faults.note(where, exc)
    return ControlError("unavailable" if cause == "too_slow" else "failed",
                        SENTENCES[cause], {"cause": cause})


def _ours(exc: BaseException) -> bool:
    """Was this raised by this project, or as a verdict on a value? Then its
    text was written for whoever asked."""
    return (type(exc).__module__.split(".")[0] == __name__.split(".")[0]
            or type(exc) is ValueError)


def verdict(exc: ValueError) -> str:
    """A refused value, in the words of whoever refused it — unless that was
    the interpreter ("Expecting value: line 1"), whose words are nobody's."""
    text = str(exc).strip()
    return text[:200] if text and _ours(exc) else SENTENCES["unreadable"]


def phrase(exc: BaseException, where: str) -> str:
    """What the older routes put in ``error``: the project's own sentence when
    there is one, else what the failure means. Never empty, never a class name."""
    if isinstance(exc, ControlError):
        return exc.message
    if isinstance(exc, ValueError):
        return verdict(exc)
    text = str(exc).strip()
    if text and _ours(exc) and not isinstance(exc, OSError):
        return text[:200]
    faults.note(where, exc)
    return explain(exc)[:200]
