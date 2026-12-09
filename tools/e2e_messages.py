#!/usr/bin/env python3
"""End-to-end message test: two Retchat services (A, B) talk over a local TCP link.

B sends a question plus three quick messages and finally "done"; A replies to the
question (reply fields). A run passes if A received every message exactly once,
B saw all of them delivered, and the reply arrived with the right quote.

    tools/e2e_messages.py [--runs N] [--hub] [--limit SECONDS] [--keep]

Run it with the Python whose RNS/LXMF/NomadNet should be tested, e.g. a venv
with the new pins (`venv/bin/python tools/e2e_messages.py`). --hub also connects
A to the public TCP hub (needs internet), otherwise everything stays local.
Each run uses fresh identities in a temporary directory; failed runs are kept.
Test output is in runN/{A,B}.log, the RNS/LXMF log (--loglevel) in runN/{A,B}/nn/logfile.
"""

import argparse
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXTS = ["frage", "eins", "zwei", "drei"]
HUB = ("sideband.connect.reticulum.network", 7822)


def write_rns_config(rns_dir, role, port, hub, loglevel):
    if role == "A":
        iface = (f"  [[S]]\n    type = TCPServerInterface\n    enabled = yes\n"
                 f"    listen_ip = 127.0.0.1\n    listen_port = {port}\n")
        # Retchat adds the public hub if no TCP client is configured; a dead local one prevents that
        host, hport = HUB if hub else ("127.0.0.1", 9)
        iface += (f"  [[Hub]]\n    type = TCPClientInterface\n    enabled = yes\n"
                  f"    target_host = {host}\n    target_port = {hport}\n")
    else:
        iface = (f"  [[C]]\n    type = TCPClientInterface\n    enabled = yes\n"
                 f"    target_host = 127.0.0.1\n    target_port = {port}\n")
    with open(os.path.join(rns_dir, "config"), "w") as f:
        f.write("[reticulum]\n  enable_transport = No\n  share_instance = No\n"
                f"[logging]\n  loglevel = {loglevel}\n[interfaces]\n{iface}")


def node(role, work, port, hub, limit, loglevel):
    home = os.path.join(work, role)
    os.makedirs(home, exist_ok=True)
    os.environ["HOME"] = home
    sys.path.insert(0, REPO)
    rns_dir = os.path.join(home, "rns")
    os.makedirs(rns_dir, exist_ok=True)
    write_rns_config(rns_dir, role, port, hub, loglevel)

    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    from retchat.database import Database
    from retchat.reticulum_service import STATE_DELIVERED, ReticulumService, library_versions

    t0 = time.time()
    svc = ReticulumService(Database(os.path.join(home, "db")),
                           configdir=os.path.join(home, "nn"), rnsconfigdir=rns_dir)
    svc._trigger_notification = lambda *a, **k: None
    import RNS
    RNS.loglevel = loglevel  # NomadNet applies the level from its own config
    with open(os.path.join(work, f"{role}.hash"), "w") as f:
        f.write(svc.delivery_destination_hex)
    loop, res = GLib.MainLoop(), {}

    def log(m):
        print(f"[{role} +{time.time() - t0:5.1f}s] {m}", flush=True)

    def finish(ok, m):
        if "ok" not in res:
            log(("PASS " if ok else "FAIL ") + m)
            res["ok"] = ok
        loop.quit()

    def peer():
        p = os.path.join(work, ("B" if role == "A" else "A") + ".hash")
        return open(p).read().strip() if os.path.exists(p) else None

    log(f"{library_versions()}")
    GLib.timeout_add_seconds(2, lambda: svc.announce() or False)
    GLib.timeout_add_seconds(12, lambda: svc.announce() or True)
    GLib.timeout_add_seconds(limit, lambda: finish(False, "timeout") or False)
    got_texts = []

    if role == "A":
        def got(m):
            log(f"got {m['content']!r}")
            got_texts.append(m["content"])
            if m["content"] == "frage":
                svc.send_message(m["sender_hash"], "antwort", reply_to=m["message_hash"])
            elif m["content"] == "done":
                # linger so late duplicates still show up
                GLib.timeout_add_seconds(5, lambda: finish(
                    sorted(got_texts) == sorted(TEXTS + ["done"]), f"received {got_texts}") or False)
        svc.add_message_received_callback(got)
    else:
        st = {"sent": [], "delivered": set(), "reply_ok": None, "done": None}

        def go():
            a = peer()
            if a and svc.peer_known(a):
                log("A known, sending")
                for t in TEXTS:
                    st["sent"].append(svc.send_message(a, t)["message_hash"])
                return False
            return True

        def on_state(h, s):
            if h in st["sent"]:
                log(f"state {TEXTS[st['sent'].index(h)]} -> {s}")
                if s == STATE_DELIVERED:
                    st["delivered"].add(h)
                    check_done()
            elif h == st["done"] and s == STATE_DELIVERED:
                log("done delivered")
                finish(st["reply_ok"], f"reply ok={st['reply_ok']}, delivered {len(st['delivered'])}/{len(TEXTS)}")

        def got(m):
            log(f"got {m['content']!r}")
            st["reply_ok"] = m["reply_to"] == st["sent"][0] and m["reply_quote"] == "frage"
            check_done()

        def check_done():
            if st["reply_ok"] is not None and len(st["delivered"]) == len(TEXTS) and st["done"] is None:
                st["done"] = svc.send_message(peer(), "done")["message_hash"]

        svc.add_message_state_callback(on_state)
        svc.add_message_received_callback(got)
        GLib.timeout_add_seconds(1, go)

    loop.run()
    if role == "A":
        log(f"received in total: {got_texts}")
    svc.shutdown()
    os._exit(0 if res.get("ok") else 1)


