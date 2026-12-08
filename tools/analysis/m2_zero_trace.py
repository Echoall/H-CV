"""Inspect unchanged M1 detector gates on the three recorded M2 zero clips."""

import argparse
from collections import Counter
from functools import lru_cache
import inspect
import json
from pathlib import Path
import sys

import numpy as np

from m2_dorm_replay import ProfileDetector, ROI_TOP


# Silhouette bounds read from the median frames, inclusive on both axes.
SILHOUETTES = {
    "normal": (287, 314, 156, 187),
    "dim": (293, 322, 156, 184),
    "side": (289, 323, 156, 184),
}
VARIANTS = {
    "baseline": (150, 198, "dark", 6),
    "track": (148, 191, "dark", 6),
    "upper": (148, 176, "dark", 6),
    "sphere_band": (156, 187, "dark", 6),
    "lower": (169, 189, "dark", 6),
    "bright": (148, 191, "bright", 6),
    "both": (148, 191, "both", 6),
    "dark_snr4": (148, 191, "dark", 4),
}


@lru_cache(maxsize=1)
def trace_lines():
    target = ProfileDetector._update_live
    lines, start = inspect.getsourcelines(target)
    events = {
        "if max_deviation * _PROFILE_SCALE < strength_limit:": ("noise", "max_deviation", "gain", "offset"),
        "for attempt in range(3):": ("best", "best_score", "threshold"),
        "if 6 * diameter <= 10 * horizontal <= 15 * diameter:": (
            "center", "peak", "peak_value", "horizontal",
        ),
        "if 0 < 2 * vertical <= 3 * diameter:": ("vertical",),
    }
    fields = {start + index: events[line.strip()] for index, line in enumerate(lines)
              if line.strip() in events}
    if len(fields) != len(events):
        raise ValueError("Detector decision points changed. Update the trace before use.")
    return target.__code__, fields


def trace(detector, profile, pixels, sphere_x):
    """Read branch locals at the production detector's actual decision points."""
    code, fields = trace_lines()
    measurements = {"candidates": []}

    def read_locals(frame, event, _):
        if event != "line" or frame.f_lineno not in fields:
            return read_locals
        keys = fields[frame.f_lineno]
        local = frame.f_locals
        values = {key: local[key] for key in keys}
        if keys[0] == "center":
            values["score_sum"] = local["scores"][local["center"]]
            measurements["candidates"].append(values)
        elif keys[0] == "vertical":
            measurements["candidates"][-1].update(values)
        elif keys[0] != "best" or "best" not in measurements:
            measurements.update(values)
            if keys[0] == "best":
                left, right = sphere_x
                scores = local["scores"]
                center = max(range(left, right + 1), key=scores.__getitem__)
                measurements["sphere_window"] = {"center": center, "score_sum": scores[center]}
        return read_locals

    previous = sys.gettrace()
    sys.settrace(lambda frame, event, _: read_locals if frame.f_code == code else None)
    try:
        detector.update(profile, roi_pixels=pixels)
    finally:
        sys.settrace(previous)
    return measurements


def replay(frames, reference, params, variant, sphere_x, *, trace_all=False):
    top, bottom, polarity, snr_min = variant
    roi = slice(top - ROI_TOP, bottom - ROI_TOP)
    background = reference[roi].mean(axis=0).astype(np.uint8)
    detector = ProfileDetector(background, dict(params, polarity=polarity, snr_min=snr_min))
    locations = []
    decisions = Counter()
    for frame in frames:
        pixels = np.ascontiguousarray(frame[roi])
        profile = pixels.mean(axis=0).astype(np.uint8)
        if trace_all:
            details = trace(detector, profile, pixels.tobytes(), sphere_x)
            if detector.found:
                decisions["found"] += 1
            elif "threshold" not in details:
                decisions["peak_below_snr"] += 1
            elif not details["candidates"]:
                decisions["window_below_snr"] += 1
            elif not any("vertical" in candidate for candidate in details["candidates"]):
                decisions["horizontal_width"] += 1
            else:
                decisions["vertical_width"] += 1
        else:
            detector.update(profile, roi_pixels=pixels.tobytes())
        if detector.found:
            locations.append(detector.u)
    pixels = np.median(frames[:, roi], axis=0).astype(np.uint8)
    detail = trace(detector, pixels.mean(axis=0).astype(np.uint8), pixels.tobytes(), sphere_x)
    return {"frames": len(frames), "found": len(locations),
            "found_near_sphere": sum(sphere_x[0] <= x <= sphere_x[1] for x in locations),
            "mean_x": float(np.mean(locations)) if locations else None,
            "terminal_decisions": dict(decisions),
            "median_trace": detail}


