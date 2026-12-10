"""Leash proof engine: measure the real timing of the system from a QNX kernel trace, then prove (or refuse to prove)
that each safety thread meets its deadline whatever the AI does.

Response-time analysis for fixed-priority preemptive scheduling on one CPU (Joseph & Pandya; Audsley et al.), with
release jitter and with *measured* interference instead of assumed interference:

    R = J + C + sum over every thread j that can preempt us:  eta_j(R)

  J       platform release jitter: how late the timer delivers our release when nothing else is running (measured)
  C       our worst observed execution time per job (measured)
  eta_j   the most CPU time thread j consumed, at a priority above ours, in ANY window of length R (measured from the
          trace with a sliding window). For the AI this is taken from a run where it burns 100% CPU, so it is the most
          its SCHED_SPORADIC budget lets it take, including QNX's measured budget overrun.

Iterate R from J + C until it stops growing (bound found) or exceeds the deadline (no guarantee). The same analysis
with the AI's *configured* budget (2 ms per 10 ms) shows what a proof based on settings alone would have claimed.
"""
from __future__ import annotations

import bisect
import math
import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # vendored Jitterbug trace engine: ./jitterbug
from jitterbug.cycles import analyze, cycles, find_thread  # noqa: E402
from jitterbug.model import RUNNING  # noqa: E402
from jitterbug.timeline import Timeline  # noqa: E402
from jitterbug.tracefile import parse  # noqa: E402

MS = 1_000_000


@dataclass
class Task:
    name: str
    prio: int
    period_ns: int
    deadline_ns: int


# The contract from target/leash.h
TASKS = [Task("ctl", 50, 1 * MS, 1 * MS), Task("monitor", 30, 5 * MS, 5 * MS)]
AI = "pilot"
AI_BUDGET_NS, AI_PERIOD_NS = 2 * MS, 10 * MS
TICK_NS = 1 * MS
CPU = 0


def ai_pilot_bound(D: int, budget: int = None, period: int = None, overrun: int = None) -> int:
    """Sound bound on the AI's CPU time at its high priority in any window of length D (QNX SCHED_SPORADIC).

    B' = budget + overrun, where QNX notices an exhausted budget only at a clock-tick interrupt, so the overrun is up
    to one tick plus however late the platform delivers that tick (the measured release jitter J).
    Back-to-back: a window can catch the end of one period's budget and the start of the next one, so
        eta(D) = min(D, B' * ceil((D + T - B') / T))
    (measured on QNX 8.0: up to 6.1 ms of a 10 ms window with a 2 ms budget)."""
    B = (AI_BUDGET_NS if budget is None else budget) + (TICK_NS if overrun is None else overrun)
    T = AI_PERIOD_NS if period is None else period
    return min(D, B * math.ceil((D + T - B) / T))


AI_GROUP = "AI (pilot, and the governor working on its requests)"
GOVERNOR_GROUP = "governor on the AI's behalf"
PRIO_AI_HIGH = 38


APP_THREADS = {"ctl", "monitor", "keeper", "governor", AI, "leashtap"}


def group_of(name: str, base_prio: int) -> str:
    """Leash's own threads by name; the AI and the governor working for it as one group; everything else (QNX
    kernel threads, drivers, sshd, ...) as one 'kernel and system threads' term."""
    if name in (AI, "governor"):
        return AI_GROUP
    if name in APP_THREADS:
        return name
    return "kernel and system threads"


def load(path: str) -> Timeline:
    import gzip
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", errors="replace") as f:
        tr = parse(f.read(), probe_only=False)
    tl = Timeline(tr.events, tr.end_ns)
    tl.names = tr.names
    tl.real_tid = {k: tid for (pid, tid), k in tr.keys.items()}
    tl.trace_ns = tr.end_ns - tr.start_ns
    return tl


