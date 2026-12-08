"""Detector contest benchmark.  python tools/detector_bench/bench.py [detector ...] [--ref startup]

A detector is tools/detector_bench/detectors/<name>.py exposing make(ctx) -> object with
  set_reference(frames)  # uint8 (N,48,640) empty-channel frames, same setup (may ignore)
  detect(roi) -> (found: bool, x: float)   # roi uint8 (48,640); x in ROI pixels
and a module string K230_OPS describing the per-frame operations on the board.
Detectors may keep state between frames of one clip (a fresh object per clip).
"""
import argparse
import importlib
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data import CONTEXT, load_all  # noqa: E402

ENTER_EXIT_VISIBLE = (25, 122)      # 0-based first/last frame with the ball visible (dorm enter-exit)
STARTUP_REF = {"bracket": "bracket/empty-normal", "dorm": "dorm/normal-empty"}
JUMP_PX = 80


def run_clip(mod, clip, ref_clip):
    det = mod.make(dict(CONTEXT[clip.session]))
    det.set_reference(ref_clip.frames[:60])
    frames = clip.frames[60:] if clip.kind == "empty" else clip.frames
    out = []
    t0 = time.perf_counter()
    for f in frames:
        found, x = det.detect(f)
        out.append(float(x) if found else None)
    return out, (time.perf_counter() - t0) * 1000 / len(frames)


def evaluate(name, ref_mode="matched", clips=None, by=None):
    mod = importlib.import_module("detectors." + name)
    res, ms = {}, []
    for c in clips:
        ref = by[STARTUP_REF[c.session]] if ref_mode == "startup" else by[c.ref]
        res[c.name], t = run_clip(mod, c, ref)
        ms.append(t)
    rep = {"detector": name, "ref": ref_mode, "pc_ms_per_frame": round(float(np.median(ms)), 3),
           "k230_ops": getattr(mod, "K230_OPS", "?")}
    for sess in ("bracket", "dorm"):
        s = {}
        ball = [c for c in clips if c.session == sess and c.kind == "ball" and not c.note.startswith("ball cut")]
        rate = {c.name: sum(v is not None for v in res[c.name]) / len(res[c.name]) for c in ball}
        ns = [r for k, r in rate.items() if by[k].light != "side"]
        sd = [r for k, r in rate.items() if by[k].light == "side"]
        s["detect_nonside_mean"] = round(float(np.mean(ns)), 4)
        s["detect_nonside_min"] = round(float(np.min(ns)), 4)
        s["detect_side_mean"] = round(float(np.mean(sd)), 4) if sd else None
        empty = [c for c in clips if c.session == sess and c.kind == "empty"]
        fp = sum(sum(v is not None for v in res[c.name]) for c in empty)
        s["false_pos"] = "%d/%d" % (fp, sum(len(res[c.name]) for c in empty))
        jit = [float(np.std([v for v in res[c.name] if v is not None])) for c in ball
               if sum(v is not None for v in res[c.name]) >= 20]
        s["jitter_sd_px_median"] = round(float(np.median(jit)), 3) if jit else None
        s["jitter_sd_px_max"] = round(float(np.max(jit)), 3) if jit else None
        s["per_clip"] = {k: {"rate": round(r, 3),
                             "mean_x": (round(float(np.mean([v for v in res[k] if v is not None])), 2)
                                        if r > 0 else None)} for k, r in rate.items()}
        rep[sess] = s
    # lighting invariance, ball untouched (bracket fixed groups), ruler-drift corrected
    li = {}
    for g in ("fixed+0", "fixed-100", "fixed+100"):
        mem = [c for c in clips if c.group == g]
        xs = {}
        for c in mem:
            v = [x for x in res[c.name] if x is not None]
            if len(v) >= 0.5 * len(res[c.name]):
                xs[c.light] = float(np.mean(v)) - c.dx
        core = [xs[k] for k in ("normal", "off", "diffuse") if k in xs]
        li[g] = {"spread_px_normal_off_diffuse": round(max(core) - min(core), 2) if len(core) == 3 else None,
                 "side_minus_diffuse_px": (round(xs["side"] - xs["diffuse"], 2)
                                           if "side" in xs and "diffuse" in xs else None),
                 "lights_ok": sorted(xs)}
    rep["light_invariance"] = li
    # motion
    ee = res["dorm/enter-exit"]
    idx = [i for i, v in enumerate(ee) if v is not None]
    rep["enter_exit"] = {"first": idx[0] if idx else None, "last": idx[-1] if idx else None,
                         "visual": ENTER_EXIT_VISIBLE,
                         "false_outside": sum(1 for i in idx if not ENTER_EXIT_VISIBLE[0] <= i <= ENTER_EXIT_VISIBLE[1])}
    mot = {}
    for c in clips:
        if c.kind != "motion":
            continue
        v = res[c.name]
        f = [x for x in v if x is not None]
        jumps = sum(1 for a, b in zip(v, v[1:]) if a is not None and b is not None and abs(a - b) > JUMP_PX)
        mot[c.name] = {"found": round(len(f) / len(v), 3), "jumps": jumps}
    rep["motion"] = mot
    return rep, res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("detectors", nargs="*")
    ap.add_argument("--ref", choices=("matched", "startup"), default="matched")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    names = a.detectors or sorted(p.stem for p in (Path(__file__).parent / "detectors").glob("*.py")
                                  if not p.stem.startswith("_"))
    clips, by = load_all()
    reps = {}
    for n in names:
        rep, res = evaluate(n, a.ref, clips, by)
        reps[n] = rep
        print(json.dumps({k: v for k, v in rep.items() if k not in ("bracket", "dorm")}, ensure_ascii=False))
        for sess in ("bracket", "dorm"):
            print("  ", sess, json.dumps({k: v for k, v in rep[sess].items() if k != "per_clip"}))
    if a.out:
        a.out.write_text(json.dumps(reps, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
