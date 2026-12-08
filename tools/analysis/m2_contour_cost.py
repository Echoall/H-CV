"""Summarize the isolated K230 ROI benchmark, in microseconds."""

import argparse
import json
from pathlib import Path

import numpy as np


def analyze(log):
    timings = {}
    conditions = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("HCV_CONTOUR_US,"):
            _, stage, *values = line.split(",")
            timings[stage] = np.array([int(value) for value in values])
        if line.startswith("HCV_CONTOUR_COST,"):
            conditions = {name: int(value) for name, value in
                          (pair.split("=") for pair in line.split(",")[1:])}
    if set(timings) != {"copy", "gaussian", "horizontal", "arc_one", "arc_three"}:
        raise ValueError("missing board benchmark stages")
    if any(len(values) != conditions["total"] for values in timings.values()):
        raise ValueError("incomplete board benchmark")
    timings["filters"] = timings["copy"] + timings["gaussian"] + timings["horizontal"]
    timings["filters_and_one_arc"] = timings["filters"] + timings["arc_one"]
    timings["filters_and_three_arcs"] = timings["filters"] + timings["arc_three"]
    return {"conditions": conditions, "timing_us": {
        name: {key: float(value) for key, value in zip(("p50", "p95", "max"), np.percentile(samples, (50, 95, 100)))}
        for name, samples in timings.items()
    }}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze(args.log), indent=2))
