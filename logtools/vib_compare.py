"""Vibration comparison from raw gyro data, at matched, mild flight states.

Why raw gyro: it sits upstream of every filter, so it compares airframes fairly
even when the PID / governor gains differ between flights. The unit is deg/s as
the sensor reports it.

Getting a fair comparison is the hard part. These logs are not ten minutes of
hover, so a hard "sticks centred" threshold finds nothing in some flights and
lets 3D through in others. Instead every flight contributes its own calmest
windows: a steadiness score is computed per 10 s window from head-speed spread,
collective spread and stick activity, and the calmest share of windows is used.
The score of the chosen windows is printed, so a flight that had no calm part is
visible rather than silently biasing the result.

PSD is averaged over the chosen windows one by one - never by concatenating
them, which would put a step at every seam.

Usage:  python logtools/vib_compare.py <csv> [<csv> ...]
"""
import sys
import numpy as np

BANDS = [(5, 20), (20, 50), (50, 85), (85, 130), (130, 220), (220, 350), (350, 520)]
ORDERS = [(1, '1x'), (2, '2x'), (3, '3x'), (5, 'tail5x'), (10, 'mot9.8x')]
KEEP_FRACTION = 0.30
MIN_WINDOWS = 3


def load(fn):
    d = np.genfromtxt(fn, delimiter=',', names=True)
    t = d['t'].astype(float)
    keep = np.r_[True, np.diff(t) > 0]
    return {n: d[n][keep].astype(float) for n in d.dtype.names}, t[keep]


def windows_with_score(hs, motor, setp, fs, win=10.0, step=2.0):
    n = int(win * fs)
    s = int(step * fs)
    out = []
    for i in range(0, len(hs) - n, s):
        h = hs[i:i + n]
        if h.min() < 600:
            continue
        c = motor[i:i + n]
        score = (h.std() / 25.0
                 + np.median(np.abs(h - np.median(h))) / 12.0
                 + np.median(np.abs(c - np.median(c))) / 25.0
                 + sum(abs(np.mean(z[i:i + n])) for z in setp) / 45.0
                 + sum(np.std(z[i:i + n]) for z in setp) / 90.0)
        out.append((score, i, i + n, float(np.median(h)), float(np.median(c))))
    return out


