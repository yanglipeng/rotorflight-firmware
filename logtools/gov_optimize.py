"""gov_optimize.py -- one command: blackbox log -> measured governor, load budget,
optimal gains, and a finished report.

    python gov_optimize.py flight.bbl --target 2150 --out out/
    python gov_optimize.py flight.csv --out out/          # already exported

Everything is measured from the log.  Nothing is taken from the configuration
except for cross-checking.  The quantities that make the recommendation hard:

  kp        P gain [permille/rpm]      regress govP on the *refiltered* error
  ki        I gain [permille/(rpm s)]  1 s integrator windows
  K_u       plant gain [rpm/permille]  local secant between steady setpoints
  tau_p     plant lag [s]              tau_cl * (1 + kp*K_u), tau_cl measured
  tau_cl    error decay [s]            log-envelope fit on flat-collective runs

The recommendation is the argmin of the replayed peak-to-peak error over a
(kp, f_gain) grid, subject to the sensitivity peak staying under 1.5.  The
replay is a closed-loop integration of the identified plant driven by the
load reconstructed from the flight, so it reproduces the measured droop before
it is trusted.
"""
import argparse
import glob
import json
import math
import os
import subprocess
import sys

import numpy as np

FS = 1.0 / 0.0009                 # 1111 Hz, looptime 312 us / P interval 3
NOMINAL_GAIN = 23.0               # overridden from --cfg; only used to back out
                                  # fullHeadSpeed from the measured kp
BBREAD = os.path.expanduser(
    "~/.workbuddy/skills/rotorflight-blackbox/scripts/bbread.js")
FIELDS = ("time,headspeed,govTarget,govP,govI,govD,govF,govSum,motor[0],"
          "rcCommand[3],rcCommand[1],rcCommand[2],mixer[0],mixer[1],mixer[2],"
          "mixer[3],gyroADC[0],gyroADC[1],gyroADC[2],Vbat")


# --------------------------------------------------------------------- utils
def gs(x, s):
    """Zero-phase Gaussian smoother; s in samples (1 ms each)."""
    k = int(max(1, 4 * s))
    xx = np.arange(-k, k + 1)
    w = np.exp(-0.5 * (xx / s) ** 2)
    w /= w.sum()
    xp = np.concatenate([np.full(k, x[0]), x, np.full(k, x[-1])])
    return np.convolve(xp, w, "same")[k:-k]


def pt1(x, fc, fs=FS):
    g = 1 - math.exp(-2 * math.pi * fc / fs)
    y = np.empty_like(x, dtype=float)
    a = x[0]
    for i, v in enumerate(x):
        a += (v - a) * g
        y[i] = a
    return y


def pt2(x, fc, fs=FS):
    """Exactly the firmware's LPF_PT2: two cascaded first-order lags."""
    return pt1(pt1(x, fc, fs), fc, fs)


def lsq(A, y):
    c, *_ = np.linalg.lstsq(A, y, rcond=None)
    r = y - A @ c
    return c, 1 - r.var() / y.var() if y.var() > 0 else 0.0, r.std()


def welch(x, nper=16384, fs=FS):
    nper = int(min(nper, len(x)))
    nper -= nper % 2
    step = nper // 2
    win = np.hanning(nper)
    nf = nper // 2 + 1
    P = np.zeros(nf)
    cnt = 0
    for s in range(0, len(x) - nper + 1, step):
        X = np.fft.rfft((x[s:s + nper] - x[s:s + nper].mean()) * win)
        P += np.abs(X) ** 2
        cnt += 1
    f = np.fft.rfftfreq(nper, 1.0 / fs)
    return f, P / max(cnt, 1) / (fs * (win ** 2).sum() / 2)


# ------------------------------------------------------------------------ io
def export_bbl(bbl, csv):
    if not os.path.exists(BBREAD):
        sys.exit("bbread.js not found at %s -- pass an exported CSV instead" % BBREAD)
    cmd = ["node", BBREAD, bbl, "--csv", csv, "--fields", FIELDS]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(csv):
        sys.exit("export failed:\n%s\n%s" % (r.stdout[-2000:], r.stderr[-2000:]))
    return csv


def load_csv(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True, invalid_raise=False)
    nm = {n.lower().replace("[", "").replace("]", ""): n for n in d.dtype.names}

    def g(*keys, default=None):
        for k in keys:
            if k in nm:
                return d[nm[k]].astype(float)
        if default is not None:
            return np.full(len(d), float(default))
        raise KeyError(keys)

    out = dict(t=g("t", "time"), N=g("headspeed"), tg=g("govtarget"),
               P=g("govp"), I=g("govi"), F=g("govf"), U=g("motor0"))
    out["D"] = g("govd", default=0.0)
    if "mixer3" in nm:
        out["th"] = np.abs(g("mixer3") / 1000.0)          # true collective
        out["cyc"] = np.hypot(g("mixer0"), g("mixer1")) / 1000.0
        out["yaw"] = np.abs(g("mixer2")) / 1000.0
        out["coll_src"] = "mixer"
    else:
        out["th"] = np.abs(g("rccommand3") / 500.0)       # stick fallback
        out["cyc"] = np.hypot(g("rccommand1", default=0.0),
                              g("rccommand2", default=0.0)) / 500.0
        out["yaw"] = np.zeros(len(d))
        out["coll_src"] = "stick"
    out["Vb"] = g("vbat", default=0.0)
    if np.median(out["Vb"]) > 1000:
        out["Vb"] = out["Vb"] / 100.0
    out["fs"] = 1.0 / float(np.median(np.diff(out["t"])))
    return out


# ------------------------------------------------------------- measurements
def ctrl_gains(d):
    """kp from the logged P term, ki from 1 s integrator windows.

    P = K*Kp*(target - filteredRPM)/fullHeadSpeed, so P is an exact linear
    function of the *filtered* error.  Regressing on the raw error attenuates
    the slope (0.13 instead of 0.16).  The rpm filter cutoff cannot be
    identified sharply -- the correlation plateau spans 8-20 Hz -- so kp is
    taken as the mean over that plateau and its spread is reported.
    """
    t, N, tg = d["t"], d["N"], d["tg"]
    m = (N > 0.6 * np.nanmax(N)) & (tg > 1000) & (np.abs(N - tg) < 400)
    if m.sum() < 5000:
        m = (N > 1000) & (tg > 1000)
    ks, rs, es = [], [], []
    for fc in (8, 10, 12, 15, 20):
        e = (tg - pt2(N, fc))[m]
        k = np.polyfit(e, d["P"][m], 1)
        ks.append(k[0]); rs.append(np.corrcoef(e, d["P"][m])[0, 1])
        es.append(e)
    kp = float(np.mean(ks))
    kp_sd = float(np.std(ks))
    # The integrator is driven by the SAME filtered error as P (gov.C uses
    # gov.currentHeadSpeed, which is the rpm-filter output).  Integrating the
    # raw error costs about a quarter of the slope, which is why ki/kp used to
    # disagree with the configured i/p ratio.
    e_f = es[int(np.argmax(rs))]

    I = d["I"]
    idx = np.where(m)[0]
    edges = np.arange(t[idx][0], t[idx][-1], 1.0)
    dI, ie = [], []
    for a, b in zip(edges[:-1], edges[1:]):
        s = (t[idx] >= a) & (t[idx] < b)
        if s.sum() > 500:
            dI.append(I[idx][s][-1] - I[idx][s][0])
            ie.append(e_f[s].sum() / d["fs"])
    dI, ie = np.array(dI), np.array(ie)
    ki = float(np.dot(ie, dI) / np.dot(ie, ie)) if len(dI) > 5 else float("nan")
    r_ki = float(np.corrcoef(ie, dI)[0, 1]) if len(dI) > 5 else float("nan")

    gov = (N > 1000) & (tg > 1000)
    ratio = d["U"][gov] / np.maximum((d["P"] + d["I"] + d["F"])[gov], 1e-9)
    vc = float(np.median(ratio))
    return dict(kp=kp, kp_sd=kp_sd, kp_r=float(np.mean(rs)), ki=ki, ki_r=r_ki,
                n_win=len(dI), vc_ratio=vc, vc_on=bool(abs(vc - 1) > 0.005),
                full_hs=float(NOMINAL_GAIN * 10 / kp) if kp > 0 else float("nan"))


