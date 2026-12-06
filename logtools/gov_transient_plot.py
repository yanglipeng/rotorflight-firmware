"""Figures for the governor transient analysis.

    python gov_transient_plot.py dyn.csv --out results/
"""
import argparse
import math
import os

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator

TAU_P = 0.385
K_U = 2.32


def gs(x, s):
    k = int(4 * s)
    xx = np.arange(-k, k + 1)
    w = np.exp(-0.5 * (xx / s) ** 2)
    w /= w.sum()
    xp = np.concatenate([np.full(k, x[0]), x, np.full(k, x[-1])])
    return np.convolve(xp, w, "same")[k:-k]


def load(fn):
    d = np.genfromtxt(fn, delimiter=",", names=True)
    return dict(t=d["t"], N=d["headspeed"], tg=d["govTarget"], P=d["govP"],
                I=d["govI"], F=d["govF"], U=d["motor0"],
                A=np.abs(d["rcCommand3"] / 500.0), Vb=d["Vbat"] / 100.0)


def replay(kp, d, idx):
    N, tg, I, F = d["N"], d["tg"], d["I"], d["F"]
    ueq = 691 + 33 * d["A"]
    L = TAU_P * np.gradient(gs(N, 15), 0.0009) - K_U * (d["U"] - ueq)
    out = np.empty(len(idx))
    out[0] = N[idx[0]]
    for j in range(1, len(idx)):
        e = tg[idx[j]] - out[j - 1]
        u = min(max(I[idx[j]] + F[idx[j]] + kp * e, 0), 1000)
        out[j] = out[j - 1] + (K_U * (u - ueq[idx[j]]) + L[idx[j]]) / TAU_P * 0.0009
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out", default=".")
    a = ap.parse_args()
    d = load(a.csv)
    kp0 = 0.1576

    # ---------------------------------------------------------- figure 1
    fig, ax = plt.subplots(3, 1, figsize=(9.2, 7.4), sharex=True,
                           gridspec_kw=dict(hspace=0.12, height_ratios=[1.15, 1, 0.8]))
    s = (d["t"] >= 143.3) & (d["t"] <= 145.0)
    t = d["t"][s]
    a0 = ax[0]
    a0.plot(t, d["A"][s], color="0.55", lw=1.0, label="collective")
    a0.set_ylabel("|collective|", color="0.4")
    a0.set_ylim(-0.06, 1.06)
    a0.tick_params(axis="y", colors="0.4")
    a1 = a0.twinx()
    a1.plot(t, d["tg"][s], "k--", lw=1.0, label="target")
    a1.plot(t, d["N"][s], color="#c0392b", lw=1.2, label="headspeed")
    a1.set_ylabel("rpm")
    a1.set_ylim(1880, 2280)
    a1.axhline(2150, color="k", lw=0.5, ls=":")
    a1.legend(loc="upper left", fontsize=8, frameon=False)
    e = d["tg"][s] - gs(d["N"], 25)[s]
    i = int(np.argmax(e))
    a1.annotate("droop %d rpm" % e[i], xy=(t[i], d["N"][s][i]),
                xytext=(t[i] + 0.18, 1935), fontsize=8.5, color="#c0392b",
                arrowprops=dict(arrowstyle="->", color="#c0392b", lw=0.8))
    a0.set_title("Worst collective slam of the flight: rpm collapses while the throttle still has 22 % in reserve",
                 fontsize=10)

    b = ax[1]
    b.plot(t, d["P"][s], color="#2c7fb8", lw=1.1, label="P")
    b.plot(t, d["F"][s], color="#31a354", lw=1.1, label="F (collective precomp)")
    b.plot(t, d["I"][s] - 690, color="#756bb1", lw=1.1, label="I  (offset by 690)")
    b.set_ylabel("permille")
    b.set_ylim(-26, 64)
    b.axhline(0, color="k", lw=0.5)
    b.legend(loc="upper left", fontsize=8, frameon=False, ncol=3)
    b2 = b.twinx()
    b2.plot(t, d["U"][s], color="0.35", lw=1.0, ls="-", alpha=0.8)
    b2.set_ylabel("throttle (permille)", color="0.35")
    b2.set_ylim(655, 805)
    b2.tick_params(axis="y", colors="0.35")
    b.text(0.985, 0.90, "grey: total throttle  (right axis)", transform=b.transAxes,
           ha="right", va="top", fontsize=7.5, color="0.35")

    c = ax[2]
    c.plot(t, d["Vb"][s], color="#d95f0e", lw=1.1)
    c.set_ylabel("pack voltage [V]")
    c.set_xlabel("time [s]")
    c.set_xlim(143.3, 145.0)
    c.xaxis.set_major_locator(MultipleLocator(0.2))
    c.text(0.015, 0.08, "8 % sag in 100 ms: the load, not the governor",
           transform=c.transAxes, fontsize=8, color="#d95f0e")
    fig.savefig(os.path.join(a.out, "gov_event.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)

    # ---------------------------------------------------------- figure 2
    fig, ax = plt.subplots(1, 2, figsize=(10.4, 4.2))
    # left: droop vs voltage sag
    from itertools import islice
    tt, A = d["t"], d["A"]
    seg = (tt >= 35.5) & (tt <= 148.0) & (np.abs(d["tg"] - 2150) < 40) & (d["N"] > 1500)
    As = gs(A, 25)
    dA = np.gradient(As, 0.0009)
    er = d["tg"] - gs(d["N"], 30)
    loc = np.where((dA[1:-1] > dA[:-2]) & (dA[1:-1] >= dA[2:]) & (dA[1:-1] > 0.8) & seg[1:-1])[0] + 1
    dr, vs, sl = [], [], []
    for k in loc:
        i0, i1 = k - 222, k + 889
        if i0 < 0 or i1 >= len(tt) or not seg[i0:i1].all():
            continue
        slc = slice(i0, i1)
        dr.append(er[slc].max())
        vs.append(d["Vb"][i0] - d["Vb"][slc].min())
        sl.append(dA[k])
    dr, vs, sl = map(np.array, (dr, vs, sl))
    r1 = np.corrcoef(dr, vs)[0, 1]
    r2 = np.corrcoef(dr, sl)[0, 1]
    ax[0].scatter(vs, dr, s=14, alpha=0.55, color="#2c7fb8", edgecolor="none")
    k = np.polyfit(vs, dr, 1)
    xx = np.linspace(0, vs.max() * 1.05, 10)
    ax[0].plot(xx, np.polyval(k, xx), color="0.3", lw=1.0, ls="--")
    ax[0].set_xlabel("pack voltage sag during the event [V]")
    ax[0].set_ylabel("peak droop [rpm]")
    ax[0].set_title("%d collective slams: droop follows the power draw,\nnot the stick (r = %.2f vs %.2f for slew)"
                    % (len(dr), r1, r2), fontsize=9.5)

    # right: replay
    cases = [(143.4, 145.0), (133.8, 135.2), (112.3, 113.8)]
    ratios = [1, 2, 3, 4]
    labels = ["current", "x2", "x3", "x4"]
    droop = np.zeros((len(cases), len(ratios)))
    reb = np.zeros_like(droop)
    for ci, (c0, c1) in enumerate(cases):
        idx = np.where((tt >= c0) & (tt <= c1))[0]
        for ri, r in enumerate(ratios):
            y = replay(kp0 * r, d, idx)
            e = d["tg"][idx] - gs(y, 25)
            k0 = int(np.argmax(e))
            droop[ci, ri] = e.max()
            reb[ci, ri] = -e[k0:k0 + 700].min()
    x = np.arange(len(ratios))
    w = 0.38
    ax[1].bar(x - w / 2, droop.mean(0), w, color="#c0392b", alpha=0.8, label="peak droop")
    ax[1].bar(x + w / 2, reb.mean(0), w, color="#2c7fb8", alpha=0.8, label="rebound overspeed")
    for xi, v in zip(x - w / 2, droop.mean(0)):
        ax[1].text(xi, v + 2, "%.0f" % v, ha="center", fontsize=8)
    for xi, v in zip(x + w / 2, reb.mean(0)):
        ax[1].text(xi, v + 2, "%.0f" % v, ha="center", fontsize=8)
    ax[1].set_xticks(x, labels)
    ax[1].set_ylabel("rpm")
    ax[1].set_xlabel("gov_p_gain")
    ax[1].set_ylim(0, 172)
    ax[1].legend(fontsize=8, frameon=False, loc="upper center", ncol=2,
                 bbox_to_anchor=(0.5, 1.005))
    ax[1].set_title("More P moves the excursion, it does not remove it\n(mean of 3 worst events)",
                    fontsize=9.5)
    fig.savefig(os.path.join(a.out, "gov_droop.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("wrote %s/gov_event.png, %s/gov_droop.png" % (a.out, a.out))
    print("replay means: droop %s  rebound %s" % (np.round(droop.mean(0), 0), np.round(reb.mean(0), 0)))


if __name__ == "__main__":
    main()
