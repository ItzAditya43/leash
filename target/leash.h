/* Leash: shared definitions for the QNX 8.0 target programs (armd, leashd, pilot, keeper). */
#ifndef LEASH_H
#define LEASH_H
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <time.h>
#include <sys/neutrino.h>

#define MS 1000000LL
#define US 1000LL

/* The arm: two links in a plane, base at the origin. */
#define L1 0.50
#define L2 0.40
/* Keep-out zone (where a person works next to the arm): x in [KX0,KX1], y in [KY0,KY1]. */
#define KX0 0.30
#define KX1 0.62
#define KY0 -0.55
#define KY1 -0.25

/* Real-time contract (what Leash proves). */
#define CTL_PERIOD_NS   (1 * MS)
#define CTL_DEADLINE_NS (1 * MS)
#define MON_PERIOD_NS   (5 * MS)
#define MON_DEADLINE_NS (5 * MS)
#define PRIO_CTL     50
#define PRIO_KEEPER  48
#define PRIO_LEASHD  45
#define PRIO_PILOT   38     /* SCHED_SPORADIC high priority (<= the unprivileged ceiling, procnto -P 39) */
#define PRIO_PILOT_LOW 5    /* after the budget is spent */
#define PILOT_BUDGET_NS  (2 * MS)
#define PILOT_PERIOD_NS  (10 * MS)
#define PILOT_MAX_REPL   8
#define PRIO_MON     30
#define STALE_NS     (100 * MS)   /* no fresh approved command for this long -> safe hold */

enum mode { MODE_HOLD = 0, MODE_FOLLOW = 1, MODE_ESTOP = 2 };
enum chaos { CH_NONE, CH_HANG, CH_BURN, CH_FLOOD, CH_ROGUE, CH_CRASH, CH_GRAB, CH_BURST, CH__N };
static const char *const chaos_names[] = {"none", "hang", "burn", "flood", "rogue", "crash", "grab", "burst"};

/* Shared memory "/leash": written by armd (state) and leashd (target, counters). The pilot never maps it. */
struct leash_shm {
    /* governor-approved target, seqlock (leashd writes, armd reads) */
    atomic_uint tseq;
    double tx, ty;
    int64_t approved_ns;
    /* arm state (armd writes) */
    atomic_uint sseq;
    double q1, q2, w1, w2, ex, ey;
    int mode;
    uint64_t ctl_cycles, ctl_misses, mon_cycles, mon_misses, estops;
    int64_t ctl_worst_ns, mon_worst_ns;
    /* governor counters (leashd writes) */
    uint64_t accepted, rej_reach, rej_keepout, rej_jump, rej_rate, rej_parse;
    int chaos;            /* chaos mode requested from the host, read by the pilot through /dev/leash */
    int burst_phase_us, burst_len_us, burst_every_ms;   /* CH_BURST: burn len us starting phase us into every window */
    uint64_t pilot_restarts;
    int64_t last_restart_ns;   /* keeper: pilot death -> new pilot running */
    int pilot_pid;
};

static inline int64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static inline void sleep_until(int64_t t) {
    struct timespec ts = {.tv_sec = t / 1000000000, .tv_nsec = t % 1000000000};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {}
}
static inline void busy_ns(int64_t ns) {
    int64_t end = now_ns() + ns;
    while (now_ns() < end) {}
}
static inline void pin_cpu0(void) { ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1); }
/* QNX timers fire on the 1 ms tick: start a periodic schedule just before a tick. */
static inline int64_t tick_aligned(int64_t period) {
    sleep_until(now_ns() + MS);
    return now_ns() + period - 100 * US;
}
/* Tick-locked periodic schedule. QNX timers fire on the clock tick, and on a PC the tick is not exactly what
 * ClockPeriod() reports (QEMU/PIT: ~999.76 us measured, not 1 ms). Adding exactly `period` every cycle drifts against
 * the real tick until one wake-up slips a whole tick late (measured: ~1 cycle in 860). So we plan each cycle LEAD_NS
 * before the tick we expect, and after a normal wake-up re-lock to the tick we actually woke on. A genuinely late
 * wake-up (woke more than SLACK_NS after the expected tick) is not re-locked, so lateness still counts.
 * Response times are measured from the release, i.e. the expected tick = planned + LEAD_NS. */
#define LEAD_NS  (250 * US)
#define SLACK_NS (200 * US)   /* must stay below LEAD_NS, or a re-lock lands after the next tick */
static inline int64_t next_release(int64_t planned, int64_t woke, int64_t period) {
    int64_t lat = woke - (planned + LEAD_NS);             /* how late after the expected tick we woke */
    if (lat > -LEAD_NS && lat < SLACK_NS) return woke + period - LEAD_NS;
    return planned + period;
}
static inline int64_t tick_start(int64_t period) {       /* first planned point: LEAD_NS before a tick */
    sleep_until(now_ns() + MS);
    return now_ns() + period - LEAD_NS;
}

static inline int in_keepout(double x, double y) { return x >= KX0 && x <= KX1 && y >= KY0 && y <= KY1; }
static inline int in_reach(double x, double y) {
    double r2 = x * x + y * y, lo = (L1 - L2) + 0.03, hi = (L1 + L2) - 0.03;
    return r2 >= lo * lo && r2 <= hi * hi;
}
#endif