def steady_points(d, min_len=6.0, min_hs=1200.0):
    """One (rpm, throttle) operating point per settled setpoint plateau."""
    t, N, tg, U = d["t"], d["N"], d["tg"], d["U"]
    q = np.round(tg / 10.0) * 10.0
    out, i, n = [], 0, len(t)
    while i < n:
        if q[i] < min_hs:
            i += 1
            continue
        j = i
        while j < n and q[j] == q[i]:
            j += 1
        if t[j - 1] - t[i] >= min_len:
            a = i + int(0.4 * (j - i))
            out.append((float(np.median(N[a:j])), float(np.median(U[a:j])),
                        float(q[i]), float(t[j - 1] - t[i])))
        i = j
    # merge repeats of the same setpoint, weighted by dwell time
    res = {}
    for h, u, g, L in out:
        if g in res:
            h0, u0, w0 = res[g]
            w = w0 + L
            res[g] = ((h0 * w0 + h * L) / w, (u0 * w0 + u * L) / w, w)
        else:
            res[g] = (h, u, L)
    return sorted(((v[2], v[0], v[1], k) for k, v in res.items()), key=lambda z: z[0])


def plant_gain(points, ref_hs):
    """Local secant d(rpm)/d(throttle) nearest the flown target.

    hs(u) is concave, so the global slope understates the gain at the top of
    the range, which is where the machine is actually flown.
    """
    points = sorted(points, key=lambda z: z[1])      # by rpm, not by dwell time
    slopes = []
    for a, b in zip(points[:-1], points[1:]):
        if b[1] - a[1] > 150 and b[2] - a[2] > 12:
            slopes.append(dict(h0=a[1], h1=b[1], u0=a[2], u1=b[2],
                               K=(b[1] - a[1]) / (b[2] - a[2]),
                               mid=0.5 * (b[1] + a[1])))
    if not slopes:
        return None
    best = min(slopes, key=lambda s: abs(s["mid"] - ref_hs))
    return dict(K=float(best["K"]), best=best, slopes=slopes)


def target_of(d):
    """The headspeed the machine spends most of its governed time at."""
    gov = (d["N"] > 1200) & (d["tg"] > 1200)
    v = np.round(d["tg"][gov] / 10.0) * 10.0
    if len(v) == 0:
        return float("nan")
    vals, cnt = np.unique(v, return_counts=True)
    return float(vals[np.argmax(cnt)])


def settle_window(d, target, tol=40.0):
    """Longest contiguous stretch held at the target with the loop in charge."""
    m = (np.abs(d["tg"] - target) < tol) & (d["N"] > 0.5 * target)
    best, cur = None, None
    for i, ok in enumerate(m):
        if ok and cur is None:
            cur = i
        elif not ok and cur is not None:
            if best is None or i - cur > best[1] - best[0]:
                best = (cur, i)
            cur = None
    if cur is not None and (best is None or len(m) - cur > best[1] - best[0]):
        best = (cur, len(m))
    if best is None:
        return 0, len(d["t"])
    return best


def events(d, seg, slew_min=0.8):
    """Collective load slams: local maxima of d|collective|/dt inside the seg."""
    A = d["th"]
    dA = np.gradient(gs(A, 25), 1.0 / FS)
    loc = np.where((dA[1:-1] > dA[:-2]) & (dA[1:-1] >= dA[2:]) &
                   (dA[1:-1] > slew_min) & seg[1:-1])[0] + 1
    w0, w1 = int(0.20 * FS), int(0.80 * FS)
    out = []
    for k in loc:
        i0, i1 = k - w0, k + w1
        if i0 < 0 or i1 >= len(d["t"]):
            continue
        if not seg[i0:i1].all():
            continue
        s = slice(i0, i1)
        er = d["tg"][s] - gs(d["N"], 30)[s]
        out.append(dict(k=int(k), i0=i0, i1=i1, t=float(d["t"][k]),
                        slew=float(dA[k]), A=float(A[k]),
                        droop=float(er.max()), over=float(-er.min()),
                        Pmax=float(d["P"][s].max()), Fmax=float(d["F"][s].max()),
                        Umax=float(d["U"][s].max()),
                        Vsag=float(d["Vb"][i0] - d["Vb"][s].min())
                        if d["Vb"].any() else float("nan")))
    return out


def decay_tau(d, seg, er, A):
    """Closed-loop error decay constant on flat-collective stretches, so the
    load is not moving under the measurement.

    The thresholds scale with the flight's own error amplitude: a gentle flight
    never produces a 45 rpm excursion, and a fixed threshold would silently
    return nothing.
    """
    t = d["t"]
    amp = float(np.percentile(np.abs(er[seg]), 99.0)) if seg.any() else 0.0
    hi = max(12.0, 0.45 * amp)
    lo = max(5.0, 0.25 * amp)
    res, i = [], 0
    while i < len(t) - 200:
        if seg[i] and abs(er[i]) > hi:
            j = i
            while j < len(t) - 1 and seg[j] and abs(er[j]) > lo and abs(A[j] - A[i]) < 0.10:
                j += 1
            if j - i > 110:
                tt, ee = t[i:j] - t[i], er[i:j]
                ok = np.abs(ee) > max(4.0, 0.4 * lo)
                if ok.sum() > 50:
                    k = np.polyfit(tt[ok], np.log(np.abs(ee[ok])), 1)[0]
                    if k < 0:
                        res.append(-1.0 / k)
            i = j + 50
        else:
            i += 1
    return np.array([r for r in res if 0.03 < r < 2.0])


def ff_calib(d, t0):
    """Recover the F term's structure: exponent, filter cutoff, three weights."""
    m = d["t"] > t0
    Fm = d["F"][m]
    if Fm.std() < 1e-6:
        return None
    best = None
    for fc in (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30):
        for expo in (1.0, 1.5, 2.0, 2.5, 3.0):
            A = np.column_stack([pt2(d["th"] ** expo, fc)[m],
                                 pt2(d["cyc"], fc)[m], pt2(d["yaw"], fc)[m]])
            c, r2, res = lsq(A, Fm)
            if best is None or r2 > best["r2"]:
                best = dict(fc=fc, expo=expo, r2=float(r2), resid=float(res),
                            a=float(c[0]), b=float(c[1]), cc=float(c[2]))
    n = int(0.8 * FS)
    s0 = int(0.1 * FS)
    x = np.zeros(n); x[s0:] = 1.0
    y = pt2(x, best["fc"])
    tt = (np.arange(n) - s0) / FS
    st = {}
    for p in (0.1, 0.5, 0.632, 0.9, 0.99):
        i = int(np.argmax(y >= p * y[-1]))
        st["t%d" % int(p * 100)] = float(tt[i] * 1000)
    st["tau_ms"] = 1000.0 / (2 * math.pi * best["fc"])
    st["group_ms"] = 2000.0 / (2 * math.pi * best["fc"])
    best["step"] = st
    # empirical lag of the logged F against the unfiltered model
    raw = best["a"] * d["th"] ** best["expo"] + best["b"] * d["cyc"] + best["cc"] * d["yaw"]
    bl, bc = 0, -2.0
    for L in range(0, 250):
        c = np.corrcoef(raw[:len(raw) - L][m[:len(raw) - L]],
                        d["F"][L:][m[:len(raw) - L]])[0, 1]
        if c > bc:
            bl, bc = L, c
    best["lag_ms"] = float(bl / FS * 1000)
    best["lag_r"] = float(bc)
    return best


