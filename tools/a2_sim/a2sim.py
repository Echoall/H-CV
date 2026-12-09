"""A-1 vs A-2 under synthetic geometry changes generated from real bracket footage."""
import io, json, sys, zipfile
from pathlib import Path
import numpy as np, cv2
ROOT = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(ROOT), str(ROOT / 'k230'), str(ROOT / 'tools/detector_bench')]
from data import CONTEXT
from detectors.hybrid import make as make_hybrid
from tools.analysis.m4_trial_calibration import generate
from k230.hcv.calibration import runtime_calibration
from k230.hcv.geometry import interpolate_lut

B = ROOT / 'reports/data/M2/bracket-20261208'
STRIP_TOP = 130            # archive strip = frame rows 130..220
A1_ROWS = (20, 68)         # production ROI rows 150..197 inside the strip
MARK_MM = np.array([-100, -50, 0, 50, 100.0])
CX, CY = 320.0, 180.0      # principal point (640x360 channel)
F_PX = 320 / np.tan(np.radians(55.6 / 2))   # from EXP-03 HFOV

def load_clips():
    rows = json.loads((B / 'manifest.json').read_text())
    out = []
    for r in rows:
        if r['placement'] == 'fixed' and r['light'] not in ('normal', 'diffuse'): continue
        if r['placement'] in ('anchor', 'independent', 'fixed', 'empty') and (r['position_mm'] is not None or r['placement'] == 'empty'):
            if r['placement'] == 'empty' and r['light'] not in ('normal', 'diffuse'): continue
            g = r['placement'] + ('-' + r['light'] if r['placement'] == 'fixed' else '')
            with zipfile.ZipFile(B / f'{g}.zip') as z:
                with np.load(io.BytesIO(z.read(r['session_dir'] + '/track-frames.npz'))) as a:
                    out.append((r['label'], r['placement'], r['position_mm'], a['frames'][::4].copy()))
    return out