def welch(x, fs, nper=None, overlap=0.5):
    if nper is None:
        nper = int(2 ** np.floor(np.log2(0.5 * fs)))
    nper = int(nper)
    step = int(nper * (1 - overlap))
    w = np.hanning(nper)
    segs = [x[i:i + nper] * w for i in range(0, len(x) - nper + 1, step)]
    if not segs:
        segs = [x * w]
    P = np.zeros(nper // 2 + 1)
    for s in segs:
        P += np.abs(np.fft.rfft(s)) ** 2
    P /= (len(segs) * fs * np.sum(w ** 2))
    P[1:-1] *= 2
    return np.fft.rfftfreq(nper, 1 / fs), P


def tail_order_peak(D, idx, fs, f1_est, k=5):
    """Find the tail-rotor line and use it to fix the rotor order.

    The logged head speed reads ~6% low (verified independently by the 1x/5x
    pair), so an order built from it would put the tail line at 179 Hz while the
    real one is at 189 Hz. On a 2.17 Hz grid that is 5 bins out - enough to read
    the wrong peak. The tail line is the strongest one in the 150-230 Hz window,
    so it is located directly and divided by the ratio.
    """
    Ps = None
    for i0, i1 in idx:
        f, P = welch(D['gyroRAW0'][i0:i1], fs)
        Ps = P if Ps is None else Ps + P
    P = Ps / len(idx)
    lo, hi = 4.4 * f1_est, 6.2 * f1_est
    m = (f >= lo) & (f <= hi)
    if not m.any():
        return f1_est, 0.0
    i = np.argmax(P[m])
    return f[m][i] / k, float(P[m][i])


def band_peaks(D, idx, fs, f1x):
    """Average PSD over the given windows, then read bands and orders off it."""
    Ps, f = None, None
    for i0, i1 in idx:
        for ax in (0, 1, 2):
            x = D[f'gyroRAW{ax}'][i0:i1]
            ff, P = welch(x, fs)
            if Ps is None:
                Ps = {0: [], 1: [], 2: []}
                f = ff
            Ps[ax].append(P)
    res = {}
    df = f[1] - f[0]
    for ax in (0, 1, 2):
        P = np.mean(Ps[ax], axis=0)
        bands = {}
        for lo, hi in BANDS:
            m = (f >= lo) & (f < hi)
            bands[(lo, hi)] = float(np.sqrt(np.sum(P[m]) * df))
        peaks = {}
        for k, lab in ORDERS:
            f0 = f1x * k
            m = (f >= f0 - 3.0) & (f <= f0 + 3.0)
            peaks[lab] = float(np.sqrt(2 * np.max(P[m]) * df)) if m.any() else np.nan
        res[ax] = {'rms': float(np.sqrt(np.sum(P) * df)), 'bands': bands,
                   'peaks': peaks, 'psd': (f, P)}
    return res


def analyse(fn, target):
    D, t = load(fn)
    hs = D['headspeed']
    dt = np.median(np.diff(t))
    fs = 1.0 / dt
    W = windows_with_score(hs, D['motor0'],
                           [D['setpoint0'], D['setpoint1'], D['setpoint2']], fs)
    W = [w for w in W if abs(w[3] - target) < 90]
    if len(W) < MIN_WINDOWS:
        return None
    W.sort(key=lambda w: w[0])
    k = max(MIN_WINDOWS, int(len(W) * KEEP_FRACTION))
    keep = W[:k]
    rpm = float(np.median([w[3] for w in keep]))
    idx = [(w[1], w[2]) for w in keep]
    f1_fixed, tail_psd = tail_order_peak(D, idx, fs, rpm / 60.0)
    res = band_peaks(D, idx, fs, f1_fixed)
    return {'file': fn, 'target': target, 'rpm': rpm, 'f1x': f1_fixed,
            'rpm_true': f1_fixed * 60.0,
            'nwin': k, 'of': len(W), 'secs': k * 10.0,
            'score': float(np.mean([w[0] for w in keep])),
            'motor': float(np.median([w[4] for w in keep])),
            'axes': res}


if __name__ == '__main__':
    rows = []
    for fn in sys.argv[1:]:
        for tgt in (2150, 1800, 1250):
            r = analyse(fn, tgt)
            if r:
                rows.append(r)
    if not rows:
        print('no usable segment')
        raise SystemExit
    rows.sort(key=lambda x: (x['target'], x['file']))
    print(f"{'flight':26s} {'tgt':>5s} {'rpm':>5s} {'sec':>4s} {'win':>5s} {'score':>6s} {'mot':>5s} | "
          f"{'roll':>7s} {'pitch':>7s} {'yaw':>7s}   RMS deg/s 5-520 Hz")
    for r in rows:
        a = r['axes']
        print(f"{r['file'].split('v2_')[-1].replace('.csv','')[:26]:26s} {r['target']:5d} "
              f"{r['rpm']:5.0f} {r['secs']:4.0f} {r['nwin']:2d}/{r['of']:<2d} {r['score']:6.2f} {r['motor']:5.0f} | "
              f"{a[0]['rms']:7.2f} {a[1]['rms']:7.2f} {a[2]['rms']:7.2f}")
    print()
    print(f"{'flight':26s} {'tgt':>5s} {'ax':>5s} | " +
          ' '.join(f'{lo:>3d}-{hi:<3d}' for lo, hi in BANDS))
    for r in rows:
        for ax, nm in ((0, 'roll'), (1, 'pitch'), (2, 'yaw')):
            b = r['axes'][ax]['bands']
            print(f"{r['file'].split('v2_')[-1].replace('.csv','')[:26]:26s} {r['target']:5d} {nm:>5s} | " +
                  ' '.join(f'{b[k]:7.2f}' for k in BANDS))
        print()
    print(f"{'flight':26s} {'tgt':>5s} {'ax':>5s} | " + ' '.join(f'{lab:>8s}' for _, lab in ORDERS))
    for r in rows:
        for ax, nm in ((0, 'roll'), (1, 'pitch'), (2, 'yaw')):
            p = r['axes'][ax]['peaks']
            print(f"{r['file'].split('v2_')[-1].replace('.csv','')[:26]:26s} {r['target']:5d} {nm:>5s} | " +
                  ' '.join(f'{p[lab]:8.2f}' for _, lab in ORDERS))
