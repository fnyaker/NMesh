"""A mesh of real NMesh nodes spread over several processes, driven from one.

One process simulating a few hundred post-quantum nodes is CPU-bound: its event
loop runs hundreds of milliseconds late and every timer in it is wrong. Here each
worker process holds a share of the nodes (real TCP between all of them, on
loopback), so the machine's cores are what limits the size.

    python tests/tools/mesh_sim.py --procs 8 --nodes 120 --pairs 100
        [--wait 12] [--seed 1] [--kill 0.3] [--src <tree to run>]

Parent and workers speak one JSON object per line on the worker's stdin/stdout.
Exit status is 1 when a link of the healthy mesh did not open or not one first
contact arrived; what the workers wrote to stderr is then shown.
"""
import argparse
import asyncio
import json
import os
import random
import socket
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(os.path.dirname(_HERE))
_LINE_MAX = 1 << 26            # the memberships of every node, on one line


# ---------------------------------------------------------------- worker ----

async def worker(src: str, fast: bool = False) -> None:
    sys.path.insert(0, src)
    if fast:
        sys.path.insert(0, _HERE)
        import fake_oqs
        fake_oqs.install()
    out = os.fdopen(os.dup(1), "w", buffering=1)
    sys.stdout = sys.stderr           # the library prints; the protocol must not mix
    from src import MeshNode
    from src.node_id import NodeID
    from src.proto2 import documents as docs
    from src.tcp_transport import TCPServer, TCPTransport
    from src.transport_manager import TransportManager

    nodes, got, lags, prof = [], [], [], []

    async def monitor():
        while True:
            t = time.monotonic()
            await asyncio.sleep(0.05)
            lags.append(time.monotonic() - t - 0.05)

    async def drain(i):
        while True:
            _, data = await nodes[i].receive_data()
            got[i].add(bytes(data))

    def free_port():
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

    asyncio.get_running_loop().create_task(monitor())
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=_LINE_MAX)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    async def handle(req):
        op = req["op"]
        if op == "start":
            info = []
            for _ in range(req["count"]):
                mgr = TransportManager(); mgr.register("tcp", TCPTransport, TCPServer)
                node = MeshNode(mgr)
                # Every node here has one address: the bound on exchanges per
                # source would be one for the whole mesh.
                node._init_rate.full = lambda _source, _now: False
                port = free_port()
                await node.start([f"tcp://127.0.0.1:{port}"])
                nodes.append(node); got.append(set())
                loop.create_task(drain(len(nodes) - 1))
                info.append({"id": node.id.raw.hex(), "port": port,
                             "key": node._registry.own.hex()})
            return info
        node = nodes[req["i"]] if "i" in req else None
        if op == "found":                     # one network, and everybody in it
            reg, now = node._registry, int(time.time())
            reg.sign_authority(node._identity, now, network_name="mesh_sim", legacy_allowed=False)
            return {"authority": reg.authority.raw.hex(), "members": {
                key: reg.sign_member(node._identity, bytes.fromhex(key), now).raw.hex()
                for key in req["keys"]}}
        if op == "enter":
            for node in nodes:
                reg = node._registry
                if reg.authority is None:
                    reg.adopt_first(docs.Authority.parse(bytes.fromhex(req["authority"])))
                    reg.absorb(docs.MEMBER, bytes.fromhex(req["members"][reg.own.hex()]),
                               int(time.time()))
            return True
        if op == "connect":                   # a further link inside the network
            target = NodeID.from_hex(req["to"])
            peer = await node._open_dial(target, req["to"], f"tcp://127.0.0.1:{req['port']}",
                                         req.get("timeout", 60.0), False)
            # A link that was there already, or opened from the other end, keeps
            # its place and this one goes.
            if peer is None and not any(p.authenticated_id == target for p in node._peers):
                raise RuntimeError(f"the link did not open: {node.handshake_refusals()}")
            return True
        if op == "direct":
            target = NodeID.from_hex(req["to"])
            return any(p.authenticated_id == target and p.session is not None for p in node._peers)
        if op == "send":
            await node.send_data(NodeID.from_hex(req["to"]), bytes.fromhex(req["payload"]))
            return True
        if op == "attempt":
            return node._e2e_attempt.get(NodeID.from_hex(req["to"]))
        if op == "got":
            return bytes.fromhex(req["payload"]) in got[req["i"]]
        if op == "blackhole":
            async def drop(*_args, **_kwargs):
                return None
            node._forward_packet = drop       # joins, gossips, answers for itself,
            node._reroute_looped = drop       # and relays nothing for anybody else
            return True
        if op == "kill":
            await node.stop()
            return True
        if op == "leafcheck":
            ids = [NodeID(bytes.fromhex(h)) for h in req["ids"]]
            out = []
            for n in nodes:
                if not n._running:
                    continue
                linked = {p.authenticated_id for p in n._peers if p.session is not None and p.authenticated_id}
                order = sorted((i for i in ids if i != n.id), key=n.id.distance)
                row = []
                for k in req["ks"]:
                    near = order[:k]
                    row.append((sum(1 for i in near if i in linked), sum(1 for i in near if n._routing.contains(i)), k))
                out.append(row)
            return out
        if op == "known_by":
            target = NodeID(bytes.fromhex(req["to"]))
            return sum(1 for n in nodes if n._running and n._routing.contains(target))
        if op == "explain":
            target = NodeID(bytes.fromhex(req["to"]))
            linked = {p.authenticated_id for p in node._peers if p.session is not None and p.authenticated_id}
            return {"links": len(linked), "table": len(node._routing.all_entries()),
                    "knows": node._routing.contains(target),
                    "direct": target in linked,
                    "nearest_gap": min((target.distance(i) for i in linked), default=None) is not None
                    and min(target.distance(i) for i in linked) >= target.distance(node.id)}
        if op == "links":
            return len({p.authenticated_id for p in node._peers if p.session is not None and p.authenticated_id})
        if op == "prof_start":
            import cProfile
            prof.append(cProfile.Profile()); prof[0].enable()
            return True
        if op == "prof_stop":
            import io, pstats
            prof[0].disable()
            buf = io.StringIO()
            pstats.Stats(prof[0], stream=buf).sort_stats("tottime").print_stats(req.get("top", 14))
            return buf.getvalue()
        if op == "budget":
            for n in nodes:
                n.set_link_budget(leaf_size=req["leaf"], finger_links=req["finger"], idle_minutes=req["idle"])
            return True
        if op == "trace_start":
            from src.node import MESSAGE_NAMES
            for n in nodes:
                if n._running:
                    n.trace.start(seconds=req["seconds"], events=1000, names=MESSAGE_NAMES)
            return True
        if op == "trace_totals":
            out = {}
            for n in nodes:
                for (direction, kind), (cnt, nbytes) in n.trace._totals.items():
                    if direction == "out":
                        row = out.setdefault(n.trace.name(kind), [0, 0])
                        row[0] += cnt
                        row[1] += nbytes
            return out
        if op == "counters":
            live = [n for n in nodes if n._running]
            return {"out": sum(n._metrics.total.pkts_out for n in live),
                    "relayed": sum(n._metrics.total.pkts_relayed for n in live)}
        if op == "lag":
            s = sorted(lags); lags.clear()
            return {"p99": s[int(len(s) * 0.99)] if s else 0.0, "max": s[-1] if s else 0.0}
        raise ValueError(op)

    while True:
        line = await reader.readline()
        if not line:
            return
        req = json.loads(line)
        try:
            res = {"ok": await handle(req)}
        except Exception as exc:
            res = {"err": f"{type(exc).__name__}: {exc}"}
        out.write(json.dumps(res) + "\n")


