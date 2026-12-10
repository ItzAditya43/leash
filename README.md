# Leash: provably safe AI on QNX 8.0

AI is moving into robots and cars, and AI is unpredictable: it hangs, floods, burns CPU, asks for dangerous moves,
crashes. Leash lets a neural network drive a robot arm on QNX 8.0 and **proves, from the kernel's own trace, that
nothing the AI does can make a safety thread miss its deadline**. Then it attacks its own proof with a timing fuzzer,
and writes the timing safety case.

![Leash dashboard: the AI asks for unsafe moves, the governor rejects them, the arm holds](docs/dashboard.png)

## What it found
The first design put the safety monitor (priority 30) below the AI (sporadic, priority 38, 2 ms per 10 ms). That
looks safe: the AI only gets 20% of the CPU. Leash's analysis said otherwise:

- QNX enforces a sporadic budget at clock-tick granularity, so the AI overruns it by about a tick (2.97 ms per 10 ms
  measured), and a window can catch **two budgets back to back**. The fuzzer measured the AI taking **5.7 ms of a
  single monitor window**, 2.9x its budget. A proof from the configured budget would have claimed 2 ms.
- So the monitor's 5 ms deadline was **not guaranteed**, and the fuzzer produced real monitor misses.
- Leash searched for a remedy: no AI budget fixes it on this platform; **moving the monitor to priority 46** removes
  the AI from its analysis. Re-proven (the AI adds 0 µs) and re-attacked: 0 µs in every attack.

See the full [timing safety case](https://itzaditya43.github.io/leash/safety-case.html).

## How the AI is contained (all QNX mechanisms)
| Mechanism | What it enforces | Verified by |
|---|---|---|
| `SCHED_SPORADIC` | the AI runs at 38 for 2 ms per 10 ms, then at 5 | measured, attacked |
| `procnto -P 39` + drop root | an unprivileged process can't go above 39; the AI drops root after confining itself | "grab" attack: `SCHED_FIFO 63 -> Operation not permitted` |
| `procmgr_ability()` | PRIORITY / SCHEDULE abilities denied and locked | on its own this did **not** stop priority 63: that needs the ceiling |
| resource manager `/dev/leash` | the only path to the arm: reach, person zone, jump size, rate limit; stale -> hold | rogue / flood attacks |
| microkernel isolation + `keeper` | a crashed AI is just a dead process; restarted | 300-530 µs restarts |

## How the proof works
For each safety thread, response-time analysis for fixed-priority scheduling with release jitter:

    R = J + C + sum over every thread j that can preempt it:  eta_j(R)

- `C`: worst execution per job, measured from the kernel trace.
- `eta_j(D)`: the most CPU thread j can take in any window D. For system threads it's **measured** from the trace
  with a sliding window; for the AI it's the **sound sporadic bound** `min(D, B'*ceil((D+T-B')/T))` with
  `B' = budget + tick + J`, because samples alone get beaten by a harder attack (the fuzzer showed it).
- `J`: platform timer jitter, measured. The largest `J` that still meets the deadline is reported as the thread's
  jitter tolerance, so "safe on this platform" and "safe on a platform with jitter under X" are separate verdicts.

Then `fuzz.py` attacks: burn, flood, rogue, crash, hang, priority grab, and adversarial CPU bursts whose timing is
searched by hill climbing toward the most demand. Each trial is traced on QNX; any window where the AI took more
than the proven maximum would falsify the analysis, and Leash reports it.

## Results (QNX 8.0, x86_64, QEMU/KVM, 2 CPUs, everything pinned to CPU 0)
| | as designed (monitor 30) | with Leash's fix (monitor 46) |
|---|---|---|
| proven max AI delay to the monitor | 9.9 ms: **can miss** | **0 µs** |
| worst AI demand seen by the fuzzer | 5.7 ms in one window | 0 µs |
| control loop (1 kHz, prio 50) | AI adds 0 µs (proven) | AI adds 0 µs (proven) |

Honest limit: this QEMU host delivers timer ticks late now and then (p99.9 1.7 ms, the CPU idle at the time), so
about 0.3% of the 1 kHz loop's cycles miss with or without the AI. Leash reports that as a platform limit, not
hides it. On hardware with microsecond jitter the 1 ms deadline holds (its tolerance is 0.79 ms).

Things measured on real QNX 8.0 while building this:
- the clock tick on this VM is 999.76 µs, not 1 ms: a loop adding exactly 1 ms drifts and slips a whole tick about
  once per 860 cycles. Leash's threads use a tick-locked schedule (`target/leash.h`, `next_release`).
- running `cat` 20 times a second to stream telemetry loaded the kernel enough to triple the loop's misses; one
  long-lived low-priority reader (`leashtap`) fixed it.

## Run it
```sh
source ~/qnx800/qnxsdp-env.sh                      # QNX SDP 8.0 (free licence: see Jitterbug's codelab)
scripts/make_image.sh ~/leashvm ~/.ssh/id_ed25519.pub   # mkqnximage + procnto -P 39
scripts/run_vm.sh ~/leashvm &                       # ssh on localhost:2222
make -C target                                      # armd leashd pilot keeper leashtap (qcc)
cd host
export LEASH_KEY=~/.ssh/id_ed25519
python3 dashboard.py --fixed                        # http://127.0.0.1:8765, chaos buttons attack the AI
python3 -c "import target; target.deploy(); [target.trial(n, c, secs=4) for n, c in (('cal','none'),('burn','burn'),('flood','flood'))]"
python3 prove.py ../traces/cal.txt ../traces/burn.txt ../traces/flood.txt          # as designed
python3 prove.py ../traces/cal.txt ../traces/burn.txt ../traces/flood.txt --fixed
python3 fuzz.py  ../traces/cal.txt ../traces/burn.txt ../traces/flood.txt --trials 30 [--fixed]
python3 report.py ../traces/cal.txt ../traces/burn.txt ../traces/flood.txt          # docs/safety-case.html
```
Retrain the AI: `python3 train/train_policy.py` (numpy; writes `target/policy_nn.h`).

## Layout
| Path | |
|---|---|
| `target/armd.c` | arm physics + 1 kHz control (`ctl`) + safety monitor; shared memory, seqlocks, tick-locked schedule |
| `target/leashd.c` | the governor: QNX resource manager `/dev/leash` |
| `target/pilot.c`, `policy*.h` | the AI: neural-network policy (4-32-32-2, 1,282 parameters), confines itself, chaos modes |
| `target/keeper.c` | restarts the AI |
| `target/leashtap.c` | telemetry streamer for the dashboard |
| `host/prove.py` | measurement + response-time analysis + remedies |
| `host/fuzz.py` | timing fuzzer |
| `host/report.py` | timing safety case |
| `host/dashboard.*` | live view |
| `host/jitterbug/` | trace engine from [Jitterbug](https://github.com/ItzAditya43/jitterbug) (traceprinter parser, timelines) |
| `train/train_policy.py` | trains the AI and exports C |

## Licence
MIT
