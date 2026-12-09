"""Main-line detector "hybrid": reference-free detection + reference-free local-background centring.

Detect : horizontal-gradient energy (claude_gradient) - no empty reference, immune to the
         rod/ruler shifting and to global light changes; 100 % / 0 FP on dev and test.
Centre : inside a +-1.5 d window around the detection, model the background of every band
         row as a straight line between the window's left and right flanks (the channel
         is smooth along x), take |row - line|, average over rows -> silhouette profile,
         centre = midpoint of the outermost crossings of half its box-averaged peak.
         The bright highlight and the dark body both count; nothing depends on a stored image.
"""
import numpy as np


SUBPIXEL = 10000

_GRAD_OPS = ("crop band 640xH (C); crop the same band shifted by 1 px (C); image.difference of the two (C) "
            "= |dI/dx|; mean_pooled(1,H) (C) -> 640 profile; then 1-D box + argmax + 3-point refine "
            "in MicroPython/ulab. No reference image to store or update.")


def _box(p, w):
    return np.convolve(p, np.ones(int(w)) / int(w), mode="same")


def _rim_score(values, positions):
    """Interpolate on the board's fixed-point grid so equal scores stay equal."""
    positions = np.clip(positions, 0, (len(values) - 1) * SUBPIXEL)
    index, fraction = np.divmod(positions, SUBPIXEL)
    right = np.minimum(index + 1, len(values) - 1)
    return values[index] * (SUBPIXEL - fraction) + values[right] * fraction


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
        # Board arithmetic: |dI/dx| is a uint8 image and mean_pooled(1,H) truncates the
        # column mean to an integer (verified on K230 v1.8, 2026-12-08). Emulated exactly
        # so the PC reference and the board agree frame by frame.
        r = roi[self.band[0]:self.band[1]].astype(np.int16)
        return np.abs(np.diff(r, axis=1)).sum(axis=0) // r.shape[0]

    def detect(self, roi, search=None):
        e = self.energy(roi)
        left, right = (0, len(e)) if search is None else (max(0, search[0]), min(len(e), search[1]))
        if right <= left:
            return False, 0.0
        if search is not None:
            e[:left] = 0
            e[right:] = 0
        base = float(np.median(e))
        mad = float(np.median(np.abs(e - base))) * 1.4826
        # Integer sums preserve exact ties. argmax picks the first maximum.
        sm = np.convolve(e, np.ones(self.box, dtype=np.int64), mode="same")
        i = left + int(np.argmax(sm[left:right]))
        if sm[i] / self.box - base < max(self.min_peak, self.k * mad):
            return False, 0.0
        if self.mode == "centroid":
            a, b = max(0, int(i - self.R)), min(len(e), int(i + self.R) + 1)
            w = np.clip(e[a:b] - base, 0, None)
            return True, float(a + (w * np.arange(b - a)).sum() / max(w.sum(), 1e-6) + 0.5)
        rims = np.convolve(e, np.ones(3, dtype=np.int64), mode="same")
        radius = int(self.R * SUBPIXEL + 0.5)
        first = max(left * SUBPIXEL, i * SUBPIXEL - radius)
        stop = min((right - 1) * SUBPIXEL, i * SUBPIXEL + radius) + SUBPIXEL // 100
        candidates = np.arange(first, stop, SUBPIXEL // 4, dtype=np.int64)
        scores = _rim_score(rims, candidates - radius) + _rim_score(rims, candidates + radius)
        return True, float((candidates[int(np.argmax(scores))] + SUBPIXEL // 2) / SUBPIXEL)


K230_OPS = ("gradient detect: crop band + crop shifted 1 px + image.difference + mean_pooled(1,H) (all C) "
            "-> 640 profile, box+argmax (ulab). Centre: ~80x40 window: two flank means per row "
            "(mean_pooled on two 6-px strips, C), line per row and |window - line| (ulab, 3200 px), "
            "column mean + two scans (ulab).")

FLANK = 6


class Hybrid:
    def __init__(self, ctx, half=0.5, win=1.5):
        self.g = Gradient(ctx)
        self.band = ctx["band"]
        self.d = ctx["px_per_mm"] * ctx["ball_diameter_mm"]
        self.half, self.win = half, win
        self.box = max(3, int(round(self.d / 2)) | 1)

    def set_reference(self, frames):
        pass

    def detect(self, roi, search=None):
        found, xg = self.g.detect(roi, search)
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
        if above.size == 0:
            x = a + (b - a) / 2
            return (True, x) if search is None or search[0] <= x < search[1] else (False, 0.0)
        lo, hi = int(above[0]), int(above[-1])
        l = lo - 1 + (lvl - q[lo - 1]) / (q[lo] - q[lo - 1]) if lo > 0 and q[lo] != q[lo - 1] else lo
        r = hi + (q[hi] - lvl) / (q[hi] - q[hi + 1]) if hi < len(q) - 1 and q[hi] != q[hi + 1] else hi
        x = float(a + (l + r) / 2 + 0.5)
        return (True, x) if search is None or search[0] <= x < search[1] else (False, 0.0)


def make(ctx):
    return Hybrid(ctx)
