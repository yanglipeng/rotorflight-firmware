#!/usr/bin/env python3
"""Plot for the report: measured vs predicted governor error spectrum."""
import sys
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
sys.path.insert(0, "logtools")
import gov_stage7 as G
from gov_stage3 import band_rms

f = G.f
m = (f >= 0.1) & (f <= 30)
meas = G.See_meas
L0, _, _ = G.loop(f, G.KP0, G.KI0)
P3, _, _ = G.loop(f, G.KP0*3, G.KI0)
P4, _, _ = G.loop(f, G.KP0*4, G.KI0)
S3 = G.Sdd_true/np.abs(1+P3)**2
S4 = G.Sdd_true/np.abs(1+P4)**2

fig, ax = plt.subplots(2, 1, figsize=(9.5, 7.2), gridspec_kw=dict(height_ratios=[3, 2]))
a = ax[0]
a.loglog(f[m], meas[m], color="0.55", lw=2.2, label="measured (2026-11-30, 2150 rpm)")
a.loglog(f[m], S3[m], color="#c0392b", lw=1.6, label="predicted, gov_p_gain x3")
a.loglog(f[m], S4[m], color="#2471a3", lw=1.3, ls="--", label="predicted, gov_p_gain x4")
a.axvspan(0.6, 3.0, color="#f39c12", alpha=0.13)
a.text(1.34, 1.6, "0.6-3 Hz\nmain audible band", ha="center", va="bottom", fontsize=8.5, color="#a04000")
a.set_xlim(0.1, 30)
a.set_ylabel("headspeed error PSD  [rpm$^2$/Hz]")
a.set_title("Error spectrum: measured now, versus model prediction after the gain change", fontsize=10.5)
a.grid(True, which="both", alpha=0.25)
a.legend(fontsize=8, loc="lower left")

b = ax[1]
mag0 = np.abs(L0)
mag3 = np.abs(P3)
b.semilogx(f[m], mag0[m], color="0.45", lw=2.0, label="current  |L| (kp = 0.146)")
b.semilogx(f[m], mag3[m], color="#c0392b", lw=1.6, label="kp x3    |L| (kp = 0.439)")
b.axhline(1.0, color="k", lw=0.9, ls=":")
b.fill_between(f[m], 0.1, np.minimum(mag0[m], 1.0), color="0.45", alpha=0.12)
b.set_xlim(0.1, 30)
b.set_ylim(0.1, 8)
b.set_xlabel("frequency [Hz]")
b.set_ylabel("open-loop gain |L|")
b.set_title("Open-loop gain: below 1 from 0.2 Hz up today", fontsize=10)
b.grid(True, which="both", alpha=0.25)
b.legend(fontsize=8, loc="upper right")

fig.tight_layout()
fig.savefig("logs/an_1130/gov_spectrum.png", dpi=140, facecolor="white")
print("saved logs/an_1130/gov_spectrum.png")
