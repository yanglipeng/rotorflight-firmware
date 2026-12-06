#!/usr/bin/env python3
"""Stage 4: model check across flights + gain scan against the raw spectra."""
import json
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_model import load, resample, pick, ctrl_gains, welch, FS
from gov_stage3 import C_of, P_of, sens, forecast, band_rms, KOBJ, TAU, TDELAY

FILES = {
    "1130": "logs/an_1130/d30.csv",
    "1128": "logs/an_1130/d28_last.csv",
    "1122": "logs/sweep/20261122_151930.csv",
    "1123": "logs/sweep/20261123_092028.csv",
}

def spectra(fn, nper=16384):
    d = resample(load(fn))
    best = None
    for i0, i1 in pick(d):
        kp, ki, r = ctrl_gains(d, i0, i1)
        if r > 0.95:
            dur = d["t"][i1-1]-d["t"][i0]
            if best is None or dur > best[0]:
                best = (dur, i0, i1, kp, ki, r)
    dur, i0, i1, kp, ki, r = best
    e = (d["govTarget"]-d["headspeed"])[i0:i1]
    u = d["govP"][i0:i1]
    f, See = welch(e, nper=nper, fs=FS)
    _, Suu = welch(u, nper=nper, fs=FS)
    return dict(f=f, See=See, Suu=Suu, kp=kp, ki=ki, r=r, dur=dur,
                hs=np.median(d["headspeed"][i0:i1]), eSD=e.std())

def smooth_log(f, S, n=7):
    """Smooth in log-log with a moving average, floor at f>0.05."""
    ls = np.log(np.maximum(S, 1e-12))
    k = np.ones(n)/n
    return np.exp(np.convolve(ls, k, mode="same"))

def main():
    D = {k: spectra(v) for k, v in FILES.items()}
    f = D["1130"]["f"]
    m = (f >= 0.08) & (f <= 60)

    print("=== plant check: reverse-engineered disturbance spectra, same machine")
    print(f"{'band':>12s}" + "".join(f"{k:>10s}" for k in D))
    bands = [(0.1, 0.3), (0.3, 0.6), (0.6, 1), (1, 3), (3, 10), (10, 60)]
    Sdd = {}
    for k, v in D.items():
        S, L = sens(f, v["kp"], v["ki"])
        Sdd[k] = v["See"]/np.maximum(np.abs(S)**2, 1e-12)
    for lo, hi in bands:
        print(f"  {lo:4.2f}-{hi:5.2f}" + "".join(f"{band_rms(f, Sdd[k], lo, hi):10.2f}" for k in D))

    print("\n=== measured error rms per band (rpm)")
    for lo, hi in bands:
        print(f"  {lo:4.2f}-{hi:5.2f}" + "".join(f"{band_rms(f, D[k]['See'], lo, hi):10.2f}" for k in D))

    print("\n=== throttle chatter (govP) rms per band, permille")
    for lo, hi in bands:
        print(f"  {lo:4.2f}-{hi:5.2f}" + "".join(f"{band_rms(f, D[k]['Suu'], lo, hi):10.2f}" for k in D))

    base = D["1130"]
    kp0, ki0 = base["kp"], base["ki"]
    Sd = smooth_log(f, Sdd["1130"])
    Sd = np.maximum(Sd, 1e-9)

    print(f"\n=== model self-check on 1130 (kp={kp0:.4f} ki={ki0:.4f})")
    See_p, Suu_p, S, L = forecast(kp0, ki0, Sd, f)
    for lo, hi in bands:
        a = band_rms(f, See_p, lo, hi); b = band_rms(f, base["See"], lo, hi)
        print(f"  {lo:4.2f}-{hi:5.2f}  model {a:7.2f}  measured {b:7.2f}  ratio {a/max(b,1e-9):5.2f}")

    print(f"\n=== open loop |L| at key frequencies, current settings")
    for ff in [0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0]:
        S, L = sens(np.array([ff]), kp0, ki0)
        print(f"  {ff:5.2f} Hz  |L|={np.abs(L)[0]:6.3f}  |S|={np.abs(S)[0]:6.3f}")

    np.savez("logs/an_1130/gov_scan.npz", f=f, Sd=Sd,
             **{f"See_{k}": v["See"] for k, v in D.items()},
             **{f"Suu_{k}": v["Suu"] for k, v in D.items()})
    json.dump({k: dict(kp=v["kp"], ki=v["ki"], r=v["r"], dur=v["dur"],
                       hs=v["hs"], eSD=v["eSD"]) for k, v in D.items()},
              open("logs/an_1130/gov_flights.json", "w"), indent=1)

if __name__ == "__main__":
    main()
