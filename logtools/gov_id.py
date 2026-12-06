#!/usr/bin/env python3
"""Governor loop identification from raw blackbox CSV exports.

Stage 1: empirical calibration of the controller (K*Kp, K*Ki) straight from
the logged governor terms, so nothing is assumed from the config file.
"""
import sys
import numpy as np

FS_NOM = 1078.0

def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True)
    n = d.dtype.names
    out = {}
    for k in n:
        out[k] = d[k].astype(float)
    return out

def segments(d, min_len=20.0):
    """Return list of (i0,i1) steady governed segments."""
    t = d["t"]; hs = d["headspeed"]; tg = d["govTarget"]; m = d["motor0"]
    good = (hs > 1200) & (tg > 1200) & (np.abs(tg - hs) < 250) & (m > 200) & (m < 980)
    segs = []
    i = 0; N = len(t)
    while i < N:
        if good[i]:
            j = i
            while j < N and good[j]:
                j += 1
            if t[j-1] - t[i] >= min_len:
                segs.append((i, j))
            i = j
        else:
            i += 1
    return segs

def calib(d, i0, i1):
    """Regress govP[permille] on rpm error; govI increment on rpm error."""
    sl = slice(i0, i1)
    err = d["govTarget"][sl] - d["headspeed"][sl]
    P = d["govP"][sl]
    I = d["govI"][sl]
    t = d["t"][sl]

    keep = (np.abs(err) > 2) & (np.abs(err) < 120)
    x = err[keep]; y = P[keep]
    # binned median slope: robust against TTA offset and quantisation
    bins = np.linspace(-120, 120, 49)
    cen, med, cnt = [], [], []
    for a, b in zip(bins[:-1], bins[1:]):
        m = (x >= a) & (x < b)
        if m.sum() > 50:
            cen.append(0.5*(a+b)); med.append(np.median(y[m])); cnt.append(m.sum())
    cen = np.array(cen); med = np.array(med); cnt = np.array(cnt)
    kp_eff = np.sum(cnt*(cen-cen.mean())*(med-med.mean()))/np.sum(cnt*(cen-cen.mean())**2)
    # Ki from I increment (permille per second) vs error
    dI = np.diff(I); dt = np.diff(t)
    ok = (dt > 0) & (dt < 0.005)
    didt = dI[ok]/dt[ok]
    e2 = err[:-1][ok]
    k2 = (np.abs(e2) > 5) & (np.abs(e2) < 120) & (np.abs(didt) < 500)
    ki_eff = np.sum(e2[k2]*(didt[k2]-didt[k2].mean()))/np.sum(e2[k2]**2)
    return dict(kp_eff=kp_eff, ki_eff=ki_eff,
                slope_pct=kp_eff/10.0, pmax=np.percentile(P, 99.9),
                imed=np.median(I), npts=len(x))

def main():
    for fn in sys.argv[1:]:
        d = load(fn)
        segs = segments(d)
        print("=" * 78)
        print(fn)
        for i0, i1 in segs:
            c = calib(d, i0, i1)
            hs = np.median(d["headspeed"][i0:i1])
            tg = np.median(d["govTarget"][i0:i1])
            print(f"  seg t={d['t'][i0]:7.1f}-{d['t'][i1-1]:7.1f} ({d['t'][i1-1]-d['t'][i0]:5.1f}s) "
                  f"hs={hs:6.0f} tg={tg:6.0f} n={i1-i0:6d}")
            print(f"      K*Kp={c['kp_eff']/1000*2150:6.3f}  dP/dErr={c['kp_eff']:6.3f}permille/rpm  "
                  f"({c['slope_pct']:6.4f}%/rpm)")
            print(f"      K*Ki={c['ki_eff']:6.3f}  dI/dt per err={c['ki_eff']:6.3f}permille/(rpm*s)  "
                  f"Imid={c['imed']:5.0f} P99.9={c['pmax']:5.0f}")

if __name__ == "__main__":
    main()
