"""Two-day governor comparison: one table, five flights.

Everything here is measured from the log.  Nothing is taken from the config
file, because -- as the header check showed -- the govPID line and the gains
that actually ran do not always agree.
"""
import sys, json, os
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gov_optimize as G

FLIGHTS = [
    # label, csv, govPID as printed in the header (p,i,d,f,gain)
    ("1128 14:34", "logs/an_2day/a1_1128_1434/dyn.csv", (10, 25, 0, 20, 26)),
    ("1128 15:06", "logs/an_2day/a2_1128_1506/dyn.csv", (10, 23, 0, 30, 34)),
    ("1128 16:09", "logs/an_2day/a3_1128_1609/dyn.csv", (10, 23, 0, 30, 34)),
    ("1128 16:52", "logs/an_2day/a4_1128_1652/dyn.csv", (10, 20, 0, 20, 23)),
    ("1130 08:07", "logs/an_1130/opt/dyn.csv",           (10, 20, 0, 20, 23)),
]

KU_HINT = {1800: 2.556, 2150: 2.32}   # measured secants, used when a flight
                                      # holds only one plateau


def measure_ki(d, seg, target):
    """ki from 1 s integrator windows, driven by the FILTERED error.

    gov.C = K*Ki*newError*dt and newError uses gov.currentHeadSpeed, which is
    the rpm-filter output -- not the raw headspeed in the log.  Using the raw
    error costs about a quarter of the slope (0.35 instead of 0.49 on the
    1128 14:34 flight).
    """
    t, N, tg, I = d["t"], d["N"], d["tg"], d["I"]
    e = tg - G.pt2(N, 15)
    w = int(1.0 * d["fs"])
    idx = np.where(seg)[0]
    idx = idx[(idx > w) & (idx < len(t) - 1)]
    if len(idx) > 40000:
        idx = idx[::7]
    dI, se = [], []
    for k in idx:
        sl = slice(k - w, k)
        if not seg[sl].all():
            continue
        dI.append(I[k] - I[k - w])
        se.append(e[sl].sum() / d["fs"])
    dI, se = np.array(dI), np.array(se)
    ok = np.abs(se) > 3.0
    if ok.sum() < 50:
        return float("nan"), float("nan"), int(ok.sum())
    k, _ = np.polyfit(se[ok], dI[ok], 1)
    r = float(np.corrcoef(se[ok], dI[ok])[0, 1])
    return float(k), r, int(ok.sum())


def fit_ff(d, seg):
    """F = a|coll|^2 + b|cyc| + c|yaw| through the firmware's two-stage PT1.

    Restricted to governed level stretches: the spin-up and the descent have a
    different collective->load relation and wreck the fit (R2 0.75 vs 0.998).
    """
    m = seg & (d["N"] > 0.8 * np.median(d["N"][seg]))
    Fm = d["F"][m]
    best = None
    for fc in (5, 6, 7, 8, 9, 10, 12, 15, 20):
        A = np.column_stack([G.pt2(d["th"] ** 2, fc)[m],
                             G.pt2(d["cyc"], fc)[m],
                             G.pt2(d["yaw"], fc)[m]])
        c, *_ = np.linalg.lstsq(A, Fm, rcond=None)
        r = Fm - A @ c
        r2 = 1 - r.var() / Fm.var()
        if best is None or r2 > best["r2"]:
            best = dict(fc=fc, a=float(c[0]), b=float(c[1]), c=float(c[2]),
                        r2=float(r2), resid=float(r.std()))
    return best