class Demand:
    """eta(D): the most CPU a thread used on CPU, at priority > above, in any window of length D (sliding window)."""

    def __init__(self, tl: Timeline, tid: int, above: int, cpu: int = CPU):
        sp = [(s.start, s.end) for s in tl.spans.get(tid, ())
              if s.state == RUNNING and s.cpu == cpu and (s.prio or 0) > above]
        self.starts = [a for a, _ in sp]
        self.ends = [b for _, b in sp]
        self.cum = [0]
        for a, b in sp:
            self.cum.append(self.cum[-1] + (b - a))
        self._cache: dict[int, int] = {}

    def _busy(self, a: int, b: int) -> int:
        """CPU time in [a, b)."""
        i = bisect.bisect_right(self.ends, a)          # first span ending after a
        j = bisect.bisect_left(self.starts, b)         # spans starting before b
        if j <= i:
            return 0
        t = self.cum[j] - self.cum[i]
        t -= max(0, a - self.starts[i])                # clip the first span
        t -= max(0, self.ends[j - 1] - b)              # clip the last span
        return max(0, t)

    def __call__(self, d: int) -> int:
        if d in self._cache:
            return self._cache[d]
        best = 0
        for a in self.starts:                          # a maximal window can be taken to start at a span start
            best = max(best, self._busy(a, a + d))
        self._cache[d] = best
        return best


def wcet(tl: Timeline, tid: int) -> int:
    """Worst execution time per job: RUNNING time between a release and the next sleep."""
    worst = 0
    for r, f in cycles(tl, tid):
        worst = max(worst, tl.time_in(tid, r, f).get(RUNNING, 0))
    return worst


def release_jitter(tl: Timeline, task: Task) -> tuple[int, int, int]:
    """(max, p99.9, count) of how late the task started running after its planned release, counting only cycles where
    no other thread ran on its CPU in between: that lateness is the platform's (timer delivery), not interference."""
    tid = find_thread(tl, task.name)
    _, _, cyc = analyze(tl, tid, task.deadline_ns, task.period_ns)
    late = []
    for planned, fin in cyc:
        first_run = next((s.start for s in tl.spans[tid] if s.state == RUNNING and s.end > planned), None)
        if first_run is None or first_run > fin:
            continue
        others = {t: ns for t, ns in tl.runners(planned, first_run, CPU).items()
                  if t != tid and (tl.base_prio.get(t) or 0) > 0 and (tl.base_prio.get(t) or 0) < 254}
        if not others:
            late.append(first_run - planned)
    late.sort()
    if not late:
        return 0, 0, 0
    return late[-1], late[min(len(late) - 1, int(len(late) * 0.999))], len(late)


@dataclass
class Proof:
    task: Task
    C: int
    ai_ns: int                    # the most the AI can add to this task's response (measured demand, at the bound)
    core_ns: int | None           # response bound with zero platform jitter (None: no bound)
    tolerance_ns: int | None      # largest platform release jitter J for which the deadline still holds
    J_p999: int = 0               # measured platform jitter on this host
    J_max: int = 0
    naive_ai_ns: int = 0          # what the AI's CONFIGURED budget would have claimed
    steps: list[int] = field(default_factory=list)
    terms: dict[str, int] = field(default_factory=dict)

    def bound_at(self, J: int) -> int | None:
        return None if self.core_ns is None else self._f(J)

    @property
    def ai_safe(self) -> bool:
        """The AI cannot cause this task to miss: either the deadline holds on this platform with the AI at its worst,
        or the AI can't add any delay at all (then any miss is the platform's)."""
        return self.ai_ns == 0 or (self.tolerance_ns is not None and self.tolerance_ns >= self.J_p999)

    @property
    def verdict(self) -> str:
        if self.core_ns is None or self.tolerance_ns is None or self.tolerance_ns < 0:
            return "not schedulable"
        if self.J_max <= self.tolerance_ns:
            return "holds on this platform"
        if self.J_p999 <= self.tolerance_ns:
            return "holds except platform spikes"
        return "holds on platforms with less jitter"


def rta(C: int, J: int, interferers: dict, deadline: int) -> tuple[int | None, list[int], dict]:
    R, steps, terms = J + C, [J + C], {}
    for _ in range(300):
        terms = {n: f(R) for n, f in interferers.items()}
        nR = J + C + sum(terms.values())
        steps.append(nR)
        if nR == R:
            return R, steps, terms
        if nR > 4 * deadline:
            return None, steps, terms
        R = nR
    return None, steps, terms


def platform_jitter(cal: Timeline) -> tuple[int, int, int]:
    """Platform release jitter, measured on the highest-priority task (nothing of ours can delay it)."""
    return release_jitter(cal, max(TASKS, key=lambda t: t.prio))


