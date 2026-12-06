#!/usr/bin/env python3
"""Step strength of the headspeed reading, per firmware build.

No std-based pre-selection (that biases against the windows we want).  Phase
centres are taken from the histogram peaks of headspeed, then only samples
within +-5% of a centre are used.  That keeps the steady-state phases and
drops the spool-up ramps, without ever looking at how smooth the signal is.

Reference: tau = 0.48 s, so even at full torque a real rotor cannot move more
than ~1% in 100 ms.
"""
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_rpm_verify import load

FILES = [
    ("logs/an_truth/AK700_20261123_143346.csv", "11-23", "Nov 19"),
    ("logs/an_truth/AK700_20261125_152020.csv", "11-25 a", "Nov 23"),
    ("logs/an_truth/AK700_20261125_202102.csv", "11-25 b", "Nov 25"),
    ("logs/an_truth/AK700_20261126_162544.csv", "11-26", "Nov 25"),
    ("logs/an_truth/a1_1250.csv", "11-28 a1", "Nov 27 v2"),
    ("logs/an_truth/a1_raw.csv", "11-28 a1", "Nov 27 v2"),
    ("logs/an_truth/a4_2150.csv", "11-28 a4", "Nov 27 v2"),
]

H = 100  # ms


def centres(N, min_frac=0.12):
    n = N[N > 500]
    if len(n) < 1000:
        return []
    h, e = np.histogram(n, bins=80)
    hs = np.convolve(h, np.ones(3) / 3, "same")
    pk = []
    for i in range(2, len(hs) - 2):
        if hs[i] == hs[i - 2:i + 3].max() and hs[i] > min_frac * hs.max():
            pk.append((0.5 * (e[i] + e[i + 1]), hs[i]))
    pk.sort(key=lambda x: -x[1])
    out = []
    for p, a in pk:
        if all(abs(p - q) > 120 for q in out):
            out.append(p)
        if len(out) >= 3:
            break
    return sorted(out)


def phase_stats(fn):
    d, t, fs = load(fn)
    N = np.asarray(d["headspeed"], float)
    L = max(1, int(H / 1000.0 * fs))
    rows = []
    for c in centres(N):
        m = np.abs(N - c) < 0.05 * c
        n = N[m]
        if len(n) < int(3 * fs):
            continue
        dd = np.abs(n[L:] - n[:-L]) / c * 100
        rows.append((c, len(n) / fs, np.percentile(dd, 50), np.percentile(dd, 90),
                     np.percentile(dd, 99), dd.max(), (dd > 2.0).mean() * 100))
    return rows


print(f"{'sortie':10s} {'fw':10s} {'rpm':>5s} {'sec':>5s} | {'d50':>5s} {'d90':>5s} "
      f"{'d99':>5s} {'max':>6s} {'>2%':>5s}   100 ms horizon, % of rpm")
for fn, tag, fw in FILES:
    for r in phase_stats(fn):
        print(f"{tag:10s} {fw:10s} {r[0]:5.0f} {r[1]:5.1f} | {r[2]:5.2f} {r[3]:5.2f} "
              f"{r[4]:5.2f} {r[5]:6.2f} {r[6]:5.2f}")
