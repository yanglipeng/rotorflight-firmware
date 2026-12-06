"""Align reported-speed steps with the pickup driver's own state (real logs).

The 12-03 logs were recorded with debug_mode = FREQ_SENSOR, so every frame also
carries what the two-level tracker thought:

  debug[1] raw edge frequency, Hz x1000
  debug[6] separation of the two levels, per-mille of level[0]
  debug[7] 1 = dwell-weighted mean reported, 0 = a single bare level reported

If the reported step is the tracker falling back from the mean to one level, then
at the step edge debug[7] changes and the step is about half the separation.
"""
import sys
import numpy as np

rows = {}

def load(fn):
    d = np.genfromtxt(fn, delimiter=',', names=True)
    t = d['t']
    keep = np.r_[True, np.diff(t) > 0]
    ren = {n: n.replace('[', '').replace(']', '') for n in d.dtype.names}
    return {ren[k]: d[k][keep] for k in d.dtype.names}, t[keep]


def analyse(fn, label, band=(2050, 2250)):
    d, t = load(fn)
    fs = 1.0 / np.median(np.diff(t))
    hs = d['headspeed']
    sep = d['debug6']
    flip = d['debug7']
    print(f'\n===== {label} =====')
    print(f'  {len(t)} rows, fs {fs:.0f} Hz, {t[-1]-t[0]:.1f} s')

    m = (hs > band[0]) & (hs < band[1])
    print(f'  in band {band[0]}-{band[1]}: {m.sum()/fs:.1f} s ({m.sum()/len(hs)*100:.0f}%)')
    s = sep[m]; s = s[(s > 0) & (s < 200)]
    print(f'  separation while tracking two levels: med {np.median(s)/10:.2f}%  '
          f'p25 {np.percentile(s,25)/10:.2f}%  p75 {np.percentile(s,75)/10:.2f}%  '
          f'({len(s)} of {m.sum()} samples have both levels)')
    print(f'  flip on {np.mean(flip[m] > 0)*100:.0f}% of the time in band')

    # steps: change across a 100 ms window, as in the earlier step statistics
    L = max(1, int(0.100 * fs))
    thr = 0.008 * np.median(hs[m])
    dh = hs[L:] - hs[:-L]
    ok = m[L:] & m[:-L]
    idx = np.nonzero((np.abs(dh) > thr) & ok)[0]
    groups = []
    for k in idx:
        if groups and k - groups[-1][-1] <= int(0.030 * fs):
            groups[-1].append(k)
        else:
            groups.append([k])
    ev = []
    Lp = int(0.020 * fs)
    for g in groups:
        a, b = g[0], g[-1]
        pre = hs[max(0, a - Lp):a]; post = hs[b + 1:b + 1 + Lp]
        if len(pre) < Lp // 2 or len(post) < Lp // 2:
            continue
        ev.append((a, b, (np.median(post) - np.median(pre)) / np.median(pre) * 100))
    amp = np.array([abs(e[2]) for e in ev])
    dur = m.sum() / fs
    print(f'  steps >{thr/np.median(hs[m])*100:.1f}%: {len(ev)} in {dur:.1f} s = '
          f'{len(ev)/dur*60:.0f}/min;  |step| med {np.median(amp):.2f}%  '
          f'p25 {np.percentile(amp,25):.2f}%  p75 {np.percentile(amp,75):.2f}%')

    # flip state around each edge
    W = int(0.040 * fs)
    b1 = []; a1 = []
    for (a, b, _s) in ev:
        fb = flip[max(0, a - W):a]; fa = flip[b + 1:b + 1 + W]
        if len(fb) < 3 or len(fa) < 3:
            continue
        b1.append(np.mean(fb > 0)); a1.append(np.mean(fa > 0))
    b1 = np.array(b1); a1 = np.array(a1)
    n = len(b1)
    if n:
        changed = np.sum((b1 > 0.5) != (a1 > 0.5))
        p1 = np.mean(b1 > 0.5)
        q1 = np.mean(a1 > 0.5)
        print(f'  flip state at the edge ({n} events with data both sides):')
        print(f'    before on/off: {np.sum(b1>0.5):3d}/{np.sum(b1<=0.5):3d}   '
              f'after on/off: {np.sum(a1>0.5):3d}/{np.sum(a1<=0.5):3d}')
        print(f'    changed across edge {changed}/{n} = {changed/n*100:.0f}%,  '
              f'independent baseline {2*p1*(1-q1)*100:.0f}%')

    # how much rpm does one level cost: reported speed when flip=0 vs flip=1
    h1 = hs[m & (flip > 0)]; h0 = hs[m & (flip <= 0)]
    tgt = np.median(d['govTarget'][m])
    if len(h1) and len(h0):
        print(f'  reported speed: flip on  median {np.median(h1):.0f} (n={len(h1)}),  '
              f'flip off median {np.median(h0):.0f} (n={len(h0)}),  '
              f'target {tgt:.0f}')
    rows[label] = dict(fs=fs, ev=len(ev), dur=dur, amp=np.median(amp),
                       sep=np.median(s) / 10, flip=np.mean(flip[m] > 0) * 100)


if __name__ == '__main__':
    analyse('logs/an_freqdbg/b2_all.csv', 'b2 p=10')
    for k, v in rows.items():
        print(k, v)
