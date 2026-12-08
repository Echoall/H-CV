"""Trace the fixed right-end false target in the first left-to-right clip."""

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

from m2_contour_replay import ContourDetector, ROI_TOP


def inspect_frame(detector, frame):
    observed = {}

    def read_return(call, event, _):
        if event == "return":
            observed.update(call.f_locals)
        return read_return

    original = sys.gettrace()
    code = ContourDetector.detect.__code__
    sys.settrace(lambda call, event, _: read_return if call.f_code == code else None)
    try:
        result = detector.detect(frame)
    finally:
        sys.settrace(original)

    radius = observed["radius"]
    gradient = observed["gradient"]
    projection = gradient.sum(axis=0)
    scores = observed["scores"]
    xs, ys = observed["xs"], observed["ys"]
    peaks = {}
    for label, bounds in (("left_ball_at_entry", (0, 13)), ("left_ball_inside", (204, 240)),
                          ("right_structure", (596, 635)), ("other", (13, 596))):
        selection = np.flatnonzero((xs >= bounds[0]) & (xs < bounds[1]))
        if selection.size == 0:
            peaks[label] = None
            continue
        row, index = np.unravel_index(np.argmax(scores[:, selection]), (len(ys), len(selection)))
        x = int(xs[selection[index]])
        y = int(ys[row])
        arcs = []
        for arc in detector.arcs:
            left = gradient[y + detector.offset_y, x - arc]
            right = gradient[y + detector.offset_y, x + arc]
            arcs.append({
                "left_columns": (x - arc).tolist(), "right_columns": (x + arc).tolist(),
                "left_mean_gradient": float(left.mean()), "right_mean_gradient": float(right.mean()),
                "pair_mean": float(np.minimum(left, right).mean()),
            })
        peaks[label] = {
            "peak_x": x, "peak_y": y + ROI_TOP, "arc_score": float(scores[row, selection[index]]),
            "left_projection_at_nominal_edge": float(projection[x - radius]),
            "right_projection_at_nominal_edge": float(projection[x + radius]),
            "arcs": arcs,
        }
    glints = observed["glints"]
    return {
        "result": result, "searched_x_bounds": [int(xs[0]), int(xs[-1])],
        "top_projection_centers": [int(x) for x in observed["centers"][:12]],
        "glint_x_min_max": [int(glints[0]), int(glints[-1])] if glints.size else None,
        "compact_glint": bool(observed["compact_glint"]),
        "peaks": peaks,
    }


def analyze(data, output):
    with np.load(data / "track-motion.npz") as archive:
        clip = archive["roll-lr"]
    with np.load(data / "track-lighting.npz") as archive:
        reference = np.median(archive["normal-empty"][:60], axis=0).astype(np.uint8)
    detector = ContourDetector(13.35)
    first_without_right = clip[0].copy()
    first_without_right[:, 598:] = first_without_right[:, 597:598]
    inside_without_right = clip[72].copy()
    inside_without_right[:, 598:] = inside_without_right[:, 597:598]
    inputs = {
        "roll_left_right_frame_1": clip[0],
        "roll_left_right_frame_21": clip[20],
        "roll_left_right_frame_73": clip[72],
        "normal_empty_median": reference,
        "frame_1_right_replaced": first_without_right,
        "frame_73_right_replaced": inside_without_right,
    }
    output.mkdir(parents=True, exist_ok=True)
    metrics = {name: inspect_frame(detector, frame) for name, frame in inputs.items()}
    (output / "scores.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    evidence = [cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
                for frame in (clip[0], clip[72], reference, first_without_right, inside_without_right)]
    for frame in evidence:
        cv2.rectangle(frame, (598, 1), (635, frame.shape[0] - 2), (0, 230, 245), 1)
    cv2.imwrite(str(output / "roi-comparison.png"), np.concatenate(evidence, axis=0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    analyze(args.data, args.output)
