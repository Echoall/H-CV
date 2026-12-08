"""Claude #3: absolute-difference profile with a vertically re-aligned reference.

Field data showed the rod/ruler shifting 2-4 rows between the empty reference and later
frames.  The channel is made of horizontal structures, so a horizontal shift does not
matter but a vertical one leaves bright/dark bands in |frame - ref| across the whole width.
Fix: keep the reference with +-6 spare rows; every frame pick the vertical offset whose
row-mean profile best matches (48 numbers, cheap), then do the |diff| column profile.

Centre = midpoint of the outermost crossings of half the ball-box-averaged peak
(the highlight spike is ignored by construction).  A slow masked reference update
(outside the ball window) follows lighting drift, as the production detector does.
"""
import numpy as np

K230_OPS = ("row profile: mean_pooled(W,1) of ROI (C) + 13-shift SAD over 48 values (ulab); "
            "crop band and the matching ref crop (C); image.difference (C); mean_pooled(1,H) (C); "
            "1-D box + argmax + window scans (ulab). Masked ref update: blend outside the ball window "
            "every N frames (C image.blend on two sub-rects).")

PAD = 6


def _box(p, w):
    return np.convolve(p, np.ones(int(w)) / int(w), mode="same")


class AbsDiffAligned:
    def __init__(self, ctx, k_sigma=8.0, min_peak=5.0, half=0.5, alpha=0.05, update=True):
        self.band = ctx["band"]
        self.d = ctx["px_per_mm"] * ctx["ball_diameter_mm"]
        self.k, self.min_peak, self.half, self.alpha, self.update = k_sigma, min_peak, half, alpha, update
        self.box = max(3, int(round(self.d / 2)) | 1)

    def set_reference(self, frames):
        f = frames.astype(np.float32).mean(axis=0)
        self.H = f.shape[0]
        self.ref = np.pad(f, ((PAD, PAD), (0, 0)), mode="edge")    # spare rows (edge-replicated)
        self.rowref = self.ref.mean(axis=1)
        self.sigma = 0.5
        prof = [self._profile(fr.astype(np.float32))[0] for fr in frames[::3]]
        sm = np.array([_box(p, self.box) - np.median(p) for p in prof])
        self.sigma = max(0.3, float(np.median(np.abs(sm)) * 1.4826))

    def _align(self, f):
        rows = f.mean(axis=1)
        best, bdy = None, 0
        for dy in range(-PAD, PAD + 1):
            r = self.rowref[PAD + dy:PAD + dy + self.H]
            s = float(np.abs((rows - rows.mean()) - (r - r.mean())).sum())
            if best is None or s < best:
                best, bdy = s, dy
        return bdy

    def _profile(self, f):
        dy = self._align(f)
        y0, y1 = self.band
        ref = self.ref[PAD + dy + y0:PAD + dy + y1]
        return np.abs(f[y0:y1] - ref).mean(axis=0), dy

    def detect(self, roi):
        f = roi.astype(np.float32)
        p, dy = self._profile(f)
        base = float(np.median(p))
        sm = _box(p, self.box) - base
        i = int(np.argmax(sm))
        peak = float(sm[i])
        found = peak >= max(self.min_peak, self.k * self.sigma)
        x = 0.0
        if found:
            q = _box(p, 3) - base
            lvl = peak * self.half
            w = int(1.5 * self.d)
            a, b = max(0, i - w), min(len(q) - 1, i + w)
            above = np.nonzero(q[a:b + 1] > lvl)[0]
            lo, hi = a + int(above[0]), a + int(above[-1])
            l = lo - 1 + (lvl - q[lo - 1]) / (q[lo] - q[lo - 1]) if lo > 0 and q[lo] != q[lo - 1] else lo
            r = hi + (q[hi] - lvl) / (q[hi] - q[hi + 1]) if hi < len(q) - 1 and q[hi] != q[hi + 1] else hi
            width = r - l
            found = 0.5 * self.d <= width <= 2.2 * self.d
            x = (l + r) / 2
        if self.update:   # masked slow update of the (aligned) reference
            a, b = (int(x - 2 * self.d), int(x + 2 * self.d)) if found else (0, 0)
            sl = self.ref[PAD + dy:PAD + dy + self.H]
            mask = np.ones(f.shape[1], bool)
            mask[max(0, a):max(0, b)] = False
            sl[:, mask] += self.alpha * (f[:, mask] - sl[:, mask])
            self.rowref = self.ref.mean(axis=1)
        return bool(found), float(x)


def make(ctx):
    return AbsDiffAligned(ctx)
