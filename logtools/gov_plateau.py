#!/usr/bin/env python3
"""
Test the freq.c two-level tracker hypothesis against the measured rpm steps.

Hypothesis: the reported step is the hard switch in freqFilterLevel()
  - while the flip tracker is active it returns the dwell-weighted mean of the
    two edge-interval levels
  - the moment levelAge exceeds levelAlive it returns the bare sample
Those two differ by ~half the level separation, and levelAlive is clamped to
FREQ_LEVEL_ALIVE_MAX = 2000 samples, i.e. 2000 / f_edge seconds.

At 2150 head speed, f_edge = 1750 Hz -> the plateau ceiling is 1.14 s.
If the measured gaps between steps pile up just under that, the mechanism is
confirmed and it is not a pickup or wiring problem.
"""
import sys, numpy as np

def load(fn):
    d = np.genfromtxt(fn, delimiter=',', names=True)
    return d

def steps(t, hs, thr_frac=0.006):
    """Return (times, signed relative amplitudes) of step edges."""
    d = np.diff(hs)
    thr = thr_frac * np.median(hs)
    idx = np.nonzero(np.abs(d) > thr)[0]
    # Merge edges that are within 20 ms (one physical transition wide)
    merged = []
    for k in idx:
        if merged and (k - merged[-1][-1]) <= 20:
            merged[-1].append(k)
        else:
            merged.append([k])
    tev, amp = [], []
    for grp in merged:
        k0, k1 = grp[0], grp[-1] + 1
        amp.append((hs[k1] - hs[k0]) / hs[k0])
        tev.append(t[k0])
    return np.array(tev), np.array(amp)

for fn, label in (('logs/an_1203/b1.csv', 'b1 (p=18)'),
                  ('logs/an_1203/b2.csv', 'b2 (p=10)')):
    d = load(fn)
    t, hs = d['t'], d['headspeed']
    fs = 1.0 / np.median(np.diff(t))
    print(f'\n=== {label}   fs={fs:.1f} Hz  hs_med={np.median(hs):.0f} rpm ===')

    for band, (lo, hi) in {'~2150': (2050, 2250), '~1800': (1700, 1900), '~1250': (1150, 1350)}.items():
        m = (hs > lo) & (hs < hi)
        if m.sum() < 2000:
            continue
        tev, amp = steps(t[m], hs[m])
        if len(tev) < 4:
            continue
        gap = np.diff(tev)
        # keep gaps inside the band (drop band transitions)
        gap = gap[(gap > 0.02) & (gap < 5.0)]
        if len(gap) == 0:
            continue

        # edge frequency from head speed via 13:127 and 10 poles (5 pole pairs)
        f_edge = np.median(hs[m]) * 13 / 127 / 60 * 5
        ceil_s = 2000 / f_edge
        print(f'  band {band}: {m.sum()/fs:5.1f}s, {len(tev):4d} steps, '
              f'{len(tev)/(m.sum()/fs)*60:5.1f}/min')
        print(f'    |amp| median {np.median(np.abs(amp))*100:.2f}%  p90 {np.percentile(np.abs(amp),90)*100:.2f}%')
        print(f'    gap median {np.median(gap):.3f}s  p25 {np.percentile(gap,25):.3f}  '
              f'p75 {np.percentile(gap,75):.3f}  p95 {np.percentile(gap,95):.3f}')
        print(f'    f_edge {f_edge:.0f} Hz -> plateau ceiling {ceil_s:.3f}s; '
              f'fraction of gaps <= ceiling+50ms: {np.mean(gap <= ceil_s+0.05)*100:.0f}%')
