"""Replay the 2026-12-08 USB recordings through the production detector on a PC."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "k230"))

from hcv.detect_profile import ProfileDetector
from protocol.python.hcv_proto import decode_status


RUNS = {
    "roll-lr": "180206-186192",
    "roll-rl": "180906-486703",
    "roll-turn": "181240-032894",
    "enter-exit": "181634-867038",
    "roll-dim": "182909-459532",
    "normal-0": "184602-060842",
    "minus-5": "185117-524933",
    "plus-5": "185453-092883",
    "minus-10": "185738-514478",
    "plus-10": "190021-316001",
    "minus-12": "190310-214017",
    "plus-12": "190600-018809",
    "normal-empty": "190939-962614",
    "dim-empty": "191038-743099",
    "dim-0": "191152-877685",
    "side-empty": "191349-347625",
    "side-0": "191455-544946",
}
REFERENCES = {"roll-dim": "dim-empty", "dim-0": "dim-empty", "side-0": "side-empty",
              "dim-empty": "dim-empty", "side-empty": "side-empty"}
GEOMETRIES = {"baseline": (150, 198), "track": (148, 191)}
CONFIG = ROOT / "reports/data/M1/m1-config.json"
ROI_TOP, ROI_BOTTOM = 148, 198


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def load_clip(path):
    with np.load(path) as archive:
        return archive["frames"], archive["elapsed_s"]


def replay(output, runs, roi_archive):
    output.mkdir(parents=True, exist_ok=True)
    params = json.loads(CONFIG.read_text(encoding="utf-8"))["detector"]["params"]
    paths = {label: runs / f"20261208-{stamp}-ball-roll" / "source-frames.npz"
             for label, stamp in RUNS.items()}
    manifest_path = output / "manifest.json"
    if roi_archive is not None:
        clips = {}
        for path in sorted(roi_archive.glob("track-*.npz")):
            with np.load(path) as archive:
                clips.update({name: (archive[name], archive[name + "_seconds"])
                              for name in RUNS if name in archive})
        clips = {name: clips[name] for name in RUNS}
        manifest = json.loads((roi_archive / "manifest.json").read_text(encoding="utf-8"))["clips"]
    else:
        clips = {}
        manifest = {}
        for name, path in paths.items():
            frames, seconds = load_clip(path)
            clips[name] = (frames[:, ROI_TOP:ROI_BOTTOM].copy(), seconds)
            manifest[name] = {"run": path.parent.name, "frames": len(frames),
                              "source_sha256": digest(path),
                              "video_sha256": digest(path.with_name("ball-roll.mp4")),
                              "capture": json.loads(path.with_name("capture.json").read_text())}
    refs = {}
    for name in ("normal-empty", "dim-empty", "side-empty"):
        frames, _ = clips[name]
        refs[name] = frames[:60].mean(axis=0)
    with (output / "replay.csv").open("w", encoding="utf-8", newline="") as stream:
        csv_out = csv.writer(stream)
        csv_out.writerow(("clip", "geometry", "reference", "frame", "seconds",
                          "found", "u_px", "quality", "roi_mean_gray"))
        for name, (frames, seconds) in clips.items():
            ref_names = dict.fromkeys(("normal-empty", REFERENCES.get(name, "normal-empty")))
            for geometry, (top, bottom) in GEOMETRIES.items():
                top -= ROI_TOP
                bottom -= ROI_TOP
                for ref_name in ref_names:
                    reference = refs[ref_name][top:bottom].mean(axis=0).astype(np.uint8)
                    detector = ProfileDetector(reference, params)
                    for idx, (frame, sec) in enumerate(zip(frames, seconds), start=1):
                        # Hold out the first 60 frames whenever this clip supplied the reference.
                        if name == ref_name and idx <= 60:
                            continue
                        roi = np.ascontiguousarray(frame[top:bottom])
                        profile = roi.mean(axis=0).astype(np.uint8)
                        detector.update(profile, roi_pixels=roi.tobytes())
                        csv_out.writerow((name, geometry, ref_name, idx, round(float(sec), 6),
                                          int(detector.found), round(detector.u, 5) if detector.found else "",
                                          detector.quality, round(float(profile.mean()), 4)))
    manifest_path.write_text(
        json.dumps({"replay_roi_rows": GEOMETRIES, "reference_frames": 60,
                    "params": params, "clips": manifest}, indent=2), encoding="utf-8"
    )


def summarize(output):
    groups = {}
    with (output / "replay.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            key = (row["clip"], row["geometry"], row["reference"])
            groups.setdefault(key, []).append(row)
    with (output / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        csv_out = csv.writer(stream)
        csv_out.writerow(("clip", "geometry", "reference", "frames", "found", "mean_u_px",
                          "std_u_px", "min_u_px", "max_u_px", "mean_gray"))
        for key, rows in groups.items():
            u = np.array([float(row["u_px"]) for row in rows if row["found"] == "1"])
            position = tuple(round(float(f(u)), 4) for f in
                             (np.mean, np.std, np.min, np.max)) if len(u) else ("",) * 4
            gray = np.mean([float(row["roi_mean_gray"]) for row in rows])
            csv_out.writerow((*key, len(rows), len(u), *position, round(float(gray), 4)))
    polarity_log = output / "polarity.log"
    if polarity_log.is_file():
        status = []
        for line in polarity_log.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("HCV_STATUS_HEX,"):
                data = line.split(",", 1)[1]
                status.append(decode_status(bytes.fromhex(data)))
        (output / "status-decoded.json").write_text(json.dumps(status, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--runs", type=Path, default=ROOT / "station/bench/runs")
    parser.add_argument("--roi-archive", type=Path)
    parser.add_argument("--summarize-only", action="store_true")
    args = parser.parse_args()
    if not args.summarize_only:
        replay(args.output, args.runs, args.roi_archive)
    summarize(args.output)
