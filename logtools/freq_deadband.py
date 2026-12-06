"""Does a wider flip tolerance create a dead band, or does it pollute the level model?

Synthetic pickup: two levels, the high one 3.8% above the low, low held 81% of
the time (measured on the 12-03 hover). True speed can step or ramp.
"""
import numpy as np

MIN, MAX, COEF = 0.012, 0.15, 15000.0
LV_A = 0.12; DUTY = 0.35; CAND_A = 0.30; CAND_G = 3; CAND_D = 1; CAND_EV = 14
ALIVE_MIN, ALIVE_MUL, ALIVE_MAX, MIN_DWELL = 10, 8, 2000, 16
OUT_A = 0.12; SEP_MAX = 0.12; TOL_CAP = 0.035
SEP = 0.038; PHI = 0.19          # level spacing, fraction of samples on the high level


def synth(n, truth, seed=3):
    """truth: array of true edge frequency per sample (low level)."""
    rng = np.random.default_rng(seed)
    out = np.empty(n)
    i = 0
    while i < n:
        hi = rng.random() < PHI
        run = int(rng.integers(60, 150))
        for _ in range(min(run, n - i)):
            out[i] = truth[i] * (1.0 + SEP if hi else 1.0)
            i += 1
    return out


def run(raw, gain):
    n = len(raw)
    level = [0.0, 0.0]; dw = [0.0, 0.0]
    cand = 0.0; valid = 0; cur = 0; lrun = 0; cev = 0
    age, alive = ALIVE_MAX, ALIVE_MIN
    outv = raw[0]; ok = False
    res = np.empty(n)
    for i, f in enumerate(raw):
        step = min(max(COEF / (f * f), MIN), MAX); target = f
        ft = SEP_MAX
        if valid == 3:
            ref = max(level[0], level[1])
            sep = abs(level[1] - level[0]) / ref if ref > 1 else 0.0
            ft = min(max(gain * sep, MIN), TOL_CAP)
        onp = False
        if not valid:
            level[0] = f; dw[0] = dw[1] = 0.0
            cand = f; valid = 1; cur = 0; lrun = 0; cev = 0
            age, alive = ALIVE_MAX, ALIVE_MIN
        else:
            o = 1 - cur
            if abs(f - level[cur]) <= level[cur] * step:
                onp = True; level[cur] += (f - level[cur]) * LV_A
                lrun += 1; age += 1; cev = max(0, cev - CAND_D)
            elif (valid & (1 << o)) and abs(f - level[o]) <= level[o] * ft:
                onp = True; level[o] += (f - level[o]) * LV_A
                dw[cur] += (lrun - dw[cur]) * DUTY
                cur = o; lrun = 0; cev = 0; age = 0
                alive = int(min(max(ALIVE_MUL * dw[cur], ALIVE_MIN), ALIVE_MAX))
            else:
                if cev == 0 or abs(f - cand) > cand * step:
                    cand = f; cev = 1
                else:
                    cand += (f - cand) * CAND_A; cev += CAND_G
                if cev >= CAND_EV:
                    if valid == 3:
                        level[cur] = cand; valid = 1 << cur
                    else:
                        level[o] = cand; valid |= 1 << o
                        dw[cur] += (lrun - dw[cur]) * DUTY
                        cur = o; lrun = 0; age = 0
                    cev = 0
                    alive = int(min(max(ALIVE_MUL * max(dw), ALIVE_MIN), ALIVE_MAX))
            if valid == 3 and max(dw) >= MIN_DWELL:
                d = dw[0] + dw[1]
                if d > 0:
                    mean = (dw[0] * level[0] + dw[1] * level[1]) / d
                    if onp and sep <= SEP_MAX:
                        target = mean; # held
        if not ok:
            outv = target; ok = True
        else:
            outv += (target - outv) * OUT_A
        res[i] = outv
    return res


N = 120000
BASE = 1740.0
cases = {}
# 1) 稳态：真值不变，看报出来的绝对值（伪影是否被平均对）
cases['steady'] = np.full(N, BASE)
# 2) 掉转 3%（真实，1 ms 内完成）
r = np.full(N, BASE); r[N // 2:] *= 0.97; cases['droop 3%'] = r
# 3) 缓慢漂移：整个窗口共掉 5%（≈0.042 %/s）。原来的 1 %/s 跑满 120 s 会让真值
#    掉到 -20%，信号已经没有物理意义，那次"无死区"结论因此无效（2026-12-06 复核）。
r = BASE * (1.0 - 0.05 * np.arange(N) / N); cases['ramp 5%/120s'] = r
# 4) 掉转 1%
r = np.full(N, BASE); r[N // 2:] *= 0.99; cases['droop 1%'] = r

for _n, _t in cases.items():
    assert _t.min() > 0.2 * BASE, f'{_n}: truth drops to {_t.min():.0f} Hz, case is not physical'

print(f"{'case':>12s} | {'gain':>5s} | {'稳态误差%':>9s} {'sep估%':>7s} | "
      f"{'阶跃后 30ms 误差%':>17s} {'峰误差%':>8s}")
for name, truth in cases.items():
    sig = synth(N, truth)
    for gain in (1.3, 0.75):
        out = run(sig, gain)
        seg = slice(N // 4, N // 2) if name == 'steady' else slice(N // 4, N // 2)
        err = (out[seg] / truth[seg] - 1) * 100
        steady = np.sqrt((err ** 2).mean())
        if name.startswith('droop'):
            k = N // 2 + 30
            post = (out[k:k + 60] / truth[k:k + 60] - 1) * 100
            pk = np.abs((out[N // 2:N // 2 + 600] / truth[N // 2:N // 2 + 600] - 1) * 100).max()
            print(f"{name:>12s} | {gain:5.2f} | {steady:9.2f} {'-':>7s} | "
                  f"{np.abs(post).max():17.2f} {pk:8.2f}")
        elif name.startswith('ramp'):
            e = (out / truth - 1) * 100
            lag = e[N // 4:]
            print(f"{name:>12s} | {gain:5.2f} | {np.sqrt((lag**2).mean()):9.2f} {'-':>7s} | "
                  f"{np.median(lag):17.2f} {np.abs(lag).max():8.2f}")
        else:
            print(f"{name:>12s} | {gain:5.2f} | {steady:9.2f} {'-':>7s} | {'-':>17s} {'-':>8s}")