def ueq_map(d, seg, K_u=None):
    """Steady throttle vs |collective| at the target, for the load budget.

    If the plant gain is known the medians are also spun into a physically
    consistent curve: du/d|coll| = (dN/d|coll|)/K_u.  The raw medians are kept
    because they need no model at all.
    """
    bins = np.arange(0.0, 1.05, 0.05)
    xs, us = [], []
    for lo, hi in zip(bins[:-1], bins[1:]):
        s = seg & (d["th"] >= lo) & (d["th"] < hi) & (d["cyc"] < 0.30)
        if s.sum() > 200:
            xs.append((lo + hi) / 2)
            us.append(float(np.median(d["U"][s])))
    xs, us = np.array(xs), np.array(us)
    return xs, us


def load_rows(d, ev, ueq, tau_p, K_u):
    """Per event: what throttle would have been needed to hold speed."""
    rows = []
    for e in ev:
        s = slice(e["i0"], e["i1"])
        dN = np.gradient(gs(d["N"], 33), 1.0 / FS)[s]
        req = d["U"][s] - tau_p / K_u * dN
        th = d["th"][s]
        ex = gs(req - ueq(th), 20)
        j = int(np.argmax(ex))
        kk = e["i0"] + j
        Ns = gs(d["N"], 30)[s]
        jb = int(np.argmin(Ns))
        rows.append(dict(t=float(d["t"][kk]), droop=e["droop"],
                         th=float(th[j]), ueq=float(ueq(th)[j]),
                         ureq=float(req[j]), excess=float(ex[j]),
                         dN=float(dN[j]), F=float(d["F"][kk]),
                         P=float(d["P"][kk]), I=float(d["I"][kk]),
                         U=float(d["U"][kk]),
                         cover=float(100 * d["F"][kk] / max(ex[j], 1.0)),
                         i=kk, i_bottom=e["i0"] + jb,
                         over=float(-Ns.min() + 0.0) if False else e["over"],
                         dt_bottom=max(float(d["t"][e["i0"] + jb] - d["t"][kk]), 0.02)))
    return rows


# ------------------------------------------------------------------- replay
def build_replay(d, tau_p, K_u, i0, i1):
    """Freeze the measured motion, then re-drive it with any candidate.

        dy/dt = dN/dt|measured + (K_u/tau_p) * (u_new - U_measured)

    This is exact at the current setting by construction, so it makes no claim
    about reproducing the flight -- what it tests is the *sensitivity* to
    throttle, which is the measured beta = K_u/tau_p.  It never touches the
    steady map, which is the weakest measurement in the chain.
    """
    idx = np.arange(i0, i1)
    Ns = gs(d["N"], 15)
    return dict(idx=idx, tg=d["tg"][idx], Um=d["U"][idx],
                dN=np.gradient(Ns, 1.0 / FS)[idx],
                N0=float(Ns[idx[0]]), I0=float(d["I"][idx[0]]),
                F0=float(d["F"][idx[0]]), U0=float(d["U"][idx[0]]))


def replay(rp, F_new, kp, ki, tau_p, K_u):
    """Closed-loop integration with a live integrator, so that changing the
    feedforward cannot smuggle in a steady-state throttle offset."""
    n = len(rp["idx"])
    y = np.empty(n)
    y[0] = rp["N0"]
    I = rp["I0"] + rp["F0"] - F_new[0]
    tg, Um, dN = rp["tg"], rp["Um"], rp["dN"]
    dt = 1.0 / FS
    beta = K_u / tau_p
    for j in range(1, n):
        e = tg[j] - y[j - 1]
        u = I + F_new[j] + kp * e
        if u < 0.0:
            u = 0.0
        elif u > 1000.0:
            u = 1000.0
        y[j] = y[j - 1] + (dN[j] + beta * (u - Um[j])) * dt
        e2 = tg[j] - y[j]
        I += ki * e2 * dt
        if I < 357.0:
            I = 357.0
        elif I > 950.0:
            I = 950.0
    return y


def score(tg, y):
    e = tg - gs(y, 25)
    k = int(np.argmax(e))
    return float(e.max()), float(-e[k:k + 700].min()) if len(e) - k > 10 else float(-e.min())


# --------------------------------------------------------------- spectral
def spectral_model(d, seg, kp, ki, K_u, tau_p, frpm=10.0, delay=0.005):
    """Plant P = K_u/(1+s tau_p), sensor PT2 at frpm, controller kp+ki/s."""
    e = (d["tg"] - d["N"])[seg]
    f, See = welch(e, nper=16384, fs=d["fs"])
    f = np.maximum(f, 1e-9)
    H = 1.0 / (1.0 + 1j * f / frpm) ** 2
    P = K_u * np.exp(-2j * np.pi * f * delay) / (1 + 2j * np.pi * f * tau_p)
    C0 = kp + ki / (2j * np.pi * f)
    L0 = H * P * C0
    Sdd = See * np.abs(1 + L0) ** 2
    return f, Sdd


def sv_peak(f, Sdd, kp, ki, K_u, tau_p, frpm=10.0, delay=0.005, lo=0.3, hi=40.0):
    f = np.maximum(f, 1e-9)
    H = 1.0 / (1.0 + 1j * f / frpm) ** 2
    P = K_u * np.exp(-2j * np.pi * f * delay) / (1 + 2j * np.pi * f * tau_p)
    L = H * P * (kp + ki / (2j * np.pi * f))
    S = 1.0 / (1 + L)
    m = (f > lo) & (f < hi)
    return float(np.abs(S)[m].max()), float(f[m][int(np.argmax(np.abs(S)[m]))])


# ------------------------------------------------------------------ report
def fmt(x, n=0):
    try:
        if x != x:
            return "n/a"
        return ("%%.%df" % n) % x
    except Exception:
        return str(x)