def prove(cal: Timeline, worst_ai: Timeline, flood: Timeline | None = None, ai_budget: int | None = None,
          ai_period: int | None = None, deadlines: dict | None = None, prios: dict | None = None) -> list[Proof]:
    """cal: a trace of normal operation; worst_ai: a trace where the AI burns 100% CPU (the most demand its budget
    allows). Each interferer's demand is the worse of the two traces."""
    J_max, J_p999, _ = platform_jitter(cal)
    overrun = TICK_NS + J_p999            # A1: budget overrun = one tick + platform tick lateness
    proofs = []
    for task0 in TASKS:
        task = Task(task0.name, (prios or {}).get(task0.name, task0.prio), task0.period_ns,
                    (deadlines or {}).get(task0.name, task0.deadline_ns))
        C = max(wcet(cal, find_thread(cal, task.name)), wcet(worst_ai, find_thread(worst_ai, task.name)))
        per_trace = []
        for tl in (x for x in (cal, worst_ai, flood) if x is not None):
            groups: dict[str, list] = {}
            for t in tl.spans:
                p = tl.base_prio.get(t) or 0
                hp = max((sp.prio or 0) for sp in tl.spans[t])
                name = tl.names.get(t, str(t))
                if prios and name in prios and name != task.name:
                    hp = prios[name]
                if name == task.name or hp <= task.prio:
                    continue
                g = GOVERNOR_GROUP if name == "governor" else group_of(name, p)
                if name == AI:
                    continue                                  # the AI itself: analytic bound A1, not samples
                groups.setdefault(g, []).append(Demand(tl, t, task.prio))
            per_trace.append(groups)
        keys = sorted({k for g in per_trace for k in g})
        inter = {k: (lambda D, k=k: max(sum(d(D) for d in g.get(k, ())) for g in per_trace)) for k in keys}
        ai_can_preempt = PRIO_AI_HIGH > task.prio
        gov = inter.pop(GOVERNOR_GROUP, None)
        if ai_can_preempt:
            inter[AI_GROUP] = (lambda D, gov=gov: ai_pilot_bound(D, ai_budget, ai_period, overrun) + (gov(D) if gov else 0))
        f = lambda J: rta(C, J, inter, task.deadline_ns)[0]
        core, steps, terms = rta(C, 0, inter, task.deadline_ns)
        # jitter tolerance: the largest J (to 1 us) with R(J) <= D
        tol = None
        if core is not None and core <= task.deadline_ns:
            lo, hi = 0, task.deadline_ns
            while hi - lo > 1000:
                mid = (lo + hi) // 2
                r = f(mid)
                lo, hi = (mid, hi) if r is not None and r <= task.deadline_ns else (lo, mid)
            tol = lo
        naive = dict(inter)
        if AI_GROUP in naive:
            naive[AI_GROUP] = lambda D: min(D, math.ceil(D / (ai_period or AI_PERIOD_NS)) * (ai_budget or AI_BUDGET_NS))
        pr = Proof(task, C, terms.get(AI_GROUP, 0), core, tol, J_p999, J_max,
                   naive[AI_GROUP](core) if (AI_GROUP in naive and core) else 0, steps, terms)
        pr._f = f
        proofs.append(pr)
    return proofs


