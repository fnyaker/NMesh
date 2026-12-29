"""Helpers shared by the integration tests."""
import socket

_KINDS = (socket.SOCK_STREAM, socket.SOCK_DGRAM)


def free_port(count: int = 1) -> int:
    """``count`` consecutive ports free on loopback, for TCP and for UDP.
    Returns the first.

    No port is written in a test: a number two tests share, or that another run
    of the suite on this machine already holds, does not fail where it is bound
    (``MeshNode.start`` survives a refused bind) but much later, on a
    "connection refused" (see gotchas: ports).
    """
    while True:
        held: list[socket.socket] = []
        try:
            base = 0
            for offset in range(count):
                for kind in _KINDS:
                    probe = socket.socket(socket.AF_INET, kind)
                    held.append(probe)
                    probe.bind(("127.0.0.1", base + offset if base else 0))
                    base = base or probe.getsockname()[1]
            return base
        except (OSError, OverflowError):
            continue                    # one of the block is taken: another base
        finally:
            for probe in held:
                probe.close()
