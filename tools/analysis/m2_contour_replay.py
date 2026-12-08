"""Offline M2 prototype using projected edge proposals and paired sphere arcs."""

import argparse
import csv
import json
from pathlib import Path
from time import perf_counter_ns

import cv2
import numpy as np

from m2_dorm_replay import ROI_TOP, RUNS


# Independent, deliberately coarse silhouette bounds from the static median frames.
STATIC_X = {
    "normal-0": (287, 314), "minus-5": (159, 190), "plus-5": (412, 445),
    "minus-10": (29, 61), "plus-10": (540, 578), "plus-12": (591, 626),
    "dim-0": (293, 322), "side-0": (289, 323),
}
EYE_TRANSITION = {"first_visible": 26, "first_absent": 124}


class ContourDetector:
    def __init__(self, radius, threshold=0.95):
        self.radius = radius
        self.threshold = threshold
        self.offset_y = np.arange(-round(radius * 0.72), round(radius * 0.72) + 1)
        nominal_arc = np.sqrt(radius ** 2 - self.offset_y ** 2)
        # Allow small projection differences away from the image center.
        self.arcs = [np.rint(nominal_arc * factor).astype(int) for factor in (0.85, 0.925, 1.0)]

    def detect(self, frame):
        smoothed = cv2.GaussianBlur(frame.astype(np.float32), (5, 5), 1.0)
        gradient = np.abs(cv2.Sobel(smoothed, cv2.CV_32F, 1, 0, ksize=3, scale=0.125))
        height, width = gradient.shape
        radius = round(self.radius)
        vertical = self.offset_y[-1]
        if width <= 2 * radius or height <= 2 * vertical or radius < 2:
            raise ValueError("configured sphere does not fit the search strip")
        # Pair two column projections. Both sides must support a candidate.
        projection = gradient.sum(axis=0)
        proposals = np.minimum(projection[:-2 * radius], projection[2 * radius:])
        centers = []
        for _ in range(12):
            peak = int(np.argmax(proposals))
            if proposals[peak] <= 0:
                break
            centers.append(peak + radius)
            margin = max(2, radius // 2)
            proposals[max(0, peak - margin):peak + margin + 1] = 0
        glint_profile = np.maximum(frame.astype(np.int16) - 210, 0).sum(axis=0)
        glints = np.flatnonzero(glint_profile >= 35)
        compact_glint = len(glints) > 0 and glints[-1] - glints[0] <= radius
        if compact_glint:
            left = max(radius, glints[0] - radius)
            right = min(width - radius, glints[-1] + radius + 1)
            centers.extend(range(left, right))
        if not centers:
            return {"score": 0.0, "arc_pairs": 0}

        # Check only side arcs, where the sphere silhouette has a vertical edge.
        shifts = np.arange(-2, 3)
        xs = np.unique(np.clip(np.asarray(centers)[:, None] + shifts, radius, width - 1 - radius))
        ys = np.arange(vertical, height - vertical)
        rows = ys[:, None, None] + self.offset_y[None, None, :]
        scores = np.zeros((len(ys), len(xs)), dtype=np.float32)
        for arc in self.arcs:
            left = gradient[rows, xs[None, :, None] - arc[None, None, :]]
            right = gradient[rows, xs[None, :, None] + arc[None, None, :]]
            scores += np.mean(np.minimum(left, right), axis=2)
        scores /= len(self.arcs)
        if compact_glint:
            near_glint = np.any(np.abs(xs[:, None] - glints) <= radius, axis=1)
            possible = scores[:, near_glint].max(initial=0)
            if possible >= self.threshold:
                scores[:, ~near_glint] = 0
        iy, ix = np.unravel_index(np.argmax(scores), scores.shape)
        score = float(scores[iy, ix])
        arc_pairs = len(ys) * len(xs) * len(self.offset_y) * len(self.arcs)
        if score < self.threshold:
            return {"score": score, "arc_pairs": arc_pairs}

        y, x = int(ys[iy]), int(xs[ix])
        neighbor_x = abs(xs - x) <= max(4, round(radius * 0.7))
        weights = (scores[:, neighbor_x] / score) ** 5
        cx = float(np.average(xs[neighbor_x], weights=weights.sum(axis=0)))
        strip = frame[y - vertical:y + vertical + 1, x - radius:x + radius + 1]
        weights = np.maximum(strip.astype(float) - 210, 0)
        highlight = float(np.average(np.arange(x - radius, x + radius + 1), weights=weights.sum(axis=0))) if weights.any() else None
        return {"score": score, "x": cx, "y": y + ROI_TOP,
                "highlight_x": highlight, "arc_pairs": arc_pairs}


def analyze(data, out, radius, threshold):
    out.mkdir(parents=True, exist_ok=True)
    detector = ContourDetector(radius, threshold)
    clips = {}
    for group in ("motion", "static", "lighting"):
        with np.load(data / f"track-{group}.npz") as archive:
            clips.update({name: (archive[name], archive[name + "_seconds"]) for name in RUNS if name in archive})
    summaries = {}
    with (out / "frames.csv").open("w", encoding="utf-8", newline="") as stream:
        csv_out = csv.DictWriter(stream, ("clip", "frame", "seconds", "score", "x", "y",
                                         "highlight_x", "arc_pairs", "us"))
        csv_out.writeheader()
        for name in RUNS:
            frames, seconds = clips[name]
            rows = []
            for i, (frame, elapsed) in enumerate(zip(frames, seconds), 1):
                start = perf_counter_ns()
                row = detector.detect(frame)
                row["us"] = (perf_counter_ns() - start) / 1000
                rows.append(row)
                csv_out.writerow(dict(clip=name, frame=i, seconds=float(elapsed), **row))
            indices = [i for i, row in enumerate(rows, 1) if "x" in row]
            found = [rows[i - 1] for i in indices]
            biases = [row["x"] - row["highlight_x"] for row in found if row["highlight_x"] is not None]
            summaries[name] = {
                "frames": len(rows), "found": len(found),
                "first_found": indices[0] if indices else None,
                "last_found": indices[-1] if indices else None,
                "mean_x": float(np.mean([row["x"] for row in found])) if found else None,
                "sd_x": float(np.std([row["x"] for row in found])) if found else None,
                "median_score": float(np.median([row["score"] for row in rows])),
                "min_score": min(row["score"] for row in rows), "max_score": max(row["score"] for row in rows),
                "mean_outline_minus_highlight_px": float(np.mean(biases)) if biases else None,
                "highlight_count": len(biases),
                "p50_us": float(np.median([row["us"] for row in rows])),
                "p95_us": float(np.percentile([row["us"] for row in rows], 95)),
                "max_arc_pairs": max(row["arc_pairs"] for row in rows),
            }
            if name in STATIC_X:
                low, high = STATIC_X[name]
                summaries[name]["found_near_silhouette"] = sum(low <= row["x"] <= high for row in found)
                summaries[name]["silhouette_bounds_x_px"] = (low, high)
    result = {"radius_px": radius, "threshold": threshold,
              "eye_transition_frames": EYE_TRANSITION, "clips": summaries}
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--diameter-mm", type=float, required=True)
    parser.add_argument("--px-per-mm", type=float, required=True)
    parser.add_argument("--threshold", type=float, default=0.95)
    args = parser.parse_args()
    if args.diameter_mm <= 0 or args.px_per_mm <= 0:
        parser.error("diameter and scale must be positive")
    analyze(args.data, args.output, 0.5 * args.diameter_mm * args.px_per_mm, args.threshold)
