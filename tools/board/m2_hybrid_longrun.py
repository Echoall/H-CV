"""Run the deployed hybrid trial without replacing the active project files."""

import os
import sys

ROOT = "/sdcard/hcv/hybrid_trial"

identity = os.uname()
if identity.machine != "k230_canmv_hiwonder" or identity.release.split("-")[0] != "v1.8":
    raise RuntimeError("Expected Hiwonder v1.8")
sys.path.insert(0, ROOT)
for name in list(sys.modules):
    if name in ("main_hcv", "hcv") or name.startswith("hcv."):
        del sys.modules[name]

# Bind this package to the isolated directory before importing the normal entrypoint.
from hcv.config import hybrid_geometry, load_config
from hcv.media_session_guard import claim
from main_hcv import run

config = load_config(ROOT)
if config["detector"]["name"] != "hybrid" or config["sensor"]["fps"] != 60:
    raise ValueError("Expected the hybrid 1080p60 trial configuration")
print("HCV_HYBRID_PREFLIGHT", hybrid_geometry(config))
if not globals().get("HYBRID_PREFLIGHT_ONLY", False):
    claim()
    run(max_runtime_s=610, config_directory=ROOT,
        calibration_path="/sdcard/hcv/calib.json", report_capture_span=True)
    print("HCV_M1_V18_RETURNED")
