"""Compare absolute pixel residuals with legacy and contour M2 detection."""

import argparse
import csv
import io
import json
from pathlib import Path
import zipfile

import cv2
import numpy as np

from m2_contour_replay import ContourDetector
from m2_dorm_replay import CONFIG, ProfileDetector, REFERENCES, RUNS


def absolute_profile(frame, reference, diameter_px, minimum, smooth_columns=0.0):
    residual = np.abs(frame.astype(np.float32) - reference).mean(axis=0)
    baseline = float(np.median(residual))
    profile = residual - baseline
    if smooth_columns:
        window = 2 * round(diameter_px * smooth_columns / 2) + 1
        profile = cv2.blur(profile[None, :], (window, 1))[0]
    peak = int(np.argmax(profile))
    strength = float(profile[peak])
    if strength < minimum:
        return None, strength, 0.0
    left = right = peak
    half = strength / 2
    while left > 0 and profile[left - 1] >= half:
        left -= 1
    while right + 1 < len(profile) and profile[right + 1] >= half:
        right += 1
    # A clipped component lacks one edge and its midpoint would be misleading.
    if left == 0 or right == len(profile) - 1:
        return None, strength, float(right - left + 1)
    x0 = left - (profile[left] - half) / (profile[left] - profile[left - 1])
    x1 = right + (profile[right] - half) / (profile[right] - profile[right + 1])
    width = float(x1 - x0)
    if 0.55 * diameter_px <= width <= 1.5 * diameter_px:
        return float((x0 + x1) / 2), strength, width
    return None, strength, width


def load_clips(data):
    dorm, bracket = data / "dorm-20261208", data / "bracket-20261208"
    clips = {}
    for group in ("motion", "static", "lighting"):
        with np.load(dorm / f"track-{group}.npz") as archive:
            for name in RUNS:
                if name in archive:
                    light = REFERENCES.get(name, "normal-empty")
                    clips["dorm/" + name] = (archive[name], "dorm/" + light,
                                             name.endswith("empty"), None)
    manifest = json.loads((bracket / "manifest.json").read_text(encoding="utf-8"))
    for row in manifest:
        group = row["placement"]
        light = row["light"]
        if group == "fixed":
            group += "-" + light
        with zipfile.ZipFile(bracket / (group + ".zip")) as bundle:
            path = row["session_dir"] + "/track-frames.npz"
            with np.load(io.BytesIO(bundle.read(path))) as archive:
                clips["bracket/" + row["session_dir"]] = (
                    archive["frames"], "bracket/empty-" + light, row["placement"] == "empty", row,
                )
    return clips


def summary(values):
    indices = [i for i, x in enumerate(values) if x is not None]
    found = [values[i] for i in indices]
    return {"count": len(found), "first": indices[0] if indices else None,
            "last": indices[-1] if indices else None,
            "mean_x": float(np.mean(found)) if found else None,
            "sd_x": float(np.std(found)) if found else None}


def evaluate(data, out, diameter, minimum, smooth_columns):
    out.mkdir(parents=True, exist_ok=True)
    clips = load_clips(data)
    refs = {("bracket/" + row["label"] if row else key): frames[:60].mean(axis=0)
            for key, (frames, _, empty, row) in clips.items() if empty}
    params = json.loads(CONFIG.read_text(encoding="utf-8"))["detector"]["params"]
    contour = ContourDetector(diameter / 2)
    results = {}
    with (out / "frames.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("clip", "frame_0_based", "absolute_x", "absolute_peak_gray",
                         "absolute_width_px", "legacy_x", "contour_x", "board_valid"))
        for name, (frames, background, empty, row) in clips.items():
            # The absolute-difference path uses the trough band, above the ruler.
            abs_rows = slice(18, 58) if row else slice(2, 41)
            compare_rows = slice(20, 68) if row else slice(0, 43)
            profile = ProfileDetector(refs[background][compare_rows].mean(axis=0).astype(np.uint8), params)
            detections = {"absolute": [], "legacy": [], "contour": []}
            paired = []
            start = 60 if empty else 0
            for i, frame in enumerate(frames[start:], start):
                crop = np.ascontiguousarray(frame[compare_rows])
                profile.update(crop.mean(axis=0).astype(np.uint8), roi_pixels=crop.tobytes())
                outline = contour.detect(crop).get("x")
                absolute, peak, width = absolute_profile(
                    frame[abs_rows], refs[background][abs_rows], diameter, minimum, smooth_columns)
                legacy = profile.u if profile.found else None
                for method, x in zip(detections, (absolute, legacy, outline)):
                    detections[method].append(x)
                if absolute is not None and outline is not None:
                    paired.append(absolute - outline)
                writer.writerow((name, i, absolute, peak, width, legacy, outline, ""))
            results[name] = {"label": row["label"] if row else name.split("/")[1],
                             "frames_evaluated": len(frames) - start, "first_test_frame": start,
                             **{method: summary(xs) for method, xs in detections.items()},
                             "absolute_minus_contour": summary(paired)}

        for number, directory in enumerate(sorted((data / "bracket-20261208").glob("*-transition-*")), 1):
            name = "transition/" + directory.name
            with (directory / "capture.bin").open("rb") as file:
                magic, width, height, count = file.readline().split()
                width, height, count = map(int, (width, height, count))
                if magic != b"HCV1":
                    raise ValueError("unexpected synchronized capture format")
                records = np.frombuffer(file.read(), dtype=np.uint8).reshape(count, 19 + width * height)
                frames = records[:, 19:].reshape(count, height, width)
            with (directory / "ball.csv").open(encoding="utf-8", newline="") as file:
                valid = [bool(int(row["status"]) & 1) for row in csv.DictReader(file)]
            # First frames are empty before the operator enters. Lower rows contain ruler pixels.
            ref = frames[:(8 if number == 1 else 40), :8].mean(axis=0)
            detected = []
            for i, (frame, flag) in enumerate(zip(frames, valid, strict=True)):
                x, peak, span = absolute_profile(frame[:8], ref, diameter / 4, minimum, smooth_columns)
                detected.append(x)
                writer.writerow((name, i, None if x is None else 4 * x + 1.5,
                                 peak, span * 4, "", "", int(flag)))
            results[name] = {"frames_evaluated": count, "first_test_frame": 0,
                             "absolute_native_160px": summary(detected), "board_valid": summary(
                                 [None if not flag else 0 for flag in valid]
                             )}
            del results[name]["board_valid"]["mean_x"], results[name]["board_valid"]["sd_x"]
    (out / "summary.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--px-per-mm", type=float, required=True)
    parser.add_argument("--diameter-mm", type=float, required=True)
    parser.add_argument("--minimum-contrast", type=float, default=6)
    parser.add_argument("--smooth-columns", type=float, default=0,
                        help="optional column box filter width, in sphere diameters")
    args = parser.parse_args()
    if min(args.px_per_mm, args.diameter_mm, args.minimum_contrast) <= 0:
        parser.error("scale, diameter and contrast must be positive")
    evaluate(args.data, args.output, args.px_per_mm * args.diameter_mm,
             args.minimum_contrast, args.smooth_columns)
