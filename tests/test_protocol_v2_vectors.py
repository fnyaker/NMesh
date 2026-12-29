"""The reference vectors of ``Docs/Design/protocol-v2.md`` still say what the
document says. No code in ``src/`` implements it yet: these hold the vectors
and their reference code together, for the implementations to come."""
import importlib.util
import json
import pathlib

import pytest
from cryptography.exceptions import InvalidTag

HERE = pathlib.Path(__file__).parent / "vectors" / "v2"
_spec = importlib.util.spec_from_file_location("nmesh2_reference", HERE / "reference.py")
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)
V = json.loads((HERE / "vectors.json").read_text())


def h(section, name):
    return bytes.fromhex(V[section][name])


def real_oqs():
    try:
        import oqs
        kem = oqs.KeyEncapsulation("ML-KEM-768")
        return oqs if kem.details["length_public_key"] == 1184 and hasattr(
            oqs.Signature, "verify_with_ctx_str") else None
    except Exception:
        return None


def test_cpace_matches_the_draft():
    """draft-irtf-cfrg-cpace-21, G_X25519 with SHA-512, copied from the draft."""
    x = bytes.fromhex
    ci = r._lv(b"A_initiator") + r._lv(b"B_responder")
    sid = x("7e4b4791d6a8ef019b936c79fb7f2c57")
    g = r.cpace_generator(b"Password", ci, sid)
    assert g == x("d04bf6d41f6a289632a2e929fa29bebd51092512a7829fdde7d314b62f05a73f")
    ya = x("21b4f4bd9e64ed355c3eb676a28ebedaf6d8f17bdc365995b319097153044080")
    yb = x("848b0779ff415f0af4ea14df9dd1d3c29ac41d836c7808896c4eba19c51ac40a")
    a, b = r.x25519(ya, g), r.x25519(yb, g)
    k = x("5b067effbdc0b2a0e1d907b21ebb25cfedb96a852179a847c37e43ee71322c6b")
    assert r.x25519(ya, b) == r.x25519(yb, a) == k
    assert r.cpace_isk(sid, k, a, b, b"ADa", b"ADb").hex().startswith(
        "6e19b875f7a561d6b3ca3dbb9ef42ac5")
    with pytest.raises(ValueError):
        r.x25519(ya, bytes(32))


@pytest.mark.parametrize("name, context", [
    ("link", 1), ("join_short", 1), ("join_long", 1), ("session", 2)])
def test_exchange(name, context):
    init, resp, fin = (h(name, k) for k in ("INIT", "RESP", "FIN"))
    join = "cpace" in V[name]
    cut = 1 + 32 + r.CT + (32 if join else 0)
    clear, box_s = resp[:cut], resp[cut:]
    isk = b""
    if join:
        p = {k: bytes.fromhex(v) for k, v in V[name]["cpace"].items()}
        sid = r.pake_sid(h(name, "C"), init[36:68])
        g = r.cpace_generator(p["k_inv"], b"nmesh2-join", sid)
        assert init[-32:] == r.x25519(p["ya"], g) and clear[-32:] == r.x25519(p["yb"], g)
        isk = r.cpace_isk(sid, r.x25519(p["yb"], init[-32:]), init[-32:], clear[-32:])
    tail = h(name, "server_sid") if context == 2 else b""
    t1 = r.th1(context, h(name, "C"), init)
    t2 = r.th2(t1, clear + tail)
    prk, ks, kc = r.handshake_keys(t2, h(name, "ss_kem"), isk)
    t3 = r.th3(t2, box_s)
    t4 = r.th4(t3, fin[1:])
    assert r.root_key(prk, t4) == h(name, "RK0")
    oqs = real_oqs()
    who = b"nmesh2 e2e " if context == 2 else b"nmesh2 "
    for key, aad, box, side in ((ks, t2, box_s, "server"), (kc, t3, fin[1:], "client")):
        body = r.unseal(key, bytes(12), aad, box)
        pub, rest = body[:r.PUB], body[r.PUB:]
        assert pub == h("documents", V[name][side] + "_pub")
        cred, rest = _lp(rest)
        params, signature = _lp(rest)
        assert len(signature) == r.SIG
        if oqs:
            assert oqs.Signature("ML-DSA-65").verify_with_ctx_str(
                r.signed_part(aad, pub, cred, params), signature,
                who + side.encode(), pub)
        with pytest.raises(InvalidTag):
            r.unseal(key, bytes(12), bytes(32), box)
    if oqs:
        assert oqs.KeyEncapsulation("ML-KEM-768", h(name, "kem_dk")).decap_secret(
            clear[33:33 + r.CT]) == h(name, "ss_kem")