# ---------------------------------------------------------------- parent ----

def _cpu_seconds(pid: int) -> float:
    """User plus system time the process has used, from /proc (Linux)."""
    try:
        with open(f"/proc/{pid}/stat") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return 0.0


class Worker:
    def __init__(self, proc, log):
        self.proc = proc
        self.log = log                # its stderr, a file
        self.lock = asyncio.Lock()

    async def call(self, **req):
        async with self.lock:
            self.proc.stdin.write((json.dumps(req) + "\n").encode())
            await self.proc.stdin.drain()
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    raise RuntimeError("worker died")
                try:
                    res = json.loads(line)
                except ValueError:
                    continue
                if "err" in res:
                    raise RuntimeError(res["err"])
                return res["ok"]

    def said(self) -> str:
        """The end of its stderr."""
        self.log.seek(max(0, self.log.seek(0, os.SEEK_END) - 4000))
        return self.log.read().decode("utf-8", "replace").strip()


async def parent(args) -> int:
    """Run the mesh; the exit status. No worker outlives this, whatever fails."""
    workers = []
    good = False
    try:
        good = await _measure(args, workers)
    finally:
        for worker in workers:
            if worker.proc.returncode is None:
                worker.proc.kill()
            await worker.proc.wait()
            if not good and worker.said():
                print(f"a worker's stderr:\n{worker.said()}", file=sys.stderr, flush=True)
            worker.log.close()
    return 0 if good else 1


