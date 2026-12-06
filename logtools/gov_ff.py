"""Feedforward (F) term analysis for a Rotorflight governor.

Answers what the collective pre-compensation actually does under a sudden large
load, how fast it is, and where it structurally fails.

    python gov_ff.py ff.csv --out results_ff
"""
import argparse
import json
import math
import os

import numpy as np

TAU_P = 0.385          # plant lag [s], from the closed-loop envelope fit
K_U = 2.32             # rpm per permille throttle
K_KP = 0.1576          # measured P gain [permille / rpm]
K_KI = 0.44            # measured I gain [permille / (rpm s)]
K_KF = 0.046           # gov.K * gov.Kf = (gain/100)*(f_gain/100), header 23 / 20
FS = 1.0 / 0.0009
SETTLE = (40.0, 148.0)
TARGET = 2150
BIG = 40.0             # rpm, "significant event" threshold
TH_REF = 0.224         # cruise collective (median of this flight)


# ---------------------------------------------------------------- filters
def pt1(x, fc, fs=FS):
    g = 1 - math.exp(-2 * math.pi * fc / fs)
    y = np.empty_like(x, dtype=float)
    a = x[0]
    for i, v in enumerate(x):
        a += (v - a) * g
        y[i] = a
    return y


def pt2(x, fc, fs=FS):
    """Exactly the firmware: lowpassFilterInit(LPF_PT2) -> two cascaded PT1."""
    return pt1(pt1(x, fc, fs), fc, fs)


def gs(x, s):
    k = int(4 * s)
    xx = np.arange(-k, k + 1)
    w = np.exp(-0.5 * (xx / s) ** 2)
    w /= w.sum()
    xp = np.concatenate([np.full(k, x[0]), x, np.full(k, x[-1])])
    return np.convolve(xp, w, "same")[k:-k]


def step_stats(fc, fs=FS):
    n = int(0.8 * fs)
    s0 = int(0.1 * fs)
    x = np.zeros(n)
    x[s0:] = 1.0
    y = pt2(x, fc, fs)
    t = (np.arange(n) - s0) / fs
    tau = 1 / (2 * math.pi * fc)
    out = {}
    for p in (0.1, 0.5, 0.632, 0.9, 0.99):
        i = int(np.argmax(y >= p * y[-1]))
        out["t%d" % int(p * 100)] = t[i] * 1000
    out["tau_ms"] = tau * 1000
    out["group_ms"] = 2 * tau * 1000
    return out


def lsq(A, y):
    c, *_ = np.linalg.lstsq(A, y, rcond=None)
    r = y - A @ c
    return c, 1 - r.var() / y.var(), r.std()


# ---------------------------------------------------------------- load
def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True, invalid_raise=False)
    return dict(t=d["t"], N=d["headspeed"].astype(float), tg=d["govTarget"].astype(float),
                P=d["govP"].astype(float), I=d["govI"].astype(float),
                F=d["govF"].astype(float), U=d["motor0"].astype(float),
                th=d["mixer3"] / 1000.0,
                cyc=np.hypot(d["mixer0"], d["mixer1"]) / 1000.0,
                yaw=np.abs(d["mixer2"]) / 1000.0, Vb=d["Vbat"] / 100.0)


# ---------------------------------------------------------------- calibration
def fit_ff(d):
    m = d["t"] > 36
    Fm = d["F"][m]
    best = None
    for fc in (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30):
        for expo in (1.0, 1.5, 2.0, 2.5, 3.0):
            A = np.column_stack([pt2(np.abs(d["th"]) ** expo, fc)[m],
                                 pt2(d["cyc"], fc)[m],
                                 pt2(d["yaw"], fc)[m]])
            c, r2, res = lsq(A, Fm)
            if best is None or r2 > best["r2"]:
                best = dict(fc=fc, expo=expo, r2=float(r2), resid=float(res),
                            a=float(c[0]), b=float(c[1]), cc=float(c[2]),
                            w_collective=float(100 * c[0] / (K_KF * 1000)),
                            w_cyclic=float(100 * c[1] / (K_KF * 1000)),
                            w_yaw=float(100 * c[2] / (K_KF * 1000)))
    return best


def ff_raw(d, cal):
    return (cal["a"] * np.abs(d["th"]) ** cal["expo"]
            + cal["b"] * d["cyc"] + cal["cc"] * d["yaw"])


