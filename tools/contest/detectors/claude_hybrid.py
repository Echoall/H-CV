"""Claude #4: reference-free detection + reference-free local-background centring.

Detect : horizontal-gradient energy (claude_gradient) - no empty reference, immune to the
         rod/ruler shifting and to global light changes; 100 % / 0 FP on dev and test.
Centre : inside a +-1.5 d window around the detection, model the background of every band
         row as a straight line between the window's left and right flanks (the channel
         is smooth along x), take |row - line|, average over rows -> silhouette profile,
         centre = midpoint of the outermost crossings of half its box-averaged peak.
         The bright highlight and the dark body both count; nothing depends on a stored image.
"""
import numpy as np

from .claude_gradient import Gradient

K230_OPS = ("gradient detect: crop band + crop shifted 1 px + image.difference + mean_pooled(1,H) (all C) "
            "-> 640 profile, box+argmax (ulab). Centre: ~80x40 window: two flank means per row "
            "(mean_pooled on two 6-px strips, C), line per row and |window - line| (ulab, 3200 px), "
            "column mean + two scans (ulab).")

FLANK = 6


def _box(p, w):
    return np.convolve(p, np.ones(int(w)) / int(w), mode="same")


class Hybrid:
    def __init__(self, ctx, half=0.5, win=1.5):
        self.g = Gradient(ctx)
        self.band = ctx["band"]
        self.d = ctx["px_per_mm"] * ctx["ball_diameter_mm"]
        self.half, self.win = half, win
        self.box = max(3, int(round(self.d / 2)) | 1)

    def set_reference(self, frames):
        pass

    def detect(self, roi):
        found, xg = self.g.detect(roi)
        if not found:
            return False, 0.0
        W = roi.shape[1]
        w = int(self.win * self.d)
        a = max(FLANK, int(xg) - w)
        b = min(W - FLANK, int(xg) + w)
        y0, y1 = self.band
        f = roi[y0:y1].astype(np.float32)
        left = f[:, a - FLANK:a].mean(axis=1, keepdims=True)
        right = f[:, b:b + FLANK].mean(axis=1, keepdims=True)
        t = (np.arange(a, b) - (a - FLANK / 2)) / ((b + FLANK / 2) - (a - FLANK / 2))
        bg = left + (right - left) * t[None, :]
        p = np.abs(f[:, a:b] - bg).mean(axis=0)
        sm = _box(p, self.box)
        i = int(np.argmax(sm))
        lvl = sm[i] * self.half
        q = _box(p, 3)
        above = np.nonzero(q > lvl)[0]
        lo, hi = int(above[0]), int(above[-1])
        l = lo - 1 + (lvl - q[lo - 1]) / (q[lo] - q[lo - 1]) if lo > 0 and q[lo] != q[lo - 1] else lo
        r = hi + (q[hi] - lvl) / (q[hi] - q[hi + 1]) if hi < len(q) - 1 and q[hi] != q[hi + 1] else hi
        return True, float(a + (l + r) / 2 + 0.5)


def make(ctx):
    return Hybrid(ctx)
