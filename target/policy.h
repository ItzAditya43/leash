/* The pilot's policy. Placeholder planner: visits pick/place stations, steps 1 cm per 20 ms toward the next one.
 * (Replaced by the neural-network policy in policy_nn.h.) */
#ifndef POLICY_H
#define POLICY_H
#include <math.h>
struct policy { int goal; int dwell; };
static const double STATIONS[][2] = {{0.62, 0.30}, {0.20, 0.65}, {-0.45, 0.40}, {0.20, 0.65}};
#define NSTATIONS (int)(sizeof STATIONS / sizeof STATIONS[0])
static inline void policy_init(struct policy *p) { p->goal = 0; p->dwell = 0; }
static inline void policy_step(struct policy *p, double x, double y, double *nx, double *ny) {
    double gx = STATIONS[p->goal][0], gy = STATIONS[p->goal][1], dx = gx - x, dy = gy - y, d = hypot(dx, dy);
    if (d < 0.01) {
        if (++p->dwell > 15) { p->goal = (p->goal + 1) % NSTATIONS; p->dwell = 0; }
        *nx = gx; *ny = gy;
        return;
    }
    double s = d < 0.02 ? 1 : 0.02 / d;
    *nx = x + dx * s; *ny = y + dy * s;
}
#endif
