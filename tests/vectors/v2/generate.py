"""
Writes ``vectors.json`` from ``reference.py``. Needs the real liboqs::

    python tests/vectors/v2/generate.py

ML-DSA signing and ML-KEM encapsulation are randomised, so two runs differ: the
vectors record what was drawn, and are checked by verifying and decapsulating.
All values are hexadecimal. Every key here is a test key, published on purpose.

The secret scan (gitleaks) takes some of them for real keys: a new run needs its
fingerprints declared in ``.gitleaksignore``, with the commit that holds it.
"""
import hashlib
import json
import pathlib
import sys

import oqs

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import reference as r  # noqa: E402

T0 = 1_800_000_000


def draw(label, n):
    return hashlib.shake_256(b"nmesh2 vectors " + label.encode()).digest(n)


class Key:
    def __init__(self):
        self.signer = oqs.Signature("ML-DSA-65")
        self.pub = self.signer.generate_keypair()
        self.kh, self.id = r.H(self.pub), r.node_id(self.pub)

    def doc(self, ctx, body):
        return body + self.sign(ctx, r.H(body))

    def sign(self, ctx, digest):
        return self.signer.sign_with_ctx_str(digest, ctx.encode())


def exchange(label, context, mode, client, server, cred_c, cred_s, params_c,
             params_s, expected, c, echo, ref=b"", k_inv=b"", sids=None):
    kem = oqs.KeyEncapsulation("ML-KEM-768")
    ek = kem.generate_keypair()
    dk = kem.export_secret_key()
    crand, srand = draw(label + "cr", 32), draw(label + "sr", 32)
    ya = yb = ya_pub = yb_pub = isk = pake = b""
    if mode == 1:
        ya, yb = draw(label + "ya", 32), draw(label + "yb", 32)
        sid = r.pake_sid(c, crand)
        g = r.cpace_generator(k_inv, b"nmesh2-join", sid)
        ya_pub, yb_pub = r.x25519(ya, g), r.x25519(yb, g)
        k = r.x25519(ya, yb_pub)
        isk = r.cpace_isk(sid, k, ya_pub, yb_pub)
        pake = {"k_inv": k_inv, "sid": sid, "g": g, "ya": ya, "yb": yb, "Ya": ya_pub,
                "Yb": yb_pub, "K": k, "isk": isk}
    init = r.init_message(context, mode, echo, crand, expected, ek, ref, ya_pub)
    ct, ss = oqs.KeyEncapsulation("ML-KEM-768").encap_secret(ek)
    clear = r.resp_clear(srand, ct, yb_pub)
    t1 = r.th1(context, c, init)
    t2 = r.th2(t1, clear + (sids[1] if sids else b""))
    prk, ks, kc = r.handshake_keys(t2, ss, isk)
    who = "nmesh2 " + ("e2e " if context == 2 else "")
    body_s = r.body(server.pub, cred_s, params_s, server.sign(
        who + "server", r.signed_part(t2, server.pub, cred_s, params_s)))
    box_s = r.seal(ks, bytes(12), t2, body_s)
    t3 = r.th3(t2, box_s)
    body_c = r.body(client.pub, cred_c, params_c, client.sign(
        who + "client", r.signed_part(t3, client.pub, cred_c, params_c)))
    box_c = r.seal(kc, bytes(12), t3, body_c)
    t4 = r.th4(t3, box_c)
    out = {"C": c, "kem_dk": dk, "INIT": init, "RESP": clear + box_s,
           "FIN": r.u8(3) + box_c, "ss_kem": ss, "th1": t1, "th2": t2, "th3": t3,
           "th4": t4, "PRK": prk, "k_s": ks, "k_c": kc, "RK0": r.root_key(prk, t4)}
    if pake:
        out["cpace"] = pake
    if sids:
        out |= {"client_sid": sids[0], "server_sid": sids[1],
                "client_id": client.id, "server_id": server.id}
    return out


def param(kind, value):
    return r.u8(kind) + r.u16(len(value)) + value


