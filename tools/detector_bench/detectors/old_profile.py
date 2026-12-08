"""Baseline: the production ProfileDetector (k230/hcv/detect_profile.py), 1080p60 config, as on the board."""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "k230")]
from hcv.detect_profile import ProfileDetector  # noqa: E402

PARAMS = json.loads((ROOT / "reports/data/M1/m1-config-1080p60.json").read_text())["detector"]["params"]
K230_OPS = "crop 640x48 + mean_pooled(1,48) in C; 1-D profile search in MicroPython (production, p95 5.66 ms total)"


class _Old:
    def __init__(self, ctx):
        self.det = None

    def set_reference(self, frames):
        self.det = ProfileDetector(frames.mean(axis=(0, 1)).astype(np.uint8), PARAMS)

    def detect(self, roi):
        self.det.update(roi.mean(axis=0).astype(np.uint8), roi_pixels=roi.tobytes())
        return bool(self.det.found), float(self.det.u)


def make(ctx):
    return _Old(ctx)
