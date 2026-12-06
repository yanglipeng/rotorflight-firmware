import sys, os, json
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gov_optimize as G

OUT = "logs/an_2day"
D = json.load(open(os.path.join(OUT, "two_day.json")))

CSV = {
    "1128 14:34": "logs/an_2day/a1_1128_1434/dyn.csv",
    "1128 15:06": "logs/an_2day/a2_1128_1506/dyn.csv",
    "1128 16:09": "logs/an_2day/a3_1128_1609/dyn.csv",
    "1128 16:52": "logs/an_2day/a4_1128_1652/dyn.csv",
    "1130 08:07": "logs/an_1130/opt/dyn.csv",
}

BLUE, RED, GREY = "#2c7fb8", "#c0392b", "0.45"


def events_of(lab):
    d = G.load_csv(CSV[lab])
    tgt = G.target_of(d)
    seg = (np.abs(d["tg"] - tgt) < 40) & (d["N"] > 0.6 * tgt) & (d["t"] > 5)
    ev = G.events(d, seg)
    U = np.array([e["Umax"] for e in ev])
    dr = np.array([e["droop"] for e in ev])
    vs = np.array([e["Vsag"] for e in ev])
    sl = np.array([e["slew"] for e in ev])
    uq = float(np.median(d["U"][seg]))
    return dict(tgt=tgt, U=U, droop=dr, vs=vs, slew=sl, uq=uq,
                Umax=float(d["U"][seg].max()), Vmin=float(d["Vb"][seg].min()))


EV = {x["label"]: events_of(x["label"]) for x in D}
print("events loaded")

labs = [x["label"] for x in D]
tgts = [x["target"] for x in D]
c18 = BLUE
c21 = RED


def col(t):
    return c18 if t < 2000 else c21


# ---------------------------------------------------------------- figure 1
fig, (a0, a1) = plt.subplots(1, 2, figsize=(10.2, 4.0),
                             gridspec_kw=dict(width_ratios=[1.15, 1.0]))

x = np.arange(len(labs))
w = 0.2
for i, (key, lb, cc) in enumerate((("p50", "p50", "0.72"), ("p90", "p90", "0.52"),
                                   ("p99", "p99", "0.34"), ("max", "max", "0.12"))):
    if key == "p50":
        v = [r["droop"][0] for r in D]
    elif key == "p90":
        v = [r["droop"][1] for r in D]
    elif key == "p99":
        v = [r["droop"][2] for r in D]
    else:
        v = [r["droop"][3] for r in D]
    a0.bar(x + (i - 1.5) * w, v, w, color=cc, label=lb,
           edgecolor="white", lw=0.4)
a0.set_xticks(x)
a0.set_xticklabels([("%s\n%.0f rpm" % (l, t)) for l, t in zip(labs, tgts)], fontsize=7.5)
a0.set_ylabel("droop (rpm)")
a0.set_title("same governor gains, two headspeeds:\nthe tail of the droop doubles", fontsize=9.5)
a0.legend(fontsize=7.5, frameon=False, ncol=4, loc="upper left")
a0.grid(axis="y", alpha=0.25, lw=0.5)
a0.set_ylim(0, 195)
for i, r in enumerate(D):
    a0.text(i + 1.5 * w + 0.02, r["droop"][3] + 3, "%.0f" % r["droop"][3],
            fontsize=7, ha="center", color="0.2")

# throttle headroom
for i, r in enumerate(D):
    e = EV[r["label"]]
    a1.bar(i, 1000, 0.55, color="0.9", edgecolor="none")
    a1.bar(i, e["uq"], 0.55, color=col(r["target"]), alpha=0.85,
           edgecolor="white", lw=0.4)
    a1.plot([i - 0.30, i + 0.30], [e["Umax"]] * 2, color="0.15", lw=1.4)
    a1.text(i, e["uq"] * 0.42, "%.0f" % e["uq"], ha="center", fontsize=7.5,
            color="white", fontweight="bold")
    a1.text(i + 0.33, e["Umax"] + 10, "%.0f" % e["Umax"], ha="center", va="bottom",
            fontsize=7, color="0.12",
            bbox=dict(fc="white", ec="none", alpha=0.75, pad=0.9))
a1.axhline(1000, color=RED, lw=1.0, ls="--")
a1.text(-0.45, 944, "full throttle", ha="left", fontsize=7.5, color=RED,
        bbox=dict(fc="white", ec="none", alpha=0.8, pad=0.8))
a1.set_xticks(x)
a1.set_xticklabels([("%s\n%.0f rpm" % (l, t)) for l, t in zip(labs, tgts)], fontsize=7.5)
a1.set_ylabel("throttle (permille)")
a1.set_ylim(0, 1090)
a1.set_title("cruise throttle and the peak reached in a slam\n(the gap to 1000 is the headroom)",
             fontsize=9.5)
a1.grid(axis="y", alpha=0.25, lw=0.5)
fig.tight_layout()
fig.savefig(os.path.join(OUT, "speed.png"), dpi=145)
plt.close(fig)

