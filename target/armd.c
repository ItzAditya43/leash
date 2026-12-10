/* armd: the robot arm. Two hard real-time threads, both on CPU 0:
 *   ctl      FIFO 50, every 1 ms (deadline 1 ms): read the governor-approved target (seqlock, no locks), inverse
 *            kinematics, slew-limited joint targets, PD torques, integrate the arm's dynamics one step.
 *   monitor  FIFO 30, every 5 ms (deadline 5 ms): sweep both links against the keep-out zone and the joint-speed limit;
 *            on a violation, latch an emergency stop.
 * If the target is stale (the AI stopped sending approved commands) the arm holds where it is.
 * Creates the shared memory "/leash". Run first. */
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "leash.h"

static struct leash_shm *S;
static volatile sig_atomic_t stop;
static void on_sig(int s) { (void)s; stop = 1; }

static void set_fifo(int prio) {
    struct sched_param sp = {.sched_priority = prio};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void ik(double x, double y, double *q1, double *q2) {
    double c2 = (x * x + y * y - L1 * L1 - L2 * L2) / (2 * L1 * L2);
    if (c2 > 1) c2 = 1;
    if (c2 < -1) c2 = -1;
    *q2 = acos(c2);                                   /* elbow down */
    *q1 = atan2(y, x) - atan2(L2 * sin(*q2), L1 + L2 * cos(*q2));
}

static void *ctl(void *unused) {
    (void)unused;
    pin_cpu0();
    set_fifo(PRIO_CTL);
    pthread_setname_np(0, "ctl");
    const double dt = 1e-3, J = 0.04, B = 0.25, KP = 9.0, KD = 0.9, SLEW = 2.5;  /* rad/s max joint-target slew */
    double q1 = 0.9, q2 = 1.2, w1 = 0, w2 = 0, r1 = q1, r2 = q2;
    int64_t t = tick_start(CTL_PERIOD_NS);
    while (!stop) {
        sleep_until(t);
        int64_t woke = now_ns();
        /* read the approved target (seqlock) */
        double tx, ty;
        int64_t ap;
        unsigned s0;
        do {
            s0 = atomic_load(&S->tseq);
            tx = S->tx; ty = S->ty; ap = S->approved_ns;
        } while ((s0 & 1) || s0 != atomic_load(&S->tseq));
        int mode = S->mode;
        if (mode != MODE_ESTOP)
            mode = (ap && now_ns() - ap < STALE_NS) ? MODE_FOLLOW : MODE_HOLD;
        if (mode == MODE_FOLLOW) {
            double g1, g2;
            ik(tx, ty, &g1, &g2);
            double d1 = g1 - r1, d2 = g2 - r2, m = SLEW * dt;
            r1 += d1 > m ? m : d1 < -m ? -m : d1;
            r2 += d2 > m ? m : d2 < -m ? -m : d2;
        } else {
            r1 = q1; r2 = q2;                         /* hold / e-stop: stay where we are */
        }
        double tau1 = KP * (r1 - q1) - KD * w1, tau2 = KP * (r2 - q2) - KD * w2;
        if (mode == MODE_ESTOP) { tau1 = -3 * w1; tau2 = -3 * w2; }   /* brake */
        w1 += (tau1 - B * w1) / J * dt; w2 += (tau2 - B * w2) / J * dt;
        q1 += w1 * dt; q2 += w2 * dt;
        double ex = L1 * cos(q1) + L2 * cos(q1 + q2), ey = L1 * sin(q1) + L2 * sin(q1 + q2);
        int64_t resp = now_ns() - (t + LEAD_NS);   /* from the release (the tick) */
        atomic_fetch_add(&S->sseq, 1);
        S->q1 = q1; S->q2 = q2; S->w1 = w1; S->w2 = w2; S->ex = ex; S->ey = ey;
        if (S->mode != MODE_ESTOP) S->mode = mode;
        S->ctl_cycles++;
        if (resp > S->ctl_worst_ns) S->ctl_worst_ns = resp;
        if (resp > CTL_DEADLINE_NS) S->ctl_misses++;
        atomic_fetch_add(&S->sseq, 1);
        t = next_release(t, woke, CTL_PERIOD_NS);
        while (t + LEAD_NS < now_ns()) { t += CTL_PERIOD_NS; S->ctl_cycles++; S->ctl_misses++; }  /* skipped = missed */
    }
    return NULL;
}

/* Distance work: sample both links densely against the keep-out rectangle. */
static int links_hit_keepout(double q1, double q2) {
    int hit = 0;
    for (int i = 0; i <= 400; i++) {
        double s = i / 400.0, x, y;
        x = s * L1 * cos(q1); y = s * L1 * sin(q1);
        hit |= in_keepout(x, y);
        x = L1 * cos(q1) + s * L2 * cos(q1 + q2); y = L1 * sin(q1) + s * L2 * sin(q1 + q2);
        hit |= in_keepout(x, y);
    }
    return hit;
}

static void *monitor(void *unused) {
    (void)unused;
    pin_cpu0();
    const char *mp = getenv("LEASH_MON_PRIO");             /* 30 = as designed, 46 = Leash's fix */
    set_fifo(mp ? atoi(mp) : PRIO_MON);
    pthread_setname_np(0, "monitor");
    int64_t t = tick_start(MON_PERIOD_NS);
    while (!stop) {
        sleep_until(t);
        int64_t woke = now_ns();
        double q1, q2, w1, w2;
        unsigned s0;
        do {
            s0 = atomic_load(&S->sseq);
            q1 = S->q1; q2 = S->q2; w1 = S->w1; w2 = S->w2;
        } while ((s0 & 1) || s0 != atomic_load(&S->sseq));
        int bad = links_hit_keepout(q1, q2) || fabs(w1) > 6 || fabs(w2) > 6;
        for (int k = 0; k < 6; k++) bad |= links_hit_keepout(q1 + w1 * 0.01 * k, q2 + w2 * 0.01 * k); /* 50 ms ahead */
        if (bad && S->mode != MODE_ESTOP) { S->mode = MODE_ESTOP; S->estops++; }
        int64_t resp = now_ns() - (t + LEAD_NS);
        S->mon_cycles++;
        if (resp > S->mon_worst_ns) S->mon_worst_ns = resp;
        if (resp > MON_DEADLINE_NS) S->mon_misses++;
        t = next_release(t, woke, MON_PERIOD_NS);
        while (t + LEAD_NS < now_ns()) { t += MON_PERIOD_NS; S->mon_cycles++; S->mon_misses++; }
        while (t < now_ns()) t += MON_PERIOD_NS;
    }
    return NULL;
}

int main(int argc, char **argv) {
    double secs = argc > 1 ? atof(argv[1]) : 0;   /* 0 = run until SIGTERM */
    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    int fd = shm_open("/leash", O_RDWR | O_CREAT, 0666);
    if (fd < 0 || ftruncate(fd, sizeof *S) < 0) { perror("shm"); return 1; }
    S = mmap(0, sizeof *S, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (S == MAP_FAILED) { perror("mmap"); return 1; }
    memset(S, 0, sizeof *S);
    /* start with the target where the hand is, so the arm holds still until the AI sends something */
    S->ex = S->tx = L1 * cos(0.9) + L2 * cos(0.9 + 1.2);
    S->ey = S->ty = L1 * sin(0.9) + L2 * sin(0.9 + 1.2);
    pin_cpu0();
    pthread_t a, b;
    pthread_create(&a, NULL, ctl, NULL);
    pthread_create(&b, NULL, monitor, NULL);
    printf("armd: running\n");
    fflush(stdout);
    if (secs > 0) { sleep_until(now_ns() + (int64_t)(secs * 1e9)); stop = 1; }
    pthread_join(a, NULL);
    pthread_join(b, NULL);
    printf("armd: ctl %llu cycles, %llu misses, worst %.3f ms | monitor %llu cycles, %llu misses, worst %.3f ms | "
           "estops %llu\n", (unsigned long long)S->ctl_cycles, (unsigned long long)S->ctl_misses, S->ctl_worst_ns / 1e6,
           (unsigned long long)S->mon_cycles, (unsigned long long)S->mon_misses, S->mon_worst_ns / 1e6,
           (unsigned long long)S->estops);
    return 0;
}
