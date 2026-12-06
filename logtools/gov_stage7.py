#!/usr/bin/env python3
"""Stage 7: final model with rpm-measurement filter, final gain choice.

Loop (derived, see report):
    y_true = (P0*C*r - d)/(1+L),  L = H*P0*C
    e_true = (r + d)/(1+L),       y_meas = H*y_true
so the measured error spectrum is |H|^2*Sdd/|1+L|^2 and the disturbance the
user actually hears is Sdd/|1+L|^2.
"""
import json
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_stage3 import band_rms

KOBJ = 2.48
TAU = 0.020
T0 = 0.005
FRPM = 10.0     # gov_rpm_filter default, PT2

d = np.load("logs/an_1130/gov_scan.npz")
f = d["f"]
See_meas = d["See_1130"].copy()

def H(f, frpm=FRPM):
    return 1.0/(1.0+1j*f/frpm)**2

def P0(f, K=KOBJ, tau=TAU, T0=T0):
    return K*np.exp(-1j*2*np.pi*f*T0)/(1+1j*2*np.pi*f*tau)

def loop(f, kp, ki, frpm=FRPM, **kw):
    C = kp + ki/(1j*2*np.pi*np.maximum(f, 1e-9))
    P = P0(f, **kw)
    L = H(f, frpm)*P*C
    return L, C, P

KP0, KI0 = 0.1462, 0.3790

# Apparent (post-filter) disturbance: defined so that the model reproduces the
# measured spectrum exactly at the current settings.  Any gain change is then a
# pure extrapolation of the identified loop.
L0, C0, P0f = loop(f, KP0, KI0)
Sdd_true = See_meas*np.abs(1+L0)**2

BANDS = [(0.3, 0.6), (0.6, 1.0), (1.0, 3.0), (3.0, 8.0), (8.0, 60.0)]

def ev(kp, ki, frpm=FRPM, **kw):
    L, C, P = loop(f, kp, ki, frpm, **kw)
    See = Sdd_true/np.abs(1+L)**2
    Suu = np.abs(C/(1+L))**2*Sdd_true
    r = [band_rms(f, See, lo, hi) for lo, hi in BANDS]
    u = [band_rms(f, Suu, lo, hi) for lo, hi in BANDS]
    mag = np.abs(L); ph = np.unwrap(np.angle(L))
    idx = np.where((mag[:-1] >= 1) & (mag[1:] < 1))[0]
    fc = f[idx[0]] if len(idx) else np.nan
    pm = 180+np.degrees(ph[idx[0]]) if len(idx) else np.nan
    return dict(kp=kp, ki=ki, frpm=frpm, fc=float(fc), pm=float(pm),
                r1=np.hypot(r[0], r[1]), r2=r[2], r3=r[3],
                mid=float(np.sqrt(r[0]**2+r[1]**2+r[2]**2)),
                tot=float(np.sqrt(sum(x**2 for x in r))),
                chat=float(np.sqrt(u[3]**2+u[4]**2)))

if __name__ == "__main__":
    b = ev(KP0, KI0)
    print(f"baseline kp={KP0} ki={KI0}: 0.3-1 {b['r1']:.2f}  1-3 {b['r2']:.2f}  "
          f"0.3-3 {b['mid']:.2f}  >3 {np.hypot(b['r3'],0):.2f}  chat {b['chat']:.2f}")
    print(f"measured, for reference: 0.3-1 {np.hypot(11.90,12.94):.2f}  "
          f"1-3 14.83  0.3-3 22.99")
    print(f"\n{'kp':>6s} {'xP':>4s} {'frpm':>5s} {'fc':>6s} {'PM':>5s} {'0.3-1':>7s} "
          f"{'1-3':>6s} {'0.3-3':>7s} {'>3':>6s} {'chat':>6s} {'vs base':>8s}")
    for frpm in (10.0, 30.0, 50.0):
        for xp in (1.5, 2, 2.5, 3, 3.5, 4, 5):
            e = ev(KP0*xp, KI0, frpm)
            print(f"{e['kp']:6.3f} {xp:4.1f} {frpm:5.0f} {e['fc']:6.2f} {e['pm']:5.0f} "
                  f"{e['r1']:7.2f} {e['r2']:6.2f} {e['mid']:7.2f} {e['r3']:6.2f} "
                  f"{e['chat']:6.2f} {100*(e['mid']/b['mid']-1):7.0f}%")
        print()
