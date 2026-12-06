#!/usr/bin/env python3
"""
Replay of the freq.c level tracker: git HEAD against the patched version.

The 12-03 logs (debug_mode = FREQ_SENSOR) give the artefact's real shape on this
airframe, so the synthetic signal is built from it rather than guessed:

  * in a flat hover the reported edge frequency sits on the true rate and throws
    a short excursion every 20-40 ms, +3.4% (median separation 3.4%, p99 5.4%);
  * every so often the signal stays on the excursion for 0.5-1 s. During that
    stretch no flip arrives, HEAD's levelAge runs past levelAlive, and the
    reported value is handed over to a bare sample - which is the excursion.

The plausibility gate (freqAcceptPeriod) is not modelled: its floor is 3%, and
the excursions that reach the tracker here are modelled with the separation that
was measured on the reported side of the gate (debug[1] is logged after it).
"""
import numpy as np

F0 = 1726.0        # edge frequency at 2150 head speed, 13:127, 10 poles
COEF = 15000.0

A_LEVEL, A_DUTY, A_CAND = 0.12, 0.35, 0.30
CAND_GAIN, CAND_DECAY, CAND_EV_MIN = 3, 1, 14
ALIVE_MIN, ALIVE_MUL, ALIVE_MAX = 10, 8, 2000
MIN_DWELL = 16
SEP_MAX = 0.12
SEP_GAIN = 1.3
OUT_ALPHA = 0.12


def synth(sep, spike_ms=3, gap_ms=25, pause_s=0.0, pause_ms=600, jitter=0.0005, n=40000):
    """True rate, with short excursions and, every pause_s, a long one."""
    rng = np.random.default_rng(11)
    spike = max(1, int(spike_ms * 1e-3 * F0))
    gap = max(spike + 1, int(gap_ms * 1e-3 * F0))
    pause = int(pause_ms * 1e-3 * F0)
    pause_every = int(pause_s * F0) if pause_s > 0 else 0

    out = np.empty(n)
    k = 0
    next_pause = pause_every if pause_every else n + 1
    while k < n:
        if pause_every and k >= next_pause:
            for _ in range(pause):
                if k >= n:
                    break
                out[k] = F0 * (1.0 + sep) * (1.0 + jitter * rng.standard_normal())
                k += 1
            next_pause += pause_every
            continue
        for _ in range(spike):
            if k >= n:
                break
            out[k] = F0 * (1.0 + sep) * (1.0 + jitter * rng.standard_normal())
            k += 1
        for _ in range(gap - spike):
            if k >= n:
                break
            out[k] = F0 * (1.0 + jitter * rng.standard_normal())
            k += 1
    return out


def replay(sig, patched):
    freq = 0.0
    fc = 8
    level = [0.0, 0.0]
    dwell = [0.0, 0.0]
    cand = 0.0
    valid = 0
    cur = 0
    lrun = 0
    cdev = 0
    age = ALIVE_MAX
    alive = ALIVE_MIN
    lout = 0.0
    lvalid = False

    out = np.empty(len(sig))
    for i, f in enumerate(sig):
        step = min(max(COEF / (f * f), 0.012), 0.15)
        target = f
        on_pair = False

        if not patched:
            tol = step
        else:
            tol = SEP_MAX if valid != 0x03 else min(max(SEP_GAIN * (
                abs(level[1] - level[0]) / max(max(level), 1.0)), 0.012), 0.15)

        if not valid:
            level[0] = f
            dwell[0] = dwell[1] = 0.0
            cand = f
            valid = 0x01
            cur = 0
            lrun = 0
            cdev = 0
            age = ALIVE_MAX
            alive = ALIVE_MIN
        else:
            other = 1 - cur
            on_cur = abs(f - level[cur]) <= level[cur] * step
            on_oth = bool(valid & (1 << other)) and abs(f - level[other]) <= level[other] * tol
            if not patched:
                on_oth = on_oth and age <= alive

            if on_cur:
                on_pair = True
                level[cur] += (f - level[cur]) * A_LEVEL
                lrun += 1
                age += 1
                cdev = cdev - CAND_DECAY if cdev > CAND_DECAY else 0
            elif on_oth:
                on_pair = True
                level[other] += (f - level[other]) * A_LEVEL
                dwell[cur] += (lrun - dwell[cur]) * A_DUTY
                cur = other
                lrun = 0
                cdev = 0
                age = 0
                alive = int(min(max(ALIVE_MUL * dwell[cur], ALIVE_MIN), ALIVE_MAX))
            else:
                if cdev == 0 or abs(f - cand) > cand * step:
                    cand = f
                    cdev = 1
                else:
                    cand += (f - cand) * A_CAND
                    cdev += CAND_GAIN
                if cdev >= CAND_EV_MIN:
                    if valid == 0x03:
                        level[cur] = cand
                        valid = 1 << cur
                    else:
                        level[other] = cand
                        valid |= 1 << other
                        dwell[cur] += (lrun - dwell[cur]) * A_DUTY
                        cur = other
                        lrun = 0
                        age = 0
                    cdev = 0
                    alive = int(min(max(ALIVE_MUL * max(dwell), ALIVE_MIN), ALIVE_MAX))

            if valid == 0x03 and max(dwell) >= MIN_DWELL:
                sep_now = abs(level[1] - level[0]) / max(max(level), 1.0)
                d = dwell[0] + dwell[1]
                if patched:
                    if on_pair and sep_now <= SEP_MAX and d > 0:
                        target = (dwell[0] * level[0] + dwell[1] * level[1]) / d
                else:
                    if age <= alive and d > 0:
                        target = (dwell[0] * level[0] + dwell[1] * level[1]) / d

        if patched:
            if not lvalid:
                lout = target
                lvalid = True
            else:
                lout += (target - lout) * OUT_ALPHA
            target = lout

        freq += (target - freq) / fc
        out[i] = freq
    return out


def report(sep, pause_s, pause_ms=600):
    sig = synth(sep, pause_s=pause_s, pause_ms=pause_ms)
    truth = F0
    skip = 3000
    L = int(0.100 * F0)
    print(f'\nsep {sep*100:.1f}%   excursion {3} ms every 25 ms   '
          f'long excursion {pause_ms} ms every {pause_s:.0f} s' if pause_s else
          f'\nsep {sep*100:.1f}%   excursion 3 ms every 25 ms   no long excursion')
    print(f"  {'version':>8s} {'d99 1smp':>9s} {'d99 100ms':>10s} {'bias':>7s} {'rms err':>8s}")
    for patched in (False, True):
        tr = replay(sig, patched)[skip:]
        d = np.abs(np.diff(tr)) / tr[:-1] * 100
        dd = np.abs(tr[L:] - tr[:-L]) / tr[:-L] * 100
        e = (tr / truth - 1.0) * 100
        print(f"  {'patched' if patched else 'HEAD':>8s} {np.percentile(d,99):9.3f} "
              f"{np.percentile(dd,99):10.3f} {np.median(e):+7.3f} {np.sqrt((e**2).mean()):8.3f}")


if __name__ == '__main__':
    print(f'edge frequency {F0:.0f} Hz  (2150 head speed, 13:127, 10 poles)')
    for sep in (0.020, 0.034, 0.054, 0.091):
        report(sep, 0.0)
    print('\n--- the long excursion is what breaks HEAD ---')
    for sep in (0.020, 0.034, 0.054):
        report(sep, 2.0)
