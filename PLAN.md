# Leash: provably safe AI on QNX 8.0 (plan, 10 Dec 2026)

AI drives a robot arm. Leash proves, from real QNX kernel traces, that the machine's real-time deadlines hold no matter
what the AI does, attacks its own proof with a timing fuzzer, enforces the AI's limits with QNX mechanisms, and writes the
timing safety case. Second entry next to Jitterbug (rules allow multiple, substantially different submissions).
Category: Robotics & Medical. Bonus: Best Use of QNX-specific Technologies.

## Target side (QNX 8.0, C, all pinned for determinism)
| Process | Thread / prio | Role | QNX features |
|---|---|---|---|
| `armd` | `ctl` FIFO 50, 1 kHz, CPU 0 | 2-link arm physics + joint PD control; reads the governor-approved target from shared memory (seqlock); deadline 1 ms | shm_open, clock_nanosleep tick-aligned |
| `leashd` | FIFO 45 | resource manager `/dev/leash`: the ONLY way to command the arm. AI writes `move x y`; governor checks joint limits, speed, keep-out zone, freshness (stale > 50 ms -> safe hold). `cat /dev/leash` = status JSON. Telemetry stream `/dev/leash/telemetry` | resmgr_attach, iofunc, message passing, client-priority inheritance |
| `pilot` | SCHED_SPORADIC prio 40 / low 5, budget 2 ms per 10 ms | the AI: a neural-network policy (MLP trained on the host, inference in C on QNX) that picks targets for pick-and-place | SCHED_SPORADIC, procmgr_ability drops PRIORITY/SCHEDULE (can't escape its budget), no access to shm |
| `keeper` | FIFO 48 | spawns pilot, restarts it within ms of death | spawn, waitid / procmgr death event |
Chaos modes for the pilot (`/dev/leash` command `chaos <mode>` or signal): hang, burn (100% CPU), flood (10k writes/s), rogue
(targets inside keep-out / beyond limits), crash (SIGSEGV), priority grab (tries SCHED_FIFO 63: denied by ability).

## Host side (Python)
1. **Measure** (Jitterbug engine): per thread from traces: min inter-release (period), max execution per job (WCET),
   max CPU demand in any window of length D (arrival curve) for the sporadic AI, critical sections / blocking.
2. **Prove**: response-time analysis per CPU, fixed priority: R = C + B + sum over higher-prio j of eta_j(R), where eta_j
   is the MEASURED max demand of j in a window R (not the configured budget: QNX sporadic overruns, see spikes/ss.c
   results). Output guaranteed worst-case response per thread vs deadline, or "no bound" with the reason.
3. **Attack**: timing fuzzer runs chaos modes + adversarial burst patterns on the target, traces each trial, checks
   observed response <= proven bound. A violation = model wrong, reported.
4. **Certify**: generate the timing safety case (HTML/PDF): assumptions, measurements, proof steps, attack results,
   residual risks. Format follows the evidence an ISO 26262 / IEC 62304 timing argument needs.
5. **Live view**: dashboard (robot arm animation, cycle counter, deadline misses = 0, AI status, governor decisions,
   chaos buttons) streaming telemetry over ssh.

## Measured facts so far (QNX 8.0, QEMU/KVM)
- SCHED_SPORADIC works but overruns its budget: configured 20% (2/10 ms) -> 26.6%; 10% (1/10) -> 18.2%; 10% (5/50) -> 12.7%.
- No `aps` on QNX 8.0; SCHED_SPORADIC is the budget mechanism.
- ClockPeriod can't be changed (1 ms tick).
- The tick is NOT exactly 1 ms on QEMU: wake-up gaps median 999,758 ns (PIT: 999,848). A loop adding exactly 1 ms
  drifts and slips one tick ~1 cycle in 860 (Jitterbug: late-wakeup exactly 1.00 ms). Fix: tick-locked schedule
  (leash.h next_release: plan LEAD 250 us before the expected tick, re-lock after normal wake-ups, SLACK 200 us < LEAD).
- Remaining ~0.3% of ctl cycles late by 0.2-2 ms (rare 10 ms): CPU 0 idle the whole time, timer interrupt late =
  host delaying the VM (pinning QEMU to cores 12-15 and a prio-1 spin loop did not help; would need host root).
  Same with or without the AI. The proof treats it as measured release jitter J (platform assumption).
- procmgr_ability(PRIORITY) does NOT stop a root process setting prio 63: the PRIORITY ability only governs priorities
  above the unprivileged ceiling (default 63). Fix: boot procnto with -P 39 and the pilot drops root (uid 1000).
  Verified: pilot "tried SCHED_FIFO 63: Operation not permitted".
- Keeper restarts a crashed pilot in 300-530 us.
