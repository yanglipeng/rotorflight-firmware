#!/usr/bin/env python3
"""Stage 5: gain scan under explicit constraints, from the identified model."""
import json
import sys
import numpy as np
sys.path.insert(0, "logtools")
from gov_stage3 import sens, C_of, P_of, band_rms, KOBJ, TAU, TDELAY

d = np.load("logs/an_1130/gov_scan.npz")
f = d["f"]
Sd = d["Sd"].copy()
# The 0.1-0.3 Hz bins are poorly resolved by the 15 s Welch window; freeze the
# disturbance there at the first well-resolved value so the scan cannot chase
# an artefact.
i03 = np.searchsorted(f, 0.30)
Sd[:i03] = Sd[i03]
BANDS = [(0.3, 0.6), (0.6, 1.0), (1.0, 3.0), (3.0, 10.0), (10.0, 60.0)]

def evaluate(kp, ki, Sdd=Sd):
    S, L = sens(f, kp, ki)
    See = np.abs(S)**2*Sdd
    Suu = np.abs(C_of(f, kp, ki)*S)**2*Sdd
    r = [band_rms(f, See, lo, hi) for lo, hi in BANDS]
    u = [band_rms(f, Suu, lo, hi) for lo, hi in BANDS]
    mag = np.abs(L); ph = np.unwrap(np.angle(L))
    idx = np.where((mag[:-1] >= 1) & (mag[1:] < 1))[0]
    if len(idx):
        i = idx[0]; fcross = f[i]; pm = 180+np.degrees(ph[i])
    else:
        fcross = np.nan; pm = 180+np.degrees(ph[-1])
    jdx = np.where(np.diff(np.sign(np.degrees(ph)+180)) != 0)[0]
    gm = min([-20*np.log10(mag[j]+1e-12) for j in jdx], default=np.inf)
    # low frequency (0.1-0.3) extrapolated with the same Sdd level
    return dict(kp=kp, ki=ki, fcross=fcross, pm=pm, gm=gm,
                bands=r, ubands=u,
                rms_mid=np.sqrt(sum(x**2 for x in r[:3])),
                rms_hi=np.sqrt(sum(x**2 for x in r[3:])),
                rms_all=np.sqrt(sum(x**2 for x in r)),
                u_hi=np.sqrt(sum(x**2 for x in u[3:])),
                u_all=np.sqrt(sum(x**2 for x in u)))

if __name__ == "__main__":
    base = evaluate(0.1462, 0.3790)
    print(f"baseline: kp=0.1462 ki=0.3790  |L|dc-ish -> fcross={base['fcross']} "
          f"PM={base['pm']:.0f} GM={base['gm']:.1f}")
    print(f"  0.3-1Hz rms {base['rms_mid']:6.2f}  >3Hz {base['rms_hi']:6.2f}  "
          f"all {base['rms_all']:6.2f}  chatter>3Hz {base['u_hi']:5.2f}")
    print(f"\n{'kp':>6s} {'ki':>6s} {'xkp':>4s} {'xki':>4s} {'fc':>6s} {'PM':>5s} {'GM':>5s} "
          f"{'0.3-1':>7s} {'1-3':>6s} {'>3':>6s} {'sum':>7s} {'chatter':>8s}")
    rows = []
    for xkp in [1, 2, 3, 4, 5, 6, 8, 10, 12]:
        for xki in [1, 2, 3, 4, 5, 7]:
            kp, ki = 0.1462*xkp, 0.3790*xki
            e = evaluate(kp, ki)
            rows.append(e)
            print(f"{kp:6.3f} {ki:6.3f} {xkp:4d} {xki:4d} {e['fcross']:6.3f} {e['pm']:5.1f} "
                  f"{e['gm']:5.1f} {e['bands'][0]:7.2f} {e['bands'][2]:6.2f} {e['rms_hi']:6.2f} "
                  f"{e['rms_all']:7.2f} {e['u_hi']:8.2f}")
    json.dump([{k: (v if not isinstance(v, list) else v) for k, v in r.items()} for r in rows],
              open("logs/an_1130/gov_scan_result.json", "w"), indent=1)
