"""Run the board detector with NumPy-backed implementations of the image operations."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "k230"))
from hcv.detect_hybrid import HybridDetector  # noqa: E402


K230_OPS = "Same hybrid core; adapter supplies NumPy equivalents for the C image operations."


class ArrayImage:
    def __init__(self, width, height, storage):
        self.pixels = np.frombuffer(storage, dtype=np.uint8).reshape(height, width)

    def draw_image(self, source, x, y, *, roi=None):
        if isinstance(source, ArrayImage):
            source = source.pixels
        if roi is not None:
            left, top, width, height = roi
            source = source[top:top + height, left:left + width]
        dest_x, dest_y = max(x, 0), max(y, 0)
        height, width = self.pixels.shape
        source_x, source_y = max(-x, 0), max(-y, 0)
        source = source[source_y:source_y + height - dest_y, source_x:source_x + width - dest_x]
        self.pixels[dest_y:dest_y + source.shape[0], dest_x:dest_x + source.shape[1]] = source

    def difference(self, other):
        self.pixels[:] = np.abs(self.pixels.astype(np.int16) - other.pixels)

    def mean_pooled(self, _xd, height, *, data):
        np.frombuffer(data, dtype=np.uint8)[:] = self.pixels.sum(axis=0) // height


class BoardHybrid:
    def __init__(self, ctx):
        first, last = ctx["band"]
        self.first_row = first
        self.detector = HybridDetector(640, last - first, ctx["px_per_mm"] * ctx["ball_diameter_mm"], ArrayImage)

    def set_reference(self, frames):
        pass

    def detect(self, roi):
        self.detector.update(roi, y=self.first_row)
        return self.detector.found, self.detector.u


def make(ctx):
    return BoardHybrid(ctx)
