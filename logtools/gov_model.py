#!/usr/bin/env python3
"""Governor closed-loop identification from raw blackbox exports.

Unit convention used everywhere below:
    error   e   [rpm]        = govTarget - headspeed
    control u   [permille]   = govP (instantaneous P term as logged)
    plant   P   [rpm/permille]
    ctrl    C   [permille/rpm]

C is measured, never assumed: the P gain from a band-passed regression of
govP on rpm error (band-passing rejects the slow tail-torque-assist term and
collective-correlated drift), the I gain from 1 s integrator windows.
"""
import json
import sys
import numpy as np

FS = 1078.0

# ---------------------------------------------------------------- loading
def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True)
    return {k: d[k].astype(float) for k in d.dtype.names}

def resample(d, fs=FS):
    """Linear resample onto a uniform grid (blackbox dt jitters 0.9-1.0 ms)."""
    t = d["t"]
    n = int((t[-1]-t[0])*fs)+1
    tu = t[0]+np.arange(n)/fs
    out = {"t": tu}
    for k, v in d.items():
        if k != "t":
            out[k] = np.interp(tu, t, v)
    return out

def pick(d, min_len=25.0):
    """Steady single-setpoint governed segments."""
    t = d["t"]; hs = d["headspeed"]; tg = d["govTarget"]; m = d["motor0"]
    good = (hs > 1200) & (tg > 1200) & (np.abs(tg-hs) < 300) & (m > 200) & (m < 985)
    segs = []; i = 0; N = len(t)
    while i < N:
        if good[i]:
            j = i
            while j < N and good[j]:
                j += 1
            if t[j-1]-t[i] >= min_len:
                segs.append((i, j))
            i = j
        else:
            i += 1
    # split on setpoint changes
    out = []
    for i0, i1 in segs:
        tgm = np.median(tg[i0:i1])
        brk = np.where(np.abs(tg[i0:i1]-tgm) > 25)[0]
        if len(brk) == 0:
            out.append((i0, i1)); continue
        cuts = [i0] + [i0+b for b in brk] + [i1]
        for a, b in zip(cuts[:-1], cuts[1:]):
            if (t[b-1]-t[a]) >= min_len:
                out.append((a, b))
    return out

# ---------------------------------------------------------------- control law
def bp(x, lo=0.5, hi=8.0, fs=FS):
    n = len(x)
    X = np.fft.rfft(x-x.mean())
    f = np.fft.rfftfreq(n, 1/fs)
    H = ((f >= lo) & (f <= hi)).astype(float)
    return np.fft.irfft(X*H, n=n)

def ctrl_gains(d, i0, i1):
    """Return (kp [permille/rpm], ki [permille/(rpm*s)], r)."""
    sl = slice(i0, i1)
    e = (d["govTarget"]-d["headspeed"])[sl]
    P = d["govP"][sl]
    I = d["govI"][sl]
    t = d["t"][sl]
    eb = bp(e); Pb = bp(P)
    kp = np.dot(eb, Pb)/np.dot(eb, eb)
    # integrator: 1 s windows
    edges = np.arange(t[0], t[-1], 1.0)
    dI = []; ie = []
    for a, b in zip(edges[:-1], edges[1:]):
        m = (t >= a) & (t < b)
        if m.sum() > 400:
            dI.append(I[m][-1]-I[m][0]); ie.append(e[m].sum()/FS)
    dI = np.array(dI); ie = np.array(ie)
    if len(dI) < 20 or np.std(ie) < 1e-9:
        return kp, np.nan, np.nan
    ki = np.dot(ie, dI)/np.dot(ie, ie)
    return kp, ki, np.corrcoef(ie, dI)[0, 1]

# ---------------------------------------------------------------- spectra
def welch(x, y=None, nper=8192, fs=FS):
    nper = min(nper, len(x))
    step = nper//2
    win = np.hanning(nper)
    nf = nper//2+1
    Sxx = np.zeros(nf); Syy = np.zeros(nf); nseg = 0
    for s in range(0, len(x)-nper+1, step):
        a = x[s:s+nper]-x[s:s+nper].mean()
        A = np.fft.rfft(a*win)
        Sxx += (A*np.conj(A)).real
        if y is not None:
            b = y[s:s+nper]-y[s:s+nper].mean()
            B = np.fft.rfft(b*win)
            Syy += (B*np.conj(B)).real
            if nseg == 0:
                Sxy = np.zeros(nf, complex)
            Sxy += B*np.conj(A)
        nseg += 1
    f = np.fft.rfftfreq(nper, 1/fs)
    sc = 2.0/(nseg*np.sum(win**2)*fs)   # single-sided PSD
    Sxx *= sc
    if y is not None:
        Syy *= sc; Sxy *= sc
        return f, Sxx, Syy, Sxy
    return f, Sxx

if __name__ == "__main__":
    for fn in sys.argv[1:]:
        d = resample(load(fn))
        print("="*80); print(fn)
        for i0, i1 in pick(d):
            kp, ki, r = ctrl_gains(d, i0, i1)
            e = (d["govTarget"]-d["headspeed"])[i0:i1]
            print(f"  {d['t'][i0]:6.1f}-{d['t'][i1-1]:6.1f} ({d['t'][i1-1]-d['t'][i0]:6.1f}s) "
                  f"hs={np.median(d['headspeed'][i0:i1]):6.0f} eSD={e.std():6.2f} "
                  f"kp={kp:7.4f}permille/rpm ki={ki:7.4f} r={r:6.3f}")
