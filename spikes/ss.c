/* Spike: does SCHED_SPORADIC cap a CPU-hungry thread on QNX 8.0? hog = sporadic prio 30 (budget 2 ms / 10 ms, low 5);
 * meter = FIFO prio 20 counting loop iterations. Pinned to CPU 0. If the cap works, the meter gets ~80% of CPU. */
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include <stdlib.h>
#include <sys/neutrino.h>
static atomic_ulong hog_n, meter_n; static atomic_int stop;
static int64_t now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec*1000000000LL+t.tv_nsec;}
static void pin(void){ThreadCtl(_NTO_TCTL_RUNMASK,(void*)(uintptr_t)1);}
static void *hog(void*a){(void)a;pin();while(!stop)atomic_fetch_add(&hog_n,1);return 0;}
static void *meter(void*a){(void)a;pin();while(!stop)atomic_fetch_add(&meter_n,1);return 0;}
static void *baseline(void*a){(void)a;pin();int64_t e=now()+500000000;while(now()<e)atomic_fetch_add(&meter_n,1);return 0;}
int main(int argc,char**argv){ long bud_us=argc>1?atol(argv[1]):2000, per_us=argc>2?atol(argv[2]):10000;
  pin(); struct sched_param me={.sched_priority=60}; pthread_setschedparam(pthread_self(),SCHED_FIFO,&me);
  pthread_attr_t a; struct sched_param sp;
  /* baseline: meter alone for 0.5 s */
  pthread_attr_init(&a); pthread_attr_setinheritsched(&a,PTHREAD_EXPLICIT_SCHED); pthread_attr_setschedpolicy(&a,SCHED_FIFO);
  sp.sched_priority=20; pthread_attr_setschedparam(&a,&sp); pthread_t tb; pthread_create(&tb,&a,meter,0);
  struct timespec s1={1,0}; nanosleep(&s1,0); stop=1; pthread_join(tb,0); stop=0;
  unsigned long base=meter_n; meter_n=0;
  /* sporadic hog + meter for 1 s */
  pthread_attr_t h; pthread_attr_init(&h); pthread_attr_setinheritsched(&h,PTHREAD_EXPLICIT_SCHED);
  pthread_attr_setschedpolicy(&h,SCHED_SPORADIC);
  struct sched_param ss={0}; ss.sched_priority=30; ss.sched_ss_low_priority=5; ss.sched_ss_max_repl=8;
  ss.sched_ss_repl_period.tv_sec=per_us/1000000; ss.sched_ss_repl_period.tv_nsec=(per_us%1000000)*1000; ss.sched_ss_init_budget.tv_nsec=bud_us*1000;
  pthread_attr_setschedparam(&h,&ss);
  pthread_t th,tm; int r=pthread_create(&th,&h,hog,0); if(r){printf("sporadic create failed: %d\n",r);return 1;}
  pthread_create(&tm,&a,meter,0);
  struct timespec s={1,0}; nanosleep(&s,0); stop=1; pthread_join(th,0); pthread_join(tm,0);
  printf("budget %ld us / period %ld us: configured %.1f%%, hog got %.1f%%\n", bud_us, per_us, 100.0*bud_us/per_us, 100.0*(base-meter_n)/base);
  return 0;}
