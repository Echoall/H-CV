"""Claude #2: reference-free horizontal-gradient energy.

Why: the rod channel is a set of *horizontal* structures (groove walls, edges, lamp bands).
|dI/dx| is ~0 on them no matter how the lighting or a small vertical setup shift changes
them, while a ball (round rim, highlight, body) produces strong horizontal gradients.
So E(x) = mean over the ball band of |I(x+1,y) - I(x,y)| needs no empty reference and is
not fooled by the rod/ruler moving a few pixels or by a global light change.

Detection: box(E, ~ball diameter) - per-frame median > threshold (from frame's own MAD).
Centre  : mode "rims" (default) - matched filter for the two outer rims, 2R apart
          (score(c) = Es(c-R) + Es(c+R), Es = E lightly smoothed), refined sub-pixel;
          mode "centroid" - E-weighted centroid within +-R of the box peak.
"""
import numpy as np

K230_OPS = ("crop band 640xH (C); crop the same band shifted by 1 px (C); image.difference of the two (C) "
            "= |dI/dx|; mean_pooled(1,H) (C) -> 640 profile; then 1-D box + argmax + 3-point refine "
            "in MicroPython/ulab. No reference image to store or update.")


def _box(p, w):
    return np.convolve(p, np.ones(int(w)) / int(w), mode="same")


class Gradient:
    def __init__(self, ctx, mode="rims", k_mad=10.0, min_peak=2.5, radius_scale=1.0):
        self.band = ctx["band"]
        self.d = ctx["px_per_mm"] * ctx["ball_diameter_mm"]
        self.R = self.d / 2 * radius_scale
        self.mode, self.k, self.min_peak = mode, k_mad, min_peak
        self.box = max(3, int(round(self.d)) | 1)

    def set_reference(self, frames):
        pass   # reference-free

    def energy(self, roi):
        r = roi[self.band[0]:self.band[1]].astype(np.int16)
        return np.abs(np.diff(r, axis=1)).mean(axis=0)

    def detect(self, roi):
        e = self.energy(roi)
        base = float(np.median(e))
        mad = float(np.median(np.abs(e - base))) * 1.4826
        sm = _box(e, self.box) - base
        i = int(np.argmax(sm))
        if sm[i] < max(self.min_peak, self.k * mad):
            return False, 0.0
        if self.mode == "centroid":
            a, b = max(0, int(i - self.R)), min(len(e), int(i + self.R) + 1)
            w = np.clip(e[a:b] - base, 0, None)
            return True, float(a + (w * np.arange(b - a)).sum() / max(w.sum(), 1e-6) + 0.5)
        es = _box(e, 3) - base
        R = self.R
        cs = np.arange(max(0, i - R), min(len(e) - 1, i + R) + 0.01, 0.25)
        xs = np.arange(len(es))
        sc = np.interp(cs - R, xs, es) + np.interp(cs + R, xs, es)
        return True, float(cs[int(np.argmax(sc))] + 0.5)


def make(ctx):
    return Gradient(ctx)