def suggest(cal: Timeline, worst_ai: Timeline, flood: Timeline | None = None) -> list[dict]:
    """Remedies, each with the verdict it gives. (1) the largest AI budget that makes every deadline hold on this
    platform; (2) move each safety thread the AI can preempt to just above the AI's priority."""
    out = []
    for period in (AI_PERIOD_NS, 2 * AI_PERIOD_NS):
        best = None
        for b in range(0, period // 2 + 1, 100_000):
            ps = prove(cal, worst_ai, flood, ai_budget=b, ai_period=period)
            if all(p.ai_safe for p in ps):
                best = b
            else:
                break
        out.append({"remedy": f"AI budget per {period / 1e6:g} ms", "value_ns": best,
                    "holds": best is not None and best > 0})
    lifted = {t.name: PRIO_AI_HIGH + 8 for t in TASKS if t.prio <= PRIO_AI_HIGH}
    if lifted:
        ps = prove(cal, worst_ai, flood, prios=lifted)
        out.append({"remedy": "priority: " + ", ".join(f"{k} -> {v}" for k, v in lifted.items()),
                    "prios": lifted, "holds": all(p.tolerance_ns is not None and p.tolerance_ns >= p.J_p999
                                                    for p in ps),
                    "ai_ns": {p.task.name: p.ai_ns for p in ps},
                    "tolerance_ns": {p.task.name: p.tolerance_ns for p in ps}})
    return out


def observed_worst(tl: Timeline, task: Task) -> tuple[int, int, int]:
    """(worst response, misses, cycles) for the task in a trace, response measured from the planned release."""
    tid = find_thread(tl, task.name)
    ms, _, cyc = analyze(tl, tid, task.deadline_ns, task.period_ns)
    worst = max((f - p for p, f in cyc), default=0)
    return worst, len(ms), len(cyc)


def to_json(proofs: list[Proof], fixed: bool, fuzz_file: str | None = None) -> dict:
    out = {"config": "fixed" if fixed else "designed", "tasks": [
        {"name": p.task.name, "prio": p.task.prio, "deadline_ms": p.task.deadline_ns / 1e6, "C_us": round(p.C / 1e3, 1),
         "ai_us": round(p.ai_ns / 1e3), "naive_ai_us": round(p.naive_ai_ns / 1e3),
         "core_us": None if p.core_ns is None else round(p.core_ns / 1e3),
         "tolerance_us": None if p.tolerance_ns is None else round(p.tolerance_ns / 1e3),
         "J_p999_us": round(p.J_p999 / 1e3), "J_max_us": round(p.J_max / 1e3),
         "ai_safe": p.ai_safe, "verdict": p.verdict,
         "terms_us": {k: round(v / 1e3) for k, v in p.terms.items() if v}} for p in proofs]}
    if fuzz_file and os.path.exists(fuzz_file):
        import json
        fz = json.load(open(fuzz_file))
        out["fuzz"] = {"trials": len(fz), "worst_ai_us": round(max(r["monitor"]["ai_ns"] for r in fz) / 1e3),
                       "broken": any(r["monitor"]["broken"] for r in fz),
                       "monitor_misses": sum(r["monitor"]["misses"] for r in fz),
                       "worst_monitor_us": round(max(r["monitor"]["worst_ns"] for r in fz) / 1e3)}
    return out


if __name__ == "__main__":
    import argparse, json
    ap = argparse.ArgumentParser()
    ap.add_argument("cal"); ap.add_argument("burn"); ap.add_argument("flood", nargs="?")
    ap.add_argument("--fixed", action="store_true"); ap.add_argument("--json")
    a = ap.parse_args()
    cal, worst = load(a.cal), load(a.burn)
    fl = load(a.flood) if a.flood else None
    if a.json:
        ps = prove(cal, worst, fl, prios={"monitor": 46} if a.fixed else None)
        fz = os.path.join(os.path.dirname(a.json), f"fuzz-{'fixed' if a.fixed else 'designed'}.json")
        json.dump(to_json(ps, a.fixed, fz), open(a.json, "w"), indent=1)
        print("wrote", a.json)
        sys.exit(0)
    us = lambda v: "none" if v is None else f"{v / 1e3:.0f} us"
    for p in prove(cal, worst, fl, prios={"monitor": 46} if a.fixed else None):
        print(f"{p.task.name} (prio {p.task.prio}, deadline {p.task.deadline_ns / 1e6:g} ms): C={us(p.C)}  "
              f"bound with no platform jitter={us(p.core_ns)}  AI adds at most {us(p.ai_ns)} "
              f"(configured budget would claim {us(p.naive_ai_ns)})")
        print(f"     jitter tolerance {us(p.tolerance_ns)}; this host: p99.9 {us(p.J_p999)}, max {us(p.J_max)} "
              f"-> {p.verdict}")
        for k, v in p.terms.items():
            if v:
                print(f"     eta[{k}] = {us(v)}")
        for tl, nm in ((cal, "normal"), (worst, "AI burning")):
            w, m, n = observed_worst(tl, p.task)
            print(f"     observed ({nm}): worst {us(w)}, {m} misses in {n} cycles")
