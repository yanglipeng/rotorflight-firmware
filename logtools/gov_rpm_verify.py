#!/usr/bin/env python3
"""Independent RPM verification from raw gyro, with no assumption about which
spectral line is the main rotor.

Key idea: the tail rotor is geared 5:1 to the main rotor (tail_rotor_gear_ratio
24/120 -> tailGearRatio = main/0.2 -> tail/main = 5.0).  That ratio is pure
mechanics and independent of main_rotor_gear_ratio, motor_poles and every
firmware constant.  So if we can find a pair of strong lines whose frequency
ratio is 5.00, that pair IS main rotor + tail rotor, and their absolute
frequencies give the true rotor speed with no circular reasoning.
"""
import sys
import numpy as np

FS_NOM = None


def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True)
    t = np.asarray(d["t"], float)
    fs = 1.0 / np.median(np.diff(t))
    # sanity: drop non-monotonic duplicate stamps
    keep = np.r_[True, np.diff(t) > 0]
    out = {n: np.asarray(d[n])[keep] for n in d.dtype.names}
    return out, t[keep], fs


def peaks_in(x, fs, lo, hi, nfft=1 << 19, n=12, rel=0.02):
    """Return the n strongest local maxima in [lo,hi] as (freq, amp), refined."""
    x = np.asarray(x, float)
    x = x - x.mean()
    S = np.abs(np.fft.rfft(x * np.hanning(len(x)), nfft))
    fr = np.fft.rfftfreq(nfft, 1.0 / fs)
    band = (fr >= lo) & (fr <= hi)
    sb = S[band]
    if len(sb) < 5:
        return []
    thr = sb.max() * rel
    idx = np.where((sb[1:-1] > sb[:-2]) & (sb[1:-1] >= sb[2:]) & (sb[1:-1] > thr))[0] + 1
    out = []
    for i in idx:
        # parabolic refinement on log amplitude
        y0, y1, y2 = np.log(max(sb[i - 1], 1e-12)), np.log(max(sb[i], 1e-12)), np.log(max(sb[i + 1], 1e-12))
        den = y0 - 2 * y1 + y2
        delta = 0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0
        f = np.interp(i, np.arange(len(sb)), fr[band]) + delta * (fr[1] - fr[0])
        out.append((f, sb[i]))
    out.sort(key=lambda p: -p[1])
    # suppress side-lobes too close to a stronger peak
    picked = []
    for f, a in out:
        if all(abs(f - p[0]) > max(0.30, 0.004 * f) for p in picked):
            picked.append((f, a))
        if len(picked) >= n:
            break
    return picked


def bandpass(x, fs, f1, f2):
    X = np.fft.rfft(x)
    fr = np.fft.rfftfreq(len(x), 1.0 / fs)
    X[(fr < f1) | (fr > f2)] = 0
    return np.fft.irfft(X, len(x))


