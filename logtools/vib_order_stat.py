"""Per-window statistics for the rotor orders, so a difference between two
flights can be called significant or not.

vib_compare averages the PSD over the calmest windows and reads one number per
order. That number has no error bar, and the orders here differ by only a few
deg/s between flights - smaller than the spread between windows of the same
flight. This script reads the order amplitude window by window (band integral,
which does not depend on where the spectral bin happens to land) and reports
mean, sd and standard error, plus the same figure read off the averaged PSD so
the numbers stay comparable with the earlier reports.

Usage:  python logtools/vib_order_stat.py <csv> [<csv> ...] [--target 2150]
"""
import sys
import numpy as np

sys.path.insert(0, 'logtools')
from vib_compare import load, windows_with_score, welch, tail_order_peak  # noqa: E402


def amp_in(f, P, f0, halfwidth=3.0):
    m = (f >= f0 - halfwidth) & (f <= f0 + halfwidth)
    if not m.any():
        return np.nan
    df = f[1] - f[0]
    return float(np.sqrt(np.sum(P[m]) * df))


def main(files, target):
    print(f'target {target} rpm, order amplitude from the raw gyro, deg/s')
    print(f"{'flight':24s} {'ax':>4s} {'win':>4s} {'sec':>4s} | "
          f"{'1x mean':>8s} {'sd':>6s} {'se':>5s} | {'2x mean':>8s} {'sd':>6s} | "
          f"{'tail mean':>9s} {'sd':>6s} | {'1x(avg PSD)':>11s}")
    for fn in files:
        D, t = load(fn)
        hs = D['headspeed']
        fs = 1.0 / np.median(np.diff(t))
        W = windows_with_score(hs, D['motor0'],
                               [D['setpoint0'], D['setpoint1'], D['setpoint2']], fs)
        W = [w for w in W if abs(w[3] - target) < 90]
        if len(W) < 3:
            print(f'{fn.split("v2_")[-1][:24]:24s} only {len(W)} windows - skipped')
            continue
        W.sort(key=lambda w: w[0])
        keep = W[:max(3, int(len(W) * 0.30))]
        rpm = float(np.median([w[3] for w in keep]))
        idx = [(w[1], w[2]) for w in keep]
        f1, _ = tail_order_peak(D, idx, fs, rpm / 60.0)
        ftail = f1 * 5.0

        for ax, nm in ((0, 'roll'), (1, 'pitch'), (2, 'yaw')):
            a1, a2, at, Pacc = [], [], [], None
            for i0, i1 in idx:
                f, P = welch(D[f'gyroRAW{ax}'][i0:i1], fs)
                Pacc = P if Pacc is None else Pacc + P
                a1.append(amp_in(f, P, f1))
                a2.append(amp_in(f, P, 2 * f1))
                at.append(amp_in(f, P, ftail))
            P = Pacc / len(idx)
            avg = amp_in(f, P, f1)
            a1, a2, at = np.array(a1), np.array(a2), np.array(at)
            print(f'{fn.split("v2_")[-1][:24]:24s} {nm:>4s} {len(idx):4d} {len(idx)*10:4d} | '
                  f'{a1.mean():8.2f} {a1.std():6.2f} {a1.std()/np.sqrt(len(a1)):5.2f} | '
                  f'{a2.mean():8.2f} {a2.std():6.2f} | '
                  f'{at.mean():9.2f} {at.std():6.2f} | {avg:11.2f}')
        print(f'{"":24s} f1 {f1:.2f} Hz  tail {ftail:.1f} Hz  motor {np.median([w[4] for w in keep]):.0f} '
              f'score {np.mean([w[0] for w in keep]):.2f}')


if __name__ == '__main__':
    tgt = 2150
    files = []
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        if argv[i] == '--target':
            tgt = int(argv[i + 1])
            i += 2
        else:
            files.append(argv[i])
            i += 1
    main(files, tgt)
