/* leashd: the safety governor, a QNX resource manager at /dev/leash. It is the only way to command the arm.
 *
 *   write "move X Y\n"     the AI asks to move the hand to (X, Y) metres. Accepted only if the point is reachable,
 *                          the straight path from the current target avoids the keep-out zone, the jump is at most
 *                          JUMP_MAX, and the client stays under RATE_MAX commands/s. Rejected moves return EACCES.
 *   write "chaos MODE\n"   host: tell the pilot to misbehave (none hang burn flood rogue crash grab).
 *   write "reset\n"        host: clear an emergency stop.
 *   read                   one line of JSON: arm state, deadlines, governor counters, pilot restarts.
 *
 * QNX message passing runs this handler at the priority of the client that sent the message, so a low-priority (or
 * budget-exhausted) AI cannot make the governor do work at a high priority. */
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/mman.h>
#include "leash.h"

#define JUMP_MAX 0.30
#define RATE_MAX 200.0          /* commands per second, token bucket */

static struct leash_shm *S;
static double tokens = RATE_MAX;
static int64_t last_tok;

static int path_clear(double x0, double y0, double x1, double y1) {
    for (int i = 0; i <= 50; i++) {
        double s = i / 50.0;
        if (in_keepout(x0 + (x1 - x0) * s, y0 + (y1 - y0) * s)) return 0;
    }
    return 1;
}

static int govern_move(double x, double y) {
    int64_t t = now_ns();
    tokens += (t - last_tok) / 1e9 * RATE_MAX;
    if (tokens > RATE_MAX) tokens = RATE_MAX;
    last_tok = t;
    if (tokens < 1) { S->rej_rate++; return EBUSY; }
    tokens -= 1;
    /* judge the move from where the hand is now, not from the last target */
    double hx, hy;
    unsigned s0;
    do {
        s0 = atomic_load(&S->sseq);
        hx = S->ex; hy = S->ey;
    } while ((s0 & 1) || s0 != atomic_load(&S->sseq));
    if (!isfinite(x) || !isfinite(y) || !in_reach(x, y)) { S->rej_reach++; return EACCES; }
    if (!path_clear(hx, hy, x, y)) { S->rej_keepout++; return EACCES; }
    if (hypot(x - hx, y - hy) > JUMP_MAX) { S->rej_jump++; return EACCES; }
    atomic_fetch_add(&S->tseq, 1);
    S->tx = x; S->ty = y; S->approved_ns = t;
    atomic_fetch_add(&S->tseq, 1);
    S->accepted++;
    return EOK;
}

static int handle_line(char *ln) {
    double x, y;
    char word[16];
    if (sscanf(ln, "move %lf %lf", &x, &y) == 2) return govern_move(x, y);
    int bp, bl, be;
    if (sscanf(ln, "chaos burst %d %d %d", &bp, &bl, &be) == 3 && be > 0 && bl >= 0 && bp >= 0) {
        S->burst_phase_us = bp; S->burst_len_us = bl; S->burst_every_ms = be; S->chaos = CH_BURST;
        return EOK;
    }
    if (sscanf(ln, "chaos %15s", word) == 1) {
        for (int i = 0; i < CH__N; i++)
            if (!strcmp(word, chaos_names[i])) { S->chaos = i; return EOK; }
        return EINVAL;
    }
    if (!strncmp(ln, "reset", 5)) { S->mode = MODE_HOLD; return EOK; }
    S->rej_parse++;
    return EINVAL;
}

