"""Replay the real pickup sample stream through HEAD and patched freq.c level logic.

Input is debug[1] (the per-edge raw sample), so this is the same stream both
firmware versions see. Output is the level tracker's target value, i.e. what
FREQ_LEVEL_OUT would feed the plain filter.
"""
import numpy as np

LV_ALPHA = 0.12; DUTY = 0.35; CAND_A = 0.30; CAND_G = 3; CAND_D = 1; CAND_EV = 14
ALIVE_MIN = 10; ALIVE_MUL = 8; ALIVE_MAX = 2000; MIN_DWELL = 16
SEP_MAX = 0.12; SEP_GAIN = 1.3; OUT_A = 0.12
COEF = 15000.0; LV_MIN = 0.012; LV_MAX = 0.15


def load(fn):
    d = np.genfromtxt(fn, delimiter=',', names=True)
    ren = {n: n.replace('[', '').replace(']', '') for n in d.dtype.names}
    D = {ren[k]: d[k] for k in d.dtype.names}
    t = D['t']
    k = np.r_[True, np.diff(t) > 0]
    return {n: v[k] for n, v in D.items()}, t[k]


def run(raw, patched):
    n = len(raw)
    level = [0.0, 0.0]; dw = [0.0, 0.0]
    cand = 0.0; valid = 0; cur = 0; lrun = 0; cev = 0
    age = ALIVE_MAX; alive = ALIVE_MIN
    out_v = 0.0; out_ok = False
    tgt_out = np.empty(n)
    held = np.zeros(n, dtype=np.int8)
    for i, f in enumerate(raw):
        step = min(max(COEF / (f * f), LV_MIN), LV_MAX) if f > 1.0 else LV_MAX
        flip_tol = SEP_MAX
        if valid == 0x03:
            ref = max(level[0], level[1])
            sep = abs(level[1] - level[0]) / ref if ref > 1.0 else 0.0
            flip_tol = min(max(SEP_GAIN * sep, LV_MIN), LV_MAX)
        on_pair = False
        if not valid:
            level[0] = f; dw[0] = dw[1] = 0.0
            cand = f; valid = 0x01; cur = 0; lrun = 0; cev = 0
            age = ALIVE_MAX; alive = ALIVE_MIN
            target = f
        else:
            other = 1 - cur
            if abs(f - level[cur]) <= level[cur] * step:
                on_pair = True
                level[cur] += (f - level[cur]) * LV_ALPHA
                lrun += 1; age += 1
                cev = max(0, cev - CAND_D)
                target = f
            elif (valid & (1 << other)) and abs(f - level[other]) <= level[other] * flip_tol:
                on_pair = True
                level[other] += (f - level[other]) * LV_ALPHA
                dw[cur] += (lrun - dw[cur]) * DUTY
                cur = other; lrun = 0; cev = 0; age = 0
                alive = int(min(max(ALIVE_MUL * dw[cur], ALIVE_MIN), ALIVE_MAX))
                target = f
            else:
                if cev == 0 or abs(f - cand) > cand * step:
                    cand = f; cev = 1
                else:
                    cand += (f - cand) * CAND_A; cev += CAND_G
                if cev >= CAND_EV:
                    if valid == 0x03:
                        level[cur] = cand; valid = 1 << cur
                    else:
                        level[other] = cand; valid |= 1 << other
                        dw[cur] += (lrun - dw[cur]) * DUTY
                        cur = other; lrun = 0; age = 0
                    cev = 0
                    alive = int(min(max(ALIVE_MUL * max(dw), ALIVE_MIN), ALIVE_MAX))
                target = f

            if valid == 0x03 and max(dw) >= MIN_DWELL:
                d = dw[0] + dw[1]
                mean = (dw[0] * level[0] + dw[1] * level[1]) / d if d > 0 else f
                if patched:
                    ok = on_pair and (abs(level[1] - level[0]) / max(level[0], level[1]) <= SEP_MAX)
                else:
                    ok = (age <= alive) or abs(f - mean) <= mean * step
                if ok:
                    target = mean
                    held[i] = 1

        if patched:
            if not out_ok:
                out_v = target; out_ok = True
            else:
                out_v += (target - out_v) * OUT_A
            tgt_out[i] = out_v
        else:
            tgt_out[i] = target
    return tgt_out, held


def steps(x, fs, thr=0.004):
    """Event count and amplitude of fast changes, 100 ms apart."""
    L = max(1, int(0.1 * fs))
    ls = x[lsx0:lsx1] if False else x
    d = np.abs(ls[L:] - ls[:-L]) / np.median(ls) * 100
    return d


if __name__ == '__main__':
    D, t = load('logs/an_freqdbg/b2_all.csv')
    raw = D['debug1'] / 1000.0        # Hz, per-edge sample
    head_hw = D['debug0'] / 1000.0    # HEAD reported, straight from the log
    hs = D['headspeed']
    fs = 1.0 / np.median(np.diff(t))
    real_1203 = D['debug7']

    print(f'{len(raw)} samples, {len(raw)/fs:.1f} s, fs {fs:.0f} Hz')
    print(f'raw sample plausible: {np.mean((raw>1200)&(raw<2400))*100:.1f}%')

    head, held_h = run(raw, False)
    pat, held_p = run(raw, True)

    # How well does the offline HEAD replay match the firmware's own output?
    m = (hs > 2050) & (hs < 2250)
    a = head[m]; b = head_hw[m]
    print(f'\nreplay vs firmware debug[0] in 2150 band: rms diff '
          f'{np.sqrt(((a-b)**2).mean()):.2f} Hz, corr {np.corrcoef(a,b)[0,1]:.4f}')
    print(f'reported-mean duty: firmware debug[7] {np.mean(real_1203[m])*100:.1f}%, '
          f'replay HEAD {np.mean(held_h[m])*100:.1f}%, patched {np.mean(held_p[m])*100:.1f}%')
