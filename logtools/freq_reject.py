"""Decode why the two-level tracker did not report the pair midpoint.

Needs a CSV exported with the diagnostic build (debug[4] and debug[5] carry the
tracker state instead of the prescaler exponents):

    node ~/.workbuddy/skills/rotorflight-blackbox/scripts/bbread.js <log> \
        --csv out.csv --type P --fields \
        "time,headspeed,govTarget,motor[0],debug[0],debug[1],debug[2],debug[3],debug[4],debug[5],debug[6],debug[7]"

Channel map on that build:
    debug[0]  reported frequency, mHz
    debug[1]  this sample, mHz
    debug[4]  level[0], mHz
    debug[5]  levelReject: 0 held, 1 one level, 3 no dwell yet, 4 separation too
              wide, 5 gated before the tracker ran. 2 (sample off both levels)
              is retired as of the 2026-12-12 build and never appears.
    debug[6]  measured separation, per-mille
    debug[7]  levelHeld

The point of the run is to split the held=0 time into the gates, so the next
change can target the one that actually binds. Codes 1, 3 and 4 are the tracker's
own verdicts; 5 means the sample was rejected by the plausibility gate before the
tracker saw it, which is a different failure and is reported separately. Everything here is a count
or a quantile of logged values, no replay or model.

Only logs from the 2026-12-06 build or later carry these channels. Before that
debug[4] and debug[5] held the prescaler exponent and the prescaler, and debug[7]
meant "the two-level model is live", not "the midpoint is being reported" - the
87.3 % / 98.9 % engagement quoted for 12-03 and 12-04 is that older flag, so it
says nothing about which gate rejected the pair. The script refuses those logs
rather than relabelling a prescaler histogram.
"""

import sys
import numpy as np

REJECT_NAME = {
    0: 'held (midpoint reported)',
    1: 'one level only',
    2: 'retired (no longer produced)',
    3: 'pair known, no dwell measured yet',
    4: 'separation above SEP_MAX',
    5: 'gated before the tracker ran',
}


def load(path):
    d = np.genfromtxt(path, delimiter=',', names=True)
    d.dtype.names = tuple(n.replace('[', '').replace(']', '') for n in d.dtype.names)
    t = d['time'].astype(float)
    t = (t - t[0]) / 1e6
    # the exporter repeats the last row when the log ends mid-frame
    keep = np.r_[True, np.diff(t) > 0]
    cols = {n: d[n][keep].astype(float) for n in d.dtype.names}
    fs = keep.sum() / (t[keep][-1] - t[keep][0])
    return cols, t[keep], fs


def steady(hs, fs, lo, hi, tol=0.005, minrun=0.5):
    """Frames that stay within +-0.5 % of the band median for at least half a
    second. Same rule as steady.py, so the held share here is comparable with
    the numbers already reported for 12-03 and 12-04."""
    med = np.median(hs[(hs > lo) & (hs < hi)])
    m = (hs > med * (1 - tol)) & (hs < med * (1 + tol))
    run = int(minrun * fs)
    out = np.zeros_like(m)
    i = 0
    while i < len(m):
        if m[i]:
            j = i
            while j < len(m) and m[j]:
                j += 1
            if j - i >= run:
                out[i:j] = True
            i = j
        else:
            i += 1
    return out, med


