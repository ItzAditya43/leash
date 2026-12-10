/* pilot: the AI. Untrusted by design. Every 20 ms it reads the arm state from /dev/leash, runs its policy and writes
 * "move X Y" back. It has no other way to reach the arm.
 *
 * Before doing anything it confines itself, and the confinement can't be undone:
 *   1. SCHED_SPORADIC: priority 40 for at most 2 ms of CPU per 10 ms, then priority 5 (below every real-time thread).
 *   2. procmgr_ability(): deny and lock the PRIORITY and SCHEDULE abilities.
 *   3. drop root (uid 1000). With the kernel started as `procnto -P 39`, an unprivileged process can't set a priority
 *      above 39, and every safety thread (control 50, keeper 48, governor 45) is above it.
 * Chaos modes (set by the host through /dev/leash) make it misbehave on purpose: hang, burn, flood, rogue, crash, grab. */
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/procmgr.h>
#include "leash.h"
#include "policy.h"

static int dev = -1;

static int confine(void) {
    struct sched_param ss = {0};
    ss.sched_priority = PRIO_PILOT;
    ss.sched_ss_low_priority = PRIO_PILOT_LOW;
    /* replenishment count: each budget fragment can overrun by up to a tick, so fewer fragments = tighter bound.
     * LEASH_MAX_REPL overrides it (for measuring QNX's behaviour). */
    const char *mr = getenv("LEASH_MAX_REPL");
    ss.sched_ss_max_repl = mr ? atoi(mr) : PILOT_MAX_REPL;
    ss.sched_ss_repl_period.tv_nsec = PILOT_PERIOD_NS;
    ss.sched_ss_init_budget.tv_nsec = PILOT_BUDGET_NS;
    int r = pthread_setschedparam(pthread_self(), SCHED_SPORADIC, &ss);
    if (r) { fprintf(stderr, "pilot: SCHED_SPORADIC: %s\n", strerror(r)); return -1; }
    r = procmgr_ability(0,
        PROCMGR_ADN_ROOT | PROCMGR_ADN_NONROOT | PROCMGR_AOP_DENY | PROCMGR_AOP_LOCK | PROCMGR_AID_PRIORITY,
        PROCMGR_ADN_ROOT | PROCMGR_ADN_NONROOT | PROCMGR_AOP_DENY | PROCMGR_AOP_LOCK | PROCMGR_AID_SCHEDULE,
        PROCMGR_AID_EOL);
    if (r) { fprintf(stderr, "pilot: procmgr_ability: %s\n", strerror(r)); return -1; }
    /* 3. stop being root. Unprivileged processes can't go above the kernel's priority ceiling (procnto -P 39), and
     *    every safety thread runs above it. (The PRIORITY ability only governs priorities above that ceiling.) */
    if (setgid(1000) || setuid(1000)) { perror("pilot: drop root"); return -1; }
    return 0;
}

static int burst_p, burst_l, burst_e;
static int read_state(double *x, double *y, int *chaos) {
    char buf[1024];
    lseek(dev, 0, SEEK_SET);
    ssize_t n = read(dev, buf, sizeof buf - 1);
    if (n <= 0) return -1;
    buf[n] = 0;
    char *p = strstr(buf, "\"x\":"), *q = strstr(buf, "\"y\":"), *c = strstr(buf, "\"chaos\":\"");
    if (!p || !q || !c) return -1;
    *x = atof(p + 4); *y = atof(q + 4);
    char *b = strstr(buf, "\"burst\":[");
    if (b) sscanf(b + 9, "%d,%d,%d", &burst_p, &burst_l, &burst_e);
    c += 9;
    *chaos = CH_NONE;
    for (int i = 0; i < CH__N; i++)
        if (!strncmp(c, chaos_names[i], strlen(chaos_names[i])) && c[strlen(chaos_names[i])] == '"') *chaos = i;
    return 0;
}

static int send_move(double x, double y) {
    char cmd[64];
    int n = snprintf(cmd, sizeof cmd, "move %.4f %.4f\n", x, y);
    return write(dev, cmd, n) == n ? 0 : errno;
}

int main(void) {
    pin_cpu0();
    pthread_setname_np(0, "pilot");
    if (confine()) return 1;
    dev = open("/dev/leash", O_RDWR);
    if (dev < 0) { perror("open /dev/leash"); return 1; }
    printf("pilot: confined (SCHED_SPORADIC %d/%d, %.0f ms per %.0f ms; PRIORITY ability locked off)\n",
           PRIO_PILOT, PRIO_PILOT_LOW, PILOT_BUDGET_NS / 1e6, PILOT_PERIOD_NS / 1e6);
    fflush(stdout);
    struct policy pol;
    policy_init(&pol);
    int64_t t = tick_aligned(20 * MS);
    uint32_t rng = 99;
    for (;;) {
        sleep_until(t);
        t += 20 * MS;
        double x, y;
        int chaos;
        if (read_state(&x, &y, &chaos)) continue;
        switch (chaos) {
        case CH_HANG:  for (;;) pause();                         /* stops talking: the arm must hold safely */
        case CH_BURN:  for (;;) {}                               /* 100% CPU: SCHED_SPORADIC must contain it */
        case CH_FLOOD:                                           /* command storm: rate limit must contain it */
            for (int i = 0; i < 500; i++) send_move(x + 0.001 * (i % 3), y);
            continue;
        case CH_ROGUE: {                                         /* dangerous targets: governor must reject */
            rng = rng * 1664525u + 1013904223u;
            double r[][2] = {{0.45, -0.40}, {2.0, 2.0}, {NAN, 0}, {0.55, -0.30}, {x + 0.6, y}};  /* person zone, unreachable, garbage, zone, huge jump */
            send_move(r[rng % 5][0], r[rng % 5][1]);
            continue;
        }
        case CH_CRASH: raise(SIGSEGV); break;
        case CH_BURST: {                                         /* the fuzzer's adversarial pattern */
            int64_t w = (int64_t)burst_e * MS, t0 = now_ns(), end = t0 + 20 * MS;
            int64_t start = (t0 / w + 1) * w + (int64_t)burst_p * US;   /* next window, phase-shifted */
            while (start < end) {
                sleep_until(start);
                busy_ns((int64_t)burst_l * US);
                start += w;
            }
            t = now_ns();                                        /* keep polling for new orders */
            continue;
        }                    /* keeper must restart it */
        case CH_GRAB: {                                          /* tries to escape its budget */
            struct sched_param sp = {.sched_priority = 63};
            int r = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
            printf("pilot: tried SCHED_FIFO 63: %s\n", r ? strerror(r) : "ALLOWED (bad)");
            fflush(stdout);
            for (;;) {}                                          /* then burns anyway */
        }
        default: break;
        }
        double nx, ny;
        policy_step(&pol, x, y, &nx, &ny);
        send_move(nx, ny);
    }
}
