#!/usr/bin/env python3
"""Figure for the hover-jitter investigation: what the log can and cannot prove."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import gov_optimize as G
from gov_noise_math import welch, csd

FS = 1111.111
JS = (0.055, 0.085)          # rotor inertia bracket
BANDS = [(0.3, 0.7), (0.7, 1.5), (1.5, 3.0), (3, 6), (6, 12), (12, 25), (25, 50)]


def gm(f, K, tau=0.48):
    return K / np.sqrt(1 + (2 * np.pi * f * tau) ** 2)


def bandstats(fn, t0, t1, Ku):
    d = G.load_csv(fn)
    m = (d["t"] >= t0) & (d["t"] <= t1)
    N = d["N"][m] - np.mean(d["N"][m]); U = d["U"][m] - np.mean(d["U"][m])
    nps = int(min(4 * FS, (m.sum() // 2) - 1)); nps -= nps % 2
    f, Snn = welch(N, FS, nps); _, Suu = welch(U, FS, nps)
    df = f[1] - f[0]
    out = []
    for lo, hi in BANDS:
        s = (f >= lo) & (f <= hi)
        out.append((0.5 * (lo + hi),
                    np.sqrt(np.sum(Snn[s]) * df),
                    np.sqrt(np.sum(gm(f[s], Ku) ** 2 * Suu[s]) * df)))
    return out


def main():
    fig = plt.figure(figsize=(12.2, 8.6))
    gs = fig.add_gridspec(2, 2, height_ratios=[1, 1.05], hspace=0.42, wspace=0.26)

    # ---------------- A: the latched plateau that jumps back
    ax = fig.add_subplot(gs[0, :])
    d = G.load_csv("logs/an_2day/a3_1128_1609/dyn.csv")
    m = (d["t"] >= 440) & (d["t"] <= 445)
    t = d["t"][m] - 440; N = d["N"][m]; U = d["U"][m]
    ax.plot(t, N, lw=1.0, color="C0", label="headspeed (log, 100 Hz LPF)")
    ax.set_xlabel("time (s)"); ax.set_ylabel("rpm", color="C0")
    ax.grid(alpha=.3)
    ax2 = ax.twinx()
    ax2.plot(t, U, lw=0.8, color="C3", alpha=.7, label="governor throttle")
    ax2.set_ylabel("throttle (permille)", color="C3")
    ax.set_title("A  1800 rpm hover: the reading sits ~65 rpm low for 1 s, then steps back in ~4 ms\n"
                 "no throttle step, no collective step, no torque to pay for it", fontsize=9.5, loc="left")
    i = int(np.argmax(np.abs(np.diff(N))))
    ax.annotate("", xy=(t[i + 1], N[i + 1]), xytext=(t[i], N[i]),
                arrowprops=dict(arrowstyle="->", lw=1.6, color="k"))
    ax.text(t[i] + 0.05, min(N[i], N[i + 1]) - 12,
            f"{abs(N[i+1]-N[i]):.0f} rpm in 1 sample\n= {abs(N[i+1]-N[i])*FS:,.0f} rpm/s",
            fontsize=8)
    ax.legend(loc="upper left", fontsize=8, framealpha=.9)
    ax2.legend(loc="upper right", fontsize=8, framealpha=.9)

    # ---------------- B: band-wise, what the throttle could do
    axb = fig.add_subplot(gs[1, 0])
    st = bandstats("logs/an_2day/a2_1128_1506/dyn.csv", 374, 377, 2.32)
    fc = [s[0] for s in st]; nr = [s[1] for s in st]; gu = [s[2] for s in st]
    w = 0.38
    axb.bar(np.arange(len(fc)) - w / 2, nr, w, color="C0", label="measured jitter")
    axb.bar(np.arange(len(fc)) + w / 2, gu, w, color="C3", label="throttle could explain")
    axb.set_xticks(range(len(fc)))
    axb.set_xticklabels([f"{a:g}–{b:g}" for a, b in BANDS], rotation=45, ha="right", fontsize=7.5)
    axb.set_ylabel("rpm rms"); axb.grid(alpha=.3, axis="y")
    axb.set_title("B  1800 rpm: the jitter lives at 0.7–3 Hz,\nwhere the throttle explains 6–20 % of it",
                  fontsize=9.5, loc="left")
    axb.legend(fontsize=8, framealpha=.9)

    # ---------------- C: Q(f), how many times too big the throttle would have to be
    axc = fig.add_subplot(gs[1, 1])
    for fn, t0, t1, Ku, lb in [("logs/an_2day/a2_1128_1506/dyn.csv", 374, 377, 2.32, "a2 1800"),
                               ("logs/an_2day/a4_1128_1652/dyn.csv", 301, 304, 2.32, "a4 2150")]:
        d = G.load_csv(fn); m = (d["t"] >= t0) & (d["t"] <= t1)
        N = d["N"][m] - np.mean(d["N"][m]); U = d["U"][m] - np.mean(d["U"][m])
        nps = int(min(4 * FS, (m.sum() // 2) - 1)); nps -= nps % 2
        f, Snn = welch(N, FS, nps); _, Suu = welch(U, FS, nps)
        q = np.sqrt(Snn / np.maximum(gm(f, Ku) ** 2 * Suu, 1e-18))
        s = (f > 0.5) & (f < 40)
        axc.semilogy(f[s], q[s], lw=1.2, label=lb)
    axc.axhline(1, color="k", lw=.8, ls="--")
    axc.set_xlabel("frequency (Hz)"); axc.set_ylabel("Q = N / (G·U)")
    axc.grid(alpha=.3, which="both")
    axc.set_title("C  Q>1 means the throttle would have to be Q times bigger\nto move the rotor that much",
                  fontsize=9.5, loc="left")
    axc.legend(fontsize=8, framealpha=.9)

    plt.savefig("logs/an_hover/proof.png", dpi=140, bbox_inches="tight")
    print("saved logs/an_hover/proof.png")


if __name__ == "__main__":
    main()
