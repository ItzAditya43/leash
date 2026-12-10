/* The pilot's policy: visits pick/place stations in turn; every 20 ms a neural network (policy_nn.h, trained on the
 * host by train/train_policy.py, inference here on QNX) decides the next hand move from (hand, goal). */
#ifndef POLICY_H
#define POLICY_H
#include <math.h>
#include "policy_nn.h"
struct policy { int goal; int dwell; };
static const double STATIONS[][2] = {{0.62, 0.30}, {0.20, 0.65}, {-0.45, 0.40}, {0.20, 0.65}};
#define NSTATIONS (int)(sizeof STATIONS / sizeof STATIONS[0])
static inline void policy_init(struct policy *p) { p->goal = 0; p->dwell = 0; }
static inline void policy_step(struct policy *p, double x, double y, double *nx, double *ny) {
    double gx = STATIONS[p->goal][0], gy = STATIONS[p->goal][1];
    if (hypot(gx - x, gy - y) < 0.01) {
        if (++p->dwell > 15) { p->goal = (p->goal + 1) % NSTATIONS; p->dwell = 0; }
        *nx = gx; *ny = gy;
        return;
    }
    double in[4] = {x, y, gx, gy}, out[2];
    nn_forward(in, out);
    *nx = x + out[0]; *ny = y + out[1];
}
#endif
