/* leashtap: streams /dev/leash to stdout N times a second from ONE long-lived, low-priority process (prio 10, on the
 * CPU the safety threads don't use). The dashboard used to run `cat` 20 times a second; creating processes that fast
 * loads the QNX kernel and showed up as extra deadline misses in the control loop. */
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include "leash.h"
int main(int argc, char **argv) {
    int hz = argc > 1 ? atoi(argv[1]) : 20;
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)2);          /* CPU 1 */
    struct sched_param sp = {.sched_priority = 10};
    pthread_setschedparam(pthread_self(), SCHED_RR, &sp);
    int fd = open("/dev/leash", O_RDONLY);
    if (fd < 0) { perror("open /dev/leash"); return 1; }
    char buf[1024];
    setvbuf(stdout, NULL, _IOLBF, 0);
    for (int64_t t = now_ns();; t += 1000000000LL / hz) {
        sleep_until(t);
        lseek(fd, 0, SEEK_SET);
        ssize_t n = read(fd, buf, sizeof buf - 1);
        if (n <= 0) return 1;
        buf[n] = 0;
        if (fputs(buf, stdout) < 0) return 0;
    }
}