def analytic(x):
    n = len(x)
    X = np.fft.fft(x)
    H = np.zeros(n)
    H[0] = 1
    if n % 2 == 0:
        H[1:n // 2] = 2
        H[n // 2] = 1
    else:
        H[1:(n + 1) // 2] = 2
    return np.fft.ifft(X * H)


def inst_freq(x, fs, f1, f2, smooth_ms):
    a = analytic(bandpass(x - x.mean(), fs, f1, f2))
    ph = np.unwrap(np.angle(a))
    f = np.gradient(ph) / (2 * np.pi) * fs
    k = max(1, int(smooth_ms / 1000.0 * fs))
    s = np.convolve(f, np.ones(k) / k, "same")
    e = k // 2
    return s[e:len(s) - e], e


def analyse(fn, tag):
    d, t, fs = load(fn)
    t = t - t[0]
    N = d["headspeed"].astype(float)
    TG = d["govTarget"].astype(float)
    g = d["gyroRAW0"].astype(float)
    n_read = float(np.median(N))
    f_read = n_read / 60.0

    print("=" * 78)
    print(f"{tag}   file={fn.split('/')[-1]}")
    print(f"  fs={fs:.1f} Hz  dur={t[-1]:.1f}s  reading N={n_read:.0f} rpm "
          f"(1x = {f_read:.3f} Hz)  target={np.median(TG):.0f}  "
          f"N range {N.min():.0f}-{N.max():.0f}")

    # ---- rotor band: 0.85 .. 1.25 x reading, wide enough for any offset we suspect
    lo, hi = f_read * 0.80, f_read * 1.30
    rotor = peaks_in(g, fs, lo, hi, n=6)
    print(f"\n  --- candidate rotor 1x lines in {lo:.1f}-{hi:.1f} Hz "
          f"(reading would put it at {f_read:.3f}) ---")
    for f, a in rotor:
        print(f"     {f:8.4f} Hz  {f*60:7.0f} rpm  amp {a:10.0f}   "
              f"f/f_read = {f/f_read:.4f}   ({(f/f_read-1)*100:+6.2f}%)")

    # ---- tail band: 4.6 .. 5.4 x the strongest rotor candidate
    if not rotor:
        print("  no rotor peak found; abort")
        return
    fr1 = rotor[0][0]
    tlo, thi = fr1 * 4.5, fr1 * 5.5
    tail = peaks_in(g, fs, tlo, thi, n=8)
    print(f"\n  --- candidate tail lines in {tlo:.1f}-{thi:.1f} Hz "
          f"(expected 5x = {fr1*5:.2f}) ---")
    for f, a in tail:
        print(f"     {f:8.4f} Hz  amp {a:9.0f}   f/f_rotor = {f/fr1:.4f}")

    # ---- motor 1x band: main*9.769 (+-5%)
    mlo, mhi = f_read * 9.769 * 0.93, f_read * 9.769 * 1.08
    mot = peaks_in(g, fs, mlo, mhi, n=6)
    print(f"\n  --- candidate motor 1x lines in {mlo:.0f}-{mhi:.0f} Hz "
          f"(reading-based = {f_read*9.769:.1f}) ---")
    for f, a in mot:
        print(f"     {f:8.3f} Hz  amp {a:9.0f}   /(5*f_read) = {f/(5*f_read):.3f}")

    # ---- decisive: is the rotor line smooth, or does it step with the reading?
    best = peak_pair(rotor, tail)
    if best is None:
        print("\n  no 5:1 pair found; cannot cross-check")
        return
    f_main, f_tail, ratio = best
    print(f"\n  *** 5:1 PAIR FOUND: main {f_main:.4f} Hz  tail {f_tail:.4f} Hz  "
          f"ratio {ratio:.4f}  -> true main rotor = {f_main*60:.0f} rpm")
    print(f"      reading {n_read:.0f} rpm  ->  true/reading = "
          f"{f_main*60/n_read:.4f}  ({(f_main*60/n_read-1)*100:+.2f}%)")

    fi, e = inst_freq(g, fs, f_main * 0.90, f_main * 1.10, 80)
    T = t[e:len(t) - e]
    Nr = N[e:len(N) - e]
    TF = fi * 60.0
    print(f"\n  --- instantaneous rotor frequency (80 ms) vs reading ---")
    print(f"     true  mean {TF.mean():7.1f}  sd {TF.std():5.1f}  range {TF.min():.0f}-{TF.max():.0f}")
    print(f"     read  mean {Nr.mean():7.1f}  sd {Nr.std():5.1f}  range {Nr.min():.0f}-{Nr.max():.0f}")
    # detrend both, then correlate the *fluctuations*
    tc = T - T.mean()
    for order in (1,):
        rt = TF - np.polyval(np.polyfit(tc, TF, order), tc)
        rr = Nr - np.polyval(np.polyfit(tc, Nr, order), tc)
        print(f"     detrend{order}: true sd {rt.std():5.1f}  read sd {rr.std():5.1f}  "
              f"r={np.corrcoef(rt, rr)[0,1]:+.3f}  slope={np.polyfit(rr, rt, 1)[0]:+.3f}")

    # step-alignment test: pick the biggest reading steps, average the TRUE response
    L = max(1, int(0.05 * fs))
    nmed = np.median(Nr)
    cand = []
    for i in range(L, len(Nr) - int(0.4 * fs)):
        if abs(Nr[i] - Nr[i - L]) / nmed > 0.015:
            if cand and i - cand[-1] < int(0.25 * fs):
                continue
            cand.append(i)
    print(f"\n  --- reading steps >1.5%/50ms: {len(cand)} events "
          f"({len(cand)/(T[-1])*60:.1f}/min) ---")
    if len(cand) >= 6:
        segs_t, segs_n = [], []
        for i in cand:
            a0 = max(0, i - int(0.15 * fs))
            a1 = min(len(Nr), i + int(0.30 * fs))
            segs_t.append(TF[a0:a1] - TF[a0:a1][:max(1, int(0.05 * fs))].mean())
            segs_n.append(Nr[a0:a1] - Nr[a0:a1][:max(1, int(0.05 * fs))].mean())
        ml = min(len(s) for s in segs_t)
        A = np.array([s[:ml] for s in segs_t])
        B = np.array([s[:ml] for s in segs_n])
        k0 = int(0.15 * fs)
        ta = (np.arange(ml) - k0) / fs * 1000
        print(f"     aligned average around the step (ms relative to step):")
        print(f"     {'t_ms':>7s} {'true dN':>9s} {'read dN':>9s}")
        for k in range(0, ml, max(1, ml // 12)):
            print(f"     {ta[k]:7.0f} {A[:,k].mean():+9.1f} {B[:,k].mean():+9.1f}")
        print(f"     peak |true| response {np.abs(A.mean(0)).max():.1f} rpm ; "
              f"peak |read| response {np.abs(B.mean(0)).max():.1f} rpm")


def peak_pair(rotor, tail):
    """Find the (rotor, tail) pair whose ratio is closest to 5.00."""
    best, berr = None, 1e9
    for f1, _ in rotor[:4]:
        for f2, _ in tail[:6]:
            r = f2 / f1
            err = abs(r - 5.0)
            if err < berr and 4.80 < r < 5.20:
                best, berr = (f1, f2, r), err
    return best


if __name__ == "__main__":
    files = [(a, b) for a, b in zip(sys.argv[1::2], sys.argv[2::2])]
    if not files:
        files = [("logs/an_truth/a1_1250.csv", "A1 1250"),
                 ("logs/an_truth/a1_raw.csv", "A1 1800"),
                 ("logs/an_truth/a4_2150.csv", "A4 2150")]
    for fn, tag in files:
        analyse(fn, tag)
        print()
