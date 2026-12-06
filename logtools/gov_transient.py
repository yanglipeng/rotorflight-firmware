"""Transient (heavy-manoeuvre) governor analysis for one flight.

Everything here is measured from the blackbox export; nothing is assumed about
the configuration except what the log header states.

    node <skill>/scripts/bbread.js flight.bbl --csv dyn.csv \
        --fields time,headspeed,govTarget,govP,govI,govF,govSum,motor[0],\
rcCommand[3],"gyroADC[0]","gyroADC[1]","gyroADC[2]",Vbat

    python gov_transient.py dyn.csv --out results/
"""
import argparse
import json
import math
import os
import numpy as np


# ------------------------------------------------------------------ loading
def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True)
    names = {n.lower().replace("[", "").replace("]", ""): n for n in d.dtype.names}
    def c(*keys):
        for k in keys:
            n = names.get(k.lower().replace("[", "").replace("]", ""))
            if n:
                return d[n].astype(float)
        raise KeyError(keys)
    out = dict(
        t=c("t", "time"),
        N=c("headspeed"),
        tg=c("govTarget"),
        P=c("govP"),
        I=c("govI"),
        F=c("govF"),
        U=c("motor0", "motor[0]"),
        q=c("rcCommand3", "rcCommand[3]"),
        Vb=c("Vbat"),
    )
    # Vbat is logged in 0.01 V
    if np.median(out["Vb"]) > 1000:
        out["Vb"] = out["Vb"] / 100.0
    out["A"] = np.abs(out["q"] / 500.0)          # collective deflection, 0..1
    return out


def gs(x, sigma_ms):
    """Zero-phase Gaussian smoother (sigma in ms, 1 kHz data)."""
    k = int(4 * sigma_ms)
    xx = np.arange(-k, k + 1)
    w = np.exp(-0.5 * (xx / sigma_ms) ** 2)
    w /= w.sum()
    return np.convolve(x, w, "same")


# ------------------------------------------------------ controller gains
def pt2(x, fc, fs=1000.0):
    """2nd-order low-pass, bilinear transform (matches the firmware's LPF_PT2)."""
    w = 2 * math.pi * fc
    k = w / fs / 2
    d0 = 1 + k + k * k
    b0 = k * k / d0
    b1, b2 = 2 * b0, b0
    a1 = 2 * (k * k - 1) / d0
    a2 = (1 - k + k * k) / d0
    y = np.empty_like(x)
    x1 = x2 = y1 = y2 = 0.0
    for i in range(len(x)):
        v = b0 * x[i] + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1 = x1, x[i]
        y2, y1 = y1, v
        y[i] = v
    return y


def controller_gains(d):
    """Recover kp from the logged P term.

    The controller computes P = K*Kp*(target - filteredRPM)/fullHeadSpeed, so
    P is an exact linear function of the *filtered* error.  Regressing P on the
    raw error attenuates the slope by the filter's noise rejection (0.13 vs
    0.16 here), so the RPM is re-filtered first.  The cutoff is identified by
    maximising the correlation -- it comes out at 10 Hz, which is the firmware
    default for gov_rpm_filter.
    """
    t, N, tg = d["t"], d["N"], d["tg"]
    m = (N > 1500) & (tg > 1500)
    best = None
    for fc in (5, 8, 10, 12, 15, 20, 30):
        e = (tg - pt2(N, fc))[m]
        k = np.polyfit(e, d["P"][m], 1)
        r = np.corrcoef(e, d["P"][m])[0, 1]
        if best is None or r > best[3]:
            best = (k[0], k[1], fc, r)
    kp, icpt, fc, r = best

    I = d["I"]
    dI, ie = [], []
    idx = np.where(m)[0]
    edges = np.arange(t[idx][0], t[idx][-1], 1.0)
    e_raw = (tg - N)[m]
    for a, b in zip(edges[:-1], edges[1:]):
        s = (t[idx] >= a) & (t[idx] < b)
        if s.sum() > 500:
            dI.append(I[idx][s][-1] - I[idx][s][0])
            ie.append(e_raw[s].sum() * 0.0009)
    dI, ie = np.array(dI), np.array(ie)
    ki = float(np.sum(ie * dI) / np.sum(ie * ie))
    return dict(kp=float(kp), ki=ki, fc=fc, r_kp=float(r),
                n_win=len(dI), r_ki=float(np.corrcoef(ie, dI)[0, 1]))