def _lp(data):
    n = int.from_bytes(data[:4], "big")
    assert 4 + n <= len(data)
    return data[4:4 + n], data[4 + n:]


def test_frames_and_new_keys():
    rk, packet = h("link", "RK0"), h("frames", "packet")
    assert r.open_frame(rk, b"c2s", h("frames", "c2s_epoch0_seq0")) == packet
    assert r.open_frame(rk, b"s2c", h("frames", "s2c_epoch0_seq1")) == packet
    with pytest.raises(InvalidTag):
        r.open_frame(rk, b"s2c", h("frames", "c2s_epoch0_seq0"))
    moved = bytearray(h("frames", "c2s_epoch0_seq0"))
    moved[9] ^= 1
    with pytest.raises(InvalidTag):
        r.open_frame(rk, b"c2s", bytes(moved))
    rk1 = r.next_root(rk, h("frames", "ss"), h("frames", "REKEY"), h("frames", "REKEY_ACK"))
    assert r.open_frame(rk1, b"c2s", h("frames", "c2s_epoch1_seq0")) == packet


def test_session_data():
    key, iv = r.direction_keys(h("session", "RK0"), b"c2s")
    nonce = h("session_wire", "data_nonce")
    aad = r.data_aad(h("session", "client_id"), h("session", "server_id"), nonce)
    assert r.unseal(key, r.frame_nonce(iv, V["session_wire"]["data_seq"]), aad,
                    h("session_wire", "data_ciphertext") + h("session_wire", "data_tag")
                    ) == h("session_wire", "data_plaintext")


def test_a_v1_node_drops_the_session_handshake():
    from src.mesh.codecs import _decode_e2e_handshake
    for step in ("INIT", "RESP", "FIN"):
        with pytest.raises(ValueError):
            _decode_e2e_handshake(h("session_wire", step + "_payload"))


def test_document_signatures():
    oqs = real_oqs()
    if not oqs:
        pytest.skip("needs the real liboqs")
    signers = {"AUTHORITY": "root", "MEMBER": "root", "GRANT": "designated",
               "ADMIT": "host", "BAN": "designated", "LIFT": "root", "COMMIT": "host"}
    for name, signer in signers.items():
        doc, pub = h("documents", name), h("documents", signer + "_pub")
        digest, ctx = r.H(doc[:-r.SIG]), b"nmesh2 " + name.lower().encode()
        verifier = oqs.Signature("ML-DSA-65")
        assert verifier.verify_with_ctx_str(digest, doc[-r.SIG:], ctx, pub)
        assert not verifier.verify_with_ctx_str(digest, doc[-r.SIG:], b"nmesh2 x", pub)
        assert not verifier.verify(digest, doc[-r.SIG:], pub)      # the v1 way


def test_short_code():
    s = V["short"]
    assert r.short_code(s["slot"], s["ip"], s["port"], s["secret"]) == s["code"]
    assert r.read_short_code(s["code"].lower().replace("0", "o"))["secret"] == s["secret"]
    assert r.read_short_code(s["two_errors"]) == s["two_errors_read"]
    assert r.read_short_code(s["other_port"])["port"] == 41234
    assert [k.hex() for k in r.short_keys(s["secret"], s["ip"], s["port"])] == [
        s["K_inv"], s["K_admit"]]
    for text in s["refused"] + [s["three_errors"]]:
        with pytest.raises(r.Refused):
            r.read_short_code(text)


def test_long_invitation():
    v, secret = V["long"], h("long", "secret")
    raw = r.read_long_blob(v["text"])
    assert raw[1:33] == secret and raw == r.read_long_blob(v["pasted"])
    assert raw[33:65] == h("documents", "NET")
    assert r.long_invite_id(secret).hex() == v["invite_id"]
    assert r.long_k(secret, r.node_id(h("documents", "host_pub"))).hex() == v["K_inv_host"]
    assert r.joiner_mac(r.long_k_admit(secret), h("documents", "NET"),
                        h("documents", "joiner_pub")).hex() == v["joiner_mac"]
    for text in v["refused"]:
        with pytest.raises(r.Refused):
            r.read_long_blob(text)
