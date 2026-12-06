#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a full-chain C harness (gate + level tracker + EMA) from the real freq.c,
once with the new graded big-step hold and once with it disabled (= old behaviour)."""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src", "main", "drivers", "freq.c")
OUTDIR = os.path.join(ROOT, "logs", "analysis_20261127")
src = open(SRC, encoding="utf-8").read()

defs = "\n".join(re.findall(r"#define FREQ_(?:SLEW|LEVEL)_\w+\s+[^\n]+", src))

def grab(name, endmark):
    m = re.search(r"(static [\w ]*%s\(.*?\n\{.*?\n\})\n\n" % re.escape(name), src, re.S)
    if not m:
        raise SystemExit("function %s not found" % name)
    return m.group(1)

f_update = grab("freqUpdateSlewHold", None)
f_acceptref = grab("freqAcceptRef", None)
f_accept = grab("freqAcceptPeriod", None)
f_sep = grab("freqLevelSeparation", None)
f_level = re.search(r"(static FAST_CODE float freqFilterLevel\(.*?\n\{.*?\n\})", src, re.S).group(1)

harness = r'''
#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <math.h>
#include <string.h>

#define FAST_CODE
#define UINT16_MAX 65535u
static inline float constrainf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

typedef struct {
    float    clock;
    uint32_t prescaler;
    uint32_t period;
    uint32_t periodRef;
    uint16_t slewStrikes;
    uint16_t slewHoldStrikes;
    int8_t   slewDir;
    float    level[2];
    float    levelDwell[2];
    float    levelCand;
    uint8_t  levelValid;
    uint8_t  levelCur;
    uint16_t levelRun;
    uint16_t levelCandEv;
    uint16_t levelAge;
    uint16_t levelAlive;
    float    levelOut;
    bool     levelOutValid;
    bool     levelHeld;
    uint8_t  levelReject;
} freqInputPort_t;

__DEFINES__

__F_UPDATE__
__F_ACCEPTREF__
__F_ACCEPT__
__F_SEP__
__F_LEVEL__

/* ---------------- simulation ---------------- */
static unsigned rs = 12345u;
static double ru(void) { rs = rs*1664525u + 1013904223u; return ((rs>>8)&0xFFFFFF)/16777216.0; }
static double rn(void) { double u1 = ru()+1e-9, u2 = ru(); return sqrt(-2.0*log(u1))*cos(6.2831853*u2); }

#define F_NOM      1465.0f      /* nominal electrical frequency */
#define T_TICK     6.58e6f      /* clock/prescaler of the real configuration */
#define T_GRID     0.046f       /* quantisation grid as a fraction of the period */
#define DT         (1.0f/F_NOM)

typedef double (*truefn)(double t);

static double f_steady(double t) { (void)t; return F_NOM; }
static double f_wander(double t) { return F_NOM * (1.0 + 0.004*sin(6.2831853*0.5*t)); }   /* governor slow hunt */
static double f_ramp(double t)   { return (t >= 3.0 && t <= 8.0) ? F_NOM*(1.0 + 0.02*(t-3.0)) : F_NOM; }
static double f_spool(double t)  { return t < 6.0 ? F_NOM*(t/6.0) : F_NOM; }

typedef struct { double *t, *f; int n; } sig_t;

/* Period generator.
   mode bits: 1 = quantised dither (levels N/N+1 with dwells), 2 = per-edge alternating,
              4 = garbage bursts, 8 = single spikes */
static void gen(sig_t *s, double dur, truefn fn, int mode, double burstStep, double burstMs, double burstHz)
{
    int cap = (int)(dur / (double)DT * 1.05) + 1000;
    s->t = malloc(sizeof(double)*cap); s->f = malloc(sizeof(double)*cap); s->n = 0;
    double t = 0.0, dwell = 0.0, next_burst = 1.0, next_spike = 0.5;
    int level = 0, in_burst = 0;
    while (t < dur && s->n < cap) {
        double ft = fn(t);
        if (ft < 1.0) { t += 1e-3; continue; }
        double T = (double)T_TICK / ft;                    /* true period, ticks */
        double Tgrid = T * T_GRID, q = T / Tgrid, N = floor(q), frac = q - N;
        double rep;
        if (mode & 2) { level ^= 1; rep = (level ? N+1 : N) * Tgrid; }
        else if (mode & 1) {
            if (dwell <= 0.0) {                             /* hold each level 20..250 ms, duty = frac */
                level ^= 1;
                dwell = (level ? frac : (1.0-frac)) * (0.020 + 0.230*ru()) * 20.0;  /* scale to ~20..250ms worth */
                dwell = (level ? frac : (1.0-frac)) * (0.020 + 0.230*ru());
            }
            rep = (level ? N+1 : N) * Tgrid;
            dwell -= DT;
        }
        else rep = T;
        rep *= (1.0 + 0.005*rn());                          /* per-edge jitter */
        if (mode & 4) {                                     /* garbage burst: wrong period for burstMs */
            if (!in_burst && t >= next_burst) { in_burst = (int)(burstMs/1e3 / DT); next_burst += 1.0/burstHz; }
            if (in_burst > 0) { rep = (double)T_TICK / (ft * burstStep); in_burst--; }
        }
        if (mode & 8) { if (t >= next_spike) { rep *= 0.5; next_spike += 0.5; } }
        t += rep / T_TICK;
        s->t[s->n] = t; s->f[s->n] = (double)T_TICK / rep; s->n++;
    }
}

typedef struct { double *out; int n; int flipOn; int accepted; } res_t;

static void run(const sig_t *s, double truefn_, res_t *r)
{
    (void)truefn_;
    freqInputPort_t in; memset(&in, 0, sizeof(in));
    in.clock = T_TICK; in.prescaler = 1;
    in.levelAge = FREQ_LEVEL_ALIVE_MAX; in.levelAlive = FREQ_LEVEL_ALIVE_MIN;
    in.periodRef = 0; in.slewHoldStrikes = FREQ_SLEW_HOLD_MIN;
    r->out = malloc(sizeof(double)*s->n); r->n = s->n; r->flipOn = 0; r->accepted = 0;
    float freq = 0.0f;
    for (int i = 0; i < s->n; i++) {
        double ft = s->f[i];
        uint32_t period = (uint32_t)((double)T_TICK / ft + 0.5);
        float f = in.clock / (in.prescaler * period);
        if (freqAcceptPeriod(&in, period, f)) {
            r->accepted++;
            in.period = period;
            if (f < 25.0f) f = 0.0f;
            if (f < 10000.0f) {
                float level = freqFilterLevel(&in, f);
                if (in.levelHeld) r->flipOn++;
                freq += (level - freq) / 8.0f;
            }
        }
        r->out[i] = freq;
    }
}

static void stats(const char *name, const sig_t *s, truefn fn, res_t *r)
{
    double se = 0, mx = 0, step = 0; int cnt = 0;
    for (int i = 0; i < s->n; i++) {
        double tr = T_TICK / ((double)T_TICK / fn(s->t[i]));   /* true frequency */
        double e = r->out[i] - tr;
        if (s->t[i] > 2.0) { se += e*e; if (fabs(e) > mx) mx = fabs(e); cnt++; }
        if (i && s->t[i] > 2.0) { double d = fabs(r->out[i]-r->out[i-1]); if (d > step) step = d; }
    }
    double sd = sqrt(se/cnt);
    printf("%-26s sd %6.2f Hz (%5.2f%%)  max err %7.1f Hz (%5.2f%%)  max step %6.1f Hz  flipOn %5.1f%%  accepted %d/%d\n",
           name, sd, sd/F_NOM*100.0, mx, mx/F_NOM*100.0, step,
           100.0*r->flipOn/r->accepted, r->accepted, s->n);
}

int main(void)
{
    static sig_t s; static res_t r;
    struct { const char *n; truefn f; int mode; double dur, step, bms, bhz; } sc[] = {
        {"wander+dither",            f_wander, 1, 20.0, 0, 0, 0},
        {"wander+dither 29ms +61%",  f_wander, 1|4, 20.0, 1.61, 29, 0.2},
        {"wander+dither 100ms +17%", f_wander, 1|4, 20.0, 1.17, 100, 0.2},
        {"wander+dither spikes",     f_wander, 1|8, 20.0, 0, 0, 0},
        {"ramp +2%/s",               f_ramp,   1, 14.0, 0, 0, 0},
        {"spool-up 0->100%",         f_spool,  1, 12.0, 0, 0, 0},
        {"alternating dither",       f_steady, 2, 10.0, 0, 0, 0},
        {"alternating + garbage",    f_steady, 2|4, 10.0, 1.61, 29, 0.2},
    };
    for (unsigned i = 0; i < sizeof(sc)/sizeof(sc[0]); i++) {
        rs = 12345u;
        gen(&s, sc[i].dur, sc[i].f, sc[i].mode, sc[i].step, sc[i].bms, sc[i].bhz);
        run(&s, 0, &r);
        stats(sc[i].n, &s, sc[i].f, &r);
        free(s.t); free(s.f); free(r.out);
    }
    return 0;
}
'''

body = harness.replace("__DEFINES__", defs).replace("__F_UPDATE__", f_update) \
              .replace("__F_ACCEPTREF__", f_acceptref).replace("__F_ACCEPT__", f_accept) \
              .replace("__F_SEP__", f_sep).replace("__F_LEVEL__", f_level)

open(r"C:\project\rotorflight-firmware\logs\analysis_20261127\gate_test_new.c", "w", encoding="utf-8").write(body)

# old variant: disable the graded big-step branch
old = body.replace("    if (relStep > fmaxf(FREQ_SLEW_BIG_STEP, FREQ_SLEW_BIG_MARGIN * dither)) {",
                   "    if (0 && relStep > fmaxf(FREQ_SLEW_BIG_STEP, FREQ_SLEW_BIG_MARGIN * dither)) {")
if old == body:
    raise SystemExit("could not disable the big-step branch")
open(r"C:\project\rotorflight-firmware\logs\analysis_20261127\gate_test_old.c", "w", encoding="utf-8").write(old)
print("generated gate_test_new.c / gate_test_old.c")