# ------------------------------------------------------------- events
def events(d, t0, t1, target, slew_min=0.8):
    """Collective load slams: local maxima of d|collective|/dt."""
    t, A = d["t"], d["A"]
    seg = (t >= t0) & (t <= t1) & (np.abs(d["tg"] - target) < 40) & (d["N"] > 1500)
    As = gs(A, 25)
    dA = np.gradient(As, 0.0009)
    Ns = gs(d["N"], 30)
    er = d["tg"] - Ns
    loc = np.where((dA[1:-1] > dA[:-2]) & (dA[1:-1] >= dA[2:]) &
                   (dA[1:-1] > slew_min) & seg[1:-1])[0] + 1
    rows = []
    for k in loc:
        i0, i1 = k - int(0.20 / 0.0009), k + int(0.80 / 0.0009)
        if i0 < 0 or i1 >= len(t) or not seg[i0:i1].all():
            continue
        s = slice(i0, i1)
        rows.append(dict(
            t=float(t[k]), slew=float(dA[k]), A=float(A[k]),
            drop=float(er[s].max()), over=float(-er[s].min()),
            Pmax=float(d["P"][s].max()), Pmin=float(d["P"][s].min()),
            Fmax=float(d["F"][s].max()), Umax=float(d["U"][s].max()),
            dI=float(d["I"][s][-1] - d["I"][s][0]),
            Vsag=float(d["Vb"][i0] - d["Vb"][s].min()),
        ))
    return rows, seg, er, dA


def decay_tau(d, seg, er, A):
    """Closed-loop error decay time constant, from error episodes with a
    constant collective (so the load is not changing under the measurement)."""
    t = d["t"]
    res, i = [], 0
    while i < len(t) - 200:
        if seg[i] and abs(er[i]) > 45:
            j = i
            while j < len(t) - 1 and seg[j] and abs(er[j]) > 25 and abs(A[j] - A[i]) < 0.10:
                j += 1
            if j - i > 110:
                tt, ee = t[i:j] - t[i], er[i:j]
                ok = np.abs(ee) > 10
                if ok.sum() > 50:
                    k = np.polyfit(tt[ok], np.log(np.abs(ee[ok])), 1)[0]
                    if k < 0:
                        res.append(-1 / k)
            i = j + 50
        else:
            i += 1
    res = np.array([r for r in res if 0.03 < r < 2])
    return res


