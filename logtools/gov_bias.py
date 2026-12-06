#!/usr/bin/env python3
"""Measure the reading-vs-truth bias precisely.

The long-window spectrum is smeared because the rotor speed drifts several
percent within one flight.  So measure in short windows where the speed is
quiet, and use two high-frequency references that have far better relative
resolution than the 1x line:

    tail line  / 5.0        (tail_rotor_gear_ratio 24/120 -> exactly 5:1)
    motor line / (127/13)   (main_rotor_gear_ratio 13/127)

Both are pure mechanics, so any consistent disagreement with the reading is a
calibration bias, not a measurement accident.
"""
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_rpm_verify import load


def win_peak(x, fs, lo, hi, pad=8):
    n = len(x)
    nfft = 1 << int(np.ceil(np.log2(max(64, n * pad))))
    S = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(n), nfft))
    fr = np.fft.rfftfreq(nfft, 1.0 / fs)
    k = (fr >= lo) & (fr <= hi)
    if not k.any():
        return None, 0.0
    idx = np.where(k)[0]
    i = idx[np.argmax(S[idx])]
    if i <= 0 or i >= len(S) - 1:
        return fr[i], S[i]
    y0, y1, y2 = np.log(S[i - 1] + 1e-12), np.log(S[i] + 1e-12), np.log(S[i + 1] + 1e-12)
    den = y0 - 2 * y1 + y2
    delta = 0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0
    return fr[i] + delta * (fr[1] - fr[0]), float(S[i])


def run(fn, tag, win_s=4.0, hop_s=1.0, quiet=0.012):
    d, t, fs = load(fn)
    t = t - t[0]
    N = np.asarray(d["headspeed"], float)
    g = np.asarray(d["gyroRAW0"], float)
    W = int(win_s * fs)
    hop = max(1, int(hop_s * fs))

    rows = []
    for i0 in range(0, len(N) - W, hop):
        sl = slice(i0, i0 + W)
        n = N[sl]
        nmed = float(np.median(n))
        if nmed < 500 or np.std(n) / nmed > quiet:
            continue
        f_read = nmed / 60.0
        ft, at = win_peak(g[sl], fs, f_read * 4.85, f_read * 5.55)
        fm, am = win_peak(g[sl], fs, f_read * 9.20, f_read * 10.15)
        fr1, ar1 = win_peak(g[sl], fs, f_read * 0.96, f_read * 1.12)
        if not ft or not fm:
            continue
        rows.append((t[i0] + win_s / 2, nmed, fr1, ft / 5.0 * 60.0, fm / (127.0 / 13.0) * 60.0,
                     at, am, ar1))

    if not rows:
        print(f"{tag}: no quiet window found")
        return None

    a = np.array([[r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]] for r in rows])
    tt, nmed, f1x, f_tail, f_mot, at, am, a1 = (a[:, i] for i in range(8))
    r_tail = (f_tail - nmed) / nmed * 100.0      # f_tail already in rpm-equivalent
    r_mot = (f_mot - nmed) / nmed * 100.0
    r_1x = (f1x * 60.0 - nmed) / nmed * 100.0

    print("=" * 76)
    print(f"{tag}   {fn.split('/')[-1]}   quiet windows: {len(a)}  (std<{quiet*100:.1f}%)")
    print(f"  {'t':>6s} {'read':>6s} {'1x':>7s} {'tail/5':>7s} {'motor':>7s} "
          f"{'1x%':>6s} {'tail%':>6s} {'mot%':>6s}")
    for r in a[::max(1, len(a) // 12)]:
        print(f"  {r[0]:6.1f} {r[1]:6.0f} {r[2]*60:7.0f} {r[3]:7.0f} {r[4]:7.0f} "
              f"{(r[2]*60-r[1])/r[1]*100:+6.2f} {(r[3]-r[1])/r[1]*100:+6.2f} "
              f"{(r[4]-r[1])/r[1]*100:+6.2f}")

    # consensus between the two high-resolution references
    ok = np.abs(r_tail - r_mot) < 2.0
    print(f"\n  tail/5  bias: median {np.median(r_tail):+6.2f}%  "
          f"IQR {np.percentile(r_tail,25):+.2f}..{np.percentile(r_tail,75):+.2f}")
    print(f"  motor/r bias: median {np.median(r_mot):+6.2f}%  "
          f"IQR {np.percentile(r_mot,25):+.2f}..{np.percentile(r_mot,75):+.2f}")
    print(f"  1x     bias : median {np.median(r_1x):+6.2f}%")
    if ok.sum() >= 3:
        cons = (r_tail[ok] + r_mot[ok]) / 2
        print(f"  windows where tail and motor agree within 2%: {ok.sum()}/{len(a)}  "
              f"-> consensus bias {np.median(cons):+6.2f}%  "
              f"(true/read = {1+np.median(cons)/100:.4f})")
        print(f"  implied 13T->14T error would be {(14/13-1)*100:+.2f}%")
        return float(np.median(cons))
    return None


if __name__ == "__main__":
    pairs = [("logs/an_truth/a1_1250.csv", "A1 1250"),
             ("logs/an_truth/a1_raw.csv", "A1 1800"),
             ("logs/an_truth/a4_2150.csv", "A4 2150")]
    if len(sys.argv) > 2:
        pairs = list(zip(sys.argv[1::2], sys.argv[2::2]))
    vals = []
    for fn, tag in pairs:
        v = run(fn, tag)
        if v is not None:
            vals.append(v)
        print()
    if vals:
        print(f"overall median bias across phases: {np.median(vals):+.2f}%  "
              f"-> true/read = {1+np.median(vals)/100:.4f}")
