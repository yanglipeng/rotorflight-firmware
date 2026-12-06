#!/usr/bin/env python3
"""Stage 6: constrained gain search with plant-uncertainty sensitivity."""
import json
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_stage3 import sens, C_of, band_rms

d = np.load("logs/an_1130/gov_scan.npz")
f = d["f"]
Sd = d["Sd"].copy()
i03 = np.searchsorted(f, 0.30)
Sd[:i03] = Sd[i03]

KP0, KI0 = 0.1462, 0.3790
BANDS = [(0.3, 0.6), (0.6, 1.0), (1.0, 3.0), (3.0, 10.0), (10.0, 60.0)]

def ev(kp, ki, Sdd=Sd, **kw):
    S, L = sens(f, kp, ki, **kw)
    See = np.abs(S)**2*Sdd
    Suu = np.abs(C_of(f, kp, ki)*S)**2*Sdd
    r = [band_rms(f, See, lo, hi) for lo, hi in BANDS]
    u = [band_rms(f, Suu, lo, hi) for lo, hi in BANDS]
    mag = np.abs(L); ph = np.unwrap(np.angle(L))
    idx = np.where((mag[:-1] >= 1) & (mag[1:] < 1))[0]
    fc = f[idx[0]] if len(idx) else np.nan
    pm = 180+np.degrees(ph[idx[0]]) if len(idx) else np.nan
    return dict(kp=kp, ki=ki, fc=fc, pm=pm[0] if hasattr(pm, "__len__") else pm,
                r03=r[0], r06=r[1], r13=r[2], r3p=np.sqrt(r[3]**2+r[4]**2),
                rmid=np.sqrt(r[0]**2+r[1]**2+r[2]**2),
                rtot=np.sqrt(sum(x**2 for x in r)),
                chat=np.sqrt(u[3]**2+u[4]**2))

if __name__ == "__main__":
    b = ev(KP0, KI0)
    print("plant sensitivity: tau {0.02,0.03,0.05,0.08} s")
    print(f"{'tau':>5s}" + "".join(f"{t:>9.2f}" for t in (0.02, 0.03, 0.05, 0.08)))
    for kp, ki in [(0.1462, 0.379), (0.30, 0.38), (0.38, 0.38), (0.44, 0.45),
                   (0.51, 0.45), (0.58, 0.53), (0.73, 0.53)]:
        row = [ev(kp, ki, tau=t, T=0.028)["pm"] for t in (0.02, 0.03, 0.05, 0.08)]
        print(f"{kp:5.3f}" + "".join(f"{x:9.0f}" for x in row) + f"   PM [deg] at |L|=1")

    print("\n" + "="*96)
    print(f"{'kp':>6s} {'ki':>6s} {'xP':>4s} {'xI':>4s} {'fc':>6s} {'PM':>5s} "
          f"{'0.3-0.6':>8s} {'0.6-1':>7s} {'1-3':>6s} {'0.3-3':>7s} {'>3':>6s} {'tot':>6s} {'chat':>6s}")
    best = []
    for xp in [1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5]:
        for xi in [1, 1.5, 2, 3]:
            e = ev(KP0*xp, KI0*xi)
            print(f"{e['kp']:6.3f} {e['ki']:6.3f} {xp:4.1f} {xi:4.1f} {e['fc']:6.2f} "
                  f"{e['pm']:5.0f} {e['r03']:8.2f} {e['r06']:7.2f} {e['r13']:6.2f} "
                  f"{e['rmid']:7.2f} {e['r3p']:6.2f} {e['rtot']:6.2f} {e['chat']:6.2f}")
            best.append(e)
    json.dump(best, open("logs/an_1130/gov_scan_fine.json", "w"), indent=1)

    print("\n--- candidates that keep PM>=45 deg at tau=0.08 s (worst case)")
    for e in best:
        w = ev(e["kp"], e["ki"], tau=0.08, T=0.028)
        if w["pm"] >= 45:
            print(f"  kp={e['kp']:.3f} ki={e['ki']:.3f}  PM(tau=.03)={e['pm']:.0f} "
                  f"PM(tau=.08)={w['pm']:.0f} fc={w['fc']:.2f}  0.3-3 rms {e['rmid']:.2f} "
                  f"(base {b['rmid']:.2f})  chatter {e['chat']:.2f}")