# ------------------------------------------------------------- reporting
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out", default="gov_transient")
    ap.add_argument("--target", type=float, default=None, help="headspeed to analyse")
    ap.add_argument("--t0", type=float, default=None)
    ap.add_argument("--t1", type=float, default=None)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    d = load(a.csv)
    N, tg, t = d["N"], d["tg"], d["t"]
    gov = (N > 1500) & (tg > 1500)
    target = a.target or float(np.median(tg[gov & (tg > 0.9 * np.percentile(tg[gov], 99))]))
    t0 = a.t0 if a.t0 is not None else float(t[gov & (np.abs(tg - target) < 40)][5])
    t1 = a.t1 if a.t1 is not None else float(t[gov & (np.abs(tg - target) < 40)][-5])
    seg = (t >= t0) & (t <= t1) & (np.abs(tg - target) < 40) & (N > 1500)

    g = controller_gains(d)
    full_hs = 0.23 * 1000 / g["kp"]        # from P = K*Kp*e/fullHS, K*Kp = gain*p/1000

    print("=== controller (measured)")
    print("  kp = %.4f permille/rpm   (r=%.4f, rpm filter id = %.0f Hz)"
          % (g["kp"], g["r_kp"], g["fc"]))
    print("  ki = %.4f permille/(rpm s)  (%d windows, r=%.4f)" % (g["ki"], g["n_win"], g["r_ki"]))
    print("  implied fullHeadSpeed = %.0f rpm" % full_hs)
    ratio = d["U"][gov] / (d["P"] + d["I"] + d["F"])[gov]
    print("  motor/(P+I+F) = %.5f +- %.5f  -> voltage comp %s"
          % (np.median(ratio), np.std(ratio),
             "OFF" if abs(np.median(ratio) - 1) < 0.005 else "ON"))

    print("\n=== error budget over %.0f s at %.0f rpm" % (t1 - t0, target))
    er = tg - N
    for th in (25, 50, 100):
        print("  |e| > %3d rpm : %5.2f %% of the time" % (th, 100 * (np.abs(er[seg]) > th).mean()))
    hp = er - gs(er, 200)
    print("  error content above ~0.8 Hz: %.1f rpm rms" % hp[seg].std())

    rows, seg2, er2, dA = events(d, t0, t1, target)
    R = {k: np.array([r[k] for r in rows]) for k in rows[0]}
    print("\n=== %d collective load slams" % len(rows))
    print("  droop  p50/p90/p99/max: %.0f / %.0f / %.0f / %.0f rpm"
          % (*np.percentile(R["drop"], [50, 90, 99]), R["drop"].max()))
    print("  overshoot after unload: %.0f / %.0f / %.0f rpm"
          % tuple(np.percentile(R["over"], [50, 90, 99])))
    print("  corr(droop, Vbat sag) = %+.3f" % np.corrcoef(R["drop"], R["Vsag"])[0, 1])
    print("  corr(droop, coll slew)= %+.3f" % np.corrcoef(R["drop"], R["slew"])[0, 1])
    print("  corr(overshoot, Vsag) = %+.3f" % np.corrcoef(R["over"], R["Vsag"])[0, 1])
    print("\n  %8s %6s %6s %6s %6s %6s %6s" %
          ("t", "slew", "droop", "over", "Pmax", "Umax", "Vsag"))
    for i in np.argsort(-R["drop"])[:8]:
        print("  %8.2f %6.2f %6.0f %6.0f %6.0f %6.0f %6.2f"
              % (R["t"][i], R["slew"][i], R["drop"][i], R["over"][i],
                 R["Pmax"][i], R["Umax"][i], R["Vsag"][i]))

    tau = decay_tau(d, seg, er2, d["A"])
    print("\n=== closed-loop error decay")
    print("  tau_cl = %.3f s  (n=%d, iqr %.3f-%.3f)"
          % (np.median(tau), len(tau), *np.percentile(tau, [25, 75])))

    # sensitivity identity: only P scales with kp, so L -> r*L and
    # tau_cl -> tau_cl * (1+L)/(1+r*L) with L = kp*K_u.
    K_u = 2.32          # rpm/permille, from iso-collective throttle maps
    L = g["kp"] * K_u
    print("  |L| = kp*K_u = %.2f  (K_u from the iso-collective throttle map)" % L)
    print("\n  kp x   L     tau_cl   overshoot/decay speed")
    for r in (1, 2, 3, 4, 5):
        tc = np.median(tau) * (1 + L) / (1 + r * L)
        print("   %.1f  %5.2f  %6.3f s   %+5.0f %%"
              % (r, r * L, tc, 100 * (tc / np.median(tau) - 1)))

    json.dump(dict(kp=g["kp"], ki=g["ki"], full_hs=full_hs, K_u=K_u, L=L,
                   tau_cl=float(np.median(tau)), n_events=len(rows),
                   droop_p50=float(np.percentile(R["drop"], 50)),
                   droop_max=float(R["drop"].max()),
                   corr_vsag=float(np.corrcoef(R["drop"], R["Vsag"])[0, 1])),
              open(os.path.join(a.out, "summary.json"), "w"), indent=1)
    print("\nwrote %s/summary.json" % a.out)


if __name__ == "__main__":
    main()
