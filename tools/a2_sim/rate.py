"""Measure fixed and ruler modes on the same archived frames and synthetic warps."""

import argparse
import json
from pathlib import Path

import numpy as np

from a2sim import A1, A2v6, calibrate_a2, load_clips, warp
from hcv.detect_ruler import RulerDetector
from tools.detector_bench.detectors.board_hybrid import ArrayImage
from tools.detector_bench.ruler_reference import RulerReference


CASES = ([{}] + [{"dy": v} for v in (-8, -4, 4, 8)]
         + [{"dx": v} for v in (-20, -8, 8, 20)]
         + [{"rot_deg": v} for v in (-1.5, 1.5)]
         + [{"tilt_deg": v} for v in (-8, -5, -2, 2, 5, 8)]
         + [{"tilt_deg": 5, "dy": 4, "dx": 8}, {"tilt_deg": -5, "dy": -4, "dx": -8, "rot_deg": 1.0}])


def stats(errors):
    if not errors:
        return None
    array = np.array(errors)
    return {"median_mm": float(np.median(array)), "p95_mm": float(np.percentile(array, 95)),
            "p99_mm": float(np.percentile(array, 99)), "over_2_mm": float((array > 2).mean()),
            "over_5_mm": float((array > 5).mean())}


def ruler_calibration(clips, legacy):
    calibration = dict(legacy, u=[-125, 125], corr=[0, 0])
    anchors = []
    for _, kind, nominal, frames in clips:
        if kind != "anchor":
            continue
        reference = RulerReference(calibration)
        values = [reference.step(frame)[0] for frame in frames]
        position = float(np.median([value for value in values if value is not None]))
        anchors.append((position, nominal - position))
    positions, corrections = zip(*sorted(anchors))
    return dict(calibration, u=list(positions), corr=list(corrections))


def run(stride=1, update_frames=1):
    clips = load_clips()
    legacy = dict(calibrate_a2(clips), search_top=40, search_stop=91)
    calibration = ruler_calibration(clips, legacy)
    names = ("A1", "A2v6", "reference", "board")
    unwarped = {name: {} for name in names}
    aggregate = {name: {"errors": [], "static": [], "ball_frames": 0, "missed": 0,
                        "empty_frames": 0, "empty_detections": 0, "geometry_invalid": 0}
                 for name in names}
    deltas, cadence_deltas, history = [], [], []
    cadence_mismatches = 0
    mismatches = total = 0
    for case in CASES:
        case_mismatches = 0
        for label, kind, nominal, frames in clips:
            fixed = A1()
            prototype = A2v6(legacy)
            reference = RulerReference(calibration)
            peer = RulerReference(calibration, update_frames=update_frames) if update_frames != 1 else None
            board = RulerDetector(640, frames.shape[1], 40, 26.8, calibration, update_frames, ArrayImage)
            outputs = {name: [] for name in names}
            for original in frames[::stride]:
                frame = warp(original, **case) if case else original
                board.update(frame)
                values = (fixed.step(frame), prototype.step(frame), reference.step(frame),
                          (board.position if board.found else None, board.geometry_valid))
                full_rate, actual = values[2][0], values[3][0]
                expected = peer.step(frame)[0] if peer else full_rate
                if (full_rate is None) != (expected is None):
                    cadence_mismatches += 1
                elif full_rate is not None and peer:
                    cadence_deltas.append(abs(expected - full_rate))
                total += 1
                if (expected is None) != (actual is None):
                    mismatches += 1
                    case_mismatches += 1
                elif expected is not None:
                    deltas.append(abs(expected - actual))
                for name, (position, valid) in zip(names, values):
                    row = aggregate[name]
                    row["geometry_invalid"] += not valid
                    if kind == "empty":
                        row["empty_frames"] += 1
                        row["empty_detections"] += position is not None
                    else:
                        row["ball_frames"] += 1
                        row["missed"] += position is None
                        if position is not None:
                            outputs[name].append(position)
            if kind != "empty":
                for name, positions in outputs.items():
                    baseline = unwarped[name]
                    if not case and positions:
                        baseline[label] = float(np.median(positions))
                        aggregate[name]["static"].extend(abs(x - nominal) for x in positions)
                    if label in baseline:
                        aggregate[name]["errors"].extend(abs(x - baseline[label]) for x in positions)
        history.append({"warp": case, "presence_mismatches": case_mismatches})
        print(json.dumps(history[-1]), flush=True)

    output = {}
    for name, result in aggregate.items():
        output[name] = dict(result, geometry_change=stats(result.pop("errors")),
                            unwarped_nominal=stats(result.pop("static")))
    output["agreement"] = {"frames": total, "presence_mismatches": mismatches,
                           "presence_agreement": 1 - mismatches / total, "position_delta": stats(deltas)}
    if update_frames != 1:
        output["relative_to_per_frame_geometry"] = {
            "presence_mismatches": cadence_mismatches,
            "presence_agreement": 1 - cadence_mismatches / total,
            "position_delta": stats(cadence_deltas),
        }
    output["cases"] = history
    output["stride"] = stride
    output["update_frames"] = update_frames
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stride", type=int, default=1, choices=range(1, 9))
    parser.add_argument("--update-frames", type=int, default=1, choices=range(1, 6))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(run(args.stride, args.update_frames), indent=2)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    print(result)