# ---------------- geometry warp (tube moves, camera fixed) ----------------
def warp(strip, dx=0.0, dy=0.0, rot_deg=0.0, tilt_deg=0.0, H_mm=227.0, px_per_mm=2.68, pivot_px=306.0):
    """Return the strip as the fixed camera would see it after the tube moved.
    tilt: rod rotates about its pivot in the vertical plane; ends move toward/away from the camera."""
    h, w = strip.shape
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    Y = ys + STRIP_TOP
    # inverse mapping: for each output pixel find the source pixel
    # 1) undo translation / in-plane rotation (about principal point)
    a = np.radians(rot_deg)
    xo = xs - dx - CX; yo = Y - dy - CY
    xr = np.cos(a) * xo + np.sin(a) * yo + CX
    yr = -np.sin(a) * xo + np.cos(a) * yo + CY
    # 2) undo tilt: output x corresponds to along-rod s with x = cx + f*(Xp + s cos)/(H - s sin)
    if tilt_deg:
        t = np.radians(tilt_deg)
        Xp = (pivot_px - CX) * H_mm / F_PX
        Xo = (xr - CX) / F_PX                    # = (Xp + s c)/(H - s s_)
        s = (Xo * H_mm - Xp) / (np.cos(t) + Xo * np.sin(t))
        z = s * np.sin(t)
        x_src = CX + F_PX * (Xp + s) / H_mm      # where that rod point was at tilt 0
        y_src = CY + (yr - CY) * (H_mm - z) / H_mm
    else:
        x_src, y_src = xr, yr
    return cv2.remap(strip, x_src.astype(np.float32), (y_src - STRIP_TOP).astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

# ---------------- shared pieces ----------------
CONFIG, LUT = generate()
LX, LM = runtime_calibration(LUT, CONFIG)[:2]
def lut_mm(x): return float(interpolate_lut(x, LX, LM))

def ruler_row(strip):
    rm = strip[40:91].astype(np.float32).mean(axis=1)
    return 40 + int(np.argmax(np.convolve(rm, np.ones(5) / 5, 'same')))

def marks(strip, yr, prev=None):
    band = strip[max(0, yr - 7):yr + 8].astype(np.float32).mean(axis=0)
    p = band - np.convolve(band, np.ones(41) / 41, 'same')
    out, ok = [], True
    guess = prev if prev is not None else np.array([36.7, 171.6, 306.0, 439.6, 570.9])
    for g in guess:
        lo, hi = int(max(1, g - 25)), int(min(638, g + 26))
        if hi - lo < 5: ok = False; out.append(g); continue
        i = lo + int(np.argmin(p[lo:hi]))
        a_, b_, c_ = p[i - 1], p[i], p[i + 1]; den = a_ - 2 * b_ + c_
        out.append(i + (0.5 * (a_ - c_) / den if den else 0)); ok &= (p[i] < -3)
    out = np.array(out)
    sp = np.diff(out)
    ok &= bool(np.all(sp > 100) and np.all(sp < 175))
    return out, ok

class A1:
    name = 'A-1'
    def __init__(self): self.h = make_hybrid(dict(CONTEXT['bracket']))
    def step(self, strip):
        ok, x = self.h.detect(strip[A1_ROWS[0]:A1_ROWS[1]])
        return (lut_mm(x) if ok else None), True

class A2:
    """Dynamic geometry: band follows the ruler row; x is measured against the ruler's 5 cm marks;
    the ball-mode correction learned at calibration is applied in mark coordinates."""
    name = 'A-2'
    def __init__(self, cal):
        self.h = make_hybrid(dict(CONTEXT['bracket'])); self.cal = cal; self.prev = None
    def step(self, strip):
        yr = ruler_row(strip)
        m, ok = marks(strip, yr, self.prev)
        if ok: self.prev = m
        top = yr - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        if not (found and ok): return None, ok
        u = float(np.interp(x, m, MARK_MM))                 # ruler-mark millimetres
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

def calibrate_a2(clips):
    """At the calibration geometry: band offset from the ruler row; correction = LUT mm - mark mm."""
    ref = next(f for l, p, mm, f in clips if l == 'empty-diffuse')[0]
    yr = ruler_row(ref); band_off = yr - A1_ROWS[0]
    us, cs = [], []
    for l, p, mm, frames in clips:
        if p != 'anchor': continue
        h = make_hybrid(dict(CONTEXT['bracket'])); xs = []
        for f in frames:
            ok, x = h.detect(f[A1_ROWS[0]:A1_ROWS[1]])
            if ok: xs.append(x)
        x = float(np.mean(xs)); m, _ = marks(np.median(frames, 0).astype(np.uint8), ruler_row(frames[0]))
        u = float(np.interp(x, m, MARK_MM)); us.append(u); cs.append(lut_mm(x) - u)
    o = np.argsort(us)
    m0, _ = marks(ref, ruler_row(ref))
    return dict(band_off=band_off, u=np.array(us)[o], corr=np.array(cs)[o], ruler_prof=ruler_profile(ref), marks=m0)

# ---------------- A-2 v2: local marks, line fit, deskew ----------------
def local_ruler_row(strip, x0, half=45):
    a, b = int(max(0, x0 - half)), int(min(strip.shape[1], x0 + half))
    rm = strip[40:91, a:b].astype(np.float32).mean(axis=1)
    return 40 + int(np.argmax(np.convolve(rm, np.ones(5) / 5, 'same')))

def marks2(strip, prev=None):
    guess = prev if prev is not None else np.array([36.7, 171.6, 306.0, 439.6, 570.9])
    out, rows, good = [], [], 0
    for g in guess:
        yr = local_ruler_row(strip, g)
        band = strip[max(0, yr - 6):yr + 7].astype(np.float32).mean(axis=0)
        p = band - np.convolve(band, np.ones(41) / 41, 'same')
        lo, hi = int(max(1, g - 25)), int(min(638, g + 26))
        if hi - lo < 5:
            out.append(np.nan); rows.append(yr); continue
        i = lo + int(np.argmin(p[lo:hi])); a_, b_, c_ = p[i - 1], p[i], p[i + 1]; den = a_ - 2 * b_ + c_
        x = i + (0.5 * (a_ - c_) / den if den else 0)
        if p[i] < -2.5: out.append(x); good += 1
        else: out.append(np.nan)
        rows.append(yr)
    out = np.array(out); rows = np.array(rows, float)
    ok = good >= 4
    if ok:   # fill one missing mark from neighbours (spacing ~ constant)
        idx = np.arange(5); v = ~np.isnan(out)
        out = np.interp(idx, idx[v], out[v]) if v.sum() < 5 else out
        sp = np.diff(out); ok = bool(np.all(sp > 100) and np.all(sp < 175))
    return out, rows, ok

class A2v2:
    name = 'A-2'
    def __init__(self, cal):
        self.h = make_hybrid(dict(CONTEXT['bracket'])); self.cal = cal; self.prev = None
    def step(self, strip):
        m, rows, ok = marks2(strip, self.prev)
        if not ok: return None, False
        self.prev = m
        k, c = np.polyfit(m, rows, 1)                     # ruler line row = k*x + c
        ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:                                # deskew about the strip centre (PC experiment)
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        yr = int(round(k * 320 + c))
        top = yr - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        if not found: return None, True
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

class A2v3(A2v2):
    """v2 + mark occlusion handling: marks near the ball keep their last value; jumps > 3 px rejected
    (a slow drift still follows through the other marks via the spacing model)."""
    def __init__(self, cal):
        super().__init__(cal); self.last_x = None
    def step(self, strip):
        raw, rows, ok = marks2(strip, self.prev)
        if not ok and self.prev is None: return None, False
        if self.prev is not None:
            m = self.prev.copy()
            near = np.abs(m - self.last_x) < 40 if self.last_x is not None else np.zeros(5, bool)
            delta = raw - self.prev
            good = (~near) & np.isfinite(raw) & (np.abs(delta - np.median(delta[~near])) < 3)
            if good.sum() >= 3:
                shift = np.median(delta[good])                     # common motion of the tube
                m = np.where(good, raw, self.prev + shift)          # occluded marks follow the others
            ok = True
        else:
            m = raw
        self.prev = m
        k, c = np.polyfit(m, rows, 1); ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        top = int(round(k * 320 + c)) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        if not found: return None, True
        self.last_x = x
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

class A2v4(A2v2):
    """Per frame, stateless: marks near the detected ball are re-derived from a smooth fit of the others."""
    def step(self, strip):
        raw, rows, ok = marks2(strip, None)
        fin = np.isfinite(raw)
        if fin.sum() < 3: return None, False
        idx = np.arange(5)
        k, c = np.polyfit(raw[fin], rows[fin], 1); ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        top = int(round(k * 320 + c)) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        good = fin & ((np.abs(raw - x) > 40) if found else True)
        if good.sum() < 3: return None, False
        deg = 2 if good.sum() >= 4 else 1
        coef = np.polyfit(idx[good], raw[good], deg)
        res = np.abs(np.polyval(coef, idx[good]) - raw[good])
        if res.max() > 2.0 and good.sum() >= 4:            # drop the worst outlier once
            g2 = good.copy(); g2[np.where(good)[0][np.argmax(res)]] = False
            coef = np.polyfit(idx[g2], raw[g2], 1 if g2.sum() < 4 else 2); good = g2
        m = np.where(good, raw, np.polyval(coef, idx))
        sp = np.diff(m)
        if not (np.all(sp > 100) and np.all(sp < 175)): return None, False
        if not found: return None, True
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

def ruler_profile(strip):
    yr = ruler_row(strip)
    band = strip[max(0, yr - 6):yr + 7].astype(np.float32).mean(axis=0)
    return band - np.convolve(band, np.ones(41) / 41, 'same')

class A2v5(A2v4):
    """v4 + global ruler alignment: shift guess from cross-correlating the whole ruler profile."""
    def __init__(self, cal):
        super().__init__(cal)
        self.ref_prof = cal['ruler_prof']; self.ref_marks = cal['marks']
    def step(self, strip):
        p = ruler_profile(strip)
        best, bs = None, 0
        for s in range(-45, 46):
            a = p[max(0, s):640 + min(0, s)]; b = self.ref_prof[max(0, -s):640 - max(0, s)]
            v = float(np.dot(a - a.mean(), b - b.mean()) / (np.linalg.norm(a - a.mean()) * np.linalg.norm(b - b.mean()) + 1e-9))
            if best is None or v > best: best, bs = v, s
        guess = self.ref_marks + bs
        raw, rows, ok = marks2(strip, guess)
        return self._finish(strip, raw, rows)
    def _finish(self, strip, raw, rows):
        fin = np.isfinite(raw)
        if fin.sum() < 3: return None, False
        idx = np.arange(5)
        k, c = np.polyfit(raw[fin], rows[fin], 1); ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        top = int(round(k * 320 + c)) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        good = fin & ((np.abs(raw - x) > 40) if found else True)
        if good.sum() < 3: return None, False
        coef = np.polyfit(idx[good], raw[good], 2 if good.sum() >= 4 else 1)
        res = np.abs(np.polyval(coef, idx[good]) - raw[good])
        if res.max() > 2.0 and good.sum() >= 4:
            g2 = good.copy(); g2[np.where(good)[0][np.argmax(res)]] = False
            coef = np.polyfit(idx[g2], raw[g2], 2 if g2.sum() >= 4 else 1); good = g2
        m = np.where(good, raw, np.polyval(coef, idx))
        sp = np.diff(m)
        if not (np.all(sp > 100) and np.all(sp < 175)): return None, False
        if not found: return None, True
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

class A2v6(A2v5):
    """v5 + temporal median (last 5 frames) of the fitted marks: a tube cannot jump between frames."""
    def __init__(self, cal):
        super().__init__(cal); self.hist = []
    def _finish(self, strip, raw, rows):
        fin = np.isfinite(raw)
        if fin.sum() < 3: return None, False
        idx = np.arange(5)
        k, c = np.polyfit(raw[fin], rows[fin], 1); ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        top = int(round(k * 320 + c)) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        good = fin & ((np.abs(raw - x) > 40) if found else True)
        if good.sum() >= 3:
            coef = np.polyfit(idx[good], raw[good], 2 if good.sum() >= 4 else 1)
            res = np.abs(np.polyval(coef, idx[good]) - raw[good])
            if res.max() > 2.0 and good.sum() >= 4:
                g2 = good.copy(); g2[np.where(good)[0][np.argmax(res)]] = False
                coef = np.polyfit(idx[g2], raw[g2], 2 if g2.sum() >= 4 else 1); good = g2
            mf = np.where(good, raw, np.polyval(coef, idx))
            sp = np.diff(mf)
            if np.all(sp > 100) and np.all(sp < 175):
                self.hist = (self.hist + [mf])[-5:]
        if not self.hist: return None, False
        m = np.median(np.array(self.hist), axis=0)
        if not found: return None, True
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

def fit_proj(u, x):
    """1-D projective map x = (a u + b) / (c u + 1), least squares on the linearised form."""
    A = np.column_stack([u, np.ones_like(u), -u * x]); sol, *_ = np.linalg.lstsq(A, x, rcond=None)
    a, b, c = sol
    return lambda uu: (a * uu + b) / (c * uu + 1)

class A2v7(A2v6):
    """v6 with occluded marks filled from a 1-D projective fit (correct for a flat ruler in perspective)."""
    def _finish(self, strip, raw, rows):
        fin = np.isfinite(raw)
        if fin.sum() < 3: return None, False
        k, c = np.polyfit(raw[fin], rows[fin], 1); ang = np.degrees(np.arctan(k))
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(k * 320 + c)), ang, 1.0)
            strip = cv2.warpAffine(strip, M, (strip.shape[1], strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        top = int(round(k * 320 + c)) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None, False
        found, x = self.h.detect(strip[top:top + 48])
        good = fin & ((np.abs(raw - x) > 40) if found else True)
        if good.sum() >= 3:
            f = fit_proj(MARK_MM[good], raw[good])
            res = np.abs(f(MARK_MM[good]) - raw[good])
            if res.max() > 1.5 and good.sum() >= 4:
                g2 = good.copy(); g2[np.where(good)[0][np.argmax(res)]] = False
                f = fit_proj(MARK_MM[g2], raw[g2]); good = g2
            mf = np.where(good, raw, f(MARK_MM))
            sp = np.diff(mf)
            if np.all(sp > 100) and np.all(sp < 175):
                self.hist = (self.hist + [mf])[-5:]
        if not self.hist: return None, False
        m = np.median(np.array(self.hist), axis=0)
        if not found: return None, True
        u = float(np.interp(x, m, MARK_MM))
        return u + float(np.interp(u, self.cal['u'], self.cal['corr'])), True

TICK_MM = np.arange(-120, 121, 10.0)

def refine_ticks(strip, pred_x, rows_line):
    k, c = rows_line
    out = np.full(len(pred_x), np.nan)
    for i, g in enumerate(pred_x):
        if not 6 <= g <= 633: continue
        yr = int(round(k * g + c))
        a, b = int(g) - 22, int(g) + 23
        if a < 0 or b > 640: continue
        seg = strip[max(0, yr - 6):yr + 7, a:b].astype(np.float32).mean(axis=0)
        seg = seg - np.median(seg)
        lo, hi = int(g - 5) - a, int(g + 6) - a
        j = lo + int(np.argmin(seg[lo:hi]))
        if 0 < j < len(seg) - 1 and seg[j] < -2.0:
            p0, p1, p2 = seg[j - 1], seg[j], seg[j + 1]; den = p0 - 2 * p1 + p2
            out[i] = a + j + (0.5 * (p0 - p2) / den if den else 0)
    return out

def robust_proj(u, x, min_n=8):
    keep = np.isfinite(x)
    if keep.sum() < min_n: return None
    for _ in range(4):
        f = fit_proj(u[keep], x[keep]); r = np.abs(f(u) - x)
        bad = keep & (r > 1.0)
        if not bad.any(): break
        worst = int(np.argmax(np.where(keep, np.nan_to_num(r, nan=-1.0), -1.0)))
        keep[worst] = False
        if keep.sum() < min_n: return None
    return fit_proj(u[keep], x[keep])

class A2v8(A2v6):
    """v6 for coarse geometry, then all 1 cm ticks (ball-adjacent excluded) in a robust projective fit."""
    def __init__(self, cal):
        super().__init__(cal); self.grid_hist = []
        self.corr_u = cal.get('corr8_u'); self.corr = cal.get('corr8')
    def ball_u(self, strip):
        p = ruler_profile(strip)
        best, bs = None, 0
        for s in range(-45, 46):
            a = p[max(0, s):640 + min(0, s)]; b = self.ref_prof[max(0, -s):640 - max(0, s)]
            v = float(np.dot(a - a.mean(), b - b.mean()) / (np.linalg.norm(a - a.mean()) * np.linalg.norm(b - b.mean()) + 1e-9))
            if best is None or v > best: best, bs = v, s
        raw, rows, ok = marks2(strip, self.ref_marks + bs)
        fin = np.isfinite(raw)
        if fin.sum() < 3: return None
        line = np.polyfit(raw[fin], rows[fin], 1)
        ang = np.degrees(np.arctan(line[0]))
        work = strip
        if abs(ang) > 0.15:
            M = cv2.getRotationMatrix2D((320.0, float(line[0] * 320 + line[1])), ang, 1.0)
            work = cv2.warpAffine(strip, M, (640, strip.shape[0]), borderMode=cv2.BORDER_REPLICATE)
            line = (0.0, float(line[0] * 320 + line[1]))
        top = int(round(line[0] * 320 + line[1])) - self.cal['band_off']
        if top < 0 or top + 48 > strip.shape[0]: return None
        found, x = self.h.detect(work[top:top + 48])
        coarse = fit_proj(MARK_MM[fin], raw[fin])
        ticks = refine_ticks(work, coarse(TICK_MM), line)
        if found: ticks[np.abs(ticks - x) < 22] = np.nan
        f = robust_proj(TICK_MM, ticks)
        if f is not None:
            self.grid_hist = (self.grid_hist + [f(TICK_MM)])[-5:]
        if not self.grid_hist or not found: return None if not self.grid_hist else ('nf',)
        g = np.median(np.array(self.grid_hist), axis=0)
        return float(np.interp(x, g, TICK_MM))
    def step(self, strip):
        u = self.ball_u(strip)
        if u is None: return None, False
        if isinstance(u, tuple): return None, True
        return u + float(np.interp(u, self.corr_u, self.corr)), True

def calibrate_a2v8(clips, cal):
    us, cs = [], []
    for l, p, mm, frames in clips:
        if p != 'anchor': continue
        m = A2v8(dict(cal, corr8_u=np.array([-1e9, 1e9]), corr8=np.zeros(2)))
        h = make_hybrid(dict(CONTEXT['bracket'])); xs = []; uu = []
        for f in frames:
            ok, x = h.detect(f[A1_ROWS[0]:A1_ROWS[1]])
            u = m.ball_u(f)
            if ok and u is not None and not isinstance(u, tuple): xs.append(x); uu.append(u)
        us.append(float(np.median(uu))); cs.append(lut_mm(float(np.median(xs))) - us[-1])
    o = np.argsort(us)
    return dict(cal, corr8_u=np.array(us)[o], corr8=np.array(cs)[o])
