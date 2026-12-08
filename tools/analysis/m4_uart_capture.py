"""Recompute link timing and integrity from the K230 UART write capture."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from protocol.python.hcv_proto import MSG_BALL, MSG_STATUS, StreamParser, decode_ball, decode_status


def analyze(raw):
    parser = StreamParser()
    frames = parser.feed(raw)
    balls = [decode_ball(frame) for frame in frames if frame.msgid == MSG_BALL]
    status = [decode_status(frame) for frame in frames if frame.msgid == MSG_STATUS]
    if len(balls) < 2 or not status:
        raise ValueError("missing BALL or STATUS evidence")
    intervals = [(b["t_cap_ms"] - a["t_cap_ms"]) & 0xffff for a, b in zip(balls, balls[1:])]
    span_ms = sum(intervals)
    fps_fields = [row["fps_x10"] / 10 for row in status[1:]]
    calibration_ids = sorted({row["calib_id"] for row in status})
    checks = {
        "sixty_seconds": span_ms >= 60000,
        "ball_around_57_hz": 55 < 1000 * len(intervals) / span_ms < 60,
        "status_around_2_hz": 1.9 <= 1000 * len(status) / span_ms <= 2.1,
        "contiguous_and_clean": not any((parser.lost_frames, parser.sync_drops, parser.crc_errors,
                                         parser.length_errors, parser.buffer)),
        "trial_lut": calibration_ids == [0xF001] and all(row["status"] & 4 for row in balls),
        "ready": all(row["err"] == 0 and row["state"] == 2 for row in status),
        "status_fps": bool(fps_fields) and all(0 < value <= 60 for value in fps_fields)
                      and 55 < median(fps_fields) < 60,
    }
    return {
        "passed": all(checks.values()), "checks": checks, "sha256": sha256(raw).hexdigest(),
        "bytes": len(raw), "span_ms": span_ms, "ball_frames": len(balls), "status_frames": len(status),
        "ball_hz": 1000 * len(intervals) / span_ms, "status_hz": 1000 * len(status) / span_ms,
        "max_ball_gap_ms": max(intervals), "crc_errors": parser.crc_errors, "lost_frames": parser.lost_frames,
        "length_errors": parser.length_errors, "sync_drops": parser.sync_drops, "trailing_bytes": len(parser.buffer),
        "valid_ball": sum(bool(row["status"] & 1) for row in balls), "calib_ids": calibration_ids,
        "status_fps_median": median(fps_fields) if fps_fields else None,
        "status_fps_min": min(fps_fields, default=None), "status_fps_max": max(fps_fields, default=None),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = analyze(args.input.read_bytes())
    rendered = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    raise SystemExit(int(not result["passed"]))
