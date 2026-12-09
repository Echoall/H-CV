"""A-1' vs A-2 (ruler registration) on the 2026-12-09 real training clips."""
import sys, json, numpy as np, cv2
from pathlib import Path
D = Path(__file__).resolve().parents[2] / 'reports/data/A2-real-20261209/original'  # needs the LFS files
ROOT = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(ROOT), str(ROOT / 'tools/detector_bench')]
from detectors.hybrid import make as make_hybrid
M = json.load(open(D / 'manifest.json'))['segments']
def load(s): return np.load(D / s / 'track-frames.npz')['frames']
CTX = dict(px_per_mm=4.1, ball_diameter_mm=10.0, band=(0, 56))
BAND_H = 56
XS = np.arange(640, dtype=np.float32)

def ruler_line(f):
    cols, rows = [], []
    for a in range(0, 640, 64):
        rm = f[110:187, a:a + 64].astype(np.float32).mean(axis=1)
        rm = np.convolve(rm, np.ones(7) / 7, 'same')
        cols.append(a + 32); rows.append(110 + int(np.argmax(rm)))
    cols, rows = np.array(cols, float), np.array(rows, float)
    k, c = np.polyfit(cols, rows, 1)
    for _ in range(2):                       # drop chunks far from the line (hand, glare)
        r = np.abs(rows - (k * cols + c)); keep = r < max(3, np.median(r) * 3)
        k, c = np.polyfit(cols[keep], rows[keep], 1)
    return k, c

def sample_rows(f, k, c, off, h):
    """Straightened band: rows (k*x+c+off .. +h) for every column x."""
    ys = (k * XS + c + off)[None, :] + np.arange(h, dtype=np.float32)[:, None]
    return cv2.remap(f, np.broadcast_to(XS, ys.shape).astype(np.float32), ys.astype(np.float32), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)

def ruler_profile(f, k, c):
    p = sample_rows(f, k, c, -5, 11).astype(np.float32).mean(axis=0)
    return p - np.convolve(p, np.ones(31) / 31, 'same')

def register(p, ref, prev=None):
    """Find x_frame = s * x_ref + t maximising NCC (coarse-to-fine)."""
    def ncc(s, t):
        xr = (XS - t) / s; valid = (xr >= 20) & (xr <= 619)
        if valid.sum() < 300: return -1
        a = p[valid]; b = np.interp(xr[valid], XS, ref)
        a = a - a.mean(); b = b - b.mean()
        return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
    best = (-2, 1, 0)
    ss = np.arange(0.92, 1.081, 0.01); ts = np.arange(-60, 61, 3)
    for s in ss:
        for t in ts:
            v = ncc(s, t)
            if v > best[0]: best = (v, s, t)
    v, s, t = best
    for step_s, step_t in ((0.004, 1.0), (0.001, 0.25)):
        for s2 in np.arange(s - 3 * step_s, s + 3.1 * step_s, step_s):
            for t2 in np.arange(t - 3 * step_t, t + 3.1 * step_t, step_t):
                v2 = ncc(s2, t2)
                if v2 > best[0]: best = (v2, s2, t2)
        v, s, t = best
    return s, t, v

class Cal:
    def __init__(self):
        e0 = load('E0'); f0 = np.median(e0, 0).astype(np.uint8)
        self.k, self.c = ruler_line(f0)
        self.ref = ruler_profile(f0, self.k, self.c)
        # groove band: search rows above the ruler for the band with the ball (from C0)
        self.band_off = None
        c0 = np.median(load('C0'), 0).astype(np.uint8)
        best = None
        for off in range(-110, -BAND_H + 2, 2):
            b = sample_rows(c0, self.k, self.c, off, BAND_H)
            h = make_hybrid(dict(CTX)); ok, x = h.detect(b)
            if ok:
                e = np.abs(np.diff(b.astype(np.int16), axis=1)).mean()
                if best is None or e > best[0]: best = (e, off)
        self.band_off = best[1]
        self.fixed_top = int(round(self.k * 320 + self.c + self.band_off))   # A-1': fixed rows

def a1_x(f, cal, h):
    return h.detect(f[cal.fixed_top:cal.fixed_top + BAND_H])

def a2_x(f, cal, h, st):
    k, c = ruler_line(f)
    s, t, v = register(ruler_profile(f, k, c), cal.ref, st.get('prev'))
    st['prev'] = (s, t)
    ok, x = h.detect(sample_rows(f, k, c, cal.band_off, BAND_H))
    if not ok: return False, 0.0, (s, t, v)
    return True, (x - t) / s, (s, t, v)          # x in calibration-frame pixels

def run(seg, method, cal, every=1):
    fr = load(seg)[::every]; h = make_hybrid(dict(CTX)); st = {}; out = []
    for f in fr:
        if method == 'A1': ok, x = a1_x(f, cal, h); g = None
        else: ok, x, g = a2_x(f, cal, h, st)
        out.append((x if ok else None, g))
    return out

def register_local(p, ref, win=96, search=45):
    """Shift per window (NCC), robust line fit x_frame = s*x_ref + t."""
    centers, shifts, quals = [], [], []
    for cx in range(70, 571, 50):
        a0, a1 = cx - win // 2, cx + win // 2
        r = ref[a0:a1]; r = r - r.mean(); nr = np.linalg.norm(r) + 1e-9
        best = (-2, 0)
        for d in range(-search, search + 1):
            b0, b1 = a0 + d, a1 + d
            if b0 < 0 or b1 > 640: continue
            q = p[b0:b1]; q = q - q.mean()
            v = float(r @ q / (nr * (np.linalg.norm(q) + 1e-9)))
            if v > best[0]: best = (v, d)
        v, d = best
        if 0 < d + search < 2 * search and v > 0.5:      # parabolic sub-pixel
            def nc(dd):
                q = p[a0 + dd:a1 + dd]; q = q - q.mean(); return float(r @ q / (nr * (np.linalg.norm(q) + 1e-9)))
            y0, y1, y2 = nc(d - 1), v, nc(d + 1); den = y0 - 2 * y1 + y2
            d = d + (0.5 * (y0 - y2) / den if den else 0)
        centers.append(cx); shifts.append(d); quals.append(v)
    c, s_, q = np.array(centers, float), np.array(shifts, float), np.array(quals)
    keep = q > 0.6
    if keep.sum() < 4: return None
    xf = c + s_
    for _ in range(3):
        A = np.column_stack([c[keep], np.ones(keep.sum())]); sol, *_ = np.linalg.lstsq(A, xf[keep], rcond=None)
        res = np.abs(c * sol[0] + sol[1] - xf)
        nk = keep & (res < max(1.5, 3 * np.median(res[keep])))
        if nk.sum() < 4 or (nk == keep).all(): break
        keep = nk
    return float(sol[0]), float(sol[1]), int(keep.sum()), float(np.median(q[keep]))

def a2l_x(f, cal, h, st):
    k, c = ruler_line(f)
    reg = register_local(ruler_profile(f, k, c), cal.ref)
    ok, x = h.detect(sample_rows(f, k, c, cal.band_off, BAND_H))
    if reg is None: return False, 0.0, None
    s, t, n, q = reg
    st['hist'] = (st.get('hist', []) + [(s, t)])[-5:]
    s, t = np.median(np.array(st['hist']), axis=0)
    if not ok: return False, 0.0, (s, t, n, q)
    return True, (x - t) / s, (s, t, n, q)