async def _measure(args, workers) -> bool:
    rnd = random.Random(args.seed)
    env = dict(os.environ)
    for _ in range(args.procs):
        log = tempfile.TemporaryFile()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, os.path.abspath(__file__), "--worker", "--src", args.src, *(["--fast"] if args.fast else []),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=_LINE_MAX,
            stderr=log, env=env)
        workers.append(Worker(proc, log))
    per = [args.nodes // args.procs + (1 if i < args.nodes % args.procs else 0) for i in range(args.procs)]
    infos = await asyncio.gather(*[w.call(op="start", count=c) for w, c in zip(workers, per)])
    nodes = []                       # global index -> (worker, local index, id, port)
    for wi, info in enumerate(infos):
        for li, item in enumerate(info):
            nodes.append((workers[wi], li, item["id"], item["port"]))
    network = await workers[0].call(op="found", i=0, keys=[item["key"] for info in infos
                                                           for item in info])
    await asyncio.gather(*[w.call(op="enter", **network) for w in workers])
    order = list(range(len(nodes)))
    rnd.shuffle(order)               # spread early (hub) nodes over the workers
    t0 = time.monotonic()
    failed = 0
    built = []
    for g in order:
        if built:
            for host in rnd.sample(built, min(args.degree, len(built))):
                _, _, hid, hport = nodes[host]
                jw, jl, _, _ = nodes[g]
                try:
                    await jw.call(op="connect", i=jl, to=hid, port=hport, timeout=30.0)
                except Exception as exc:
                    failed += 1
                    print(f"  no link: {exc}", flush=True)
        built.append(g)
    print(f"built {len(nodes)} nodes on {args.procs} processes in {time.monotonic() - t0:.0f}s, "
          f"{failed} links failed", flush=True)
    async def counters():
        rows = await asyncio.gather(*[w.call(op="counters") for w in workers])
        return sum(r["out"] for r in rows), sum(r["relayed"] for r in rows)

    if args.link_budget:
        leaf, finger, idle = (int(x) for x in args.link_budget.split(","))
        await asyncio.gather(*[w.call(op="budget", leaf=leaf, finger=finger, idle=idle) for w in workers])
    c0 = await counters()
    idle_cpu0 = sum(_cpu_seconds(w.proc.pid) for w in workers)
    await asyncio.sleep(args.settle)
    c1 = await counters()
    idle_cores = (sum(_cpu_seconds(w.proc.pid) for w in workers) - idle_cpu0) / args.settle
    print(f"idle: {(c1[0] - c0[0]) / args.settle / len(nodes):.1f} packets/s/node sent, "
          f"{(c1[1] - c0[1]) / args.settle / len(nodes):.2f} relayed for others, "
          f"workers used {idle_cores:.2f} cores", flush=True)
    held = sorted(await asyncio.gather(*[nodes[g][0].call(op="links", i=nodes[g][1])
                                         for g in range(len(nodes))]))
    print(f"links per node (distinct nodes): min {held[0]}, median {held[len(held) // 2]}, "
          f"mean {sum(held) / len(held):.1f}, max {held[-1]}", flush=True)
    if args.rest_window:
        await asyncio.gather(*[w.call(op="trace_start", seconds=args.rest_window + 10) for w in workers])
        await asyncio.sleep(args.rest_window)
        rows: dict = {}
        for part in await asyncio.gather(*[w.call(op="trace_totals") for w in workers]):
            for name, (cnt, size) in part.items():
                row = rows.setdefault(name, [0, 0])
                row[0] += cnt
                row[1] += size
        per = len(nodes) * args.rest_window
        print(f"at rest, per node per second ({args.rest_window:.0f} s window): "
              f"{sum(r[0] for r in rows.values()) / per:.2f} packets, "
              f"{sum(r[1] for r in rows.values()) / per / 1024:.2f} KiB", flush=True)
        for name, (cnt, size) in sorted(rows.items(), key=lambda kv: -kv[1][1])[:10]:
            print(f"  {name:20s} {cnt / per:6.2f}/s  {size / max(cnt, 1):7.0f} B each  "
                  f"{size / per / 1024:6.2f} KiB/s", flush=True)
    await asyncio.gather(*[w.call(op="lag") for w in workers])      # reset
    c2 = await counters()
    cpu0 = sum(_cpu_seconds(w.proc.pid) for w in workers)
    wall0 = time.monotonic()

    ks = [1, 3, 8]
    rows = [r for rs in await asyncio.gather(*[w.call(op="leafcheck", ids=[n[2] for n in nodes], ks=ks)
                                               for w in workers]) for r in rs]
    for column, k in enumerate(ks):
        linked = sum(r[column][0] for r in rows) / (len(rows) * k)
        known = sum(r[column][1] for r in rows) / (len(rows) * k)
        print(f"true {k} nearest: {linked:.0%} are linked, {known:.0%} are in the routing table", flush=True)
    alive = list(range(len(nodes)))
    if args.blackhole:
        bad = rnd.sample(alive, int(len(alive) * args.blackhole))
        await asyncio.gather(*[nodes[g][0].call(op="blackhole", i=nodes[g][1]) for g in bad])
        alive = [g for g in alive if g not in set(bad)]      # honest senders and receivers only
        print(f"{len(bad)} relays now drop everything they should forward; "
              f"waiting {args.heal}s", flush=True)
        await asyncio.sleep(args.heal)
    if args.kill:
        dead = rnd.sample(alive, int(len(alive) * args.kill))
        await asyncio.gather(*[nodes[d][0].call(op="kill", i=nodes[d][1]) for d in dead])
        alive = [g for g in alive if g not in set(dead)]
        print(f"killed {len(dead)} nodes, {len(alive)} left; waiting {args.heal}s", flush=True)
        await asyncio.sleep(args.heal)

    if args.profile:
        await workers[0].call(op="prof_start")
    results, retried = [], []
    for _ in range(args.pairs):
        for _try in range(1000):
            a, b = rnd.sample(alive, 2)
            if not await nodes[a][0].call(op="direct", i=nodes[a][1], to=nodes[b][2]):
                break
        payload = os.urandom(24).hex()
        t = time.monotonic()
        await nodes[a][0].call(op="send", i=nodes[a][1], to=nodes[b][2], payload=payload)
        first = await nodes[a][0].call(op="attempt", i=nodes[a][1], to=nodes[b][2])
        got = None
        while time.monotonic() - t < args.wait:
            if await nodes[b][0].call(op="got", i=nodes[b][1], payload=payload):
                got = time.monotonic() - t
                break
            await asyncio.sleep(0.05)
        last = await nodes[a][0].call(op="attempt", i=nodes[a][1], to=nodes[b][2])
        retried.append(last is not None and last != first)
        results.append(got)
        if got is None and args.explain:
            sender = await nodes[a][0].call(op="explain", i=nodes[a][1], to=nodes[b][2])
            receiver = await nodes[b][0].call(op="explain", i=nodes[b][1], to=nodes[a][2])
            known = sum(await asyncio.gather(*[w.call(op="known_by", to=nodes[b][2]) for w in workers]))
            print(f"  undelivered: sender {sender}, receiver {receiver}, receiver known to {known} nodes", flush=True)
    lags = await asyncio.gather(*[w.call(op="lag") for w in workers])
    if args.profile:
        print((await workers[0].call(op="prof_stop", top=args.profile)).strip(), flush=True)
    c3 = await counters()
    cores = (sum(_cpu_seconds(w.proc.pid) for w in workers) - cpu0) / (time.monotonic() - wall0)
    print(f"during the {args.pairs} first contacts: {c3[0] - c2[0]} packets sent in all, "
          f"{c3[1] - c2[1]} of them relayed, workers used {cores:.2f} cores", flush=True)
    ok = sorted(r for r in results if r is not None)
    fast = sum(1 for r in ok if r < 1.0)
    label = (f"killed {args.kill}" if args.kill else
             f"blackhole {args.blackhole}" if args.blackhole else "healthy")
    print(f"{label}: first contacts {len(ok)}/{args.pairs} within {args.wait:.0f}s, "
          f"<1s: {fast}, median {ok[len(ok) // 2] if ok else float('nan'):.2f}s, "
          f"p90 {ok[int(len(ok) * .9)] if ok else float('nan'):.2f}s, max {ok[-1] if ok else float('nan'):.1f}s | "
          f"needed a retry: {sum(retried)}/{args.pairs} | "
          f"worst loop lag p99 {max(l['p99'] for l in lags) * 1000:.0f}ms, max {max(l['max'] for l in lags) * 1000:.0f}ms",
          flush=True)
    return not failed and bool(ok)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rest-window", type=float, default=0.0,
                    help="after settling, count what each node sends, by message type, for this many seconds")
    ap.add_argument("--link-budget", default="", metavar="LEAF,FINGER,IDLE_MIN",
                    help="set the nodes' permanent-link budget before the settling time (e.g. 8,1,1)")
    ap.add_argument("--worker", action="store_true")
    ap.add_argument("--fast", action="store_true",
                    help="stub the post-quantum crypto (same sizes, no cost): routing at sizes the real thing cannot reach")
    ap.add_argument("--src", default=_TREE, help="the tree whose nodes are run")
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--nodes", type=int, default=240)
    ap.add_argument("--degree", type=int, default=2)
    ap.add_argument("--pairs", type=int, default=100)
    ap.add_argument("--wait", type=float, default=10.0)
    ap.add_argument("--settle", type=float, default=20.0)
    ap.add_argument("--heal", type=float, default=15.0)
    ap.add_argument("--kill", type=float, default=0.0)
    ap.add_argument("--blackhole", type=float, default=0.0,
                    help="fraction of nodes that stay in the mesh and relay nothing")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--explain", action="store_true",
                    help="say what the two ends of each undelivered first contact looked like")
    ap.add_argument("--profile", type=int, default=0, metavar="N",
                    help="print the top N functions of the first worker while the pairs run")
    args = ap.parse_args()
    sys.exit(asyncio.run(worker(args.src, args.fast) if args.worker else parent(args)))
