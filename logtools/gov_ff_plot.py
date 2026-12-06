"""Figures for the feedforward analysis.

    python gov_ff_plot.py ff.csv --out results_ff
"""
import argparse
import json
import math
import os

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

TAU_P = 0.385
K_U = 2.32
FS = 1.0 / 0.0009
FC = 8.0
TH_REF = 0.224
UEQ = np.array([138.9, -50.6, 696.1])


def gs(x, s):
    k = int(4 * s)
    xx = np.arange(-k, k + 1)
    w = np.exp(-0.5 * (xx / s) ** 2)
    w /= w.sum()
    xp = np.concatenate([np.full(k, x[0]), x, np.full(k, x[-1])])
    return np.convolve(xp, w, "same")[k:-k]


def pt2(x, fc, fs=FS):
    for _ in range(2):
        g = 1 - math.exp(-2 * math.pi * fc / fs)
        y = np.empty_like(x, dtype=float)
        a = x[0]
        for i, v in enumerate(x):
            a += (v - a) * g
            y[i] = a
        x = y
    return x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out", default=".")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    d = np.genfromtxt(a.csv, delimiter=",", names=True, invalid_raise=False)
    t = d["t"]
    th = np.abs(d["mixer3"] / 1000.0)
    N = d["headspeed"].astype(float)
    U = d["motor0"].astype(float)
    F = d["govF"].astype(float)
    P = d["govP"].astype(float)
    ueq = np.polyval(UEQ, th)
    dN = np.gradient(gs(N, 33), 1.0 / FS)
    req = U - TAU_P / K_U * dN
    exc = gs(req - ueq, 20)

    # ---------------------------------------------------------------- fig 1
    s = (t >= 143.3) & (t <= 145.0)
    fig, ax = plt.subplots(3, 1, figsize=(9.2, 7.6), sharex=True,
                           gridspec_kw=dict(hspace=0.13, height_ratios=[1.0, 1.05, 1.0]))
    x = t[s]
    a0 = ax[0]
    a0.fill_between(x, 0, th[s], color="0.62", alpha=0.45, lw=0)
    a0.plot(x, th[s], color="0.42", lw=1.0)
    a0.set_ylabel("|collective|", color="0.42")
    a0.set_ylim(-0.03, 0.95)
    a0.set_yticks([0, 0.25, 0.5, 0.75])
    a0.tick_params(axis="y", colors="0.42")
    a1 = a0.twinx()
    a1.plot(x, N[s], color="#c0392b", lw=1.2)
    a1.axhline(2150, color="k", lw=0.5, ls=":")
    a1.set_ylabel("rpm", color="#c0392b")
    a1.set_ylim(1900, 2260)
    a1.tick_params(axis="y", colors="#c0392b")
    a0.set_title("Worst slam: the collective term F is built to model is a small\n"
                 "part of what the rotor actually asks for", fontsize=10)

    b = ax[1]
    b.fill_between(x, U[s], req[s], where=req[s] > U[s], color="#c0392b", alpha=0.16,
                   lw=0, interpolate=True, label="throttle deficit")
    b.plot(x, U[s], color="0.30", lw=1.3, label="throttle commanded")
    b.plot(x, req[s], color="#c0392b", lw=1.1, ls="--", label="throttle that would hold 2150")
    b.set_ylabel("permille")
    b.set_ylim(668, 1090)
    b.legend(loc="upper left", fontsize=8, frameon=False, ncol=1)
    j = np.where(s)[0][int(np.argmax(exc[s]))]
    b.annotate("needs %d, gets %d" % (req[j], U[j]),
               xy=(t[j], (req[j] + U[j]) / 2), xytext=(t[j] + 0.16, 1000),
               fontsize=8.5, color="#c0392b",
               arrowprops=dict(arrowstyle="->", color="#c0392b", lw=0.8))

    c = ax[2]
    c.axhline(0, color="k", lw=0.5)
    c.plot(x, F[s], color="#31a354", lw=1.4, label="F  (collective feedforward)")
    c.plot(x, P[s], color="#2c7fb8", lw=1.1, label="P  (rpm error)")
    c.plot(x, exc[s], color="0.35", lw=1.2, ls="-", label="load above the steady map")
    c.set_ylabel("permille")
    c.set_ylim(-30, 330)
    c.legend(loc="upper left", fontsize=8, frameon=False, ncol=1)
    c.set_xlabel("time [s]")
    c.set_xlim(143.3, 145.0)
    c.text(0.985, 0.72,
           "at the load peak  F %d   P %d   unmodelled load %d"
           % (F[j], P[j], exc[j]),
           transform=c.transAxes, ha="right", va="top", fontsize=8.5, color="0.25")
    fig.savefig(os.path.join(a.out, "ff_event.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)

    # ---------------------------------------------------------------- fig 2
    sw = dict(f0=(169.1, 1.8), f10=(151.7, -2.7), f20=(137.3, 18.0), f30=(123.3, 38.8),
              f40=(109.7, 59.6), f60=(83.7, 101.6), f80=(59.6, 144.9))
    fg = [0, 10, 20, 30, 40, 60, 80]
    dr = np.array([sw["f%d" % v][0] for v in fg])
    rb = np.array([sw["f%d" % v][1] for v in fg])

    fig, ax = plt.subplots(1, 3, figsize=(12.4, 3.9),
                           gridspec_kw=dict(wspace=0.30, width_ratios=[1.15, 0.85, 1.05]))
    ax[0].plot(fg, dr, "o-", color="#c0392b", lw=1.4, ms=4)
    ax[0].plot(fg, rb, "s-", color="#2c7fb8", lw=1.4, ms=4)
    ax[0].plot(fg, dr + rb, "^--", color="0.35", lw=1.1, ms=4)
    ax[0].text(82, dr[-1], " droop", color="#c0392b", fontsize=8, va="center")
    ax[0].text(82, rb[-1], " rebound", color="#2c7fb8", fontsize=8, va="center")
    ax[0].text(82, dr[-1] + rb[-1], " peak-2-peak", color="0.35", fontsize=8, va="center")
    ax[0].axvline(20, color="k", lw=0.7, ls=":")
    ax[0].text(21, 190, "current", fontsize=8, color="0.3")
    ax[0].set_xlabel("gov_f_gain")
    ax[0].set_ylabel("rpm")
    ax[0].set_ylim(-12, 218)
    ax[0].set_xlim(-4, 112)
    ax[0].set_title("F is a real lever on droop, but the peak-to-peak\n"
                    "excursion bottoms out near the current value", fontsize=9.5)

    fc = [2, 5, 8, 10, 15, 20, 40, 80]
    fv = [154.7, 141.9, 137.3, 136.1, 134.0, 133.0, 131.7, 131.2]
    ax[1].plot(fc, fv, "o-", color="#31a354", lw=1.4, ms=4)
    ax[1].axvline(FC, color="k", lw=0.7, ls=":")
    ax[1].set_xscale("log")
    ax[1].set_xticks([2, 5, 10, 20, 40, 80])
    ax[1].set_xticklabels(["2", "5", "10", "20", "40", "80"])
    ax[1].xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    ax[1].set_xlabel("gov_ff_filter [Hz]")
    ax[1].set_ylabel("peak droop [rpm]")
    ax[1].set_ylim(126, 162)
    ax[1].set_title("Making F faster buys 6 rpm, and that is all\n"
                    "the filter ever cost", fontsize=9.5)
    ax[1].annotate("8 Hz now", xy=(FC, 137.3), xytext=(10.5, 146),
                   fontsize=8, color="0.3",
                   arrowprops=dict(arrowstyle="->", color="0.5", lw=0.7))

    n = int(0.30 * FS)
    xx = np.zeros(n)
    xx[10:] = 1.0
    yy = pt2(xx, FC)
    tt = (np.arange(n) - 10) / FS * 1000
    ax[2].plot(tt, yy, color="#31a354", lw=1.5, label="F response (8 Hz, two lags)")
    ax[2].axvline(40, color="#31a354", lw=0.8, ls="--")
    ax[2].axvline(160, color="#c0392b", lw=1.2, ls="--")
    ax[2].axhline(1.0, color="k", lw=0.5, ls=":")
    ax[2].text(44, 0.30, "F is already\n40 ms late", fontsize=8, color="#31a354")
    ax[2].text(168, 0.46, "the load peaks\n160 ms after\nthe stick stops", fontsize=8,
               color="#c0392b", ha="left")
    ax[2].set_xlim(0, 300)
    ax[2].set_ylim(0, 1.12)
    ax[2].set_xlabel("time after the collective step [ms]")
    ax[2].set_ylabel("fraction of final value")
    ax[2].set_title("No stick-derived feedforward can be on time:\n"
                    "the lag is in the rotor, not the filter", fontsize=9.5)
    fig.savefig(os.path.join(a.out, "ff_tradeoff.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("wrote %s/ff_event.png, %s/ff_tradeoff.png" % (a.out, a.out))
    print("worst event: req %d  U %d  F %d  P %d  excess %d" %
          (req[j], U[j], F[j], P[j], exc[j]))
    print("step: 50%% %.0f ms  90%% %.0f ms" %
          (tt[int(np.argmax(yy >= 0.5))], tt[int(np.argmax(yy >= 0.9))]))


if __name__ == "__main__":
    main()
