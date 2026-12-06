#!/usr/bin/env python3
"""Stage 3: closed-loop model, cross-check against the raw spectra, gain scan.

Model (all in the same units as the log):
    C(jw) = kp + ki/(jw)                      [permille/rpm]
    P(jw) = Kobj * exp(-jwT) / (1 + jw*tau)   [rpm/permille]
    S(jw) = 1 / (1 + C*P)                     sensitivity
    S_ee   = |S|^2 * S_dd
    S_uu   = |C*S|^2 * S_dd   (throttle chatter)
"""
import json
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_model import load, resample, pick, ctrl_gains, welch, FS

KOBJ = 2.70      # rpm per permille throttle  (from 1250/1800/2150 steady points)
TAU = 0.030      # s, rotor/ESC lag            (from spool-up step fit)
TDELAY = 0.028   # s, transport + rpm filter   (from spool-up step fit)

def C_of(f, kp, ki):
    w = 2*np.pi*np.maximum(f, 1e-6)
    return kp + ki/(1j*w)

def P_of(f, K=KOBJ, tau=TAU, T=TDELAY):
    w = 2*np.pi*f
    return K*np.exp(-1j*w*T)/(1+1j*w*tau)

def sens(f, kp, ki, **kw):
    L = C_of(f, kp, ki)*P_of(f, **kw)
    return 1/(1+L), L

def band_rms(f, S, lo, hi):
    m = (f >= lo) & (f < hi)
    if m.sum() < 1:
        return 0.0
    df = f[1]-f[0]
    return np.sqrt(np.trapezoid(S[m], f[m]))

def forecast(kp, ki, Sdd, f):
    S, L = sens(f, kp, ki)
    See = np.abs(S)**2*Sdd
    Suu = np.abs(C_of(f, kp, ki)*S)**2*Sdd
    return See, Suu, S, L

def margins(f, kp, ki):
    S, L = sens(f, kp, ki)
    mag = np.abs(L)
    # gain crossover
    idx = np.where((mag[:-1] >= 1) & (mag[1:] < 1))[0]
    if len(idx) == 0:
        return np.nan, np.nan, np.nan
    i = idx[0]
    ph = np.unwrap(np.angle(L))
    fcross = f[i]
    pm = 180 + np.degrees(ph[i])
    # gain margin at phase crossover
    jdx = np.where(np.diff(np.sign(np.degrees(ph)+180)) != 0)[0]
    gm = np.inf
    for j in jdx:
        gm = min(gm, -20*np.log10(mag[j]+1e-12))
    return fcross, pm, gm

def main():
    files = {
        "1130_last": "logs/an_1130/d30.csv",
        "1128_last": "logs/an_1130/d28_last.csv",
        "1122_1519": "logs/sweep/20261122_151930.csv",
        "1123_0920": "logs/sweep/20261123_092028.csv",
        "1123_1446": "logs/sweep/20261123_144658.csv",
    }
    out = {}
    for tag, fn in files.items():
        d = resample(load(fn))
        best = None
        for i0, i1 in pick(d):
            kp, ki, r = ctrl_gains(d, i0, i1)
            if not (r > 0.95):
                continue
            dur = d["t"][i1-1]-d["t"][i0]
            if best is None or dur > best[0]:
                best = (dur, i0, i1, kp, ki, r)
        if best is None:
            print(f"{tag}: no clean segment"); continue
        dur, i0, i1, kp, ki, r = best
        e = (d["govTarget"]-d["headspeed"])[i0:i1]
        u = d["govP"][i0:i1]
        f, See = welch(e, nper=16384, fs=FS)
        _, Suu = welch(u, nper=16384, fs=FS)
        out[tag] = dict(kp=kp, ki=ki, r=r, dur=dur, hs=np.median(d["headspeed"][i0:i1]),
                        See=See, Suu=Suu, f=f, eSD=e.std(), edc=e.mean())
        print(f"{tag:10s} dur={dur:6.1f}s hs={np.median(d['headspeed'][i0:i1]):5.0f} "
              f"kp={kp:6.4f} ki={ki:6.4f} r={r:.4f} eSD={e.std():6.2f}")
    np.savez("logs/an_1130/gov_spec.npz",
             f=out["1130_last"]["f"],
             **{f"{k}_{p}": v[p] for k, v in out.items() for p in ("See", "Suu") if p in v})
    meta = {k: {kk: vv for kk, vv in v.items() if kk not in ("See", "Suu", "f")} for k, v in out.items()}
    json.dump(meta, open("logs/an_1130/gov_meta.json", "w"), indent=1)

    f = out["1130_last"]["f"]
    print("\n--- measured error spectrum, 1130_last (rpm rms per band)")
    See = out["1130_last"]["See"]
    tot = 0
    bands = [(0.02, 0.1), (0.1, 0.3), (0.3, 0.6), (0.6, 1.0), (1, 3), (3, 10), (10, 60)]
    for lo, hi in bands:
        v = band_rms(f, See, lo, hi)
        tot += v**2
        print(f"  {lo:5.2f}-{hi:5.2f} Hz : {v:7.2f} rpm")
    print(f"  total 0.02-60: {np.sqrt(tot):7.2f} rpm ; time-domain sd {out['1130_last']['eSD']:.2f}")

    print("\n--- reverse-engineered disturbance spectrum (rpm^2/Hz), same band rms")
    kp, ki = out["1130_last"]["kp"], out["1130_last"]["ki"]
    S, L = sens(f, kp, ki)
    Sdd = See/np.maximum(np.abs(S)**2, 1e-12)
    for lo, hi in bands:
        print(f"  {lo:5.2f}-{hi:5.2f} Hz : {band_rms(f, Sdd, lo, hi):7.2f} rpm")

if __name__ == "__main__":
    main()
