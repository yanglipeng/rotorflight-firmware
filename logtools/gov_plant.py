#!/usr/bin/env python3
"""Stage 2: plant identification from throttle steps (spool-up / setpoint jumps).

These transients run under the throttle-tracking slewer, i.e. the governor
output follows a rate-limited ramp rather than the PID, so hs(t) responds to a
known u(t).  Fitting hs(t) = K * (1-exp(-(t-T)/tau)) gives K, tau, T directly
from the raw log - no closed-loop assumptions.
"""
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_model import load, resample, welch, FS

def step_windows(d, lo=0.25, hi=0.90):
    """Find ramp-up transients: motor rising fast, headspeed rising."""
    t = d["t"]; m = d["motor0"]; hs = d["headspeed"]
    w = int(0.15*FS)
    ms = np.convolve(m, np.ones(w)/w, mode="same")
    dm = np.gradient(ms, 1/FS)
    rising = (dm > 15.0) & (hs > 400) & (hs < 2300)
    segs = []; i = 0; N = len(t)
    while i < N:
        if rising[i]:
            j = i
            while j < N and rising[j]:
                j += 1
            if t[j-1]-t[i] > 0.3:
                segs.append((i, j))
            i = j
        else:
            i += 1
    return segs

def fit_first_order(t, u, hs):
    """Grid search T, tau, K on hs = hs0 + K*(usmooth(t-T) convolved exp)."""
    best = None
    for T in np.arange(0.00, 0.16, 0.004):
        for tau in np.arange(0.02, 0.60, 0.01):
            n = int(T*FS); a = np.exp(-1/(tau*FS))
            us = np.concatenate([np.full(n, u[0]), u[:len(u)-n]]) if n else u
            y = np.zeros_like(us); acc = 0.0
            for k in range(len(us)):
                acc = acc*a + (1-a)*us[k]
                y[k] = acc
            A = np.vstack([np.ones_like(y), y]).T
            coef, *_ = np.linalg.lstsq(A, hs, rcond=None)
            res = hs - A@coef
            sse = np.dot(res, res)
            if best is None or sse < best[0]:
                best = (sse, T, tau, coef[1], coef[0])
    return best

if __name__ == "__main__":
    for fn in sys.argv[1:]:
        d = resample(load(fn))
        print("="*78); print(fn)
        print(f"{'t0':>6s} {'dt':>5s} {'u0->u1':>13s} {'hs0->hs1':>14s} {'K rpm/permille':>15s} "
              f"{'tau':>6s} {'T':>6s}")
        res = []
        for i0, i1 in step_windows(d):
            seg = slice(i0, i1)
            t = d["t"][seg]-d["t"][i0]
            u = d["motor0"][seg]; hs = d["headspeed"][seg]
            if hs[-1]-hs[0] < 150 or u[-1]-u[0] < 30:
                continue
            sse, T, tau, K, c0 = fit_first_order(t, u, hs)
            res.append((K, tau, T))
            print(f"{d['t'][i0]:6.1f} {t[-1]:5.2f} {u[0]:6.0f}->{u[-1]:5.0f} "
                  f"{hs[0]:6.0f}->{hs[-1]:6.0f} {K:15.3f} {tau:6.3f} {T:6.3f} "
                  f"  sse/hs^2={sse/len(t)/np.var(hs):.4f}")
        if res:
            print(f"  median: K={np.median([r[0] for r in res]):.3f} "
                  f"tau={np.median([r[1] for r in res]):.3f}s T={np.median([r[2] for r in res]):.3f}s")