# ---------------------------------------------------------------- figure 2
fig, (b0, b1) = plt.subplots(1, 2, figsize=(10.0, 4.0))

grp = {1800: ([], []), 2150: ([], [])}
for r in D:
    e = EV[r["label"]]
    m = np.isfinite(e["vs"])
    b0.scatter(e["vs"][m], e["droop"][m], s=11, alpha=0.45, lw=0,
               color=col(r["target"]))
    key = 1800 if r["target"] < 2000 else 2150
    grp[key][0].append(e["vs"][m])
    grp[key][1].append(e["droop"][m])
rs = {}
for key in (1800, 2150):
    xs = np.concatenate(grp[key][0]); ys = np.concatenate(grp[key][1])
    k, b = np.polyfit(xs, ys, 1)
    rs[key] = np.corrcoef(xs, ys)[0, 1]
    gx = np.linspace(xs.min(), xs.max(), 50)
    b0.plot(gx, k * gx + b, color=col(key), lw=1.8, alpha=0.95)
b0.set_xlabel("battery sag during the slam (V)")
b0.set_ylabel("droop (rpm)")
b0.grid(alpha=0.25, lw=0.5)
b0.set_title("droop vs the power drawn from the pack", fontsize=9.5)
from matplotlib.lines import Line2D
b0.legend(handles=[Line2D([], [], color=c18, lw=2,
                          label="1800 rpm   r = %+.2f" % rs[1800]),
                   Line2D([], [], color=c21, lw=2,
                          label="2150 rpm   r = %+.2f" % rs[2150])],
          fontsize=7.5, frameon=True, framealpha=0.9, edgecolor="none", loc="upper left")

for r in D:
    e = EV[r["label"]]
    b1.scatter(e["U"], e["droop"], s=11, alpha=0.5, lw=0, color=col(r["target"]))
b1.axvline(1000, color=RED, lw=1.0, ls="--")
b1.text(992, -62, "full\nthrottle", ha="right", va="bottom", fontsize=7.5, color=RED)
b1.set_xlabel("peak throttle reached during the slam (permille)")
b1.set_ylabel("droop (rpm)")
b1.grid(alpha=0.25, lw=0.5)
b1.set_title("at 2150 every slam starts 150 permille closer to the ceiling", fontsize=9.5)
fig.tight_layout()
fig.savefig(os.path.join(OUT, "droop.png"), dpi=145)
plt.close(fig)

# ---------------------------------------------------------------- figure 3
fig, (c0, c1) = plt.subplots(1, 2, figsize=(10.0, 3.8))

nom = [r["nom_gain_p"] for r in D]
meas = [r["ff"]["a"] / 0.05 for r in D]      # a = gain*f_gain*0.05
c0.plot([0, 1150], [0, 1150], color="0.7", lw=1.0, ls=":")
c0.plot(nom, nom, "o", color="0.4", ms=6, mfc="none", label="what govPID claims", mew=1.2)
c0.plot(nom, meas, "o", color=RED, ms=6, label="what actually ran")
for r, n_, m_ in zip(D, nom, meas):
    c0.annotate("", xy=(n_, m_), xytext=(n_, n_), arrowprops=dict(arrowstyle="-", color="0.6", lw=0.6))
c0.set_xlabel("gain x f_gain printed in the log header")
c0.set_ylabel("gain x f_gain measured from the F trace")
c0.set_title("the header does not describe the governor that flew", fontsize=9.5)
c0.legend(fontsize=7.5, frameon=True, framealpha=0.9, edgecolor="none", loc="lower right")
c0.grid(alpha=0.25, lw=0.5)
c0.set_xlim(0, 1150)
c0.set_ylim(0, 1150)

# kp is normalised by fullHeadSpeed, so the invariant quantity is kp*target;
# plotting kp itself just shows that 2150 divides by a bigger number.
for r in D:
    c1.scatter(r["kp"] * r["target"], r["ki"] * r["target"], s=48,
               color=col(r["target"]), zorder=3, alpha=0.85)
gx = np.array([r["kp"] * r["target"] for r in D])
gy = np.array([r["ki"] * r["target"] for r in D])
c1.axvline(gx.mean(), color="0.65", lw=0.9, ls=":")
c1.axhline(gy.mean(), color="0.65", lw=0.9, ls=":")
c1.text(gx.mean() + 4, gy.min() - 26, "mean %.0f" % gx.mean(), fontsize=7, color="0.4")
c1.text(gx.min() - 6, gy.mean() + 8, "mean %.0f" % gy.mean(), fontsize=7,
        color="0.4", ha="right")
c1.set_xlabel("kp x headspeed  =  gain x p_gain")
c1.set_ylabel("ki x headspeed  =  gain x i_gain x 10")
c1.set_xlim(290, 375)
c1.set_ylim(760, 910)
c1.set_title("the gains themselves are the same in all five flights", fontsize=9.5)
c1.grid(alpha=0.25, lw=0.5)
fig.tight_layout()
fig.savefig(os.path.join(OUT, "gain.png"), dpi=145)
plt.close(fig)

print("wrote speed.png droop.png gain.png")
