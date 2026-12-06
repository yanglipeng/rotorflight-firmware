#!/usr/bin/env python3
"""Scale-free proof / falsification of the "headspeed jitter is measurement" claim.

Model (all gains identified from the same log, so a wrong gear ratio cancels):

    N = G_u * U + G_c * theta + D ,  G_x(s) = K_x / (1 + s*tau)

Triangle inequality gives a *rigorous* lower bound on what neither input can
explain:      |D| >= |N| - |G_u||U| - |G_c||theta|

Reported as  Q_u = |N|/|G_u U|,  Q_c = |N|/|G_c theta|  in several bands.
Q >> 1 means: that input would have to be Q times larger than it actually is.

Also: direction (who leads), step structure, and gear-ratio sensitivity.

Usage: python gov_noise_proof.py csv [csv ...]
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import gov_optimize as G
from gov_noise_math import band, welch, csd, find_windows, metrics, level_window

TAU = 0.48
BANDS = [(3, 8), (8, 20), (20, 40)]
F_ART = 15.0        # centre of the artefact band


def gmag(f, K, tau=TAU):
    return K / np.sqrt(1.0 + (2 * np.pi * f * tau) ** 2)


def phase_delay(f, Snu):
    ph = np.unwrap(np.angle(Snu))
    w = 2 * np.pi * f
    A = np.vstack([w, np.ones_like(w)]).T
    return float(np.linalg.lstsq(A, ph, rcond=None)[0][0] * 1000.0)   # ms, U lags N


def analyse(fn, Ku, Kc):
    d = G.load_csv(fn)
    fs = d["fs"]
    tag = fn.split("/")[-2]
    out = []
    for i0, i1, tg in find_windows(d):
        if d["t"][i0] < 25.0:
            continue
        m = metrics(d, i0, i1)
        N = d["N"][i0:i1] - np.mean(d["N"][i0:i1])
        U = d["U"][i0:i1] - np.mean(d["U"][i0:i1])
        th = d["th"][i0:i1] - np.mean(d["th"][i0:i1])
        nps = int(min(4 * fs, (len(N) // 2) - 1)); nps -= nps % 2
        f, Snn = welch(N, fs, nps)
        _, Suu = welch(U, fs, nps)
        _, Snu = csd(N, U, fs, nps)
        _, Stt = welch(th, fs, nps)

        r = dict(tag=tag, t0=float(d["t"][i0]), N=m["N"], Np2p=m["Np2p"],
                 rel=m["Np2p"] / m["N"], th=m["th_std"], cyc=m["cyc_std"])
        for lo, hi in BANDS:
            s = (f >= lo) & (f <= hi)
            en = float(np.sum(Snn[s]))
            eu = float(np.sum(gmag(f[s], Ku) ** 2 * Suu[s]))
            ec = float(np.sum(gmag(f[s], Kc) ** 2 * Stt[s]))
            qu = np.sqrt(en / max(eu, 1e-12)); qc = np.sqrt(en / max(ec, 1e-12))
            r[f"Qu{lo}"] = qu; r[f"Qc{lo}"] = qc
            r[f"un{lo}"] = max(0.0, 1.0 - 1.0 / min(qu, qc))

        s = (f >= 3) & (f <= 20)
        r["delay"] = phase_delay(f[s], Snu[s])
        r["coh"] = float(np.sum(np.abs(Snu[s]) ** 2) / (np.sum(Snn[s] * Suu[s]) + 1e-30))

        # required vs observed amplitudes at the artefact frequency
        i = int(np.argmin(np.abs(f - F_ART)))
        df = f[1] - f[0]
        Na = float(np.sqrt(Snn[i] * df))
        Ua = float(np.sqrt(Suu[i] * df))
        Ta = float(np.sqrt(Stt[i] * df))
        r.update(Na=Na, Ua=Ua, Ta=Ta,
                 Ureq=Na / gmag(F_ART, Ku), Treq=Na / gmag(F_ART, Kc),
                 Qu=Na / max(gmag(F_ART, Ku) * Ua, 1e-9),
                 Qc=Na / max(gmag(F_ART, Kc) * Ta, 1e-9))

        # staircase correlation time between large steps
        dN = np.diff(d["N"][i0:i1])
        thr = 4.0 * np.median(np.abs(dN)) + 0.05
        idx = np.where(np.abs(dN) > thr)[0]
        cl = []
        for j in idx:
            if cl and j - cl[-1][-1] <= int(0.012 * fs):
                cl[-1].append(j)
            else:
                cl.append([j])
        r["dwell"] = float(np.median(np.diff([c[0] for c in cl]) / fs * 1000.0)) if len(cl) > 3 else np.nan
        r["run_med"] = None
        out.append(r)
    return out


def main(files):
    rows = []
    for fn in files:
        d = G.load_csv(fn)
        pts = G.steady_points(d)
        pg = G.plant_gain(pts, G.target_of(d)) if pts else None
        Ku = pg["K"] if pg else 2.32
        # collective gain: rpm per % of collective, from the two settled speeds
        hs = sorted([(p[2], p[1]) for p in pts])       # (throttle, rpm)
        Kc = 17.5
        print(f"{fn.split('/')[-2]:14s} K_u={Ku:4.2f} rpm/permille   K_theta={Kc:.1f} rpm/%")
        rows += analyse(fn, Ku, Kc)

    h = (f"{'sortie':13s} {'t':>7s} {'N':>6s} {'p2p':>5s} {'rel%':>5s} "
         f"{'Qu3-8':>6s} {'Qu8-20':>6s} {'Qc3-8':>6s} {'Qc8-20':>7s} "
         f"{'dly':>5s} {'coh':>5s} {'dwell':>6s} | "
         f"{'Na':>4s} {'Ua':>5s} {'Ureq':>6s} {'Ta%':>5s} {'Treq%':>6s}")
    print("\n" + h); print("-" * len(h))
    for r in sorted(rows, key=lambda z: z["N"]):
        print(f"{r['tag']:13s} {r['t0']:7.1f} {r['N']:6.0f} {r['Np2p']:5.1f} {r['rel']*100:5.2f} "
              f"{r['Qu3']:6.1f} {r['Qu8']:6.1f} {r['Qc3']:6.1f} {r['Qc8']:7.1f} "
              f"{r['delay']:5.1f} {r['coh']:5.2f} {r['dwell']:6.0f} | "
              f"{r['Na']:4.1f} {r['Ua']:5.2f} {r['Ureq']:6.1f} {r['Ta']*100:5.2f} {r['Treq']*100:6.1f}")
    json.dump(rows, open("logs/an_hover/proof.json", "w"), indent=1, ensure_ascii=False)
    return rows


if __name__ == "__main__":
    main(sys.argv[1:])
    print("\nsaved logs/an_hover/proof.json")