def scene_detail(frames, empty, bounds):
    xl, xr, yt, yb = bounds
    median = np.median(frames, axis=0)
    difference = median - empty
    ball = difference[yt - ROI_TOP:yb - ROI_TOP + 1, xl:xr + 1]
    dark = np.maximum(-ball, 0).sum(axis=0)
    bright = np.maximum(ball, 0).sum(axis=0)
    x = np.arange(xl, xr + 1)

    # Find the ridge positions independently of the sphere in two side bands.
    quiet = np.r_[75:250, 375:560]
    edges = {}
    for label, frame in (("ball", median), ("empty", empty)):
        gradient = np.diff(frame[:, quiet].mean(axis=1))
        edges[label] = {
            "upper": int(np.argmin(gradient[:13])) + ROI_TOP,
            "lower": int(np.argmax(gradient[30:])) + 30 + ROI_TOP,
        }
    residual = difference[:, quiet]
    return {
        "silhouette_bounds": bounds, "outline_midpoint_x": (xl + xr) / 2,
        "unfitted_dark_mass_x": float(np.average(x, weights=dark)),
        "unfitted_bright_mass_x": float(np.average(x, weights=bright)),
        "same_light_track_edges": edges,
        "non_ball_median_gray_delta": float(np.median(residual)),
        "non_ball_spatial_delta_p95": float(np.percentile(np.abs(residual - np.median(residual)), 95)),
    }


def align_reference(reference, edges):
    """Map empty-slot rows to the two measured rail edges of the ball clip."""
    source = edges["empty"]
    target = edges["ball"]
    current_y = np.arange(len(reference)) + ROI_TOP
    source_y = (source["upper"] + (current_y - target["upper"])
                * (source["lower"] - source["upper"])
                / (target["lower"] - target["upper"]) - ROI_TOP)
    source_y = np.clip(source_y, 0, len(reference) - 1)
    lower = source_y.astype(int)
    upper = np.minimum(lower + 1, len(reference) - 1)
    fraction = (source_y - lower)[:, None]
    return (1 - fraction) * reference[lower] + fraction * reference[upper]


def analyze(data):
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    params = manifest["params"]
    clips = {}
    for name in ("static", "lighting"):
        with np.load(data / f"track-{name}.npz") as archive:
            clips.update({key: archive[key] for key in archive if key.endswith(("-0", "-empty"))})
    empty = {light: clips[light + "-empty"][:60].mean(axis=0) for light in SILHOUETTES}
    output = {}
    for light, bounds in SILHOUETTES.items():
        ball = clips[light + "-0"]
        detail = scene_detail(ball, empty[light], bounds)
        detail["variants"] = {}
        for name, variant in VARIANTS.items():
            detail["variants"][name] = replay(
                ball, empty[light], params, variant, bounds[:2], trace_all=name in ("baseline", "track")
            )
        detail["normal_reference"] = replay(ball, empty["normal"], params, VARIANTS["track"], bounds[:2])
        aligned = align_reference(empty[light], detail["same_light_track_edges"])
        detail["rail_aligned_reference"] = replay(ball, aligned, params, VARIANTS["track"], bounds[:2])
        detail["empty_controls"] = {
            name: replay(clips[light + "-empty"][60:], empty[light], params, variant, bounds[:2])["found"]
            for name, variant in VARIANTS.items()
        }
        output[light] = detail
    return {"variants": VARIANTS, "lights": output}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(analyze(args.data), indent=2) + "\n", encoding="utf-8")
