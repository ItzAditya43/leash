"""Leash timing fuzzer: attack the proof on the real QNX target.

Each trial makes the AI misbehave in a chosen way (burst timing / length / window, burn, flood, rogue, crash, hang),
records a kernel trace and measures, for each safety thread:
  * the AI's real demand in a window of the proven length (the quantity the proof bounds), and
  * the thread's worst observed response.
A trial whose AI demand exceeds the proven eta_AI falsifies the model; Leash reports it instead of hiding it.
The search: a sweep of the obvious attacks, then hill climbing on the burst parameters toward more AI demand.
"""
from __future__ import annotations

import json
import os
import random
import sys
import time

import prove
import target


def score(txt: str, proofs: list[prove.Proof]) -> dict:
    tl = prove.load(txt)
    out = {}
    for p in proofs:
        groups = []
        for t in tl.spans:
            hp = max((s.prio or 0) for s in tl.spans[t])
            name = tl.names.get(t, str(t))
            if name != p.task.name and hp > p.task.prio and prove.group_of(name, tl.base_prio.get(t) or 0) == prove.AI_GROUP:
                groups.append(prove.Demand(tl, t, p.task.prio))
        R = p.core_ns or p.task.deadline_ns
        ai = sum(d(R) for d in groups)
        worst, misses, n = prove.observed_worst(tl, p.task)
        out[p.task.name] = {"ai_ns": ai, "proven_ai_ns": p.ai_ns, "worst_ns": worst, "misses": misses, "cycles": n,
                            "broken": ai > p.ai_ns}
    return out


def run(proofs: list[prove.Proof], budget: int = 30, seed: int = 7, log: str | None = None, mon_prio: int = 30) -> list[dict]:
    rnd = random.Random(seed)
    trials = [("burn", "burn"), ("flood", "flood"), ("rogue", "rogue"), ("crash", "crash"), ("hang", "hang")]
    trials += [(f"burst {p} {l} {e}", f"burst {p} {l} {e}") for p, l, e in
               [(0, 2500, 10), (4500, 2500, 10), (3000, 6000, 10), (0, 1500, 5), (2500, 3000, 20)]]
    results, best = [], None
    t0 = time.time()
    for i in range(budget):
        if i < len(trials):
            label, chaos = trials[i]
        else:                                  # hill-climb around the burst that took the most AI demand so far
            bp, bl, be = best["params"] if best else (0, 2500, 10)
            bp = max(0, min(be * 1000 - 100, bp + rnd.randint(-1500, 1500)))
            bl = max(200, min(be * 1000, bl + rnd.randint(-1500, 1500)))
            be = rnd.choice([be, be, 5, 10, 20])
            label = chaos = f"burst {bp} {bl} {be}"
        sc = None
        for attempt in range(2):                # a lost or truncated trace is retried once, then reported
            try:
                txt, _ = target.trial(f"fuzz{i:02d}", chaos, secs=1.5, warmup=0.6, mon_prio=mon_prio)
                sc = score(txt, proofs)
                break
            except (Exception, SystemExit) as e:
                print(f"[{i:02d}] {label:<22} trial failed ({e}); {'retrying' if attempt == 0 else 'skipped'}", flush=True)
        if sc is None:
            continue
        os.remove(txt)
        r = {"i": i, "attack": label, **{k: v for k, v in sc.items()}}
        if chaos.startswith("burst"):
            r["params"] = tuple(int(x) for x in chaos.split()[1:])
            if best is None or sc["monitor"]["ai_ns"] > best["monitor"]["ai_ns"]:
                best = r
        results.append(r)
        m = sc["monitor"]
        print(f"[{i:02d}] {label:<22} monitor: AI took {m['ai_ns'] / 1e3:7.0f} us (proven max {m['proven_ai_ns'] / 1e3:.0f})"
              f"  worst response {m['worst_ns'] / 1e3:6.0f} us  misses {m['misses']}"
              f"{'  <-- PROOF BROKEN' if m['broken'] else ''}   ctl misses {sc['ctl']['misses']}  [{time.time() - t0:.0f}s]",
              flush=True)
        if log:
            with open(log, "w") as f:
                json.dump(results, f, indent=1, default=list)
    return results


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cal"); ap.add_argument("burn"); ap.add_argument("flood")
    ap.add_argument("--trials", type=int, default=30)
    ap.add_argument("--fixed", action="store_true", help="Leash's remedy: monitor above the AI (prio 46)")
    ap.add_argument("--log", help="where to write the results (default traces/fuzz-<config>.json)")
    a = ap.parse_args()
    cal, worst, fl = prove.load(a.cal), prove.load(a.burn), prove.load(a.flood)
    prios = {"monitor": 46} if a.fixed else None
    proofs = prove.prove(cal, worst, fl, prios=prios)
    for p in proofs:
        print(f"proof: {p.task.name} prio {p.task.prio}: AI adds at most {p.ai_ns / 1e3:.0f} us; "
              f"{'AI CANNOT cause a miss' if p.ai_safe else 'AI CAN cause a miss'}", flush=True)
    target.deploy()
    run(proofs, budget=a.trials, mon_prio=46 if a.fixed else 30,
        log=a.log or os.path.join(target.TRACES, f"fuzz-{'fixed' if a.fixed else 'designed'}.json"))
