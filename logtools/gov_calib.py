#!/usr/bin/env python3
"""Verify the governor gains from a raw blackbox CSV export.

Prints, per steady segment:
    kp  [permille throttle per rpm]   band-passed regression of govP on error
    ki  [permille throttle per rpm/s] 1 s integrator windows
    r                                 correlation of the integrator fit

Reference values for AK700 @2150 (2026-11-28 / 11-30): kp 0.146-0.148, ki 0.378-0.379.
Configuration change: p_gain scales kp linearly; i_gain scales ki linearly.
"""
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_model import load, resample, pick, ctrl_gains

def main():
    print(f"{'file':26s} {'t0':>6s} {'dur':>6s} {'hs':>6s} {'eSD':>6s} "
          f"{'kp':>8s} {'ki':>8s} {'r':>7s}")
    for fn in sys.argv[1:]:
        try:
            d = resample(load(fn))
        except Exception as e:
            print(f"{fn}: load failed ({e})"); continue
        hit = False
        for i0, i1 in pick(d):
            kp, ki, r = ctrl_gains(d, i0, i1)
            e = (d["govTarget"]-d["headspeed"])[i0:i1]
            hit = True
            print(f"{fn.split('/')[-1][:26]:26s} {d['t'][i0]:6.1f} {d['t'][i1-1]-d['t'][i0]:6.1f} "
                  f"{np.median(d['headspeed'][i0:i1]):6.0f} {e.std():6.2f} "
                  f"{kp:8.4f} {ki:8.4f} {r:7.4f}")
        if not hit:
            print(f"{fn}: no steady governed segment found")

if __name__ == "__main__":
    main()
