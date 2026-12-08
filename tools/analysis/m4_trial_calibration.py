"""Generate the bracket-only hybrid configuration and LUT used for wiring checkout."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

from tools.calib.ruler_lut import _calibration_record, ball_anchor
from tools.detector_bench.data import BRACKET, CONTEXT, _bracket
from tools.detector_bench.detectors.board_hybrid import BoardHybrid
from k230.hcv.config import calibration_fingerprint
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
TRIAL_ID = 0xF001


def generate():
    config = json.loads((ROOT / "reports/data/M2/hybrid-firmware-gate/longrun-config.json").read_text())
    shifts = {}
    with (BRACKET / "ruler-shift.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            shifts.setdefault(row["label"], []).append(int(row["dx"]))
    clips = _bracket()
    empty = next(clip.frames[:60] for clip in clips if clip.name == "bracket/empty-normal")
    reference = {"samples": len(empty), "fingerprint": calibration_fingerprint(config),
                 "bg_profile": np.mean(empty, axis=(0, 1)).round().astype(int).tolist()}
    anchors = []
    for clip in clips:
        if not clip.name.startswith("bracket/anchor-"):
            continue
        label = clip.name.split("/")[1]
        dx = median(shifts[label])
        detector = BoardHybrid(CONTEXT["bracket"])
        columns = [float(x) - dx if found else None for found, x in map(detector.detect, clip.frames)]
        anchors.append(ball_anchor(clip.position_mm, columns))
    anchors.sort(key=lambda anchor: anchor["x_mm"])
    if [anchor["x_mm"] for anchor in anchors] != [-100, -50, 0, 50, 100]:
        raise ValueError("expected five saved bracket anchors")
    lut = _calibration_record(anchors, [], reference, config, 0, "ball")
    lut["id"] = TRIAL_ID
    lut["created"] = "2026-12-08T20:41:05+08:00"
    lut["conditions"]["operator_note"] = "Bracket-only temporary LUT for UART checkout. Recalibrate after moving camera."
    return config, lut


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for name, data in zip(("config.json", "calib.json"), generate()):
        (args.output / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
