"""Protocol v2: signed documents, sealed links, sessions, invitations.

Everything in this package is bytes in, bytes out: no socket, no task, and no
clock of its own (every function that needs the time is given it). The node
(`src/node.py`, `src/governor.py`) does the rest. The document it follows is
``Docs/Design/protocol-v2.md``, and ``tests/vectors/v2`` says whether it does.
"""