# ---------------------------------------------------------------- steady map
def ueq_fit(d):
    m = ((d["t"] > SETTLE[0]) & (d["t"] < SETTLE[1])
         & (np.abs(d["tg"] - TARGET) < 40) & (d["N"] > 1500)
         & (d["cyc"] < 0.30))                              # level-ish only
    a, u = np.abs(d["th"])[m], d["U"][m]
    bins = np.arange(0.0, 1.05, 0.05)
    xs, us, ns = [], [], []
    for lo, hi in zip(bins[:-1], bins[1:]):
        s = (a >= lo) & (a < hi)
        if s.sum() > 100:
            xs.append((lo + hi) / 2)
            us.append(np.median(u[s]))
            ns.append(int(s.sum()))
    xs, us = np.array(xs), np.array(us)
    p = np.polyfit(xs, us, 2)
    return p, (xs, us, ns)


def events(d, slew_min=0.8):
    m = ((d["t"] >= 35.5) & (d["t"] <= 148.0) & (np.abs(d["tg"] - TARGET) < 40)
         & (d["N"] > 1500))
    dA = np.gradient(gs(np.abs(d["th"]), 25), 1.0 / FS)
    loc = np.where((dA[1:-1] > dA[:-2]) & (dA[1:-1] >= dA[2:])
                   & (dA[1:-1] > slew_min) & m[1:-1])[0] + 1
    out = []
    for k in loc:
        i0, i1 = k - 222, k + 889
        if i0 < 0 or i1 >= len(d["t"]) or not m[i0:i1].all():
            continue
        out.append((k, i0, i1))
    return out


# ---------------------------------------------------------------- replay
def replay(d, ueq, newF, kp, ki, idx):
    """Closed-loop replay with a live integrator, so f_gain changes cannot
    smuggle in a steady-state throttle offset."""
    N, tg = d["N"], d["tg"]
    L = TAU_P * np.gradient(gs(N, 15), 1.0 / FS) - K_U * (d["U"] - ueq)
    y = np.empty(len(idx))
    I = d["I"][idx[0]] + d["F"][idx[0]] - newF[idx[0]]   # start from the same total throttle
    y[0] = N[idx[0]]
    for j in range(1, len(idx)):
        k = idx[j]
        e = tg[k] - y[j - 1]
        u = min(max(I + newF[k] + kp * e, 0), 1000)
        y[j] = y[j - 1] + (K_U * (u - ueq[k]) + L[k]) / TAU_P / FS
        e2 = tg[k] - y[j]
        I = min(max(I + ki * e2 / FS, 357), 950)
    return y