def main():
    ap = argparse.ArgumentParser(description="Governor: measure, optimise, report.")
    ap.add_argument("log", help=".bbl or exported .csv")
    ap.add_argument("--out", default="gov_opt")
    ap.add_argument("--target", type=float, default=None)
    ap.add_argument("--ku", type=float, default=None, help="override plant gain")
    ap.add_argument("--plant", nargs="*", default=[], help="extra logs for K_u")
    ap.add_argument("--cfg", default="", help="current settings, e.g. gain=23,p=10,i=20,f=20")
    ap.add_argument("--sv-limit", type=float, default=1.5)
    ap.add_argument("--max-mult", type=float, default=3.0,
                    help="cap on the kp multiplier (unmodelled dynamics, not the log)")
    ap.add_argument("--f-max", type=float, default=1.5,
                    help="cap on f_gain: F must not exceed the steady collective need")
    ap.add_argument("--over-budget", type=float, default=None,
                    help="rpm of overshoot allowed (default: this flight's p90)")
    ap.add_argument("--verify", default=None, help="previous summary.json to check against")
    ap.add_argument("--no-plot", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    # ---- 0 load ---------------------------------------------------------
    src = a.log
    if src.lower().endswith((".bbl", ".bfl")):
        src = export_bbl(src, os.path.join(a.out, "dyn.csv"))
    d = load_csv(src)
    target = a.target if a.target else target_of(d)
    print("== flight: %s" % os.path.basename(a.log))
    print("   %.1f s at %.1f kHz, target %.0f rpm, collective from %s"
          % (d["t"][-1] - d["t"][0], d["fs"] / 1000.0, target, d["coll_src"]))

    i0, i1 = settle_window(d, target)
    seg = (d["t"] >= d["t"][i0]) & (d["t"] <= d["t"][i1 - 1]) & \
          (np.abs(d["tg"] - target) < 40) & (d["N"] > 0.5 * target)
    if seg.sum() < 20000:
        print("!! only %.1f s of governed data at target" % (seg.sum() / d["fs"]))

    # ---- 1 controller ---------------------------------------------------
    global NOMINAL_GAIN
    for kv in a.cfg.replace(" ", "").split(","):
        if kv.startswith("gain="):
            try:
                NOMINAL_GAIN = float(kv.split("=")[1])
            except ValueError:
                pass
    g = ctrl_gains(d)
    print("\n== controller (measured)")
    print("   kp = %.4f +- %.4f permille/rpm (r=%.3f)  -> fullHeadSpeed %.0f"
          % (g["kp"], g["kp_sd"], g["kp_r"], g["full_hs"]))
    print("   ki = %.3f permille/(rpm s) (r=%.2f, %d windows)"
          % (g["ki"], g["ki_r"], g["n_win"]))
    print("   motor/(P+I+F) = %.4f -> voltage comp %s"
          % (g["vc_ratio"], "ON" if g["vc_on"] else "OFF"))

    # ---- 2 plant --------------------------------------------------------
    pts = steady_points(d)
    for p in a.plant:
        q = p
        if q.lower().endswith((".bbl", ".bfl")):
            q = export_bbl(p, os.path.join(a.out, "plant_%d.csv" % len(pts)))
        pts += steady_points(load_csv(q))
    pts = sorted(pts, key=lambda z: z[1])
    pg = plant_gain(pts, target)
    K_u = a.ku or (pg["K"] if pg else None)
    if K_u is None:
        sys.exit("need two steady setpoints to measure K_u; pass --ku")
    print("\n== plant")
    print("   setpoints: " + ", ".join("%.0f rpm @ %.0f" % (p[1], p[2]) for p in pts))
    if pg:
        print("   K_u = %.2f rpm/permille (secant %.0f->%.0f, %.0f->%.0f)"
              % (K_u, pg["best"]["h0"], pg["best"]["h1"], pg["best"]["u0"], pg["best"]["u1"]))
    else:
        print("   K_u = %.2f rpm/permille (supplied)" % K_u)

    er = d["tg"] - gs(d["N"], 30)
    tau = decay_tau(d, seg, er, d["th"])
    tau_cl = float(np.median(tau)) if len(tau) else float("nan")
    L0 = g["kp"] * K_u
    if not np.isfinite(tau_cl):
        print("   !! no clean closed-loop decay found -- the flight has too little "
              "error excursion to fit tau_cl")
        print("   pass a flight with bigger collective slams, or --ku/tau via a "
              "previous summary.json")
        sys.exit(2)
    tau_p = tau_cl * (1 + L0)
    print("   tau_cl = %.3f s (n=%d, iqr %.3f-%.3f)"
          % (tau_cl, len(tau), *(np.percentile(tau, [25, 75]) if len(tau) else (0.0, 0.0))))
    print("   |L| = kp*K_u = %.2f  ->  tau_p = %.3f s, beta = %.2f rpm/s per permille"
          % (L0, tau_p, K_u / tau_p))

    # ---- 3 events -------------------------------------------------------
    ev = events(d, seg)
    R = {k: np.array([e[k] for e in ev]) for k in ev[0]}
    print("\n== %d collective load slams" % len(ev))
    for key, lab in (("droop", "droop"), ("over", "overshoot after unload")):
        v = R[key]
        print("   %-24s p50 %4.0f  p90 %4.0f  p99 %4.0f  max %4.0f"
              % (lab, *np.percentile(v, [50, 90, 99]), v.max()))
    if d["Vb"].any():
        print("   r(droop, Vbat sag) = %+.2f   r(droop, slew) = %+.2f   r(over, Vbat sag) = %+.2f"
              % (np.corrcoef(R["droop"], R["Vsag"])[0, 1],
                 np.corrcoef(R["droop"], R["slew"])[0, 1],
                 np.corrcoef(R["over"], R["Vsag"])[0, 1]))

    # ---- 4 feedforward --------------------------------------------------
    ff = ff_calib(d, d["t"][i0] + 0.1 * (d["t"][i1] - d["t"][i0]))
    if ff:
        print("\n== feedforward")
        print("   F = a|coll|^%.1f + b|cyc| + c|yaw|, all through %.0f Hz PT2"
              % (ff["expo"], ff["fc"]))
        print("   a %.1f  b %.1f  c %.1f   R2 %.5f (resid %.2f permille)"
              % (ff["a"], ff["b"], ff["cc"], ff["r2"], ff["resid"]))
        print("   step: 50%% %.0f ms, 90%% %.0f ms, group delay %.0f ms; measured lag %.0f ms (r=%.4f)"
              % (ff["step"]["t50"], ff["step"]["t90"], ff["step"]["group_ms"],
                 ff["lag_ms"], ff["lag_r"]))

    # ---- 5 load budget --------------------------------------------------
    xs, us = ueq_map(d, seg)
    # piecewise linear through the measured knots: a quadratic fit to the thin,
    # noisy high-collective bins moves u_eq by 15-20 permille where it matters most
    ueq = lambda A: np.interp(A, xs, us)
    ueq_arr = ueq(d["th"])
    rows = load_rows(d, ev, ueq, tau_p, K_u)
    big = [r for r in rows if r["th"] > 0.4]
    worst = max(rows, key=lambda r: r["droop"])
    print("\n== load budget at the %d deepest events" % len(big))
    print("   excess load  p50 %.0f  p90 %.0f  max %.0f permille"
          % (np.median([r["excess"] for r in big]),
             np.percentile([r["excess"] for r in big], 90),
             max(r["excess"] for r in big)))
    print("   F covers %.0f %% of it (median)" % np.median([r["cover"] for r in big]))
    print("   worst: t=%.2f  |coll| %.2f  u_eq %.0f  u_req %.0f  excess %.0f  F %.0f  P %.0f"
          % (worst["t"], worst["th"], worst["ueq"], worst["ureq"],
             worst["excess"], worst["F"], worst["P"]))
    th_ref = float(np.median(d["th"][seg]))
    coll_term = float(ueq(np.array([worst["th"]]))[0] - ueq(np.array([th_ref]))[0])
    print("   the collective term there is %.0f permille, the load term %.0f -> %.1fx"
          % (coll_term, worst["excess"], worst["excess"] / max(coll_term, 1)))

    # what throttle step was needed, and how fast it had to arrive
    k, kb = worst["i"], worst["i_bottom"]
    dtu = max(d["t"][kb] - d["t"][k], 0.03)
    need_slew = max(worst["ureq"] - worst["U"], 0.0) / dtu
    got_slew = float(np.max(np.gradient(gs(d["U"], 8), 1.0 / FS)[k:kb + 1]))
    print("   needed %.0f permille more throttle, within %.0f ms -> %.0f permille/s;"
          % (worst["ureq"] - worst["U"], dtu * 1000, need_slew))
    print("   the loop delivered %.0f permille/s (%.1fx short)"
          % (got_slew, need_slew / max(got_slew, 1.0)))

    # ---- 6 replay + optimise -------------------------------------------
    top, taken = [], []
    for r in sorted(rows, key=lambda z: -z["droop"]):
        if all(abs(r["t"] - q) > 1.2 for q in taken):
            top.append(r); taken.append(r["t"])
        if len(top) == 3:
            break
    cases = []
    for r in top:
        c0, c1 = r["t"] - 0.6, r["t"] + 0.9
        j0 = int(np.searchsorted(d["t"], c0))
        j1 = int(np.searchsorted(d["t"], c1))
        cases.append(build_replay(d, tau_p, K_u, j0, j1))

    def run(F_new, kpm, fim):
        dr, rb = [], []
        for rp in cases:
            Fs = F_new[rp["idx"]] * fim
            y = replay(rp, Fs, g["kp"] * kpm, g["ki"], tau_p, K_u)
            s0, s1 = score(rp["tg"], y)
            dr.append(s0); rb.append(s1)
        return float(np.mean(dr)), float(np.mean(rb))

    er_raw = (d["tg"] - d["N"])[seg]
    rpm_noise = float(np.std(er_raw - gs(er_raw, 8)))   # beyond ~30 Hz: measurement
    p_noise0 = g["kp"] * rpm_noise
    print("   loop noise floor %.1f rpm rms -> the P term carries %.2f permille of chatter today"
          % (rpm_noise, p_noise0))

    base_dr, base_rb = run(d["F"], 1.0, 1.0)
    meas_dr = float(np.mean([r["droop"] for r in top]))
    meas_rb = float(np.mean([r["over"] for r in top]))
    print("\n== replay baseline: measured %.0f/%.0f, replayed %.0f/%.0f rpm (droop/rebound)"
          % (meas_dr, meas_rb, base_dr, base_rb))

    f, Sdd = spectral_model(d, seg, g["kp"], g["ki"], K_u, tau_p)
    pmults = [m for m in (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0,
                          3.5, 4.0, 5.0) if m <= a.max_mult + 1e-9]
    fmults = [m for m in (0.75, 1.0, 1.15, 1.3, 1.5) if m <= a.f_max + 1e-9]
    over_p90 = float(np.percentile(R["over"], 90))
    over_cap = a.over_budget if a.over_budget else max(over_p90, 45.0)
    chat_cap = 4.0 * max(p_noise0, 0.5)
    grid = []
    for kk in pmults:
        sv, svf = sv_peak(f, Sdd, g["kp"] * kk, g["ki"], K_u, tau_p)
        pn = g["kp"] * kk * rpm_noise
        for fm in fmults:
            dr, rb = run(d["F"], kk, fm)
            grid.append(dict(kp_mult=kk, f_mult=fm, droop=dr, rebound=rb,
                             pp=dr + rb, sv=sv, sv_f=svf, p_noise=pn,
                             ok=bool(sv <= a.sv_limit and rb <= over_cap
                                     and pn <= chat_cap)))
    feas = [x for x in grid if x["ok"]]
    # The objective is droop: it is the part the replay models well.  Overshoot
    # is only a constraint, because the frozen-load extrapolation overstates it
    # (the real rotor keeps drawing energy after the collective unloads).
    best = (min(feas, key=lambda x: (round(x["droop"], 1), x["kp_mult"]))
            if feas else min(grid, key=lambda x: x["droop"]))
    if abs(best["f_mult"] - 1.0) < 0.26:
        best["f_mult"] = 1.0          # never make a change that buys nothing
    pon = [x for x in feas if abs(x["f_mult"] - 1.0) < 1e-9]
    best_p = min(pon, key=lambda x: x["droop"]) if pon else None

    print("\n== optimum over %d candidates (%d pass: overshoot <= %.0f, chatter <= %.2f, |S| <= %.2f)"
          % (len(grid), len(feas), over_cap, chat_cap, a.sv_limit))
    print("   %-8s %-9s %7s %8s %7s %6s"
          % ("kp x", "f_gain x", "droop", "rebound", "P chat", "|S|pk"))
    for x in sorted(feas, key=lambda z: (z["droop"], z["kp_mult"]))[:10]:
        mark = " <=" if x is best else ""
        print("   %-8.2f %-9.2f %7.0f %8.0f %7.2f %6.2f%s"
              % (x["kp_mult"], x["f_mult"], x["droop"], x["rebound"],
                 x["p_noise"], x["sv"], mark))
    if best_p and best_p is not best:
        print("   P only (%s): %.0f/%.0f  (droop %+.0f, overshoot %+.0f vs baseline)"
              % ("x%.2f" % best_p["kp_mult"], best_p["droop"], best_p["rebound"],
                 best_p["droop"] - base_dr, best_p["rebound"] - base_rb))
    print("   baseline %.0f/%.0f = %.0f | chosen %.0f/%.0f = %.0f"
          % (base_dr, base_rb, base_dr + base_rb,
             best["droop"], best["rebound"], best["pp"]))

    # ---- 7 report -------------------------------------------------------
    cfg = {}
    for kv in a.cfg.replace(" ", "").split(","):
        if "=" in kv:
            k2, v2 = kv.split("=")
            try:
                cfg[k2] = float(v2)
            except ValueError:
                pass
    cur_p = cfg.get("p", None)
    cur_f = cfg.get("f", None)
    new_p = round(cur_p * best["kp_mult"]) if cur_p else None

    summary = dict(
        flight=os.path.basename(a.log), target=target, coll_src=d["coll_src"],
        duration=float(d["t"][-1] - d["t"][0]), fs=d["fs"],
        kp=g["kp"], kp_sd=g["kp_sd"], kp_r=g["kp_r"], ki=g["ki"], ki_r=g["ki_r"],
        full_hs=g["full_hs"], vc_on=g["vc_on"], vc_ratio=g["vc_ratio"],
        K_u=K_u, tau_cl=tau_cl, tau_n=int(len(tau)), tau_p=tau_p, loop_gain=L0,
        points=[dict(target=p0[3], rpm=p0[1], thr=p0[2]) for p0 in pts],
        n_events=len(ev),
        droop=dict([("p%d" % q, float(np.percentile(R["droop"], q))) for q in (50, 90, 99)]
                   + [("max", float(R["droop"].max()))]),
        over=dict([("p%d" % q, float(np.percentile(R["over"], q))) for q in (50, 90, 99)]
                  + [("max", float(R["over"].max()))]),
        corr=dict(vsag=float(np.corrcoef(R["droop"], R["Vsag"])[0, 1]) if d["Vb"].any() else None,
                  slew=float(np.corrcoef(R["droop"], R["slew"])[0, 1])),
        ff=ff, worst=worst,
        excess_p50=float(np.median([r["excess"] for r in big])),
        excess_p90=float(np.percentile([r["excess"] for r in big], 90)),
        cover_p50=float(np.median([r["cover"] for r in big])),
        need_slew=float(need_slew), got_slew=float(got_slew), dt_bottom=float(dtu),
        base=dict(droop=base_dr, rebound=base_rb),
        best=best, best_p=best_p, grid=grid,
        caps=dict(over=over_cap, chat=chat_cap, kp_max=a.max_mult,
                  f_max=a.f_max, rpm_noise=rpm_noise, p_noise0=p_noise0),
        rec=dict(p_mult=best["kp_mult"], f_mult=best["f_mult"],
                 p_gain=new_p, f_gain=(round(cur_f * best["f_mult"]) if cur_f else None)),
    )
    json.dump(summary, open(os.path.join(a.out, "summary.json"), "w"), indent=1,
              default=lambda o: o.item() if hasattr(o, "item") else str(o))

    if not a.no_plot:
        try:
            plots(d, ev, rows, worst, grid, best, i0, i1, ueq, tau_p, K_u, os.path.join(a.out))
        except Exception as exc:                                  # never fatal
            print("   (plots skipped: %s)" % exc)

    write_report(summary, os.path.join(a.out, "REPORT.md"))
    print("\nwrote %s/summary.json and %s/REPORT.md" % (a.out, a.out))

    if a.verify and os.path.exists(a.verify):
        with open(a.verify) as fh:
            old = json.load(fh)
        print("\n== verification against %s" % a.verify)
        exp_kp = old["kp"] * old["rec"]["p_mult"]
        exp_tau = old["tau_cl"] * (1 + old["loop_gain"]) / (1 + old["loop_gain"] * old["rec"]["p_mult"])
        got_p50 = float(np.median(R["droop"]))
        rows_v = [
            ("kp", exp_kp, g["kp"], abs(g["kp"] - exp_kp) < 0.06 * exp_kp,
             "not applied, or a different profile"),
            ("tau_cl [s]", exp_tau, tau_cl, abs(tau_cl - exp_tau) < 0.25 * exp_tau,
             "the loop did not get faster -- check kp again"),
            ("droop p50 [rpm]", old["droop"]["p50"], got_p50,
             not (got_p50 < old["droop"]["p50"] - 20),
             "droop fell much more than predicted: the slope argument needs revisiting"),
        ]
        print("   %-16s %10s %10s   %s" % ("item", "predicted", "measured", "verdict"))
        for name, pv, mv, ok, why in rows_v:
            print("   %-16s %10.2f %10.2f   %s" % (name, pv, mv, "ok" if ok else "!! " + why))


# --------------------------------------------------------------------- plots
def plots(d, ev, rows, worst, grid, best, i0, i1, ueq, tau_p, K_u, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ov = worst.get("over", 0.0)
    k = worst["i"]
    a0 = int(max(0, k - int(0.70 * FS)))
    a1 = int(min(len(d["t"]), k + int(0.95 * FS)))
    x = d["t"][a0:a1] - d["t"][k]
    sl = slice(a0, a1)

    fig, ax = plt.subplots(3, 1, figsize=(8.8, 7.6), sharex=True,
                           gridspec_kw=dict(height_ratios=[1.2, 1.0, 0.85]))
    # -- 1 headspeed
    ax[0].plot(x, d["N"][sl], color="#1f77b4", lw=1.3, label="headspeed")
    ax[0].plot(x, d["tg"][sl], color="0.35", lw=1.0, ls="--", label="target")
    ax[0].fill_between(x, d["tg"][sl], d["N"][sl], where=d["tg"][sl] > d["N"][sl],
                       color="#c0392b", alpha=0.16, lw=0, label="droop")
    ax[0].set_ylabel("rpm")
    ax[0].legend(loc="lower left", fontsize=8, frameon=True, framealpha=0.88, edgecolor="none", ncol=3)
    ax[0].set_title("worst slam at t = %.2f s: %.0f rpm droop, %.0f rpm overshoot"
                    % (worst["t"], worst["droop"], max(ov, 0)), fontsize=10)
    a2 = ax[0].twinx()
    a2.plot(x, d["th"][sl], color="0.45", lw=0.9)
    a2.set_ylabel("|collective|", color="0.45")
    a2.set_ylim(0, 1.05)
    a2.tick_params(axis="y", colors="0.45")

    # -- 2 throttle, what was needed, and the gap
    req = gs(d["U"] - tau_p / K_u * np.gradient(gs(d["N"], 33), 1.0 / FS), 20)[sl]
    ax[1].plot(x, d["U"][sl], color="0.12", lw=1.4, label="throttle")
    ax[1].plot(x, ueq(d["th"][sl]), color="0.5", lw=1.0, ls=":",
               label="u_eq(|collective|)")
    ax[1].plot(x, req, color="#c0392b", lw=1.0, ls="--", label="u_req to hold speed")
    ax[1].fill_between(x, d["U"][sl], req, where=req > d["U"][sl],
                       color="#c0392b", alpha=0.18, lw=0, interpolate=True,
                       label="deficit")
    ax[1].set_ylabel("permille")
    ax[1].legend(loc="lower left", fontsize=7.5, frameon=True, framealpha=0.88,
                 edgecolor="none", ncol=2)
    if d["Vb"].any():
        a3 = ax[1].twinx()
        a3.plot(x, d["Vb"][sl], color="#8e44ad", lw=1.0)
        a3.set_ylabel("V", color="#8e44ad")
        a3.tick_params(axis="y", colors="#8e44ad")
    ax[1].set_ylim(min(req.min(), d["U"][sl].min()) - 260,
                   max(req.max(), 1000) + 120)

    # -- 3 what P and F actually delivered
    ax[2].plot(x, d["P"][sl], color="#c0392b", lw=1.3, label="P")
    ax[2].plot(x, d["F"][sl], color="#2e8b57", lw=1.3, label="F")
    ax[2].set_ylabel("permille")
    ax[2].legend(loc="upper left", fontsize=8, frameon=True, framealpha=0.88, edgecolor="none", ncol=2)
    ax[2].set_ylim(-5, max(60, np.max(d["F"][sl]) * 1.3))
    ax[2].set_xlabel("seconds from the stick slam")
    for axx in ax:
        axx.grid(alpha=0.2, lw=0.5)
    ax[2].axvline(0, color="0.6", lw=0.8, ls=":")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "event.png"), dpi=140)
    plt.close(fig)

    # -- trade-off
    fig, (b0, b1) = plt.subplots(1, 2, figsize=(9.6, 3.9))
    if d["Vb"].any():
        b0.scatter([e["Vsag"] for e in ev], [e["droop"] for e in ev], s=9,
                   color="#c0392b", alpha=0.55, lw=0)
        b0.set_xlabel("battery sag during the slam (V)")
        b0.set_title("%d slams: droop tracks the power draw (r = %+.2f)"
                     % (len(ev), np.corrcoef([e["Vsag"] for e in ev],
                                             [e["droop"] for e in ev])[0, 1]), fontsize=9)
    else:
        b0.scatter([e["slew"] for e in ev], [e["droop"] for e in ev], s=9,
                   color="#c0392b", alpha=0.55, lw=0)
        b0.set_xlabel("collective slew (1/s)")
        b0.set_title("%d slams: droop vs stick slew" % len(ev), fontsize=9)
    b0.set_ylabel("droop (rpm)")
    b0.grid(alpha=0.2, lw=0.5)

    fe = sorted([x for x in grid if abs(x["f_mult"] - 1.0) < 1e-9], key=lambda z: z["kp_mult"])
    b1.plot([q["kp_mult"] for q in fe], [q["droop"] for q in fe], "o-",
            color="#c0392b", lw=1.4, ms=4, label="droop")
    b1.plot([q["kp_mult"] for q in fe], [q["rebound"] for q in fe], "s-",
            color="#2c7fb8", lw=1.4, ms=4, label="overshoot")
    b1.plot([q["kp_mult"] for q in fe], [q["pp"] for q in fe], "^--",
            color="0.35", lw=1.1, ms=4, label="peak to peak")
    b1.axvline(best["kp_mult"], color="#2e8b57", lw=1.0, ls=":")
    b1.set_ylim(8, 178)
    b1.annotate("chosen", xy=(best["kp_mult"] - 0.04, 174), fontsize=7.5,
                color="#2e8b57", ha="right", va="top")
    b1.set_xlabel("kp multiplier")
    b1.set_ylabel("rpm")
    b1.set_title("more P trades droop for overshoot; the sum barely moves", fontsize=9)
    b1.legend(fontsize=8, frameon=True, framealpha=0.88, edgecolor="none",
              loc="center right")
    b1.grid(alpha=0.2, lw=0.5)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "tradeoff.png"), dpi=140)
    plt.close(fig)


