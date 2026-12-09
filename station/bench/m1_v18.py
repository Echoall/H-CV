"""Single-board v1.8 M1 field measurement and offline assessment of its serial log."""
import argparse
from pathlib import Path
import re

from station.bench import bench, hubei
from tools.analysis.m1_board import analyze


MODULES = ("__init__", "calibration", "compat", "config", "detect_hybrid", "detect_profile", "guard", "health",
           "link_uart", "media_session_guard", "proto", "tracker")
RULER_MODULES = ("detect_ruler",)
MODES = {"720p90": (1280, 720, 90), "1080p60": (1920, 1080, 60)}


def prepare(run, *, combined=False, board_command=None, mode="720p90",
            config_directory=None, ruler_geometry=False):
    if board_command is None:
        board_command = bench.BOARD
    modules = MODULES + ("hubei_detection", "video_observation") if combined else MODULES
    if ruler_geometry:
        modules += RULER_MODULES
    files = [(f"k230/hcv/{name}.py", f"hcv/{name}.py") for name in modules]
    runner = "hubei_m1_runner.py" if combined else "main_hcv.py"
    config_name = "m1-config-1080p60.json" if mode == "1080p60" else "m1-config.json"
    if config_directory is None:
        config_directory = "m1_v18_1080p60" if mode == "1080p60" else "m1_v18"
    files.extend([("k230/main_hcv.py", runner),
                  ("reports/data/M1/" + config_name, config_directory + "/config.json")])
    for source, target in files:
        code, _, _ = run.command("upload-" + Path(target).name, board_command + [
            "put", str(bench.ROOT / source), "/sdcard/hcv/" + target, "--hiwonder-v18"], timeout=45)
        if code != 0:
            raise RuntimeError("板端文件核对失败：" + target)
    return "/sdcard/hcv/" + config_directory


