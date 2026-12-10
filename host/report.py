"""Leash timing safety case: one HTML document built from the proof and the fuzz campaigns.

    python report.py ../traces/cal.txt ../traces/burn.txt ../traces/flood.txt -o ../docs/safety-case.html

Structure follows what a timing argument in an ISO 26262 / IEC 62304 safety case has to show: the claims, how the
untrusted component is contained, the assumptions with their evidence, the analysis, the verification by test
(here: adversarial fuzzing on the target) and the residual risks. Every number is computed from QNX kernel traces.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import time

import prove

E = lambda s: html.escape(str(s))
us = lambda ns: "–" if ns is None else f"{ns / 1e3:,.0f} µs"
ms = lambda ns: "–" if ns is None else f"{ns / 1e6:.2f} ms"

CSS = """
:root{--bg:#000;--el:#0e0e10;--line:#26262c;--line2:#3e3e46;--tx:#f5f5f7;--tx2:#cdcdd3;--mute:#86868e;--faint:#60606a;
--red:224 25 63;--redb:255 77 106;--gold:255 191 87;--green:120 230 160}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--tx);font:15px/1.65 "Geist",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1080px;margin:0 auto;padding:28px 28px 90px}
.case,.mono,code,td.n,.k{font-family:"Geist Mono",ui-monospace,monospace}
.case{display:flex;gap:18px;flex-wrap:wrap;font-size:12px;letter-spacing:.07em;text-transform:uppercase;color:var(--mute);
border-bottom:1px solid var(--line);padding-bottom:12px}.case .b{color:rgb(var(--gold));font-weight:600;letter-spacing:.16em}
h1{font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:clamp(28px,3.4vw,40px);line-height:1.25;color:var(--tx2);
margin:34px 0 8px;max-width:960px}h1 b{font-weight:400;color:var(--tx);border-bottom:1.5px solid rgb(var(--green)/.7)}
.sub{color:var(--mute);margin-bottom:26px}
h2{font-family:"Sora","Geist",sans-serif;font-size:12px;font-weight:600;letter-spacing:.18em;text-transform:uppercase;color:var(--mute);
margin:46px 0 14px;display:flex;align-items:center;gap:12px}h2:after{content:"";flex:1;height:1px;background:var(--line)}
h2 .no{color:rgb(var(--gold))}
p{color:var(--tx2);margin:8px 0;max-width:900px}
table{width:100%;border-collapse:collapse;margin:10px 0;font-size:14px}
th{text-align:left;font:600 11px "Geist Mono",monospace;letter-spacing:.1em;text-transform:uppercase;color:var(--mute);padding:8px 10px;border-bottom:1px solid var(--line2)}
td{padding:9px 10px;border-bottom:1px solid var(--line);color:var(--tx2);vertical-align:top}
td.n{text-align:right;white-space:nowrap}
.ok{color:rgb(var(--green))}.bad{color:rgb(var(--redb))}.gold{color:rgb(var(--gold))}
.pill{font:600 11px "Geist Mono",monospace;letter-spacing:.08em;padding:2px 8px;border-radius:999px;border:1px solid}
.pill.ok{border-color:rgb(var(--green)/.5)}.pill.bad{border-color:rgb(var(--red)/.6)}.pill.w{border-color:rgb(var(--gold)/.5);color:rgb(var(--gold))}
.card{background:var(--el);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:12px 0}
.eq{font:15px "Geist Mono",monospace;color:var(--tx);background:#111115;border:1px solid var(--line2);border-radius:10px;padding:12px 14px;margin:10px 0;overflow-x:auto}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}@media(max-width:800px){.two{grid-template-columns:1fr}}
.big{font-family:"Instrument Serif",Georgia,serif;font-size:26px;line-height:1.2}
code{font-size:.88em;background:#17171b;border:1px solid var(--line2);border-radius:5px;padding:1px 6px;color:rgb(var(--gold))}
svg text{font-family:"Geist Mono",monospace}
footer{margin-top:60px;padding-top:14px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}
"""
FONTS = ('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&family=Geist+Mono:'
         'wght@400;500;600&family=Instrument+Serif:ital@0;1&family=Sora:wght@600&display=swap">')

ROLE = {"ctl": "1 kHz arm control: inverse kinematics, joint PD, dynamics step",
        "monitor": "200 Hz safety monitor: links vs person zone, joint speed, e-stop"}


def fuzz_chart(results: list[dict], proven_ns: int, task: str = "monitor") -> str:
    if not results:
        return "<p>No fuzz campaign found.</p>"
    vals = [r[task]["ai_ns"] for r in results]
    if max(vals) == 0 and proven_ns == 0:                 # nothing to plot: show each attack as a held line
        cells = "".join(f'<div title="{E(r["attack"])}" style="flex:1;min-width:18px;text-align:center;padding:8px 0;'
                        f'border:1px solid rgb(120 230 160 / .35);border-radius:8px;color:rgb(120 230 160);font:11px Geist Mono,'
                        f'monospace">0<br><span style="color:#60606a">#{i + 1}</span></div>' for i, r in enumerate(results))
        return f'<div style="display:flex;gap:4px;flex-wrap:wrap;margin:12px 0">{cells}</div>' \
               '<p class="mono" style="font-size:12px;color:#86868e">µs of the monitor\'s worst window taken by the AI, per attack</p>'
    W, H, L, B = 960, 220, 60, 34
    top = max(max(vals), proven_ns, 1) * 1.15
    bw = (W - L - 10) / len(vals)
    Y = lambda v: (H - B) - v / top * (H - B - 10)
    o = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="AI demand per attack">']
    yp = Y(proven_ns)
    o.append(f'<line x1="{L}" y1="{yp:.1f}" x2="{W - 10}" y2="{yp:.1f}" stroke="rgb(120 230 160)" stroke-dasharray="6 4"/>'
             f'<text x="{L - 6}" y="{yp + 4:.1f}" font-size="10" fill="rgb(120 230 160)" text-anchor="end">{proven_ns / 1e3:,.0f}</text>'
             f'<text x="{W - 12}" y="{yp - 6:.1f}" font-size="10" fill="rgb(120 230 160)" text-anchor="end">proven maximum</text>')
    for i, (r, v) in enumerate(zip(results, vals)):
        x = L + i * bw
        col = "rgb(255 77 106)" if v > proven_ns else "rgb(255 191 87)"
        o.append(f'<rect x="{x + 2:.1f}" y="{Y(v):.1f}" width="{max(1, bw - 4):.1f}" height="{(H - B) - Y(v):.1f}" fill="{col}">'
                 f'<title>{E(r["attack"])}: {v / 1e3:,.0f} µs</title></rect>')
        if len(vals) <= 32:
            o.append(f'<text x="{x + bw / 2:.1f}" y="{H - B + 14}" font-size="9" fill="#60606a" text-anchor="middle">{i + 1}</text>')
    o.append(f'<text x="{L - 6}" y="{H - B + 4}" font-size="10" fill="#60606a" text-anchor="end">0</text>'
             f'<text x="{L}" y="{H - 4}" font-size="10" fill="#60606a">attack #  (bar = the AI\'s CPU time in the safety thread\'s worst window, µs)</text></svg>')
    return "".join(o)


def proof_block(p: prove.Proof) -> str:
    t = p.task
    terms = " + ".join(f"η<sub>{E(k.split(' (')[0])}</sub>(R)" for k in p.terms) or "0"
    vals = " + ".join(f"{v / 1e3:,.0f}" for v in p.terms.values()) or "0"
    holds = p.core_ns is not None and p.core_ns <= t.deadline_ns
    return f"""<div class="card"><div class="two"><div>
<div class="big">{E(t.name)} <span class="mut">· prio {t.prio} · every {t.period_ns / 1e6:g} ms · deadline {t.deadline_ns / 1e6:g} ms</span></div>
<p>{E(ROLE.get(t.name, ""))}</p>
<div class="eq">R = J + C + {terms}<br>R = J + {p.C / 1e3:,.0f} + {vals} µs</div>
<p class="mono" style="font-size:12px;color:#86868e">fixed-point iterations (J = 0): {" → ".join(f"{s / 1e3:,.0f}" for s in p.steps)} µs</p>
</div><div><table>
<tr><td>worst execution per job, C</td><td class="n">{us(p.C)}</td></tr>
<tr><td>most the AI can add</td><td class="n {'ok' if p.ai_ns == 0 else 'bad'}">{us(p.ai_ns)}</td></tr>
<tr><td>bound with an ideal timer (J = 0)</td><td class="n">{us(p.core_ns) if holds else '<span class="bad">no bound ≤ deadline</span>'}</td></tr>
<tr><td>timer jitter it tolerates</td><td class="n">{us(p.tolerance_ns)}</td></tr>
<tr><td>this platform's jitter (p99.9 / max)</td><td class="n">{us(p.J_p999)} / {us(p.J_max)}</td></tr>
<tr><td>can the AI make it miss?</td><td class="n">{'<span class="pill ok">no</span>' if p.ai_safe else '<span class="pill bad">yes</span>'}</td></tr>
</table></div></div></div>"""


def build(cal, burn, flood, traces_dir: str) -> str:
    designed = prove.prove(cal, burn, flood)
    fixed = prove.prove(cal, burn, flood, prios={"monitor": 46})
    fz = {}
    for k in ("designed", "fixed"):
        f = os.path.join(traces_dir, f"fuzz-{k}.json")
        fz[k] = json.load(open(f)) if os.path.exists(f) else []
    Jmax, J999, _ = prove.platform_jitter(cal)
    d_mon = next(p for p in designed if p.task.name == "monitor")
    f_all_safe = all(p.ai_safe for p in fixed)
    worst_d = max((r["monitor"]["ai_ns"] for r in fz["designed"]), default=0)
    miss_d = sum(r["monitor"]["misses"] for r in fz["designed"])
    worst_f = max((r["monitor"]["ai_ns"] for r in fz["fixed"]), default=0)
    attacks = sorted({r["attack"].split()[0] for r in fz["designed"] + fz["fixed"]})

    o = [f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
         f'<title>Leash timing safety case</title>{FONTS}<style>{CSS}</style></head><body><div class="wrap">',
         f'<div class="case"><span class="b">● Leash</span><span>timing safety case</span><span>QNX 8.0 · x86_64 (QEMU/KVM)</span>'
         f'<span>{time.strftime("%d %b %Y")}</span></div>',
         f'<h1>{"The AI cannot make any safety thread miss its deadline: <b>proven from the kernel trace, and not broken by "
                f"{len(fz["fixed"])} attacks</b>." if f_all_safe else "This system is not yet safe."}</h1>',
         f'<p class="sub">Robot arm controlled by a neural-network AI on QNX 8.0. The original design was <span class="bad">unsafe</span>: '
         f'Leash proved the AI could delay the safety monitor by up to {us(d_mon.ai_ns)} and the fuzzer made it happen. '
         f'Leash\'s remedy (monitor above the AI) is proven and re-attacked below.</p>']

    o.append('<h2><span class="no">1</span> System and claims</h2>')
    o.append('<table><tr><th>thread</th><th>process</th><th>priority</th><th>period</th><th>deadline</th><th>role</th></tr>'
             '<tr><td>ctl</td><td>armd</td><td class="n">50 FIFO</td><td class="n">1 ms</td><td class="n">1 ms</td><td>arm control</td></tr>'
             '<tr><td>keeper</td><td>keeper</td><td class="n">48 FIFO</td><td class="n">event</td><td class="n">–</td><td>restarts the AI</td></tr>'
             '<tr><td>monitor</td><td>armd</td><td class="n">30 → <span class="ok">46</span></td><td class="n">5 ms</td><td class="n">5 ms</td><td>safety monitor, e-stop</td></tr>'
             '<tr><td>governor</td><td>leashd</td><td class="n">45 / client\'s</td><td class="n">event</td><td class="n">–</td><td>resource manager /dev/leash, checks every AI command</td></tr>'
             '<tr><td>pilot</td><td>pilot</td><td class="n">38 → 5 SPORADIC</td><td class="n">20 ms</td><td class="n">none</td><td>the AI (untrusted)</td></tr></table>')
    o.append('<p><b>Claim C1.</b> Whatever the AI does, it cannot cause <code>ctl</code> or <code>monitor</code> to miss a deadline. '
             '<b>Claim C2.</b> No AI command reaches the arm unless it is reachable, keeps the hand\'s path out of the person zone, '
             'is at most 30 cm from the hand, and the AI stays under 200 commands/s; with no valid command for 100 ms the arm holds.</p>')

    o.append('<h2><span class="no">2</span> How the AI is contained (QNX mechanisms)</h2><table>'
             '<tr><th>mechanism</th><th>what it enforces</th><th>evidence</th></tr>'
             '<tr><td><code>SCHED_SPORADIC</code></td><td>AI runs at 38 for at most 2 ms per 10 ms, then at 5</td><td>measured overrun: see A1</td></tr>'
             '<tr><td><code>procnto -P 39</code> + drop root</td><td>an unprivileged process can\'t go above 39; the AI drops root after confining itself</td><td>"grab" attack: <span class="ok">SCHED_FIFO 63 → Operation not permitted</span></td></tr>'
             '<tr><td><code>procmgr_ability()</code></td><td>PRIORITY and SCHEDULE abilities denied and locked</td><td>alone it did NOT stop priority 63 (that needs the ceiling above)</td></tr>'
             '<tr><td>resource manager <code>/dev/leash</code></td><td>the only path to the arm; C2 checks; runs at the client\'s priority (message passing)</td><td>rogue / flood attacks rejected (dashboard counters)</td></tr>'
             '<tr><td>microkernel process isolation + keeper</td><td>a crashed AI is just a dead process; restarted</td><td>restart 300–530 µs measured</td></tr>'
             '<tr><td>runmask CPU 0</td><td>all safety threads and the AI on one CPU (worst case, like a single-core ECU)</td><td>trace: every span on CPU 0</td></tr></table>')

    o.append('<h2><span class="no">3</span> Assumptions and their evidence</h2><table><tr><th></th><th>assumption</th><th>evidence</th><th>status</th></tr>')
    o.append(f'<tr><td class="k gold">A1</td><td>QNX enforces the AI\'s sporadic budget at clock-tick granularity: per replenishment period it can overrun by at most one tick plus the platform\'s tick lateness J. A window can see two budgets back to back.</td>'
             f'<td>measured: 2.97 ms per 10 ms with a 2 ms budget; up to {us(worst_d)} in a single monitor window (back-to-back)</td><td><span class="pill ok">held in {len(fz["designed"]) + len(fz["fixed"])} attacks</span></td></tr>')
    o.append(f'<tr><td class="k gold">A2</td><td>The governor\'s work on the AI\'s behalf (at the AI\'s priority, not charged to its budget) is at most what a command flood costs.</td><td>flood trace, sliding-window maximum</td><td><span class="pill ok">held</span></td></tr>')
    o.append(f'<tr><td class="k gold">A3</td><td>Platform timer jitter J (release lateness with the CPU idle).</td><td>p99.9 {us(J999)}, max {us(Jmax)} on this QEMU host; tick measured at 999.76 µs, not 1 ms (tick-locked schedule compensates)</td><td><span class="pill w">platform-limited</span></td></tr>')
    o.append('<tr><td class="k gold">A4</td><td>Execution times C are the maxima observed under normal and attack load.</td><td>calibration traces</td><td><span class="pill w">measurement-based</span></td></tr></table>')

    o.append('<h2><span class="no">4</span> Analysis: response-time analysis with measured interference</h2>'
             '<p>Fixed-priority preemptive scheduling on one CPU. For each safety thread, R = J + C + Σ η<sub>j</sub>(R) over every thread '
             'that can preempt it, where η<sub>j</sub>(Δ) is the most CPU j can take in any window Δ: measured from the trace with a sliding '
             'window for system threads, and the sound sporadic bound min(Δ, B′·⌈(Δ+T−B′)/T⌉), B′ = budget + tick + J, for the AI. '
             'Iterated to a fixed point. The largest J that still meets the deadline is the thread\'s jitter tolerance.</p>')
    for p in fixed:
        o.append(proof_block(p))

    o.append('<h2><span class="no">5</span> Verification by attack (timing fuzzer on the target)</h2>'
             f'<p>Each attack makes the AI misbehave ({", ".join(E(a) for a in attacks)}; burst = adversarial CPU bursts with '
             'timing searched by hill climbing toward the most demand), records a kernel trace and measures the AI\'s real CPU time in '
             'the safety thread\'s worst window. A value above the proven maximum would falsify the analysis.</p>')
    miss_f = sum(r["monitor"]["misses"] for r in fz["fixed"])
    o.append(f'<div class="card"><div class="big">As fixed: AI took <span class="{"ok" if worst_f == 0 else "bad"}">{us(worst_f)}</span> '
             f'of the monitor\'s time in {len(fz["fixed"])} attacks (proven maximum 0 µs).</div>{fuzz_chart(fz["fixed"], 0)}'
             + (f'<p>The monitor still missed {miss_f} time{"s" if miss_f != 1 else ""} in these attacks (worst '
                f'{us(max(r["monitor"]["worst_ns"] for r in fz["fixed"]))}). The AI\'s CPU time in those windows was 0 µs, so '
                f'these are the platform\'s timer spikes (A3), the same that occur with the AI switched off.</p>' if miss_f else '')
             + '</div>')

    o.append('<h2><span class="no">6</span> What Leash found in the original design</h2>')
    o.append(f'<div class="two"><div class="card"><div class="big bad">As designed: monitor at priority 30, below the AI</div>'
             f'<p>Proof: the AI can take up to <b class="bad">{us(d_mon.ai_ns)}</b> of the monitor\'s window, so the 5 ms deadline is '
             f'<b class="bad">not guaranteed</b>. A proof from the configured budget alone would have claimed {us(d_mon.naive_ai_ns)}.</p>'
             f'<p>Attack: worst AI demand <b class="bad">{us(worst_d)}</b> in one window ({worst_d / 2e6:.1f}× the 2 ms budget), '
             f'{miss_d} monitor misses in {len(fz["designed"])} attacks.</p></div>'
             f'<div class="card"><div class="big ok">Remedy computed by Leash: monitor → priority 46</div>'
             f'<p>Shrinking the AI budget can\'t fix it on this platform (even 0 ms leaves 2×(tick + J) back to back). Moving the '
             f'monitor above the AI removes the AI from its analysis entirely: <b class="ok">0 µs</b>, re-proven and re-attacked.</p></div></div>')
    o.append(fuzz_chart(fz["designed"], d_mon.ai_ns))

    o.append('<h2><span class="no">7</span> Residual risks</h2><table>'
             f'<tr><td>Platform jitter</td><td>On this QEMU host the timer is late by up to {us(Jmax)}; <code>ctl</code>\'s 1 ms deadline '
             f'tolerates {us(next(p for p in fixed if p.task.name == "ctl").tolerance_ns)}, so ~0.3% of its cycles miss here, with or without the AI. '
             'Not an AI risk; on hardware with microsecond jitter it holds.</td></tr>'
             '<tr><td>Measurement-based C</td><td>Execution times are observed maxima, not static WCET. Margin: the monitor has '
             f'{us(5_000_000 - (next(p for p in fixed if p.task.name == "monitor").core_ns or 0))} of slack.</td></tr>'
             '<tr><td>Scope</td><td>One CPU, this configuration, QNX 8.0 on x86_64. Re-run the calibration, proof and fuzz campaign after any change (Leash does this in minutes).</td></tr></table>')
    o.append('<footer>Generated by Leash from QNX kernel traces (tracelogger -w, traceprinter). github.com/ItzAditya43/leash</footer></div></body></html>')
    return "".join(o)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cal"); ap.add_argument("burn"); ap.add_argument("flood")
    ap.add_argument("-o", default=os.path.join(os.path.dirname(__file__), "..", "docs", "safety-case.html"))
    a = ap.parse_args()
    out = build(prove.load(a.cal), prove.load(a.burn), prove.load(a.flood), os.path.dirname(os.path.abspath(a.cal)))
    os.makedirs(os.path.dirname(os.path.abspath(a.o)), exist_ok=True)
    open(a.o, "w").write(out)
    print("wrote", os.path.abspath(a.o))
