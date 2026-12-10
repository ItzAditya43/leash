/* keeper: starts the pilot and restarts it the moment it dies. On QNX a crashed process is just a process: the
 * microkernel reclaims it and nothing else (arm, governor, monitor) is touched. Records how long the AI was gone:
 * from its death to the new pilot running. */
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>
#include "leash.h"

extern char **environ;

int main(int argc, char **argv) {
    const char *pilot = argc > 1 ? argv[1] : "./pilot";
    int fd = shm_open("/leash", O_RDWR, 0);
    if (fd < 0) { perror("shm_open /leash (start armd first)"); return 1; }
    struct leash_shm *S = mmap(0, sizeof *S, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (S == MAP_FAILED) { perror("mmap"); return 1; }
    pin_cpu0();
    struct sched_param sp = {.sched_priority = PRIO_KEEPER};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    pthread_setname_np(0, "keeper");
    printf("keeper: watching %s\n", pilot);
    fflush(stdout);
    int64_t died = 0;
    for (;;) {
        /* the pilot must not inherit our real-time priority: spawn it at a plain one, it confines itself */
        posix_spawnattr_t at;
        posix_spawnattr_init(&at);
        struct sched_param cp = {.sched_priority = 10};
        posix_spawnattr_setschedparam(&at, &cp);
        posix_spawnattr_setschedpolicy(&at, SCHED_RR);
        posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSCHEDPARAM | POSIX_SPAWN_SETSCHEDULER);
        pid_t pid;
        char *av[] = {(char *)pilot, NULL};
        if (posix_spawn(&pid, pilot, NULL, &at, av, environ)) { perror("posix_spawn"); sleep(1); continue; }
        posix_spawnattr_destroy(&at);
        S->pilot_pid = pid;
        if (died) {
            S->last_restart_ns = now_ns() - died;
            S->pilot_restarts++;
            printf("keeper: pilot restarted in %.0f us (restart #%llu)\n", S->last_restart_ns / 1e3,
                   (unsigned long long)S->pilot_restarts);
            fflush(stdout);
        }
        int status;
        while (waitpid(pid, &status, 0) < 0) {}
        died = now_ns();
        printf("keeper: pilot %d died (%s %d)\n", pid, WIFSIGNALED(status) ? "signal" : "exit",
               WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status));
        fflush(stdout);
        if (S->chaos == CH_CRASH) S->chaos = CH_NONE;   /* a crash is a one-off; the new pilot behaves */
    }
}
