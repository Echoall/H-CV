"""Compare the installed hybrid and profile detection routes on identical pixels."""

from array import array
import gc
import sys
import time

from image import GRAYSCALE, Image

ROOT = "/sdcard/hcv/hybrid_trial"
sys.path.insert(0, ROOT)
for name in list(sys.modules):
    if name in ("main_hcv", "hcv") or name.startswith("hcv."):
        del sys.modules[name]

from hcv.compat import np
from hcv.config import hybrid_geometry, load_config
from hcv.detect_hybrid import HybridDetector
from hcv.detect_profile import ProfileDetector
from hcv.guard import start, tick
from main_hcv import _write_column_profile

start(12)
cfg = load_config(ROOT)
diameter, first, band = hybrid_geometry(cfg)
width, height = cfg["roi"]["w"], cfg["roi"]["h"]
image = Image(width, height, GRAYSCALE)
view = image.to_numpy_ref()
view[:] = 156
hybrid = HybridDetector(width, band, diameter)
profile = ProfileDetector(np.array([156] * width), cfg["detector"]["params"], width=width)
roi_pixels, profile_pixels = bytearray(width * height), bytearray(width)
profile_array = np.frombuffer(profile_pixels, dtype=np.uint8)
bounds = (0, 0, width, height)

def update_profile():
    _write_column_profile(image, bounds, roi_pixels, profile_pixels)
    profile.update(profile_array, roi_pixels=roi_pixels)

def update_hybrid():
    hybrid.update(image, y=first)

reps = 60
times = array("I", [0] * reps)
allocations = array("I", [0] * reps)
cx, cy = width // 2, first + band // 2
for has_ball in (False, True):
    if has_ball:
        radius = int(diameter / 2)
        for y in range(cy - radius, cy + radius + 1):
            tick()
            for x in range(cx - radius, cx + radius + 1):
                if (x - cx) ** 2 + (y - cy) ** 2 < radius ** 2:
                    view[y, x] = 45
    for label, detector, update in (("profile", profile, update_profile), ("hybrid", hybrid, update_hybrid)):
        for i in range(reps):
            tick()
            gc.collect()
            gc.disable()
            try:
                before = gc.mem_free()
                t0 = time.ticks_us()
                update()
                t1 = time.ticks_us()
                after = gc.mem_free()
            finally:
                gc.enable()
            if detector.found != has_ball:
                raise RuntimeError("fixture detection disagreed with presence")
            times[i] = time.ticks_diff(t1, t0)
            allocations[i] = before - after
        fit = sorted(times)
        print("HCV_HYBRID_AB,%s,%d,%d,%d,%d,%d,%d,%d" %
              (label, has_ball, reps, (fit[29] + fit[30]) // 2, fit[56], max(fit),
               min(allocations), max(allocations)))