def assess(path, expected_mode=None):
    metrics = analyze(path)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    starts = [s for s in lines if s.startswith("HCV_M1_BEGIN,")]
    if len(starts) != 1 or sum(s.startswith("HCV_M1_SUMMARY,") for s in lines) != 1:
        raise ValueError("需要单次完整长跑记录")
    summary = metrics["summary"]
    rounds = metrics.get("rounds", [])
    samples = [s for s in lines if s.startswith("HCV_M1_SAMPLE,")]
    recorded = re.search(r"\bmode=(\d+)x(\d+)x(\d+)(?:,|$)", starts[0])
    shape = tuple(map(int, recorded.groups())) if recorded else None
    if shape not in MODES.values() or (expected_mode is not None and shape != MODES[expected_mode]):
        raise ValueError("M1 日志中的传感器模式不符合本轮设定")
    width, height, fps = shape
    sensor = any(re.search(rf"find sensor gc2093.*output {width}x{height}@{fps}\b", s) for s in lines)
    spans = [int(s.split(",")[1]) for s in lines if s.startswith("HCV_M1_CAPTURE_SPAN_US,")]
    sample_count = sum(int(s.split(",", 2)[1].split("=")[1]) for s in samples)
    evidence = {
        "sensor_selected_" + next(name for name, mode in MODES.items() if mode == shape): sensor,
        "configured_m1": "detector_fast=1" in starts[0].split(","),
        "ten_minutes": summary["elapsed_us"] >= 600_000_000,
        "rounds_complete": bool(rounds and rounds[-1].get("final") == 1
                                and [r["round"] for r in rounds] == list(range(len(rounds)))
                                and sum(r["frames"] for r in rounds) == summary["frames"]),
        "process_windows_complete": bool(samples and all(",process=" in s for s in samples)
                                         and sample_count == summary["frames"]),
        "p95_within_6ms": 0 < metrics["max_sample_process_p95_us"] <= 6000,
        "parser_clean": summary.get("rx_crc") == summary.get("rx_len") == 0,
    }
    span = spans[0] if len(spans) == 1 else None
    evidence["capture_span_complete"] = span is not None and 600_000_000 <= span <= summary["elapsed_us"]
    metrics["checks"] = evidence
    metrics["frames_in_sample_windows"] = sample_count
    metrics["capture_span_us"] = span
    metrics["nominal_fps"] = fps
    metrics["wall_duration_dropped"] = None if span is None else max(0, span * fps // 1_000_000 - summary["frames"])
    timing = metrics.get("boundary_timing_us")
    if timing and span is not None and "active_us" in metrics:
        attributed = sum(timing[key] for key in ("pre_gc_log_us", "post_gc_log_us", "round_stats_us",
                                                   "round_log_us", "bookkeeping_us"))
        metrics["boundary_unattributed_us"] = span - metrics["active_us"] - metrics["inter_round_gc_us"] - attributed
    return metrics


def verify_modes(run, mode="720p90"):
    path = bench.ROOT / "tools/board/m1_v18_modes.py"
    width, height, fps = MODES[mode]
    marker = f"{width}x{height}@{fps}"
    args = [str(path)]
    options = {}
    if mode != "720p90":
        args = ["-"]
        options["data"] = (f"M1_SENSOR_MODE = {MODES[mode]!r}\n" + path.read_text(encoding="utf-8")).encode()
    code, output, _ = run.command("sensor-modes", bench.BOARD + [
        "run", *args, "--timeout", "12"], timeout=30, **options)
    if code != 0 or not re.search(rf"^HCV_M1_SENSOR_MODE v1\.8-\S+ \S*gc2093\S* {marker} 1\s*$",
                                  output, re.MULTILINE | re.IGNORECASE):
        raise RuntimeError(f"未确认板上 GC2093 的 {marker} 模式，请保留枚举日志。")


def field(run, ask, *, skip_mode_list=False, empty_scene=True, mode="720p90"):
    hubei.verify_power(run, ask, "v1.8")
    run.summary["mode_list_skipped"] = skip_mode_list
    if not skip_mode_list:
        verify_modes(run, mode)
    config_directory = prepare(run, mode=mode)
    print("保持相机固定，让画面中的检测区空着。采集约 10 分钟。" if empty_scene else
          "保持当前取景。采集约 10 分钟，记录 VALID 数量及处理耗时。")
    hubei.confirm_capture(ask)
    log = run.directory / "m1.serial.log"
    runner = bench.ROOT / "tools/board/m1_v18_longrun.py"
    data = (f"M1_CONFIG_DIRECTORY = {config_directory!r}\n" + runner.read_text(encoding="utf-8")).encode()
    code, _, _ = run.command("m1", bench.BOARD + ["run", "-",
        "--timeout", "680", "--stream", "--log", str(log.resolve())], timeout=710, data=data)
    if log.is_file():
        run.summary["measurement"] = assess(log, expected_mode=mode)
    if code != 0 or not log.is_file():
        raise RuntimeError("板上长跑未确认正常返回。")
    if "HCV_M1_V18_RETURNED" not in log.read_text(encoding="utf-8", errors="replace").splitlines():
        raise RuntimeError("板上长跑未确认正常返回。")
    code, output, _ = run.command("after-info", bench.BOARD + ["info"], timeout=18)
    if code != 0 or not hubei.image_matches(output, "v1.8"):
        raise RuntimeError("长跑完成后未读回板端版本。")


def main(args, ask=input):
    directory = args.runs / (bench.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-m1-v18")
    run = bench.Run(directory, {"id": "m1-v18", "title": "v1.8 独占找球长跑"}, bool(args.replay))
    empty_scene = not getattr(args, "timing_only", False)
    run.summary["empty_scene_required"] = empty_scene
    try:
        if args.replay:
            run.summary["measurement"] = assess(args.replay)
        else:
            field(run, ask, skip_mode_list=getattr(args, "skip_mode_list", False), empty_scene=empty_scene,
                  mode=getattr(args, "mode", "1080p60"))
        m = run.summary["measurement"]
        run.summary["timing_checks_passed"] = all(m["checks"].values())
        run.summary["passed"] = (run.summary["timing_checks_passed"] and m["wall_duration_dropped"] == 0
                                 and (not empty_scene or m["summary"]["valid"] == 0))
        if run.summary["passed"]:
            run.summary["message"] = "长跑指标达标"
        elif empty_scene:
            run.summary["message"] = "请复核丢帧、处理耗时和空场 VALID 计数。"
        else:
            run.summary["message"] = "请复核丢帧、处理耗时和分项指标。"
    except (RuntimeError, ValueError, KeyError, OSError, EOFError, KeyboardInterrupt) as error:
        run.summary.update(passed=False, message=str(error) or type(error).__name__)
    finally:
        run.finish()
    print(run.summary["message"], directory)
    return int(not run.summary["passed"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=bench.HERE / "runs")
    parser.add_argument("--replay", type=Path, help="用既有串口日志离线复算")
    parser.add_argument("--skip-mode-list", action="store_true", help="独立上电后跳过 Sensor.list_mode 对照")
    parser.add_argument("--timing-only", action="store_true", help="保留实际取景，VALID 仅记录")
    parser.add_argument("--mode", choices=MODES, default="1080p60", help="实板长跑传感器模式")
    args = parser.parse_args()
    with bench.only_instance(args.runs):
        raise SystemExit(main(args))
