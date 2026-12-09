"""Recompute the paired K230 timing replay from serial logs and per-frame timings."""

import argparse
import json
from math import ceil
from pathlib import Path
from struct import iter_unpack


def fields(line):
    return dict(item.split("=", 1) for item in line.split(",")[1:] if "=" in item)


def one(lines, prefix):
    rows = [line for line in lines if line.startswith(prefix + ",")]
    if len(rows) != 1:
        raise ValueError(f"expected one {prefix} record, found {len(rows)}")
    return rows[0]


def analyze(directory):
    dump = (directory / "process-replay.log").read_text(encoding="utf-8", errors="replace")
    runs = {}
    for block in dump.split("HCV_A2_PROCESS_BEGIN,")[1:]:
        name, _, text = block.partition("\n")
        if name not in ("fixed", "ruler") or name in runs:
            raise ValueError(f"unexpected or duplicate mode {name!r}")
        lines = text.splitlines()
        if one(lines, "HCV_A2_PROCESS_RETURNED") != f"HCV_A2_PROCESS_RETURNED,{name}":
            raise ValueError(f"unexpected run return for {name}")
        summary = fields(one(lines, "HCV_M1_SUMMARY"))
        span = int(one(lines, "HCV_M1_CAPTURE_SPAN_US").split(",")[1])
        windows = [fields(line) for line in lines if line.startswith("HCV_M1_SAMPLE,")]
        rounds = [fields(line) for line in lines if line.startswith("HCV_M1_ROUND,")]
        frames = int(summary["frames"])
        timings = sorted(item[0] for item in iter_unpack("<I", (directory / f"{name}-process-us.bin").read_bytes()))
        if not timings or timings[0] == 0 or len(timings) != frames or sum(int(w["frames"]) for w in windows) != frames:
            raise ValueError(f"process samples do not cover all {name} frames")
        if sum(int(r["frames"]) for r in rounds) != frames or rounds[-1].get("final") != "1":
            raise ValueError(f"round logs do not cover all {name} frames")
        pauses = [int(row["gc_us"]) for row in rounds if int(row["gc_us"]) > 0]
        valid = frames
        if name == "ruler":
            geometry = fields(one(lines, "HCV_A2_GEOMETRY"))
            if int(geometry["frames"]) != frames:
                raise ValueError("ruler geometry count differs from process count")
            valid = int(geometry["valid"])
        runs[name] = {
            "frames": frames, "span_us": span, "valid_geometry_frames": valid,
            "found": int(summary["found"]), "valid_ball_frames": int(summary["valid"]),
            "gc_count": len(pauses), "gc_total_us": sum(pauses), "gc_max_us": max(pauses, default=0),
            "process_us": {
                **{f"p{q}": timings[ceil(q * frames / 100) - 1] for q in (50, 95, 99)},
                "max": timings[-1],
            },
            "max_regular_window_p95_us": max(int(w["process"].split("/")[1]) for w in windows if int(w["frames"]) >= 16),
            "parser_clean": int(summary["rx_crc"]) == int(summary["rx_len"]) == 0,
        }
    fixed, ruler = runs["fixed"], runs["ruler"]
    runs["checks"] = {
        "five_minutes_each": min(r["span_us"] for r in (fixed, ruler)) >= 300_000_000,
        "process_p95_within_6ms": ruler["process_us"]["p95"] <= 6000,
        "all_frames_have_valid_geometry": ruler["valid_geometry_frames"] == ruler["frames"],
        "gc_count_no_higher": ruler["gc_count"] <= fixed["gc_count"],
        "gc_total_no_higher": ruler["gc_total_us"] <= fixed["gc_total_us"],
    }
    return runs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(analyze(args.directory), indent=2)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    print(result)