def one(lab, fn, cfg):
    d = G.load_csv(fn)
    t, N, tg = d["t"], d["N"], d["tg"]
    target = G.target_of(d)
    seg = (np.abs(tg - target) < 40) & (N > 0.6 * target) & (t > 5)
    if seg.sum() < 20000:
        seg = (np.abs(tg - target) < 40) & (N > 0.6 * target)

    g = G.ctrl_gains(d)
    ki, ki_r, ki_n = measure_ki(d, seg, target)

    pts = G.steady_points(d)
    pg = G.plant_gain(pts, target)
    if pg is None:
        K_u = KU_HINT.get(int(target), 2.4)
        ku_src = "hint"
    else:
        K_u = pg["K"]
        ku_src = "secant"

    er = tg - G.gs(N, 30)
    tau = G.decay_tau(d, seg, er, d["th"])
    tau_cl = float(np.median(tau)) if len(tau) else float("nan")
    L = g["kp"] * K_u
    tau_p = tau_cl * (1 + L) if np.isfinite(tau_cl) else float("nan")

    ev = G.events(d, seg)
    dr = np.array([e["droop"] for e in ev]) if ev else np.array([0.0])
    ov = np.array([e["over"] for e in ev]) if ev else np.array([0.0])
    vs = np.array([e["Vsag"] for e in ev]) if ev else np.array([0.0])
    sl = np.array([e["slew"] for e in ev]) if ev else np.array([0.0])
    ok = np.isfinite(vs)
    r_vs = float(np.corrcoef(vs[ok], dr[ok])[0, 1]) if ok.sum() > 20 else float("nan")
    r_sl = float(np.corrcoef(sl, dr)[0, 1]) if len(sl) > 20 else float("nan")

    ff = fit_ff(d, seg)

    # effective gain x p_gain, assuming fullHeadSpeed == the flown target
    eq_gp = g["kp"] * target
    return dict(label=lab, file=os.path.basename(fn), cfg=cfg, dur=float(t[-1]),
                target=target, n_seg=int(seg.sum()),
                kp=g["kp"], kp_sd=g["kp_sd"], kp_r=g["kp_r"],
                ki=ki, ki_r=ki_r, ki_n=ki_n, vc=g["vc_on"],
                K_u=float(K_u), ku_src=ku_src, points=[list(p) for p in pts],
                tau_cl=tau_cl, tau_n=int(len(tau)), L=float(L), tau_p=float(tau_p),
                n_ev=len(ev),
                droop=[float(np.median(dr)), float(np.percentile(dr, 90)),
                       float(np.percentile(dr, 99)), float(dr.max())],
                over=[float(np.median(ov)), float(np.percentile(ov, 90)),
                      float(np.percentile(ov, 99)), float(ov.max())],
                r_vs=r_vs, r_sl=r_sl, ff=ff,
                eq_gain_p=float(eq_gp),
                nom_gain_p=float(cfg[4] * cfg[0]),
                ratio=float(eq_gp / (cfg[4] * cfg[0])) if cfg[4] * cfg[0] else float("nan"))


def main():
    out = []
    for lab, fn, cfg in FLIGHTS:
        if not os.path.exists(fn):
            print("!! missing %s" % fn)
            continue
        r = one(lab, fn, cfg)
        out.append(r)
        print("%-10s tgt %4.0f  kp %.4f(+-%.4f)  ki %.3f(r%.2f)  Ku %.2f%s  "
              "tau_cl %.3f(n%d)  L %.2f  droop p50 %2.0f max %3.0f  "
              "over p50 %2.0f max %3.0f  ev %3d  r_vs %+.2f" %
              (r["label"], r["target"], r["kp"], r["kp_sd"], r["ki"], r["ki_r"],
               r["K_u"], "" if r["ku_src"] == "secant" else "?", r["tau_cl"],
               r["tau_n"], r["L"], r["droop"][0], r["droop"][3],
               r["over"][0], r["over"][3], r["n_ev"], r["r_vs"]))
        print("           pts %s" % [("%.0f/%.0f/%.0f" % (p[1], p[2], p[3])) for p in r["points"]])
        print("           ff: fc %2d Hz  a %5.1f  R2 %.4f  |  eq gain*p %.0f vs "
              "nominal %.0f -> ratio %.2f" %
              (r["ff"]["fc"], r["ff"]["a"], r["ff"]["r2"],
               r["eq_gain_p"], r["nom_gain_p"], r["ratio"]))
        sys.stdout.flush()

    dst = "logs/an_2day/two_day.json"
    json.dump(out, open(dst, "w"), indent=1,
              default=lambda o: o.item() if hasattr(o, "item") else str(o))
    print("\nwrote %s" % dst)


if __name__ == "__main__":
    main()
