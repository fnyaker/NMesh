"""
The message vocabulary: every packet type this node can speak.

One number per kind of message, and the name each carries in a trace.
Split out of ``node.py`` so the protocol's vocabulary has a module of
its own: it is what a transport, an app and the console all name a
message by, and none of them should have to import the node to name
one.
"""

DATA          = 0x00
PING          = 0x01
PONG          = 0x02
FIND_NODE     = 0x03
FOUND_NODE    = 0x04
FIND_VALUE    = 0x05
FOUND_VALUE   = 0x06
STORE         = 0x07
HANDSHAKE     = 0x08
HANDSHAKE_ACK = 0x09
# 0x0A, 0x0B, 0x14, 0x15 and 0x30 were the invitations of version 1: never reused.
CHALLENGE         = 0x0C
E2E_HANDSHAKE     = 0x0D
E2E_HANDSHAKE_ACK = 0x0E
OBSERVED_ADDR     = 0x0F
# 0x10 to 0x13 were the hole punching of version 1: never reused.
REACH_PROBE       = 0x16   # ask a peer to dial us back and confirm we're reachable
REACH_PROBE_ACK   = 0x17   # reply: did the dial-back succeed?
CATALOG_ANNOUNCE  = 0x18   # gossip a signed app-store release descriptor
DIR_STORE         = 0x19   # store a signed pseudo-directory claim
DIR_FIND          = 0x1A   # look up pseudo-directory claims by key
DIR_FOUND         = 0x1B   # reply: the claims held for a pseudo key
ECHO_REQUEST      = 0x1C   # routed liveness probe to a node id (multi-hop)
ECHO_REPLY        = 0x1D   # routed reply to an ECHO_REQUEST
# 0x1E to 0x20 were the releases of version 1: never reused.
PSEUDO_ANNOUNCE   = 0x21   # gossip a signed claim binding a pseudo to its node
CERT_RENEW        = 0x22   # "re-issue the membership certificate you signed for me"
CERT_RENEWED      = 0x23   # reply: the fresh certificate
CERT_REVOKE       = 0x24   # gossip a signed revocation of a membership
ABUSE_REPORT      = 0x25   # gossip a signed accusation: "this node is misbehaving"
CAPABILITIES      = 0x26   # "here is what I can speak" — the base negotiation
KA_PROPOSE        = 0x27   # "the keepalive cadences I can work with" (min, max)
KA_REQUEST        = 0x28   # "slow your keepalive down to this" — never speed up
PKG_STORE         = 0x29   # store a signed package-directory record
PKG_FIND          = 0x2A   # look up package-directory records by key
PKG_FOUND         = 0x2B   # reply: the records held for a package key
PKG_ANNOUNCE      = 0x2C   # gossip a signed record: "this key publishes that"
# 0x2D to 0x2F handed a signing key to another node: never reused.
SPEED_PROBE       = 0x31   # padding, to measure a link by loading it
SPEED_ECHO        = 0x32   # the same padding back — one for one, never more
STOP_RELAY        = 0x33   # a destination's signed "stop relaying that node to me"
LINK_RELEASE      = 0x34   # "I am closing this link on purpose — do not chase me"
LINK2             = 0x35   # one step of the v2 key exchange, or of new keys
GOV               = 0x36   # who belongs to the network: signed documents (v2)
HAVE              = 0x37   # which gossiped records we hold, on a new link
# A release from one linked node to another (`mesh/releases.py`).
RELEASE2_ANNOUNCE = 0x38   # there is a release; whether we hold it
RELEASE2_ASK      = 0x39   # its signed envelope, please
RELEASE2_SLICE    = 0x3A   # some bytes of its artifact, please
RELEASE2_ANSWER   = 0x3B   # to either

# Built from this module's own constants so a message type added above can never
# be missing here — a trace showing "0x1e" for a type the code knows the name of
# is exactly the moment a trace stops being useful.
MESSAGE_NAMES = {
    value: name for name, value in list(globals().items())
    if isinstance(value, int) and name.isupper() and not name.startswith("_")
    and 0x00 <= value <= 0xFF
}


__all__ = [
    "ABUSE_REPORT",
    "CAPABILITIES",
    "CATALOG_ANNOUNCE",
    "CERT_RENEW",
    "CERT_RENEWED",
    "CERT_REVOKE",
    "CHALLENGE",
    "DATA",
    "DIR_FIND",
    "DIR_FOUND",
    "DIR_STORE",
    "E2E_HANDSHAKE",
    "E2E_HANDSHAKE_ACK",
    "ECHO_REPLY",
    "ECHO_REQUEST",
    "FIND_NODE",
    "FIND_VALUE",
    "FOUND_NODE",
    "FOUND_VALUE",
    "GOV",
    "HANDSHAKE",
    "HANDSHAKE_ACK",
    "HAVE",
    "KA_PROPOSE",
    "KA_REQUEST",
    "LINK2",
    "LINK_RELEASE",
    "MESSAGE_NAMES",
    "OBSERVED_ADDR",
    "PING",
    "PKG_ANNOUNCE",
    "PKG_FIND",
    "PKG_FOUND",
    "PKG_STORE",
    "PONG",
    "PSEUDO_ANNOUNCE",
    "REACH_PROBE",
    "REACH_PROBE_ACK",
    "RELEASE2_ANNOUNCE",
    "RELEASE2_ANSWER",
    "RELEASE2_ASK",
    "RELEASE2_SLICE",
    "SPEED_ECHO",
    "SPEED_PROBE",
    "STOP_RELAY",
    "STORE",
]