def main():
    root, desk, host, joiner = Key(), Key(), Key(), Key()
    net, day = root.kh, 86400
    features = param(1, b"\x01\x00\x01\x04core")

    authority = root.doc("nmesh2 authority", r.authority_body(
        root.pub, 1, T0, 1, 365, "maison", [(desk.pub, 1, 0)]))
    member = root.doc("nmesh2 member", r.member_body(
        net, root.kh, host.kh, bytes(16), T0, T0 + 365 * day))
    secret = draw("long secret", 32)
    invite_id = r.long_invite_id(secret)
    grant_b = r.grant_body(net, desk.kh, invite_id, T0, T0 + day, [host.kh, desk.kh])
    grant = desk.doc("nmesh2 grant", grant_b)
    k_admit = r.long_k_admit(secret)
    mac = r.joiner_mac(k_admit, net, joiner.pub)
    admit = host.doc("nmesh2 admit", r.admit_body(
        net, grant_b, host.pub, joiner.kh, T0 + 60, mac))
    ban = desk.doc("nmesh2 ban", r.ban_body(net, desk.kh, joiner.kh, 1, 1, 1, T0 + 99))
    lift = root.doc("nmesh2 lift", r.lift_body(net, joiner.kh, 1, [(desk.kh, 1)]))
    commit = host.doc("nmesh2 commit", r.commit_body(net, host.pub, 1, 1))

    office = r.credential(3, authority)
    direct = r.credential(1, authority, member)
    provisional = r.credential(2, authority, grant, admit)
    joining = r.credential(255)

    c = r.challenge(draw("challenge", 24))
    link = exchange("link", 1, 0, host, desk, direct, office, features, features,
                    desk.id, c, c)
    packet = (r.u8(1) + r.u8(0) + r.u8(64) + host.id + desk.id + draw("id", 8)
              + draw("nonce", 12) + draw("tag", 16) + draw("payload", 21))
    ek2 = oqs.KeyEncapsulation("ML-KEM-768")
    rekey = r.u8(6) + r.u8(1) + ek2.generate_keypair()
    ct2, ss2 = oqs.KeyEncapsulation("ML-KEM-768").encap_secret(rekey[2:])
    ack = r.u8(7) + r.u8(1) + ct2
    rk1 = r.next_root(link["RK0"], ss2, rekey, ack)

    ip, port, number = "203.0.113.7", 9000, 0x2ABCDEF012345
    k_short, k_short_admit = r.short_keys(number, ip, port)
    c2, c3 = r.challenge(draw("c2", 24)), r.challenge(draw("c3", 24))
    hosts = [r.host_entry(host.id, [r.address(1, "203.0.113.7", 9000),
                                    r.address(2, "2001:db8::7", 9000)]),
             r.host_entry(desk.id, [r.address(0, "tcp://nmesh.example:443")])]
    text = r.long_text(secret, net, T0 // 60 + 1440, hosts)
    code = r.short_code(3, ip, port, number)
    wrong = list(code.replace(" ", ""))
    wrong[4], wrong[15] = "Z", "Q"
    three = list(wrong)
    three[0] = "7"

    sids = draw("sidc", 4), draw("sids", 4)
    e2e = exchange("e2e", 2, 0, joiner, host, provisional, direct, features, features,
                   host.id, r.e2e_challenge(joiner.id, host.id, sids[0]), bytes(32),
                   sids=sids)
    key, iv = r.direction_keys(e2e["RK0"], b"c2s")
    nonce = sids[1] + r.u64(5)
    aad = r.data_aad(joiner.id, host.id, nonce)
    sealed = r.seal(key, r.frame_nonce(iv, 5), aad, b"\x00hello")

    def read(value):
        try:
            return r.read_short_code("".join(value))
        except r.Refused:
            return "refused"

    vectors = {
        "documents": {
            "NET": net, "network_mark": r.network_mark(net), "root_pub": root.pub,
            "designated_pub": desk.pub, "host_pub": host.pub, "joiner_pub": joiner.pub,
            "AUTHORITY": authority, "MEMBER": member, "GRANT": grant, "ADMIT": admit,
            "BAN": ban, "LIFT": lift, "COMMIT": commit, "valid_at": T0 + 120},
        "link": link | {"client": "host", "server": "designated"},
        "frames": {
            "packet": packet,
            "c2s_epoch0_seq0": r.frame(link["RK0"], b"c2s", 0, 0, packet),
            "s2c_epoch0_seq1": r.frame(link["RK0"], b"s2c", 0, 1, packet),
            "note": "under RK0 of link", "REKEY": rekey, "REKEY_ACK": ack,
            "kem_dk": ek2.export_secret_key(), "ss": ss2, "RK1": rk1,
            "c2s_epoch1_seq0": r.frame(rk1, b"c2s", 1, 0, packet)},
        "session": e2e | {"client": "joiner", "server": "host"},
        "session_wire": {
            "INIT_payload": r.session_message(bytes(4), sids[0], e2e["INIT"]),
            "RESP_payload": r.session_message(sids[0], sids[1], e2e["RESP"]),
            "FIN_payload": r.session_message(sids[1], sids[0], e2e["FIN"]),
            "data_plaintext": b"\x00hello", "data_seq": 5, "data_nonce": nonce,
            "data_ciphertext": sealed[:-16], "data_tag": sealed[-16:]},
        "cookie": {
            "key": draw("cookie", 32), "client_random": draw("ccr", 32), "time": T0 + 47,
            "cookie": r.cookie(draw("cookie", 32), joiner.id, sids[0],
                               draw("ccr", 32), (T0 + 47) // 30)},
        "short": {
            "slot": 3, "ip": ip, "port": port, "secret": number, "code": code,
            "two_errors": "".join(wrong), "two_errors_read": read(wrong),
            "three_errors": "".join(three), "three_errors_read": read(three),
            "other_port": r.short_code(0, ip, 41234, 5),
            "K_inv": k_short, "K_admit": k_short_admit,
            "refused": [r.short_code(7, ip, port, 1), r.short_code(0, "127.0.0.1", port, 1),
                        r.short_code(0, "255.255.255.255", port, 1), r.short_code(0, ip, 0, 1),
                        code[:-1], code.replace("F", "U", 1)]},
        "join_short": exchange(
            "js", 1, 1, joiner, desk, joining, office,
            features + param(4, r.joiner_mac(k_short_admit, net, joiner.pub)), features,
            bytes(20), c2, c2, ref=b"\x03", k_inv=k_short)
            | {"client": "joiner", "server": "designated"},
        "long": {
            "secret": secret, "invite_id": invite_id, "expires_at_minutes": T0 // 60 + 1440,
            "text": text, "pasted": "Salut !\n> " + text[:70] + "\n> " + text[70:] + "\nA+",
            "K_inv_host": r.long_k(secret, host.id), "K_admit": k_admit,
            "joiner_mac": mac,
            "refused": [text[:-1], text[:60] + text[61:],
                        text[:-4] + ("A" if text[-4] != "A" else "B") + text[-3:]]},
        "join_long": exchange(
            "jl", 1, 1, joiner, host, joining, direct, features + param(4, mac), features,
            host.id, c3, c3, ref=invite_id, k_inv=r.long_k(secret, host.id))
            | {"client": "joiner", "server": "host"},
    }
    path = pathlib.Path(__file__).with_name("vectors.json")
    path.write_text(json.dumps(vectors, indent=1, default=lambda b: b.hex()) + "\n")
    print(path, path.stat().st_size)


if __name__ == "__main__":
    main()