def result_line(path, prefix):
    lines = [l for l in open(path, errors="replace") if l.startswith(prefix)]
    return lines[-1].split("] ", 1)[1].strip() if lines else "(no result, see log)"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--hub", action="store_true", help="also connect A to the public TCP hub")
    ap.add_argument("--limit", type=int, default=120, help="seconds per run before giving up")
    ap.add_argument("--loglevel", type=int, default=2, help="RNS log level (2 = errors, 6 = debug)")
    ap.add_argument("--keep", action="store_true", help="keep the work directories of passed runs too")
    ap.add_argument("--node", nargs=3, metavar=("ROLE", "DIR", "PORT"), help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.node:
        role, work, port = args.node
        node(role, work, int(port), args.hub, args.limit, args.loglevel)
        return

    base = tempfile.mkdtemp(prefix="retchat-e2e-")
    failed = 0
    for i in range(1, args.runs + 1):
        work = os.path.join(base, f"run{i}")
        os.makedirs(work)
        port = random.randint(40000, 60000)
        cmd = [sys.executable, os.path.abspath(__file__), "--limit", str(args.limit),
               "--loglevel", str(args.loglevel)] + (["--hub"] if args.hub else [])
        logs = {r: open(os.path.join(work, f"{r}.log"), "w") for r in "AB"}
        procs = {"A": subprocess.Popen(cmd + ["--node", "A", work, str(port)], stdout=logs["A"], stderr=subprocess.STDOUT)}
        time.sleep(3)
        procs["B"] = subprocess.Popen(cmd + ["--node", "B", work, str(port)], stdout=logs["B"], stderr=subprocess.STDOUT)
        for p in procs.values():
            try:
                p.wait(timeout=args.limit + 30)
            except subprocess.TimeoutExpired:
                p.kill()
        for f in logs.values():
            f.close()
        ok = all(p.returncode == 0 for p in procs.values())
        failed += not ok
        print(f"run {i}: {'PASS' if ok else 'FAIL'}  A: {result_line(logs['A'].name, '[A')}  |  "
              f"B: {result_line(logs['B'].name, '[B')}", flush=True)
        if ok and not args.keep:
            shutil.rmtree(work)
    print(f"{args.runs - failed}/{args.runs} passed" + (f", logs in {base}" if failed or args.keep else ""))
    if not failed and not args.keep:
        shutil.rmtree(base)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