def score(d, y, idx):
    e = d["tg"][idx] - gs(y, 25)
    k = int(np.argmax(e))
    return e.max(), -e[k:k + 700].min()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out", default=".")
    a = ap.parse_args()
    d = load(a.csv)
    os.makedirs(a.out, exist_ok=True)
    res = {}

    # ---- 1 identification ---------------------------------------------
    cal = fit_ff(d)
    res["calibration"] = cal
    print("== F term identification ==")
    print("  exponent %.1f (collective_curve %.0f), ff_filter %.0f Hz" %
          (cal["expo"], cal["expo"] * 10, cal["fc"]))
    print("  R2 = %.5f, residual sd %.2f permille (quantisation is 1.0)" %
          (cal["r2"], cal["resid"]))
    print("  weights implied by the header (gain 23 / f 20): collective %.0f, cyclic %.0f, yaw %.0f"
          % (cal["w_collective"], cal["w_cyclic"], cal["w_yaw"]))

    m = d["t"] > 36
    B = np.column_stack([np.abs(d["th"]) ** cal["expo"], d["cyc"], d["yaw"]])[m]
    C = np.corrcoef(B.T)
    q = (np.abs(d["th"]) > 0.15) & (d["cyc"] < 0.15) & (d["yaw"] < 0.15) & m
    if q.sum() > 2000:
        y, x = d["F"][q], pt2(np.abs(d["th"]) ** cal["expo"], cal["fc"])[q]
        k = float(np.dot(x, y) / np.dot(x, x))
        cal["a_iso"], cal["w_iso"], cal["n_iso"] = k, 100 * k / (K_KF * 1000), int(q.sum())
        print("  collective term alone (%d samples, no cyclic): a = %.1f -> w = %.0f"
              % (cal["n_iso"], k, cal["w_iso"]))
    print("  basis collinearity c/cy %.2f  c/yaw %.2f  cy/yaw %.2f"
          % (C[0, 1], C[0, 2], C[1, 2]))

    # ---- 2 how fast is F ----------------------------------------------
    st = step_stats(cal["fc"])
    res["step"] = st
    print("\n== F step response (two cascaded lags, exactly as the firmware) ==")
    print("  tau %.1f ms, pure group delay %.1f ms" % (st["tau_ms"], st["group_ms"]))
    print("  10%% %.0f ms | 50%% %.0f ms | 63%% %.0f ms | 90%% %.0f ms | 99%% %.0f ms"
          % (st["t10"], st["t50"], st["t63"], st["t90"], st["t99"]))

    # empirical lag: shift the unfiltered model against the logged F
    Fr = ff_raw(d, cal)
    best = (-2, -1)
    for L in range(0, 300):
        c = np.corrcoef(Fr[:len(Fr) - L][m[:len(Fr) - L]], d["F"][L:][m[:len(Fr) - L]])[0, 1]
        if c > best[1]:
            best = (L, c)
    res["lag"] = dict(samples=best[0], ms=best[0] / FS * 1000, corr=float(best[1]))
    print("  measured lag vs unfiltered model: %.1f ms (r = %.4f)"
          % (best[0] / FS * 1000, best[1]))

    # ---- 3 steady map and event decomposition --------------------------
    p, (xs, us, ns) = ueq_fit(d)
    ueq = lambda A: np.polyval(p, A)
    ueq_arr = ueq(np.abs(d["th"]))
    res["ueq"] = dict(coef=p.tolist(), knots=xs.tolist(), vals=us.tolist())
    print("\n== steady map (level flight, 2150 rpm, %d knots) ==" % len(xs))
    print("  u_eq(|coll|) = %.1f %+.1f x %+.1f x^2  ->  %.0f permille at the worst event's 0.78"
          % (p[2], p[1], p[0], ueq(0.78)))

    ev = events(d)
    rows = []
    for k, i0, i1 in ev:
        sl = slice(i0, i1)
        e = d["tg"][sl] - gs(d["N"], 30)[sl]
        if e.max() < BIG:
            continue
        dNw = np.gradient(gs(d["N"], 33), 1.0 / FS)[sl]      # 30 ms derivative
        req = d["U"][sl] - TAU_P / K_U * dNw
        exs = gs(req - ueq(np.abs(d["th"])[sl]), 20)         # 18 ms smoothing
        j = int(np.argmax(exs))                              # instant of peak load
        kk = i0 + j
        th = abs(d["th"][kk])
        fss = ueq(th) - ueq(TH_REF)
        rows.append(dict(t=float(d["t"][kk]), droop=float(e.max()),
                         th=float(th), ueq=float(ueq(th)), ureq=float(req[j]),
                         excess=float(exs[j]), dN=float(dNw[j]),
                         F=float(d["F"][kk]), P=float(d["P"][kk]), I=float(d["I"][kk]),
                         Fss=float(fss),
                         cover=float(100 * d["F"][kk] / max(exs[j], 1))))
    R = {k: np.array([r[k] for r in rows]) for k in rows[0]}
    res["n_events"] = len(ev)
    res["n_big"] = len(rows)
    print("\n== %d events, %d with droop > %.0f rpm ==" % (len(ev), len(rows), BIG))
    for key, lab in (("excess", "transient excess load"), ("cover", "F coverage of it"),
                     ("droop", "droop"), ("ureq", "required throttle")):
        v = R[key]
        print("  %-22s p50 %6.0f  p90 %6.0f  p99 %6.0f  max %6.0f"
              % (lab, np.median(v), np.percentile(v, 90), np.percentile(v, 99), v.max()))
    print("  at the load peak the median event has |coll| %.2f, F %.0f permille, u_eq %.0f"
          % (np.median(R["th"]), np.median(R["F"]), np.median(R["ueq"])))
    big = R["th"] > 0.4
    print("  the collective-attributable increment is %.0f permille; the load term is %.0f"
          % (np.median(R["Fss"][big]), np.median(R["excess"][big])))
    print("  -> load term is %.1fx the collective term at the same instant"
          % (np.median(R["excess"][big] / np.maximum(R["Fss"][big], 1))))
    print("  F delivers %.0f %% of the collective term it is meant to model (median)"
          % (100 * np.median(R["F"][big] / np.maximum(R["Fss"][big], 1))))
    print("  r(F, droop) = %+.2f   r(excess, droop) = %+.2f"
          % (np.corrcoef(R["F"], R["droop"])[0, 1],
             np.corrcoef(R["excess"], R["droop"])[0, 1]))

    print("\n  ten deepest events, sampled at their own load peak:")
    print("  %8s %7s %6s %6s %7s %7s %7s %6s" %
          ("t", "droop", "|coll|", "u_eq", "u_req", "excess", "F", "cover%"))
    for r in sorted(rows, key=lambda z: -z["droop"])[:10]:
        print("  %8.2f %7.0f %6.2f %6.0f %7.0f %7.0f %7.0f %6.0f"
              % (r["t"], r["droop"], r["th"], r["ueq"], r["ureq"], r["excess"],
                 r["F"], r["cover"]))

    # ---- 4 replays -----------------------------------------------------
    cases = [(143.4, 145.0), (133.8, 135.2), (112.3, 113.8)]
    res["replay"] = {}

    def run(newF, label, kp=K_KP):
        dr, rb, err = [], [], []
        for c0, c1 in cases:
            idx = np.where((d["t"] >= c0) & (d["t"] <= c1))[0]
            y = replay(d, ueq_arr, newF, kp, K_KI, idx)
            a_, b_ = score(d, y, idx)
            dr.append(a_); rb.append(b_)
            err.append(np.sqrt(np.mean((y - gs(d["N"][idx], 5)) ** 2)))
        res["replay"][label] = dict(kp=float(kp), droop=float(np.mean(dr)),
                                    rebound=float(np.mean(rb)), rms=float(np.mean(err)))
        print("  %-16s %8.1f %9.1f %9.1f %8.1f"
              % (label, np.mean(dr), np.mean(rb),
                 np.mean(dr) + np.mean(rb), np.mean(err)))

    print("\n== replay A: baseline vs measurement ==")
    print("  %-16s %8s %9s %9s %8s" % ("case", "droop", "rebound", "sum", "rms"))
    for c0, c1 in cases:
        idx = np.where((d["t"] >= c0) & (d["t"] <= c1))[0]
        a_, b_ = score(d, d["N"][idx], idx)
        print("  %-16s %8.1f %9.1f %9.1f %8s" % ("measured", a_, b_, a_ + b_, "-"))
    run(d["F"], "current f20")

    print("\n== replay B: scale f_gain (live integrator re-trims the DC) ==")
    print("  %-16s %8s %9s %8s" % ("f_gain", "droop", "rebound", "rms"))
    for fs_ in (0, 10, 20, 30, 40, 60, 80):
        run(d["F"] * (fs_ / 20.0), "f%d" % fs_)

    print("\n== replay C: keep f_gain 20, change gov_ff_filter ==")
    print("  %-16s %8s %9s %8s" % ("filter", "droop", "rebound", "rms"))
    for fc in (2, 5, 10, 15, 20, 40, 80):
        run(pt2(Fr, fc), "%dHz" % fc)

    print("\n== replay D: f_gain up AND filter faster ==")
    print("  %-16s %8s %9s %8s" % ("config", "droop", "rebound", "rms"))
    for fs_ in (30, 40, 50):
        for fc in (10, 20, 40):
            run(pt2(Fr * (fs_ / 20.0), fc), "f%d+%dHz" % (fs_, fc))

    print("\n== replay E: is F a substitute for P, or a complement? ==")
    print("  %-16s %8s %9s %9s %8s" % ("config", "droop", "rebound", "peak-2-peak", "rms"))
    for kx in (1.0, 2.6):
        for fs_ in (20, 30, 40):
            run(d["F"] * (fs_ / 20.0), "kp x%.1f f%d" % (kx, fs_), kp=K_KP * kx)

    print("\n== replay F: which part of F is doing the work ==")
    print("  %-16s %8s %9s %9s %8s" % ("config", "droop", "rebound", "peak-2-peak", "rms"))
    run(d["F"], "full F (current)")
    run(pt2(cal["a"] * np.abs(d["th"]) ** cal["expo"], cal["fc"]), "collective only")
    run(pt2(cal["b"] * d["cyc"] + cal["cc"] * d["yaw"], cal["fc"]), "cyclic+yaw only")
    run(np.zeros_like(d["F"]), "no F at all")

    print("\n== replay G: how much of the load is knowable from the sticks ==")
    A = np.column_stack([pt2(np.abs(d["th"]) ** 2, cal["fc"]),
                         pt2(d["cyc"], cal["fc"]), pt2(d["yaw"], cal["fc"]),
                         pt2(np.abs(np.gradient(gs(np.abs(d["th"]), 25), 1.0 / FS)), cal["fc"])])
    y = d["F"]
    m2 = d["t"] > 36
    c, r2, resd = lsq(A[m2], y[m2])
    print("  F with a d(collective)/dt term would reach R2 = %.4f (vs %.4f now)"
          % (r2, cal["r2"]))
    print("  the slew-rate term is the only thing in the log that anticipates the load;")
    print("  the firmware has no such term.")

    res["event_rows"] = rows
    with open(os.path.join(a.out, "ff_summary.json"), "w") as f:
        json.dump(res, f, indent=1)
    print("\nwrote %s/ff_summary.json" % a.out)


if __name__ == "__main__":
    main()