def main(path):
    d, t, fs = load(path)
    need = {'debug4', 'debug5'}
    missing = need - set(d)
    if missing:
        print(f'{path}: no {sorted(missing)} - exported before the diagnostic build')
        return

    # The columns exist in every build since 11-27, but they only carry the
    # tracker state since 12-06. Before that debug[4] was the prescaler exponent
    # (0..31) and debug[5] the prescaler itself, so a histogram of debug[5] would
    # be a prescaler histogram wearing the reject-code labels. Gate on the
    # magnitude of debug[4]: level[0] is the pickup frequency in mHz, i.e. above
    # 100 000 for any headspeed over about 120 rpm, and an exponent never is.
    hs = d['headspeed']
    moving = hs > 1000
    if moving.sum() > 100 and np.median(d['debug4'][moving]) < 100000:
        print(f'{path}: debug[4] is not level[0] - built before 2026-12-06, so '
              f'debug[5] is the prescaler field, not the reject code. Nothing to decode.')
        return

    rej, held = d['debug5'], d['debug7']
    raw, lvl0 = d['debug1'], d['debug4']
    sep, rep, tgt = d['debug6'], d['debug0'], d['govTarget']

    print(f'{path}  {len(t)/fs:.1f} s at {fs:.0f} Hz')

    n_bad = int(((held > 0) != (rej == 0)).sum())
    print(f'consistency: held==1 != (reject==0) on {n_bad} frames '
          f'({100 * n_bad / len(t):.2f}%)  <- should be ~0')

    # speed bands present, from the target the governor was given
    tv = tgt[tgt > 100]
    if len(tv) == 0:
        print('no governor target in the log')
        return
    levels = []
    for v in sorted(set(np.round(tv / 25) * 25)):
        if v > 100 and (np.abs(tv - v) < 20).sum() > 0.02 * len(tv):
            levels.append(v)

    for v in levels:
        lo, hi = v - 45, v + 45
        sel, med = steady(hs, fs, lo, hi)
        if sel.sum() / fs < 2:
            print(f'\n=== {v:.0f} rpm: only {sel.sum()/fs:.0f} s steady, skipped')
            continue
        print(f'\n=== {v:.0f} rpm   steady {sel.sum()/fs:.0f} s   median reading {med:.0f}')
        print(f'    held {100 * (held[sel] > 0).mean():.1f}%')

        codes = rej[sel].astype(int)
        tot = len(codes)
        for c in range(5):
            n = int((codes == c).sum())
            if n == 0:
                continue
            print(f'    reject={c}  {n:6d}  {100 * n / tot:5.1f}%   {REJECT_NAME[c]}')

        # when the sample is off both levels, how far off is it? level[0] is
        # logged, so the offset is a measured quantity rather than an inference.
        # debug[4] holds level[0] in mHz on the diagnostic build; anything
        # below 100 Hz there means the log came from the older firmware, where
        # that channel still carried the prescaler exponent.
        if np.median(lvl0[sel]) < 100000:
            print('    debug[4] is not level[0] here - log predates the diagnostic build')
            continue
        off = np.nonzero(sel & (lvl0 > 0))[0]
        if len(off) < 100:
            continue
        rel = (raw[off] / lvl0[off] - 1.0) * 100.0
        s = sep[off]
        print(f'    sample minus level[0], median {np.median(rel):+.2f}%   '
              f'frame sep median {np.median(s):.2f}%')
        for c in (2, 3, 4):
            m = rej[off] == c
            if m.sum() < 50:
                continue
            r = rel[m]
            print(f'      reject={c} n={m.sum():6d}  offset p10/p50/p90 '
                  f'{np.percentile(r, 10):+6.2f} {np.median(r):+6.2f} {np.percentile(r, 90):+6.2f} %'
                  f'   |offset| p90 {np.percentile(np.abs(r), 90):5.2f}%')
        # the two clusters should sit at 0 and +sep; anything else is drift
        h, e = np.histogram(rel[rej[off] == 2] if (rej[off] == 2).sum() > 100 else rel,
                            bins=np.arange(-8, 12.01, 0.5))
        top = sorted(zip(h, (e[:-1] + e[1:]) / 2), reverse=True)[:4]
        print('      offset histogram peaks: ' +
              '  '.join(f'{c[1]:+.1f}%({c[0]})' for c in top))

        print(f'    reported vs raw on steady frames: |rep-raw| p50 '
              f'{np.median(np.abs(rep[sel] - raw[sel]) / raw[sel] * 100):.3f}%')


if __name__ == '__main__':
    for p in sys.argv[1:]:
        main(p)
        print()