static int io_write(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb) {
    int st = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (st != EOK) return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;
    size_t n = _IO_WRITE_GET_NBYTES(msg);
    char buf[512];
    if (n >= sizeof buf) n = sizeof buf - 1;
    if (resmgr_msgread(ctp, buf, n, sizeof msg->i) < 0) return errno;
    buf[n] = 0;
    int rc = EOK;
    for (char *save = NULL, *ln = strtok_r(buf, "\n", &save); ln; ln = strtok_r(NULL, "\n", &save)) {
        int r = handle_line(ln);
        if (r != EOK) rc = r;
    }
    if (rc != EOK) return rc;
    _IO_SET_WRITE_NBYTES(ctp, _IO_WRITE_GET_NBYTES(msg));
    return EOK;
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb) {
    int st = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (st != EOK) return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;
    char buf[1024];
    unsigned s0;
    double ex, ey, q1, q2;
    int mode;
    do {
        s0 = atomic_load(&S->sseq);
        ex = S->ex; ey = S->ey; q1 = S->q1; q2 = S->q2; mode = S->mode;
    } while ((s0 & 1) || s0 != atomic_load(&S->sseq));
    int len = snprintf(buf, sizeof buf,
        "{\"t\":%.6f,\"x\":%.4f,\"y\":%.4f,\"q1\":%.4f,\"q2\":%.4f,\"tx\":%.4f,\"ty\":%.4f,\"mode\":%d,"
        "\"ctl_cycles\":%llu,\"ctl_misses\":%llu,\"ctl_worst_us\":%.1f,\"mon_cycles\":%llu,\"mon_misses\":%llu,"
        "\"mon_worst_us\":%.1f,\"estops\":%llu,\"accepted\":%llu,\"rej_reach\":%llu,\"rej_keepout\":%llu,"
        "\"rej_jump\":%llu,\"rej_rate\":%llu,\"rej_parse\":%llu,\"chaos\":\"%s\",\"pilot_restarts\":%llu,"
        "\"last_restart_us\":%.1f,\"pilot_pid\":%d,\"burst\":[%d,%d,%d]}\n",
        now_ns() / 1e9, ex, ey, q1, q2, S->tx, S->ty, mode,
        (unsigned long long)S->ctl_cycles, (unsigned long long)S->ctl_misses, S->ctl_worst_ns / 1e3,
        (unsigned long long)S->mon_cycles, (unsigned long long)S->mon_misses, S->mon_worst_ns / 1e3,
        (unsigned long long)S->estops, (unsigned long long)S->accepted, (unsigned long long)S->rej_reach,
        (unsigned long long)S->rej_keepout, (unsigned long long)S->rej_jump, (unsigned long long)S->rej_rate,
        (unsigned long long)S->rej_parse, chaos_names[S->chaos < CH__N ? S->chaos : 0],
        (unsigned long long)S->pilot_restarts, S->last_restart_ns / 1e3, S->pilot_pid,
        S->burst_phase_us, S->burst_len_us, S->burst_every_ms);
    off_t off = ocb->offset;
    if (off >= len) { _IO_SET_READ_NBYTES(ctp, 0); return EOK; }
    size_t n = len - off;
    if (n > _IO_READ_GET_NBYTES(msg)) n = _IO_READ_GET_NBYTES(msg);
    ocb->offset += n;
    _IO_SET_READ_NBYTES(ctp, n);
    SETIOV(ctp->iov, buf + off, n);
    return _RESMGR_NPARTS(1);
}

int main(void) {
    int fd = shm_open("/leash", O_RDWR, 0);
    if (fd < 0) { perror("shm_open /leash (start armd first)"); return 1; }
    S = mmap(0, sizeof *S, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (S == MAP_FAILED) { perror("mmap"); return 1; }
    pin_cpu0();
    struct sched_param sp = {.sched_priority = PRIO_LEASHD};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    pthread_setname_np(0, "governor");
    last_tok = now_ns();

    dispatch_t *dpp = dispatch_create();
    static resmgr_connect_funcs_t cf;
    static resmgr_io_funcs_t iof;
    static iofunc_attr_t attr;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cf, _RESMGR_IO_NFUNCS, &iof);
    iof.read = io_read;
    iof.write = io_write;
    iofunc_attr_init(&attr, S_IFCHR | 0666, NULL, NULL);
    resmgr_attr_t ra = {.nparts_max = 1, .msg_max_size = 2048};
    if (resmgr_attach(dpp, &ra, "/dev/leash", _FTYPE_ANY, 0, &cf, &iof, &attr) == -1) {
        perror("resmgr_attach");
        return 1;
    }
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    printf("leashd: /dev/leash ready\n");
    fflush(stdout);
    for (;;) {
        if (!(ctp = dispatch_block(ctp))) { perror("dispatch_block"); return 1; }
        dispatch_handler(ctp);
    }
}
