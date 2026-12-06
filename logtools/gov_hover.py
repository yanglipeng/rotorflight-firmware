"""Hover small-signal health check.

Question it answers: at hover, is the headspeed wiggle coming from the sticks or
from the loop itself?  A well-behaved governor should show a low
`U_to_N` ratio (the loop is not manufacturing the wiggle) and a decent share of
the variance explained by stick input.

`U_to_N` = std(U) * K_u / std(N).  Around 1.0 means the throttle ripple alone is
enough to produce the whole headspeed ripple, i.e. the loop is driving it.

Usage:
    python gov_hover.py logs/an_2day/a1_1128_1434/dyn.csv [--win 8]
"""
import sys, os
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gov_optimize as G

# measured secants, rpm per permille (see REPORT_2DAY.md §2)
KU = [(1250, 2.40), (1800, 2.556), (2150, 2.32)]


def ku_at(target):
    xs, ys = zip(*KU)
    return float(np.interp(target, xs, ys))


def scan(d, win):
    fs = d["fs"]
    w = int(win * fs)
    t, tg, N, th, cyc, U, F, P = (d[k] for k in ("t", "tg", "N", "th", "cyc", "U", "F", "P"))
    rows = []
    for k in range(w, len(t), w // 2):
        sl = slice(k - w, k)
        target = np.median(tg[sl])
        if target < 800 or np.std(tg[sl]) > 25:
            continue
        if np.mean(cyc[sl]) > 0.25 or np.std(th[sl]) > 0.06:
            continue
        if np.std(N[sl]) < 6:
            continue
        X = np.column_stack([th[sl], cyc[sl], np.ones(w)])
        c, *_ = np.linalg.lstsq(X, N[sl], rcond=None)
        r = N[sl] - X @ c
        r2 = 1 - r.var() / N[sl].var()
        A = np.column_stack([G.pt2(th[sl] ** 2, 5), G.pt2(cyc[sl], 5), np.ones(w)])
        ca, *_ = np.linalg.lstsq(A, F[sl], rcond=None)
        rows.append(dict(t=t[k], target=target,
                         Nm=np.mean(N[sl]), Ns=np.std(N[sl]),
                         thm=np.mean(th[sl]) * 100, ths=np.std(th[sl]) * 100,
                         cm=np.mean(cyc[sl]) * 100, cs=np.std(cyc[sl]) * 100,
                         Um=np.mean(U[sl]), Us=np.std(U[sl]),
                         Fm=np.mean(F[sl]), Fs=np.std(F[sl]),
                         Ps=np.std(P[sl]), r2=r2, a=ca[0], b=ca[1]))
    return rows


def show(r, ku):
    u2n = r["Us"] * ku / r["Ns"]
    print(f"\n t={r['t']:.0f}s  target {r['target']:.0f}  N={r['Nm']:.0f}±{r['Ns']:.1f} "
          f"({r['Ns']/r['Nm']*100:.1f}%)")
    print(f"   stick: coll {r['thm']:.1f}%±{r['ths']:.2f}   cyc {r['cm']:.1f}%±{r['cs']:.2f}")
    print(f"   output: U {r['Um']:.0f}±{r['Us']:.1f}‰   P std {r['Ps']:.1f}   F {r['Fm']:.1f}±{r['Fs']:.1f}‰")
    print(f"   F = {r['a']:.1f}*coll^2 + {r['b']:.1f}*cyc")
    print(f"   stick explains R2={r['r2']:.2f} of the headspeed variance")
    print(f"   U ripple => {r['Us']*ku:.1f} rpm, actual {r['Ns']:.1f} rpm  "
          f"-> U_to_N={u2n:.2f}  ({'loop-driven' if u2n > 0.7 else 'input-driven'})")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    win = 8.0
    if "--win" in sys.argv:
        win = float(sys.argv[sys.argv.index("--win") + 1])
    d = G.load_csv(sys.argv[1])
    rows = scan(d, win)
    print(f"{sys.argv[1]}  fs={d['fs']:.0f}  hover windows={len(rows)}")
    if not rows:
        print("no hover-like window found (loosen --win or check the flight)")
        return
    rows.sort(key=lambda r: r["Ns"])
    for r in rows[:8]:
        show(r, ku_at(r["target"]))


if __name__ == "__main__":
    main()
