"""Check the two-level tracker inside the pickup driver, from real flight data.

debug_mode = FREQ_SENSOR was already active in the 12-03 logs, so the blackbox
carries the driver's own view of the signal:

  debug[0] filtered edge frequency   x1000 Hz
  debug[1] raw edge frequency        x1000 Hz
  debug[2] filtered period (ticks)
  debug[3] raw period (ticks)
  debug[4] leading-zero count (range)
  debug[5] prescaler bits
  debug[6] level separation          per-mille of level[0]
  debug[7] flip mode                 1 = dwell-weighted mean is reported

The question this answers: is the reported-speed step the level separation that
the tracker failed to average?
"""
import sys, os
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'logs'))
from bbdecode import split_logs

KEEP = ['time', 'headspeed', 'motor[0]', 'debug[0]', 'debug[1]', 'debug[6]', 'debug[7]']

def load(path, idx=0):
    logs = split_logs(path, keep=KEEP)
    f = logs[idx]['fields']
    t = f['time'].astype(float) / 1e6
    hs = f['headspeed'].astype(float)
    return t, hs, f

def hover_mask(hs, target, tol=0.045):
    return np.abs(hs - target) < target * tol

if __name__ == '__main__':
    for path in sys.argv[1:]:
        print(f'\n===== {os.path.basename(path)} =====')
        for i, lg in enumerate(split_logs(path, keep=KEEP)):
            t, hs, f = load(path, i)
            d6 = f['debug[6]'].astype(float)
            d7 = f['debug[7]'].astype(float)
            d0 = f['debug[0]'].astype(float) / 1000.0
            d1 = f['debug[1]'].astype(float) / 1000.0
            dur = t[-1] - t[0]
            print(f'  log {i}: {dur:.1f} s, {len(t)} frames, fs {len(t)/dur:.0f} Hz')
            nz = d6[d6 > 0]
            print(f'    debug[6] separation: nonzero {len(nz)/len(d6)*100:.1f}% of samples, '
                  f'p50 {np.percentile(nz,50) if len(nz) else 0:.1f} permille, '
                  f'p10 {np.percentile(nz,10) if len(nz) else 0:.1f}, '
                  f'p90 {np.percentile(nz,90) if len(nz) else 0:.1f}')
            print(f'    debug[7] flip active: {np.mean(d7 > 0)*100:.1f}% of samples, '
                  f'{int(np.sum(np.diff(d7) != 0))} transitions')
            # hover section
            for tgt in (1250, 1800, 2150):
                m = hover_mask(hs, tgt)
                if m.sum() < len(hs) * 0.02:
                    continue
                s6 = d6[m]; s7 = d7[m]
                print(f'    ~{tgt} rpm: {m.sum()/len(hs)*100:4.1f}% of flight, '
                      f'sep>0 {np.mean(s6 > 0)*100:5.1f}%, '
                      f'sep med {np.median(s6[s6 > 0]) if np.any(s6 > 0) else 0:5.1f} permille, '
                      f'flip {np.mean(s7 > 0)*100:5.1f}%')
