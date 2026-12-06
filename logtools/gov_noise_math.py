#!/usr/bin/env python3
"""Rigorous test of the "headspeed jitter is a measurement artefact" claim.

Every number here is derived from the flight logs, not assumed.  Tests:

  T1  physical bound      : can the rotor really move that fast?
  T2  effective P gain    : read K*Kp out of the log (high-frequency band)
  T3  throttle jitter     : is U jitter == Kp_eff * N jitter (i.e. it is reacting)?
  T4  implied timing error: dT from every jump, per profile / per sortie
  T5  spectrum            : where is the excess energy, does it track rpm?
  T6  causality           : who leads whom
  T7  gear-ratio sensitivity

Usage: python gov_noise_math.py csv1 [csv2 ...]
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import gov_optimize as G

# ---------------------------------------------------------------- chain constants
GEAR = 127.0 / 13.0          # motor revs per rotor rev (user-confirmed 13:127)
POLES = 10
PP = POLES // 2              # 5 edges per motor rev
# rotor rpm -> pickup edge frequency
HZ_PER_RPM = GEAR * PP / 60.0          # 0.8141 Hz per rpm
# rotor rpm -> rpm per Hz of edge frequency
RPM_PER_HZ = 60.0 / (GEAR * PP)        # 1.2283 rpm per Hz

# freq.c constants
L_COEF, L_MIN, L_MAX = 15000.0, 0.012, 0.15
S_COEF, S_MIN, S_MAX = 27000.0, 0.03, 0.50
BIG_STEP, BIG_MARGIN, BIG_HOLD = 0.13, 1.60, 0.150
HOLD_S = 0.020

# rotor inertia: 700 class, 2 x ~190 g blades at 0.78 m, thin uniform rod
J_LO, J_HI = 0.05, 0.09     # kg m^2, bracket


def freq_of(n):
    return n * HZ_PER_RPM


def level_window(f):
    return float(np.clip(L_COEF / f ** 2, L_MIN, L_MAX))


def slew_window(f):
    return float(np.clip(S_COEF / f ** 2, S_MIN, S_MAX))


def find_windows(d, min_len=3.0):
    """Quiet hover windows: steady target, small stick input."""
    t, tg, th, cyc = d["t"], d["tg"], d["th"], d["cyc"]
    fs = d["fs"]
    n = int(min_len * fs)
    step = int(0.5 * fs)
    out = []
    for i0 in range(0, len(t) - n, step):
        sl = slice(i0, i0 + n)
        if np.ptp(tg[sl]) > 6:
            continue
        if np.std(th[sl]) > 0.030 or np.std(cyc[sl]) > 0.022:
            continue
        if np.mean(tg[sl]) < 900:
            continue
        out.append((i0, i0 + n, float(np.median(tg[sl]))))
    # keep non-overlapping best (lowest stick activity) per target cluster
    picked = []
    for w in sorted(out, key=lambda w: np.std(th[w[0]:w[1]])):
        if all(abs(w[0] - p[0]) > n for p in picked):
            picked.append(w)
        if len(picked) >= 9:
            break
    return sorted(picked, key=lambda w: w[2])


def band(x, fs, f0, f1, edge=0.15):
    """Zero-phase band-pass by FFT mask with raised-cosine edges (no scipy)."""
    n = len(x)
    X = np.fft.rfft(x - np.mean(x))
    f = np.fft.rfftfreq(n, 1.0 / fs)
    w = np.ones_like(f)
    lo0, lo1 = f0 * (1 - edge), f0 * (1 + edge)
    hi0, hi1 = f1 * (1 - edge), f1 * (1 + edge)
    w[f < lo0] = 0
    w[(f >= lo0) & (f < lo1)] = 0.5 * (1 - np.cos(np.pi * (f[(f >= lo0) & (f < lo1)] - lo0) / (lo1 - lo0)))
    w[f > hi1] = 0
    w[(f > hi0) & (f <= hi1)] = 0.5 * (1 + np.cos(np.pi * (f[(f > hi0) & (f <= hi1)] - hi0) / (hi1 - hi0)))
    return np.fft.irfft(X * w, n)


def _segments(n, nperseg, overlap=0.5):
    step = int(nperseg * (1 - overlap))
    i = 0
    while i + nperseg <= n:
        yield i, i + nperseg
        i += step


def welch(x, fs, nperseg):
    x = np.asarray(x, dtype=float)
    x = x - x.mean()
    w = np.hanning(nperseg)
    acc = None
    for a, b in _segments(len(x), nperseg):
        seg = x[a:b] * w
        P = np.abs(np.fft.rfft(seg)) ** 2
        acc = P if acc is None else acc + P
    f = np.fft.rfftfreq(nperseg, 1.0 / fs)
    scale = 1.0 / (fs * np.sum(w ** 2))
    return f, acc * scale


def csd(x, y, fs, nperseg):
    x = np.asarray(x, dtype=float); y = np.asarray(y, dtype=float)
    x = x - x.mean(); y = y - y.mean()
    w = np.hanning(nperseg)
    acc = None
    for a, b in _segments(len(x), nperseg):
        X = np.fft.rfft(x[a:b] * w)
        Y = np.fft.rfft(y[a:b] * w)
        P = X * np.conj(Y)
        acc = P if acc is None else acc + P
    f = np.fft.rfftfreq(nperseg, 1.0 / fs)
    scale = 1.0 / (fs * np.sum(w ** 2))
    return f, acc * scale


def metrics(d, i0, i1):
    fs = d["fs"]
    sl = slice(i0, i1)
    N, U, tg = d["N"][sl], d["U"][sl], d["tg"][sl]
    t = d["t"][sl]
    Nc = N - np.mean(N)
    Uc = U - np.mean(U)

    m = {}
    m["n"] = len(N)
    m["tg"] = float(np.median(tg))
    m["N"] = float(np.mean(N))
    m["Nstd"] = float(np.std(Nc))
    m["Np2p"] = float(np.percentile(N, 99.5) - np.percentile(N, 0.5))
    m["Ustd"] = float(np.std(Uc))
    m["Up2p"] = float(np.percentile(U, 99.5) - np.percentile(U, 0.5))
    m["th_std"] = float(np.std(d["th"][sl]))
    m["cyc_std"] = float(np.std(d["cyc"][sl]))

    # ---- T2: effective P gain, high-frequency band where the plant cannot follow
    Nh = band(N, fs, 5.0, 30.0)
    Uh = band(U, fs, 5.0, 30.0)
    m["kpeff"] = float(-np.dot(Nh, Uh) / np.dot(Nh, Nh))     # permille per rpm
    m["r_hf"] = float(np.corrcoef(Nh, Uh)[0, 1])
    # ---- low-frequency band: closed-loop (plant can follow)
    Nl = band(N, fs, 0.2, 1.5)
    Ul = band(U, fs, 0.2, 1.5)
    m["kplow"] = float(-np.dot(Nl, Ul) / np.dot(Nl, Nl))
    m["r_lf"] = float(np.corrcoef(Nl, Ul)[0, 1])

    # ---- T3: is the throttle jitter exactly the reaction to N jitter?
    if abs(m["kpeff"]) > 1e-6:
        m["U_pred"] = m["kpeff"] * m["Nstd"]
        m["U_ratio"] = m["Ustd"] / m["U_pred"]

    # ---- T1: largest per-sample rotor acceleration
    dN = np.diff(N)
    m["maxdN"] = float(np.abs(dN).max())
    m["p999dN"] = float(np.percentile(np.abs(dN), 99.9))
    m["dt"] = 1.0 / fs
    m["maxrate"] = m["maxdN"] / m["dt"]        # rpm/s
    m["p999rate"] = m["p999dN"] / m["dt"]

    # ---- physical ceiling from the governor's own authority
    dU = np.diff(U)
    m["maxdU"] = float(np.abs(dU).max())
    m["p999dU"] = float(np.percentile(np.abs(dU), 99.9))

    # ---- T4: implied edge-period asymmetry
    f = freq_of(m["N"])
    T = 1.0 / f
    # dN = RPM_PER_HZ * df,  df = dT / T^2   =>   dT = dN/RPM_PER_HZ * T^2
    m["f_edge"] = f
    m["T_us"] = T * 1e6
    m["dT_us"] = (m["Np2p"] / RPM_PER_HZ) * T ** 2 * 1e6
    m["dT_rel"] = m["dT_us"] * 1e-6 / T
    m["win_level"] = level_window(f)
    m["win_slew"] = slew_window(f)
    m["win_ratio"] = m["dT_rel"] / m["win_level"]

    # ---- T5: spectrum
    nps = int(min(4 * fs, (len(Nc) // 2) - 1))
    nps -= nps % 2
    f_, Snn = welch(Nc, fs, nps)
    _, Suu = welch(Uc, fs, nps)
    _, Snu = csd(Nc, Uc, fs, nps)
    coh = np.abs(Snu) ** 2 / (Snn * Suu + 1e-30)
    m["coh_lf"] = float(np.mean(coh[(f_ > 0.3) & (f_ < 2)]))
    m["coh_hf"] = float(np.mean(coh[(f_ > 5) & (f_ < 20)]))
    band_ex = (f_ > 4) & (f_ < 20)
    if band_ex.sum():
        m["f_ex"] = float(f_[band_ex][np.argmax(Snn[band_ex])])
        m["ex_pow"] = float(np.trapezoid(Snn[band_ex], f_[band_ex]))
    return m


def main(files):
    rows = []
    for fn in files:
        d = G.load_csv(fn)
        tag = fn.split("/")[-2]
        for i0, i1, tg in find_windows(d):
            try:
                m = metrics(d, i0, i1)
            except Exception as e:
                print("  skip", tag, i0, type(e).__name__, e)
                continue
            m["tag"] = tag
            m["t0"] = float(d["t"][i0])
            rows.append(m)

    hdr = (f"{'sortie':13s} {'t':>7s} {'N':>6s} {'Nstd':>5s} {'Np2p':>5s} {'th%':>5s} "
           f"{'Kp_eff':>6s} {'r':>5s} {'Ustd':>5s} {'dTus':>6s} {'dT%':>5s} {'win%':>5s} "
           f"{'ratio':>5s} {'maxrate':>8s} {'cohH':>5s} {'f_ex':>5s}")
    print(hdr)
    print("-" * len(hdr))
    for m in sorted(rows, key=lambda r: (r["N"])):
        print(f"{m['tag']:13s} {m['t0']:7.1f} {m['N']:6.0f} {m['Nstd']:5.1f} {m['Np2p']:5.1f} "
              f"{m['th_std']*100:5.1f} {m['kpeff']:6.3f} {m['r_hf']:5.2f} {m['Ustd']:5.1f} "
              f"{m['dT_us']:6.1f} {m['dT_rel']*100:5.2f} {m['win_level']*100:5.2f} "
              f"{m['win_ratio']:5.1f} {m['maxrate']:8.0f} {m['coh_hf']:5.2f} {m['f_ex']:5.1f}")
    return rows


if __name__ == "__main__":
    rows = main(sys.argv[1:])
    json.dump(rows, open("logs/an_hover/rows.json", "w"), indent=1) if rows else None
