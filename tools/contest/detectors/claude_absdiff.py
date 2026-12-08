"""Claude #1: absolute-difference column profile.

Why: the production detector averages each column *with sign* and looks for a dark dip.
A chrome ball is a dark body with a bright highlight; in the column mean they cancel, so
the dip shrinks or splits and the width gate rejects it.  Using |frame - empty reference|
before the column sum keeps both the dark body and the highlight as positive evidence.

Per frame: d = sum_rows |roi - ref| over the ball band  ->  smooth with a ball-sized box
-> peak -> threshold from the reference's own frame-to-frame noise -> centre = midpoint
of the half-maximum crossings of the *unsmoothed-by-box* (light Gaussian) profile.
"""
import numpy as np

K230_OPS = ("crop band 640xH (C) + image.difference(ref) (C) + mean_pooled(1,H) (C) -> 640 profile; "
            "then 1-D box smooth + argmax + two half-max scans in MicroPython/ulab (same order as today's 1-D search)")


def _smooth(p, w):
    k = np.ones(int(w)) / int(w)
    return np.convolve(p, k, mode="same")


class AbsDiff:
    def __init__(self, ctx, k_sigma=8.0, min_peak=6.0, half=0.5, box=None):
        self.band = ctx["band"]
        self.d_px = ctx["px_per_mm"] * ctx["ball_diameter_mm"]
        self.k, self.min_peak, self.half = k_sigma, min_peak, half
        self.box = box or max(3, int(round(self.d_px / 2)) | 1)
        self.ref = None

    def set_reference(self, frames):
        y0, y1 = self.band
        f = frames[:, y0:y1].astype(np.float32)
        self.ref = f.mean(axis=0)
        # noise: column profile of |frame - ref| on the empty frames themselves
        prof = np.abs(f - self.ref).mean(axis=1)                # (N, W)
        sm = np.array([_smooth(p, self.box) - np.median(p) for p in prof])
        self.sigma = max(0.3, float(np.median(np.abs(sm)) * 1.4826))

    def profile(self, roi):
        y0, y1 = self.band
        return np.abs(roi[y0:y1].astype(np.float32) - self.ref).mean(axis=0)

    def detect(self, roi):
        p = self.profile(roi)
        base = float(np.median(p))       # removes uniform offsets (setup drift, global light change)
        sm = _smooth(p, self.box) - base
        i = int(np.argmax(sm))
        peak = sm[i]
        if peak < max(self.min_peak, self.k * self.sigma):
            return False, 0.0
        # centre: outermost crossings of half the *box-averaged* peak inside a +-1.5 d window.
        # (the highlight makes a narrow spike; a level tied to the spike would measure only it)
        q = _smooth(p, 3) - base
        lvl = peak * self.half
        w = int(1.5 * self.d_px)
        a, b = max(0, i - w), min(len(q) - 1, i + w)
        above = np.nonzero(q[a:b + 1] > lvl)[0]
        if len(above) == 0:
            return False, 0.0
        lo, hi = a + int(above[0]), a + int(above[-1])
        l = lo - 1 + (lvl - q[lo - 1]) / (q[lo] - q[lo - 1]) if lo > 0 and q[lo] != q[lo - 1] else lo
        r = hi + (q[hi] - lvl) / (q[hi] - q[hi + 1]) if hi < len(q) - 1 and q[hi] != q[hi + 1] else hi
        width = r - l
        if not 0.5 * self.d_px <= width <= 2.2 * self.d_px:
            return False, 0.0
        return True, float((l + r) / 2)


def make(ctx):
    return AbsDiff(ctx)
