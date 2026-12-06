"""Per-profile check: did the governor gains really change between headspeeds?

The blackbox header prints `govPID` once, at log start.  If the aircraft changes
PID profile in flight (flight mode, stick command, AUX box), the header keeps
showing the takeoff profile while `governorInitProfile()` has already reloaded
`gov.K/Kp/Ki/Kf` twice.  This script measures the F coefficient

    F = a|coll|^2 + b|cyc| + c|yaw|,   a = (gain/100)(f_gain/100) w * 1000

and K*Kp per headspeed plateau.  A step in `a` between plateaus proves the
profile switch took effect; a constant `a` proves it did not.

Usage:
    python gov_profile_check.py logs/an_2day/a1_1128_1434/dyn.csv [--roll]
"""
import sys, os
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gov_optimize as G


def fit_a(d, m, fc=15):
    th2 = G.pt2(d["th"] ** 2, fc)
    cyc = G.pt2(d["cyc"], fc)
    yaw = G.pt2(d["yaw"], fc)
    A = np.column_stack([th2[m], cyc[m], yaw[m]])
    c, *_ = np.linalg.lstsq(A, d["F"][m], rcond=None)
    r = d["F"][m] - A @ c
    return float(c[0]), float(1 - r.var() / d["F"][m].var())


def fit_kp(d, m):
    e = d["tg"] - G.pt2(d["N"], 15)
    ok = m & (np.abs(e) > 3)
    if ok.sum() < 200:
        return float("nan"), float("nan")
    k = np.polyfit(e[ok], d["P"][ok], 1)[0]
    r = np.corrcoef(e[ok], d["P"][ok])[0, 1]
    return float(k), float(r)


def plateaus(d):
    tgs = np.round(d["tg"] / 50.0) * 50
    dN = np.abs(np.gradient(G.pt2(d["N"], 15), 1.0 / d["fs"]))
    print(" target      n   a_meas   R2   K*Kp    r     Nmed")
    for target in sorted(set(tgs[(tgs > 800) & (d["N"] > 500)])):
        m = (tgs == target) & (d["N"] > 500) & (dN < 150)
        if m.sum() < 500:
            continue
        if np.std(d["th"][m]) < 0.02 or np.ptp(d["F"][m]) < 0.02:
            print(f"{target:7.0f} {m.sum():6d}   (no collective excitation)")
            continue
        a, r2 = fit_a(d, m)
        kp, rp = fit_kp(d, m)
        print(f"{target:7.0f} {m.sum():6d} {a:7.1f} {r2:5.2f} {kp:6.3f} {rp:6.3f}"
              f" {np.median(d['N'][m]):6.0f}")


def rolling(d, win=8.0, step=4.0):
    fs = d["fs"]
    th2 = G.pt2(d["th"] ** 2, 15)
    cyc = G.pt2(d["cyc"], 15)
    yaw = G.pt2(d["yaw"], 15)
    w, s = int(win * fs), int(step * fs)
    print("  t_s target  a_roll    R2   Nmed")
    for k in range(w, len(d["t"]), s):
        sl = slice(k - w, k)
        tg = np.median(d["tg"][sl])
        if tg < 800 or np.std(d["th"][sl]) < 0.03:
            continue
        A = np.column_stack([th2[sl], cyc[sl], yaw[sl]])
        c, *_ = np.linalg.lstsq(A, d["F"][sl], rcond=None)
        r = d["F"][sl] - A @ c
        r2 = 1 - r.var() / d["F"][sl].var()
        print(f"{d['t'][k]:6.0f} {tg:6.0f} {c[0]:7.1f} {r2:5.2f}"
              f" {np.median(d['N'][sl]):6.0f}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    d = G.load_csv(sys.argv[1])
    print(f"{sys.argv[1]}  fs={d['fs']:.0f} Hz  coll={d['coll_src']}")
    plateaus(d)
    if "--roll" in sys.argv:
        print()
        rolling(d)


if __name__ == "__main__":
    main()
