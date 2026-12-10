#include <stdio.h>
#include <time.h>
#include <sys/neutrino.h>
int main(void){ struct _clockperiod cp; ClockPeriod(CLOCK_REALTIME,NULL,&cp,0);
  struct timespec r; clock_getres(CLOCK_MONOTONIC,&r);
  printf("ClockPeriod nsec=%lu fract=%ld ; clock_getres MONOTONIC=%ld ns\n",(unsigned long)cp.nsec,(long)cp.fract,r.tv_nsec); return 0;}
