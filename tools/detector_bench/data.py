"""Benchmark clips for the detector contest (all from real captures, 2026-12-08).

Every clip is returned as uint8 frames of the production ROI: 48 rows x 640 columns
(detection channel 640x360, rows 150..197), exactly what `main_hcv` crops on the board.

DEV  = bracket session (tune here).   TEST = dorm session (held out, do not tune on it).
"""
import io
import json
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DORM = ROOT / "reports/data/M2/dorm-20261208"
BRACKET = ROOT / "reports/data/M2/bracket-20261208"
ROI_TOP = 150          # production ROI y
ROI_H = 48

# Context handed to detectors. px_per_mm from the ruler (both sessions ~26.8 px/cm on the
# 640-wide channel); ball diameter is the project's nominal 10 mm (not re-measured).
# band = rows (inside the 48-row ROI) of the ball channel, ruler strip excluded.
CONTEXT = {
    "bracket": {"px_per_mm": 2.68, "ball_diameter_mm": 10.0, "band": (0, 40)},
    "dorm": {"px_per_mm": 2.67, "ball_diameter_mm": 10.0, "band": (0, 36)},
}


class Clip:
    def __init__(self, name, session, kind, frames, light, ref, position_mm=None, dx=0.0,
                 group=None, note=""):
        self.name, self.session, self.kind = name, session, kind   # kind: ball/empty/motion
        self.frames, self.light, self.ref = frames, light, ref     # ref = name of empty clip
        self.position_mm, self.dx, self.group, self.note = position_mm, dx, group, note


def _dorm():
    clips = []
    arch = {}
    for part in ("static", "lighting", "motion"):
        with np.load(DORM / f"track-{part}.npz") as z:
            arch.update({k: z[k][:, 2:50].copy() for k in z.files if not k.endswith("_seconds")})
    pos = {"normal-0": 0, "minus-5": -50, "plus-5": 50, "minus-10": -100, "plus-10": 100,
           "minus-12": -120, "plus-12": 120}
    for k, mm in pos.items():
        note = "ball cut by the image edge; excluded from detection rate" if k == "minus-12" else ""
        clips.append(Clip("dorm/" + k, "dorm", "ball", arch[k], "normal", "dorm/normal-empty", mm,
                          note=note))
    for k, light in (("normal-empty", "normal"), ("dim-empty", "dim"), ("side-empty", "side")):
        clips.append(Clip("dorm/" + k, "dorm", "empty", arch[k], light, "dorm/" + k))
    clips.append(Clip("dorm/dim-0", "dorm", "ball", arch["dim-0"], "dim", "dorm/dim-empty", 0))
    clips.append(Clip("dorm/side-0", "dorm", "ball", arch["side-0"], "side", "dorm/side-empty", 0))
    for k in ("roll-lr", "roll-rl", "roll-turn", "enter-exit", "roll-dim"):
        light = "dim" if k == "roll-dim" else "normal"
        clips.append(Clip("dorm/" + k, "dorm", "motion", arch[k], light, "dorm/%s-empty" % light))
    return clips


def _bracket():
    rows = json.loads((BRACKET / "manifest.json").read_text(encoding="utf-8"))
    shift = {}
    sc = BRACKET / "ruler-shift.csv"
    clips, seen = [], set()
    for r in rows:
        group = r["placement"] + ("-" + r["light"] if r["placement"] == "fixed" else "")
        with zipfile.ZipFile(BRACKET / (group + ".zip")) as z:
            with np.load(io.BytesIO(z.read(r["session_dir"] + "/track-frames.npz"))) as a:
                frames = a["frames"][:, 20:68].copy()
        name = "bracket/" + r["label"]
        if name in seen:
            name += "#2"
        seen.add(name)
        if r["placement"] == "empty":
            clips.append(Clip(name, "bracket", "empty", frames, r["light"], name))
            continue
        if r["position_mm"] is None:
            continue   # mis-placed clip (about +5 cm), excluded by the capture report
        grp = None
        if r["placement"] == "fixed":
            grp = "fixed%+d" % r["position_mm"]
        clips.append(Clip(name, "bracket", "ball", frames, r["light"], "bracket/empty-" + r["light"],
                          r["position_mm"], group=grp, note=r["placement"]))
    return clips


def load_all():
    clips = _bracket() + _dorm()
    by = {c.name: c for c in clips}
    drift = json.loads((Path(__file__).parent / "drift.json").read_text())
    for c in clips:
        c.dx = drift.get(c.name, 0.0)
    return clips, by