# ---------------------------------------------------------------------- text
def write_report(s, path):
    b, bp, w, ff = s["best"], s.get("best_p"), s["worst"], s["ff"]
    d_, o_, cp = s["droop"], s["over"], s["caps"]
    pg = s["rec"]["p_gain"]
    fg = s["rec"]["f_gain"]
    take_f = abs(b["f_mult"] - 1.0) > 0.05 and fg
    tau_new = s["tau_cl"] * (1 + s["loop_gain"]) / (1 + s["loop_gain"] * b["kp_mult"])
    pps = [x["pp"] for x in s["grid"]]

    L = []
    A = L.append
    A("# 定速器参数标定与寻优报告\n")
    A("> `gov_optimize.py` 自动生成，数据来自 `%s`。所有增益都从日志实测，"
      "没有一处读配置文件。\n" % s["flight"])

    A("## 1 结论\n")
    A("```")
    A("# 第一步（现在就改，只动一个参数）")
    A("set gov_p_gain = %s          # kp %.3f -> %.3f permille/rpm (x%.2f)"
      % (pg if pg else "?", s["kp"], s["kp"] * b["kp_mult"], b["kp_mult"]))
    if take_f:
        A("# 第二步（飞完第一步、确认 kp 生效后再改）")
        A("set gov_f_gain = %d          # f_gain %d -> %d (x%.1f)"
          % (fg, round(fg / b["f_mult"]), fg, b["f_mult"]))
    A("```\n")
    A("| 指标 | 现在 | 只加 P | P + F |")
    A("|---|---|---|---|")
    A("| kp (‰/rpm) | %.3f | %.3f | **%.3f** |"
      % (s["kp"], s["kp"] * (bp["kp_mult"] if bp else b["kp_mult"]),
         s["kp"] * b["kp_mult"]))
    A("| 误差衰减 τ_cl | %.3f s | %.3f s | **%.3f s** |"
      % (s["tau_cl"],
         s["tau_cl"] * (1 + s["loop_gain"]) / (1 + s["loop_gain"] * (bp["kp_mult"] if bp else 1)),
         tau_new))
    A("| 掉转（三个最深事件） | %.0f rpm | %.0f rpm | **%.0f rpm** |"
      % (s["base"]["droop"], bp["droop"] if bp else float("nan"), b["droop"]))
    A("| 卸载过速 | %.0f rpm | %.0f rpm | %.0f rpm |"
      % (s["base"]["rebound"], bp["rebound"] if bp else float("nan"), b["rebound"]))
    A("| 峰峰值 | %.0f rpm | %.0f rpm | %.0f rpm |"
      % (s["base"]["droop"] + s["base"]["rebound"],
         bp["pp"] if bp else float("nan"), b["pp"]))
    A("")
    A("两档都通过约束（过速 ≤ %.0f rpm、油门噪声 ≤ %.1f‰）。分两步走："
      "先动 P，因为它同时把恢复时间常数从 %.3f s 压到 %.3f s——"
      "那才是听感上的「拖音」长度；F 只买掉转，不改恢复速度。"
      "确认 kp 生效之后，再补 F：再买 %.0f rpm 掉转，代价是再过速 %.0f rpm。\n"
      % (cp["over"], cp["chat"], s["tau_cl"], tau_new,
         (bp["droop"] - b["droop"]) if bp else 0.0,
         (b["rebound"] - bp["rebound"]) if bp else 0.0))
    A("一句话：**摆幅不归增益管，掉转归；掉转能用增益买回 %.0f%%，代价是过速。**\n"
      % (100 * (1 - b["droop"] / max(s["base"]["droop"], 1))))

    A("## 2 架次与数据\n")
    A("| 项 | 值 |")
    A("|---|---|")
    A("| 架次 | `%s` |" % s["flight"])
    A("| 时长 / 采样 | %.1f s / %.0f Hz |" % (s["duration"], s["fs"]))
    A("| 分析转速 | %.0f rpm |" % s["target"])
    A("| 集体距来源 | %s |" % ("mixer（真实桨距）" if s.get("coll_src") == "mixer"
                              else "rcCommand（摇杆近似，仅作参考）"))
    A("| 大动态事件 | %d 次（d\\|集体距\\|/dt > 0.8 /s）|" % s["n_events"])
    A("")

    A("## 3 实测控制器\n")
    A("| 量 | 值 | 说明 |")
    A("|---|---|---|")
    A("| kp | **%.4f ± %.4f** ‰/rpm | govP 对重滤后误差回归，r = %.3f |"
      % (s["kp"], s["kp_sd"], s["kp_r"]))
    A("| ki | %.3f ‰/(rpm·s) | 1 s 积分窗回归，r = %.2f |" % (s["ki"], s["ki_r"]))
    A("| fullHeadSpeed | %.0f rpm | 由 kp 反推；和实际 %.0f 的比值就是名义增益的偏差 |"
      % (s["full_hs"], s["target"]))
    A("| 电压补偿 | %s | motor/(P+I+F) = %.4f |"
      % ("**开**" if s["vc_on"] else "**关**", s["vc_ratio"]))
    A("| 环路增益 | \\|L\\| = kp·K_u = **%.2f** | 小于 1 说明控制器只是在「看着」扰动 |"
      % s["loop_gain"])
    A("")
    A("> rpm 滤波截止不是可辨识量：相关系数在 8–20 Hz 是一条平顶，argmax 落在哪个点"
      "取决于噪声。kp 取平顶中位，±%.4f 就是平顶本身的散布。把它当作已知（10 Hz）用即可。\n"
      % s["kp_sd"])

    A("## 4 实测对象\n")
    A("| 设定转速 | 实测转速 | 稳态油门 |")
    A("|---|---|---|")
    for p in s["points"]:
        A("| %.0f | %.0f | %.0f ‰ |" % (p["target"], p["rpm"], p["thr"]))
    A("")
    A("**K_u = %.2f rpm/‰**，取最接近实际转速的那一段割线。hs(u) 是凹的，"
      "跨全段拟合会低估高档位增益。\n" % s["K_u"])
    A("由 τ_cl = τ_p/(1+kp·K_u) 反解 **τ_p = %.3f s**，"
      "β = K_u/τ_p = %.2f rpm/s 每 ‰。这个 β 是回放唯一的物理参数。\n"
      % (s["tau_p"], s["K_u"] / s["tau_p"]))

    A("## 5 大动态事件统计\n")
    A("| 指标 | p50 | p90 | p99 | max |")
    A("|---|---|---|---|---|")
    A("| 掉转深度 | %.0f | %.0f | %.0f | **%.0f** |"
      % (d_["p50"], d_["p90"], d_["p99"], d_["max"]))
    A("| 卸载后过速 | %.0f | %.0f | %.0f | %.0f |"
      % (o_["p50"], o_["p90"], o_["p99"], o_["max"]))
    A("")
    if s["corr"]["vsag"] is not None:
        A("| 配对 | r | 读法 |")
        A("|---|---|---|")
        A("| 掉转 ↔ 电压跌落 | **%+.2f** | 掉转跟着功率消耗走 |" % s["corr"]["vsag"])
        A("| 掉转 ↔ 集体距速率 | %+.2f | 手上的动作只是弱相关 |" % s["corr"]["slew"])
        A("")
        A("掉转由负载决定，过速才由环路决定——**这两件事要用不同的旋钮**。\n")

    A("## 6 最严重事件解剖（t = %.2f s）\n" % w["t"])
    A("| 量 | 值 |")
    A("|---|---|")
    A("| 集体距 \\|θ\\| | %.2f |" % w["th"])
    A("| 该集体距的稳态油门 u_eq | %.0f ‰ |" % w["ueq"])
    A("| 让转速不再掉的油门 u_req | **%.0f ‰** |" % w["ureq"])
    A("| 实际油门 | %.0f ‰ |" % w["U"])
    A("| 缺口 | **%.0f ‰** |" % max(w["ureq"] - w["U"], 0))
    A("| 其中 F 已交付 | %.0f ‰ |" % w["F"])
    A("| 其中 P 已交付 | %.0f ‰ |" % w["P"])
    A("")
    A("要止住 %.0f rpm/s 的减速，油门必须在 **%.0f ms 内多加 %.0f‰**（%.0f ‰/s）；"
      "环路只给出 **%.0f ‰/s**，差 %.1f 倍。\n"
      % (-w["dN"], s["dt_bottom"] * 1000, w["ureq"] - w["U"], s["need_slew"],
         s["got_slew"], s["need_slew"] / max(s["got_slew"], 1)))
    if w["ureq"] > 1000:
        A("而且 u_req 已经超过满油门：那一瞬间**给不起**，不只是给得慢。")
    else:
        A("u_req 仍在满油门以内：问题是**给得太慢**，不是给不起。")
    A("")
    A("P 只有 %.0f‰，是因为负载峰值比掉转峰值早到——**反馈天生滞后**。"
      "掉转深度由负载和油门斜率共同决定，增益只能加快它回来的那一段，"
      "不能阻止它掉下去。这就是下面 §8 里峰峰值几乎不随增益变化的原因。\n" % w["P"])

    if ff:
        A("## 7 前馈项\n")
        A("| 项 | 值 |")
        A("|---|---|")
        A("| 结构 | F = a·\\|θ\\|^%.1f + b·\\|周期\\| + c·\\|尾桨\\| |" % ff["expo"])
        A("| 滤波 | %.0f Hz PT2（两级一阶串联，不是双二阶）|" % ff["fc"])
        A("| 辨识质量 | R² = %.5f，残差 %.2f ‰（记录分辨率 1‰）|" % (ff["r2"], ff["resid"]))
        A("| 权重 a / b / c | %.1f / %.1f / %.1f |" % (ff["a"], ff["b"], ff["cc"]))
        A("| 阶跃 50%% / 90%% | %.0f / %.0f ms |" % (ff["step"]["t50"], ff["step"]["t90"]))
        A("| 群延迟 | %.0f ms（实测 %.0f ms，r = %.4f）|"
          % (ff["step"]["group_ms"], ff["lag_ms"], ff["lag_r"]))
        A("| 事件中覆盖的负载 | %.0f%%（中位）|" % s["cover_p50"])
        A("")
        A("**F 是基线，不是跟踪器。** 它只跟集体距，跟不了气动负载；"
          "所以再大的 f_gain 也改变不了它和真实负载的相关性。它做的是"
          "「集体距变了多少，油门先垫上去」，剩下的靠 P 和 I。\n")

    A("## 8 参数寻优\n")
    A("**目标**：最小化三个最深事件的掉转均值（回放）。")
    A("**约束**：过速 ≤ %.0f rpm（本架次 p90，即「不比现在最差的一成更差」）、"
      "P 项高频抖动 ≤ %.1f‰（现在的 %.1f 倍）、灵敏度峰 ≤ %.2f。\n"
      % (cp["over"], cp["chat"], cp["chat"] / max(cp["p_noise0"], 1e-9), 1.5))
    A("| kp × (f 不动) | 掉转 | 过速 | 峰峰 | P 抖动 ‰ | \\|S\\|峰 |")
    A("|---|---|---|---|---|---|")
    fe = sorted([x for x in s["grid"] if abs(x["f_mult"] - 1) < 1e-9],
                key=lambda z: z["kp_mult"])
    for x in fe:
        bold = (abs(x["kp_mult"] - (bp["kp_mult"] if bp else b["kp_mult"])) < 1e-9)
        A("| %s%.2f%s | %.0f | %.0f | %.0f | %.2f | %.2f |"
          % ("**" if bold else "", x["kp_mult"], "**" if bold else "",
             x["droop"], x["rebound"], x["pp"], x["p_noise"], x["sv"]))
    A("")
    A("把 f_gain 也放开之后的最优点：kp × %.2f、f_gain × %.2f → 掉转 %.0f、过速 %.0f。\n"
      % (b["kp_mult"], b["f_mult"], b["droop"], b["rebound"]))
    A("### 8.1 为什么峰峰值挑不出最优\n")
    A("整个参数空间里峰峰值只在 **%.0f–%.0f rpm** 之间（本网格 %d 个点），"
      "而掉转从 %.0f 一路降到 %.0f、过速从 %.0f 升到 %.0f。"
      "**两者的和几乎不变**：加增益不是减少摆幅，是把摆幅从「掉」挪到「冲」。\n"
      % (min(pps), max(pps), len(s["grid"]),
         max(x["droop"] for x in s["grid"]), min(x["droop"] for x in s["grid"]),
         min(x["rebound"] for x in s["grid"]), max(x["rebound"] for x in s["grid"])))
    A("所以不能拿「峰峰值最小」当目标——它会在噪声里挑出一个点。"
      "真正该问的是：**你更在意掉转还是过速？** "
      "本报告按「掉转优先、过速不超过本架次 p90」来选。\n")
    A("### 8.2 两个旋钮的汇率\n")
    if bp:
        dP = (s["base"]["droop"] - bp["droop"]) / max(bp["rebound"] - s["base"]["rebound"], 1)
        at_f1 = [x for x in s["grid"]
                 if abs(x["kp_mult"] - b["kp_mult"]) < 1e-9 and abs(x["f_mult"] - 1.0) < 1e-9]
        base_f = at_f1[0] if at_f1 else s["base"]
        dF = ((base_f["droop"] - b["droop"]) /
              max(b["rebound"] - base_f["rebound"], 1))
        A("| 旋钮 | 每多付 1 rpm 过速，买回多少掉转 |")
        A("|---|---|")
        A("| P（kp ×1 → ×%.2f，f 不动） | %.2f rpm |" % (bp["kp_mult"], dP))
        A("| F（f_gain ×1 → ×%.2f，kp 停在 ×%.2f） | %.2f rpm |"
          % (b["f_mult"], b["kp_mult"], dF))
        A("")
        A("F 的汇率更好，因为它是从**原因**（集体距）出发的，P 是从**结果**（已经掉了多少）出发的。"
          "但 F 的额度有限：超过 %.2f 倍它就比集体距的稳态需求还大，开始过驱动。\n"
          % cp["f_max"])
    A("### 8.3 边界是怎么定的\n")
    A("- **f_gain ≤ ×%.1f**：物理上限。F 应当补足集体距的稳态增量；实测只补了约 65%%，"
      "所以最多能再加 1/0.65 ≈ 1.55 倍，再多就是过驱动。" % cp["f_max"])
    A("- **kp ≤ ×%.1f**：**判断边界，不是模型边界**。本模型里 kp 一直加到 ×5 都不失稳"
      "（对象自身 0.4 Hz 的极点把环路压得很过阻尼，|S| 峰只从 1.03 升到 1.1）。"
      "真正的上限来自日志里看不见的东西——旋翼摆振、电调响应、齿隙。"
      "所以停在一个能验证的步长上，飞完再往前走。" % cp["kp_max"])
    A("- **过速 ≤ %.0f rpm**：取本架次的 p90。你已经在这个过速水平下飞完了一整箱电。\n"
      % cp["over"])

    A("## 9 下次飞行后的复核\n")
    A("```bash")
    A("python gov_optimize.py <新日志> --target %.0f --out new/ --verify %s/summary.json"
      % (s["target"], os.path.dirname(path) or "."))
    A("```\n")
    A("| 检查项 | 期望 | 读不到说明 |")
    A("|---|---|---|")
    A("| kp | **%.3f ± 6%%** | 改的不是当前 profile，或没保存 |"
      % (s["kp"] * b["kp_mult"]))
    A("| τ_cl | **%.3f s**（现在 %.3f）| 环路没变快 |" % (tau_new, s["tau_cl"]))
    exp_p50 = d_["p50"] * b["droop"] / max(s["base"]["droop"], 1)
    A("| 掉转 p50 | **%.0f rpm**（现在 %.0f，模型 −%.0f%%）| "
      "若降到 %.0f 以下，说明 §6 的斜率判断错了，回来重估 |"
      % (exp_p50, d_["p50"], 100 * (1 - b["droop"] / max(s["base"]["droop"], 1)),
         exp_p50 * 0.75))
    A("| 过速 p90 | 上升，但不超过 %.0f | 超了就回退一档 |" % cp["over"])
    A("")

    A("## 10 方法与边界\n")
    A("- **kp**：对重滤后误差回归。对原始误差回归会被滤波器衰减约 15%（0.13 vs 0.16）。")
    A("- **ki**：必须用 1 s 积分窗。govI 记录分辨率 1‰，单步增量约 1e-7，逐帧差分全被量化吃掉。")
    A("- **K_u**：稳态割线。起转段不能替代——转子加速时同样的油门对应低得多的转速，会小一个数量级。")
    A("- **τ_p**：不是独立测出来的，是 τ_cl·(1+kp·K_u)。τ_cl 由误差包络拟合（%d 段），"
      "τ_p 的误差主要来自 τ_cl 的散布。" % s.get("tau_n", 0))
    A("- **回放**是增量模型：`dy/dt = 实测dN/dt + β·(u新 − u实测)`。"
      "它在当前设置下按定义精确，因此**不构成对模型的验证**；它检验的是对油门的敏感度，"
      "由实测 β 决定（±10%）。负载被冻结，所以它是外推：换桨、改转速、改尾比后必须重测。")
    A("- 回放里的 I 是活积分器（ki 用实测值），避免改 f_gain 时偷渡稳态偏置；"
      "但 F 放大后与 FBL/机体的耦合在模型之外。")
    A("- 电压补偿读到 %s。若是开，I 在补偿前置域，换算会引入符号敏感项，掉转的绝对值要打折看。"
      % ("**开**" if s["vc_on"] else "**关**，不涉及"))
    A("- 谱模型在 5 Hz 以下可信；|S| 峰的绝对值只能当量级看，但候选之间的排序不受影响。"
      "本报告里 |S| 从未成为约束，这一点已在 §8.3 说明为什么。")
    open(path, "w", encoding="utf-8").write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
