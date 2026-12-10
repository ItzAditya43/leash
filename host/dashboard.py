"""Leash live dashboard: http://127.0.0.1:8765

Starts the system on the QNX target (as designed, or with Leash's fix), streams /dev/leash over one ssh connection
(~20 updates/s) and shows the arm, the deadlines, the AI and the governor. Chaos buttons attack the AI live.
    python dashboard.py [--fixed]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import target

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = {"connected": False}
HISTORY: list[dict] = []
LOCK = threading.Lock()
PROOF_FILE = os.path.join(target.TRACES, "proof.json")
FIXED = "--fixed" in sys.argv

START = r'''cd /tmp/leash; slay -f keeper pilot leashd armd >/dev/null 2>&1; sleep 0.2
LEASH_MON_PRIO={mp} ./armd > armd.log 2>&1 & sleep 0.3; ./leashd > leashd.log 2>&1 & sleep 0.3
./keeper ./pilot > keeper.log 2>&1 & sleep 0.5; echo started'''
STREAM = "/tmp/leash/leashtap 20"


def start_system():
    target.deploy()
    target.ssh(START.format(mp=46 if FIXED else 30), timeout=60)


def stream():
    while True:
        p = subprocess.Popen(["ssh", *target.OPTS, "-p", target.PORT, target.TARGET, STREAM],
                             stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, bufsize=1)
        for line in p.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            d["connected"], d["fixed"], d["wall"] = True, FIXED, time.time()
            with LOCK:
                STATE.clear()
                STATE.update(d)
                HISTORY.append({"x": d["x"], "y": d["y"]})
                del HISTORY[:-240]
        with LOCK:
            STATE["connected"] = False
        time.sleep(1)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            with open(os.path.join(HERE, "dashboard.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/state":
            with LOCK:
                return self._send(200, json.dumps({**STATE, "trail": HISTORY[-240:]}))
        if u.path == "/proof":
            if os.path.exists(PROOF_FILE):
                with open(PROOF_FILE) as f:
                    return self._send(200, f.read())
            return self._send(200, "{}")
        self._send(404, "{}")

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/chaos":
            mode = q.get("mode", ["none"])[0]
            if mode not in ("none", "hang", "burn", "flood", "rogue", "crash", "grab", "burst"):
                return self._send(400, "{}")
            cmd = "chaos burst 4230 2556 20" if mode == "burst" else f"chaos {mode}"
            # a stuck pilot (hang/burn/grab) is ended by the operator's "calm" button: keeper restarts it
            extra = "slay -f pilot >/dev/null 2>&1; " if mode == "none" and STATE.get("chaos") in ("hang", "burn", "grab", "burst") else ""
            target.ssh(f"{extra}echo '{cmd}' > /dev/leash", timeout=20)
            return self._send(200, "{}")
        if u.path == "/reset":
            target.ssh("echo reset > /dev/leash", timeout=20)
            return self._send(200, "{}")
        self._send(404, "{}")


if __name__ == "__main__":
    print("starting the system on the target ...", flush=True)
    start_system()
    threading.Thread(target=stream, daemon=True).start()
    print(f"Leash dashboard: http://127.0.0.1:8765  ({'with Leash fix' if FIXED else 'as designed'})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 8765), H).serve_forever()
