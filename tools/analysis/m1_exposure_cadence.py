"""Recompute the 1080p60 GC2093 pure-capture exposure A/B."""

import argparse
import json
from pathlib import Path

import numpy as np


def analyze(path):
    intervals = []
    exposures = {}
    cadence = None
    released = False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("HCV_INTERVALS,"):
            intervals.extend(int(value) for value in line.split(",")[1:])
        elif line.startswith("HCV_EXPOSURE,"):
            _, phase, ae, exposure = line.split(",")
            exposures[phase] = {"ae": ae == "True", "exposure_us": float(exposure)}
        elif line.startswith("HCV_CADENCE,"):
            cadence = tuple(int(value) for value in line.split(",")[1:])
        elif line == "HCV_CADENCE_RELEASED":
            released = True
    if not released or set(exposures) != {"start", "end"} or cadence != (len(intervals), sum(intervals)):
        raise ValueError(f"incomplete or inconsistent capture: {path}")
    span = cadence[1]
    return {
        "intervals": len(intervals), "span_us": span, "fps": len(intervals) * 1e6 / span,
        "exposure": exposures,
        "interval_quantiles_us": dict(zip(("p5", "p50", "p95", "max"), map(float, np.percentile(intervals, (5, 50, 95, 100))))),
        "interval_counts": dict(zip(("under_15ms", "15_to_20ms", "20_to_30ms", "at_least_30ms"),
                                    map(int, np.histogram(intervals, bins=(0, 15_000, 20_000, 30_000, np.inf))[0]))),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    print(json.dumps({mode: analyze(args.data / f"{mode}.log") for mode in ("auto", "fixed")}, indent=2))
