"""Build A-2 training originals and a first per-frame roll correction."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil

import cv2
import numpy as np


ROI_Y = 82
WIDTH, HEIGHT, STRIP_HEIGHT = 640, 360, 187
X = np.arange(48, 593, 16)
CENTER_X = (WIDTH - 1) / 2
# Search the lower edge of the bright top rim, across the middle of the strip.
CENTER_ROWS = np.arange(47, 128)
SLOPES = np.arange(-0.16, 0.1601, 0.005)
GRID = np.rint(CENTER_ROWS[None, :, None] +
               SLOPES[:, None, None] * (X - CENTER_X)).astype(int)
GRID = np.clip(GRID, 2, STRIP_HEIGHT - 3)


def rail_angle(strip):
    profiles = cv2.blur(strip.astype(np.float32), (17, 1))[:, X]
    score = np.zeros_like(profiles)
    score[2:-2] = profiles[:-4] - profiles[4:]
    # The bright rim followed by the dark lower edge distinguishes it from the ruler.
    score[6:-2] += 0.28 * np.maximum(0, profiles[4:-4] - profiles[:-8])
    strengths = score[GRID, np.arange(len(X))]
    consensus = np.median(strengths, axis=-1)
    j, k = np.unravel_index(np.argmax(consensus), consensus.shape)
    rows = GRID[j, k]
    candidates = np.clip(rows + np.arange(-2, 3)[:, None], 2, len(strip) - 3)
    values = score[candidates, np.arange(len(X))]
    peaks = candidates[np.argmax(values, axis=0), np.arange(len(X))]
    good = values.max(axis=0) >= 12
    if good.sum() < 25 or consensus[j, k] < 20:
        raise ValueError("upper rail fit has insufficient edge support")
    slope, intercept = np.polyfit(X[good], peaks[good], 1)
    residual = np.abs(peaks - (slope * X + intercept))
    good &= residual <= 2.2
    if good.sum() < 24:
        raise ValueError("upper rail fit has insufficient line support")
    slope, intercept = np.polyfit(X[good], peaks[good], 1)
    return np.degrees(np.arctan(slope)), slope * CENTER_X + intercept


def warp(frame, angle, padding):
    h, w = frame.shape
    m = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), float(angle), 1)
    m[:, 2] += padding
    corrected = cv2.warpAffine(frame, m, (w + 2 * padding, h + 2 * padding),
                               flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    return corrected, m


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare(source, output):
    cv2.setNumThreads(1)
    original = output / "original"
    corrected = output / "rectified"
    for folder in (original, corrected):
        folder.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    rows = manifest["segments"]
    expected = {"E0", "C0", "Cminus3", "Cplus3", "Cminus5", "Cplus5", "Cminus7",
                "Cplus7", "T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "E1", "R"}
    assert len(rows) == len(expected) and {row["segment"] for row in rows} == expected
    adjs = []
    for row in rows:
        segment = row["segment"]
        src = source / segment
        preview = src / "preview.pgm"
        npz = src / "track-frames.npz"
        assert row["roi_xywh"] == [0, ROI_Y, WIDTH, STRIP_HEIGHT]
        for file in (preview, npz):
            assert sha(file) == row["sha256"][file.name], file
        dest = original / segment
        dest.mkdir(exist_ok=True)
        for name in ("preview.pgm", "track-frames.npz", "capture-info.json", "verified.json"):
            shutil.copy2(src / name, dest / name)
            assert sha(src / name) == sha(dest / name), name
        with np.load(npz, allow_pickle=False) as archive:
            frames, ticks = archive["frames"], archive["elapsed_s"]
        assert frames.shape == (row["frames"], STRIP_HEIGHT, WIDTH) and frames.dtype == np.uint8
        assert len(ticks) == len(frames) and np.isfinite(ticks).all() and np.all(np.diff(ticks) > 0)
        still = cv2.imread(str(preview), cv2.IMREAD_GRAYSCALE)
        assert still.shape == (HEIGHT, WIDTH)
        dest = corrected / segment
        dest.mkdir(exist_ok=True)
        padding = 40
        adjs_for_frames = np.empty(len(frames), dtype=np.float32)
        residuals = np.empty(len(frames), dtype=np.float32)
        transforms = np.empty((len(frames), 2, 3), dtype=np.float64)
        result = np.empty((len(frames), STRIP_HEIGHT + 2 * padding, WIDTH + 2 * padding),
                          dtype=np.uint8)
        for i, frame in enumerate(frames):
            try:
                angle, _ = rail_angle(frame)
            except ValueError as exc:
                raise ValueError(f"{segment} frame {i}: {exc}") from exc
            adjs_for_frames[i] = angle
            assert abs(angle) <= 6.5, (segment, i, angle)
            result[i], transforms[i] = warp(frame, angle, padding)
            core = result[i, padding:padding + STRIP_HEIGHT, padding:padding + WIDTH]
            residuals[i], _ = rail_angle(core)
        angle, _ = rail_angle(still[ROI_Y:ROI_Y + STRIP_HEIGHT])
        fixed, preview_transform = warp(still, angle, padding)
        assert abs(angle) <= 6.5 and cv2.imwrite(str(dest / "preview.pgm"), fixed)
        path = dest / "track-frames.npz"
        np.savez_compressed(path, frames=result, elapsed_s=ticks, affine_src_to_rectified=transforms,
                            image_angle_deg=adjs_for_frames, residual_angle_deg=residuals)
        with np.load(path, allow_pickle=False) as check:
            assert np.array_equal(check["elapsed_s"], ticks)
            assert np.array_equal(check["frames"], result)
            assert np.array_equal(check["affine_src_to_rectified"], transforms)
        adjusted = deepcopy(row)
        adjusted["source_roi_xywh"] = adjusted.pop("roi_xywh")
        adjusted["source_channel"] = adjusted.pop("channel")
        adjusted["corrected_strip_wh"] = [WIDTH + 2 * padding, STRIP_HEIGHT + 2 * padding]
        adjusted["corrected_preview_wh"] = [WIDTH + 2 * padding, HEIGHT + 2 * padding]
        adjusted["preview_affine_src_to_rectified"] = preview_transform.tolist()
        adjusted["preview_angle_deg"] = angle
        adjusted["angle_before_deg"] = {
            "min": float(adjs_for_frames.min()), "max": float(adjs_for_frames.max()),
            "abs_p95": float(np.percentile(np.abs(adjs_for_frames), 95)),
        }
        adjusted["angle_after_abs_p95_deg"] = float(np.percentile(np.abs(residuals), 95))
        adjusted["angle_after_abs_max_deg"] = float(np.max(np.abs(residuals)))
        adjusted["sha256"] = {p.name: sha(p) for p in (path, dest / "preview.pgm")}
        adjs.append(adjusted)
        print(segment, row["frames"], adjusted["angle_before_deg"], "after max",
              adjusted["angle_after_abs_max_deg"], flush=True)
    shutil.copy2(source / "manifest.json", original / "manifest.json")
    assert sha(source / "manifest.json") == sha(original / "manifest.json")
    dump(corrected / "manifest.json", {
        "dataset_role": "training", "variant": "rectified",
        "ruler_note": manifest["ruler_note"],
        "interpolation": "bilinear", "outside_original": 0,
        "coordinate_system": "x, y are zero-based pixel coordinates; affine maps source to output",
        "segments": adjs,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.source, args.output)
