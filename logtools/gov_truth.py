"""Independent rotor speed from the gyro vibration line, against the pickup reading.

The blackbox `headspeed` is what the pickup chain (freq.c + motor filter) believes.
The gyro is a separate sensor: the main rotor imbalance shows up in it at the true
rotation frequency whatever the pickup says. This tool tracks that line over time
with short windows and puts it next to the reading, so "the rotor really moved"
can be separated from "the reading moved".

Usage:
  python gov_truth.py <dyn.csv> --win t0 t1 [--res 0.6] [--step 0.15] [--axis 0]
"""
import sys, os
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gov_optimize as G


def gyro_col(fn, axis=0):
    raw = np.genfromtxt(fn, delimiter=",", names=True, invalid_raise=False)
    cols = {n.lower().replace("[", "").replace("]", ""): n for n in raw.dtype.names}
    for key in ("gyroadc%d" % axis, "gyroraw%d" % axis, "gyro%d" % axis):
        if key in cols:
            return raw[cols[key]].astype(float)
    raise SystemExit("no gyro column for axis %d in %s" % (axis, fn))


def line_freq(x, fs, f0, span, zero_pad=8):
    """Strongest line in [f0-span, f0+span], parabolic interpolation."""
    n = len(x)
    nfft = 1 << int(np.ceil(np.log2(max(n * zero_pad, 4096))))
    S = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(n), nfft))
    fr = np.fft.rfftfreq(nfft, 1.0 / fs)
    k = np.where((fr >= f0 - span) & (fr <= f0 + span))[0]
    if len(k) < 3:
        return np.nan, 0.0
    j = k[np.argmax(S[k])]
    if 0 < j < len(S) - 1:
        y0, y1, y2 = np.log(S[j - 1] + 1e-12), np.log(S[j] + 1e-12), np.log(S[j + 1] + 1e-12)
        den = y0 - 2 * y1 + y2
        d = 0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0
    else:
        d = 0.0
    return fr[j] + d * (fr[1] - fr[0]), S[j]


def main():
    fn = sys.argv[1]
    if "--win" not in sys.argv:
        raise SystemExit("usage: gov_truth.py <dyn.csv> --win t0 t1")
    i = sys.argv.index("--win")
    t0, t1 = float(sys.argv[i + 1]), float(sys.argv[i + 2])
    res = float(sys.argv[sys.argv.index("--res") + 1]) if "--res" in sys.argv else 0.6
    step = float(sys.argv[sys.argv.index("--step") + 1]) if "--step" in sys.argv else 0.15
    axis = int(sys.argv[sys.argv.index("--axis") + 1]) if "--axis" in sys.argv else 0

    d = G.load_csv(fn)
    fs = d["fs"]
    g = gyro_col(fn, axis)
    t, N = d["t"], d["N"]

    print(f"{os.path.basename(os.path.dirname(fn))}  {t0:.0f}-{t1:.0f}s  fs={fs:.0f} Hz  axis={axis}")

    # coarse: where is the 1x line over the whole window
    m = (t >= t0) & (t <= t1)
    n_med = np.median(N[m])
    f_med, a_med = line_freq(g[m], fs, n_med / 60.0, n_med / 60.0 * 0.12)
    ratio = f_med * 60.0 / n_med
    print(f"whole window: reading {n_med:.0f} rpm = {n_med/60:.3f} Hz, "
          f"line {f_med:.3f} Hz = {f_med*60:.0f} rpm  ->  true/read {ratio:.5f} "
          f"({(ratio-1)*100:+.2f}%)")

    # harmonic check around the found line
    print("harmonics:", end="")
    for h in range(1, 5):
        fa, aa = line_freq(g[m], fs, f_med * h, max(0.8, f_med * h * 0.02))
        print(f"  {h}x={fa:.2f}Hz({aa:.0f})", end="")
    print()

    # rolling: true line frequency vs reading, same windows
    nw = int(res * fs)
    ns = max(1, int(step * fs))
    rows = []
    for s in range(int((t0 - t[0]) * fs), int((t1 - t[0]) * fs) - nw, ns):
        seg_t = t[s:s + nw]
        if seg_t[-1] - seg_t[0] < res * 0.9:
            continue
        f, a = line_freq(g[s:s + nw], fs, f_med, f_med * 0.05)
        if not np.isfinite(f) or a < 0.3 * a_med:
            continue
        rows.append((float(np.mean(seg_t)), f * 60.0, float(np.median(N[s:s + nw])),
                     float(np.ptp(N[s:s + nw]))))
    if len(rows) < 5:
        raise SystemExit("too few windows")
    a = np.array(rows)
    tt, n_true, n_read, ptp = a[:, 0], a[:, 1], a[:, 2], a[:, 3]

    print(f"\n{'t(s)':>7s} {'true rpm':>9s} {'reading':>8s} {'gap %':>7s} {'read ptp':>9s}")
    for k in range(0, len(a), max(1, len(a) // 14)):
        print(f"{tt[k]:7.2f} {n_true[k]:9.0f} {n_read[k]:8.0f} "
              f"{(n_true[k]/n_read[k]-1)*100:+7.2f} {ptp[k]:9.0f}")

    print(f"\ntrue   : mean {n_true.mean():.0f}  sd {n_true.std():.1f}  "
          f"range {n_true.max()-n_true.min():.0f}")
    print(f"reading: mean {n_read.mean():.0f}  sd {n_read.std():.1f}  "
          f"range {n_read.max()-n_read.min():.0f}")
    # detrended wobble comparison
    for order, tag in ((1, "linear trend"), (3, "cubic trend")):
        tc = tt - tt.mean()
        p = np.polyfit(tc, n_true, order)
        dt_ = n_true - np.polyval(p, tc)
        p2 = np.polyfit(tc, n_read, order)
        dr_ = n_read - np.polyval(p2, tc)
        r = np.corrcoef(dt_, dr_)[0, 1]
        print(f"{tag:12s}: true sd {dt_.std():5.1f} rpm, reading sd {dr_.std():5.1f} rpm, "
              f"r = {r:+.2f}")
    # how much of the reading's excursion does the true line follow
    tc = tt - tt.mean()
    pt_ = n_true - np.polyval(np.polyfit(tc, n_true, 1), tc)
    pr_ = n_read - np.polyval(np.polyfit(tc, n_read, 1), tc)
    slope = np.polyfit(pr_, pt_, 1)[0]
    print(f"regression true-on-reading slope = {slope:+.3f} "
          f"(1.0 = reading is honest, 0 = reading moves alone)")


if __name__ == "__main__":
    main()
