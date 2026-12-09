"""Guide a single K230 session for static calibration, lighting and transitions."""

import argparse
import csv
from itertools import count
import json
from math import ceil
import statistics
import subprocess
import sys
import tempfile
from threading import Timer
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.analysis.m1_ball_evidence import decode_recording
from tools.calib.ruler_lut import (
    BALL_POSITIONS_MM,
    ball_anchor,
    build_ball_calibration,
    build_calibration,
    build_coarse_ruler_calibration,
    compare_calibrations,
)
from k230.hcv.calibration import runtime_calibration
from k230.hcv.config import calibration_fingerprint, hybrid_geometry
from k230.hcv.geometry import interpolate_lut
from station.bench import m1_v18, power
from tools.detector_bench.ruler_reference import MARK_MM, locate_marks, ruler_profile, ruler_row, ruler_search


BOARD_TOOLS = ROOT / "tools" / "board"
REMOTE = "/sdcard/hcv/"
HYBRID_CONFIG_DIR = REMOTE + "m2_hybrid"
RULER_CONFIG_DIR = REMOTE + "m2_ruler"
HYBRID_BASELINE = ROOT / "reports/data/M2/hybrid-firmware-gate/hybrid-longrun.log"
STATIC_POSITIONS_MM = (0, -50, 50, -100, 100, -120, 120)
CALIB_OK = 1 << 2
VALID = 1


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def save_results(output, results):
    write_json(output / "results.json", results)
    fields = ["case", *dict.fromkeys(key for row in results.values() for key in row)]
    with (output / "results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(dict(case=case, **row) for case, row in results.items())


def board_command(port, *args):
    return [sys.executable, "-u", str(BOARD_TOOLS / "board.py"), "--port", port, *map(str, args)]


def capture_reference(port, output, *, config_directory=None):
    countdown()
    params = "HCV_CAPTURE_CUE = True\n"
    if config_directory:
        params += f"HCV_M2_CONFIG_DIRECTORY = {config_directory!r}\n"
    run_cued_capture(port, output, "m2_reference.py", params,
                     "HCV_M2_CAPTURE_CUE", 30, log_path=output / "reference.log")
    for name in ("m2-ruler.pgm", "m2-reference.json"):
        subprocess.run(board_command(port, "get", REMOTE + name, output / name), check=True, timeout=120)
    reference = json.loads((output / "m2-reference.json").read_text(encoding="utf-8"))
    image = cv2.imdecode(np.fromfile(output / "m2-ruler.pgm", dtype=np.uint8),
                         cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError("could not decode the captured ruler image")
    return image, reference


def setup_hybrid(port, output, config_directory, *, ruler_geometry=False):
    input("正常柔光下把球放在 0 点。准备好拍球和球道的全幅预览后按回车。")
    params = f"HCV_PREVIEW_ONLY = True\nHCV_M2_CONFIG_DIRECTORY = {config_directory!r}\n"
    run_cued_capture(port, output, "m2_reference.py", params, "HCV_M2_PREVIEW,", 25,
                     log_path=output / "setup.log")
    photo = output / "setup.pgm"
    subprocess.run(board_command(port, "get", REMOTE + "m2-rehearsal-preview.pgm", photo),
                   check=True, timeout=120)
    image = cv2.imdecode(np.fromfile(photo, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None or image.shape != (360, 640):
        raise ValueError("搭台预览应为 640×360 灰度画面")
    try:
        bx, by, ball_width, ball_height = map(int, cv2.selectROI("Box the steel ball, then Enter", image, False, False))
        _, top, band_width, rows = map(int, cv2.selectROI("Box the track band from top to bottom, then Enter",
                                                        image, False, False))
    finally:
        cv2.destroyAllWindows()
    if min(ball_width, ball_height, band_width) <= 0 or not top <= by < by + ball_height <= top + rows:
        raise ValueError("请框住钢球，球道条带应完整包含钢球并排除纸尺和槽沿")
    roi_rows = ceil(rows / 4) * 4
    if top + roi_rows > image.shape[0]:
        raise ValueError("球道条带下方需留出对齐取证画面的余量")
    config = json.loads((ROOT / "reports/data/M1/m1-config-1080p60.json").read_text(encoding="utf-8"))
    config["roi"] = dict(x=0, y=top, w=image.shape[1], h=roi_rows)
    config["detector"]["name"] = "hybrid"
    config["detector"]["params"].update(hybrid_diameter_px=ball_width, hybrid_first_row=0, hybrid_rows=rows)
    hybrid_geometry(config)
    if ruler_geometry:
        config["geometry"] = {"mode": "ruler", "update_frames": 1}
    path = output / "config.json"
    write_json(path, config)
    subprocess.run(board_command(port, "put", path, config_directory + "/config.json", "--hiwonder-v18"),
                   check=True, timeout=120)
    write_json(output / "geometry.json", {"ball_box": [bx, by, ball_width, ball_height],
                                          "track_first_row": top, "track_rows": rows})
    return config


def assess_occupied(log, calibration_id, baseline=HYBRID_BASELINE):
    measured = m1_v18.assess(log, expected_mode="1080p60")
    empty = m1_v18.assess(baseline, expected_mode="1080p60")
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    start = next(line for line in lines if line.startswith("HCV_M1_BEGIN,")).split(",")
    summary = measured["summary"]
    gc_count = sum(window["gc_us"] > 0 for window in measured["rounds"])
    empty_gc_count = sum(window["gc_us"] > 0 for window in empty["rounds"])
    geometry_line = next((line for line in lines if line.startswith("HCV_A2_GEOMETRY,")), None)
    geometry_ok = (geometry_line is not None
                   and f"valid={summary['frames']}" in geometry_line.split(","))
    checks = dict(measured["checks"],
                  returned="HCV_M1_V18_RETURNED" in lines,
                  hybrid="detector=hybrid" in start,
                  calibrated=("calib_ok=1" in start or geometry_ok) and f"calib_id={calibration_id}" in start,
                  occupied=summary["found"] > 0 and all(window["valid"] > 0 for window in measured["rounds"]),
                  gc_count=gc_count <= empty_gc_count,
                  gc_pause=measured["inter_round_gc_us"] <= empty["inter_round_gc_us"])
    return dict(passed=all(checks.values()), checks=checks, frames=summary["frames"],
                found=summary["found"], valid=summary["valid"], capture_span_us=measured["capture_span_us"],
                process_p95_us=measured["max_sample_process_p95_us"],
                gc_count=gc_count, gc_pause_us=measured["inter_round_gc_us"],
                empty_gc_count=empty_gc_count, empty_gc_pause_us=empty["inter_round_gc_us"])


def occupied_longrun(port, output, config_directory, calibration_id, calibration_path):
    input("把球放在 0 点并固定。接下来跑 10 分钟，保持球、相机和灯原位，准备好按回车。")
    power.reconnect(input)
    subprocess.run(board_command(port, "info"), check=True, timeout=20)
    log = output / "occupied-longrun.log"
    params = f"M1_CONFIG_DIRECTORY = {config_directory!r}\nM1_CALIBRATION_PATH = {calibration_path!r}\n"
    runner = params + (BOARD_TOOLS / "m1_v18_longrun.py").read_text(encoding="utf-8")
    subprocess.run(board_command(port, "run", "-", "--timeout", 680, "--stream", "--log", log),
                   input=runner.encode("utf-8"), check=True, timeout=710)
    verdict = assess_occupied(log, calibration_id)
    write_json(output / "occupied-longrun.json", verdict)
    return verdict


def select_ruler(image):
    title = "Drag across long ticks only, from -12 cm to +12 cm, then Enter"
    view = cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    try:
        x, y, width, height = cv2.selectROI(title, view, False, False)
    finally:
        cv2.destroyAllWindows()
    if min(width, height) < 4:
        raise ValueError("select the narrow strip containing the tips of the long ruler ticks")
    return round(x / 2), round((x + width) / 2), y // 2, (y + height + 1) // 2


def select_coarse_ticks(image, selection):
    """Pick the printed 5 cm ticks from the full-width strip."""
    _, _, top, bottom = selection
    title = "Click the five coarse ticks from -10 to +10 cm"
    strip = cv2.resize(image[top:bottom], None, fx=2, fy=4, interpolation=cv2.INTER_NEAREST)
    points = []

    def click(event, x, _y, _flags, _data):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 5:
            points.append(x / 2)
        elif event == cv2.EVENT_RBUTTONDOWN and points:
            points.pop()

    print("依次点 −10、−5、0、+5、+10 cm 粗刻线。右键撤销，五条点完按回车。", flush=True)
    try:
        cv2.namedWindow(title, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(title, click)
        while True:
            preview = cv2.cvtColor(strip, cv2.COLOR_GRAY2BGR)
            for mm, column in zip((-100, -50, 0, 50, 100), points):
                x = round(column * 2)
                cv2.line(preview, (x, 0), (x, preview.shape[0] - 1), (0, 255, 0), 1)
                cv2.putText(preview, str(mm // 10), (x + 4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)
            cv2.imshow(title, preview)
            key = cv2.waitKey(100) & 0xFF
            if key in (10, 13) and len(points) == 5:
                return points
            if key == 27 or cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                raise ValueError("需要确认五条粗刻线以逐段校正漂移")
    finally:
        cv2.destroyAllWindows()


def measure_ruler_shift(reference_strip, segment_strip, centers):
    shifts = []
    for center in centers:
        base = cv2.Sobel(reference_strip[5:-5, center - 14:center + 15], cv2.CV_32F, 1, 0)
        search = cv2.Sobel(segment_strip[:, center - 22:center + 23], cv2.CV_32F, 1, 0)
        if base.std() < 2:
            continue
        score = cv2.matchTemplate(search, base, cv2.TM_CCOEFF_NORMED)
        _, similarity, _, (x, y) = cv2.minMaxLoc(score)
        if similarity >= 0.45 and 0 < x < 16:
            before, peak, after = map(float, score[y, x - 1:x + 2])
            curvature = before - 2 * peak + after
            fraction = (before - after) / (2 * curvature) if curvature < 0 else 0
            shifts.append((x - 8 + fraction, y - 5, float(similarity)))
    if len(shifts) >= 2:
        center_shift = statistics.median(match[0] for match in shifts)
        agreed = [match[0] for match in shifts if abs(match[0] - center_shift) <= 1]
        if len(agreed) >= 2:
            return {"dx_px": statistics.median(agreed), "matches": shifts}
    raise ValueError("至少两处粗刻线须给出一致的横向位移。请检查遮挡、固定机位后重采该段。")


def fetch_ruler_shift(port, directory, alignment):
    rows, reference_strip, centers = alignment
    path = directory / "ruler-strip.raw"
    subprocess.run(board_command(port, "get", REMOTE + "m2-ruler-strip.raw", path), check=True, timeout=120)
    pixels = np.fromfile(path, dtype=np.uint8)
    expected = 5 * reference_strip.size
    if pixels.size != expected:
        raise ValueError("尺条取证帧数不符")
    median = np.median(pixels.reshape(5, rows[1] - rows[0], 640), axis=0).astype(np.float32)
    shift = measure_ruler_shift(reference_strip, median, centers)
    write_json(directory / "ruler-shift.json", shift)
    return shift["dx_px"]


def confirm_numbering(image, calibration, output):
    view = cv2.resize(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR), None, fx=2, fy=2)
    markers = calibration["markers_ref"]
    center_missing = not any(marker["x_mm"] == 0 for marker in markers)
    if center_missing:
        origin = np.interp(0, [marker["x_mm"] for marker in markers],
                           [marker["u_px"] for marker in markers])
        markers = [*markers, {"x_mm": 0, "u_px": origin, "v_px": markers[0]["v_px"]}]
    for marker in markers:
        x, y = round(2 * marker["u_px"]), round(2 * marker["v_px"])
        value = int(marker["x_mm"] / 10)
        color = (0, 200, 255) if value == 0 else (80, 255, 80)
        cv2.line(view, (x, y), (x, max(0, y - 18)), color, 2)
        label = "0*" if value == 0 and center_missing else str(value)
        cv2.putText(view, label, (x - 9, max(12, y - 23)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    success, preview = cv2.imencode(".png", view)
    if not success:
        raise RuntimeError("could not encode the numbered preview")
    preview.tofile(output / "numbered-ruler.png")
    title = "Confirm 0 cm matches the ruler center. Y to continue, N to stop"
    print("请确认画面中的 0 号刻度与摆杆中心一致。按 Y 继续，按 N 或 Esc 退出。", flush=True)
    if center_missing:
        print("0* 由相邻刻度插值，请对照尺子上实际印刷的 0。", flush=True)
    try:
        cv2.imshow(title, view)
        while True:
            key = cv2.waitKey(100) & 0xFF
            if key in (ord("y"), ord("Y")):
                return True
            if key in (ord("n"), ord("N"), 27) or (
                cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1
            ):
                break
    finally:
        cv2.destroyAllWindows()
    return False


def tone(high=False):
    if sys.platform == "win32":
        import winsound
        winsound.Beep(1250 if high else 440, 140)
    else:
        print("\a", end="", flush=True)


def countdown(beeps=5):
    for _ in range(beeps):
        tone()
        time.sleep(0.86)


def run_cued_capture(port, directory, source, params, cue, timeout, log_path=None, *, ending_cue=None):
    if log_path is None:
        directory.mkdir()
        log_path = directory / "board.log"
    with tempfile.TemporaryDirectory(prefix="hcv-field-") as temporary:
        script = Path(temporary) / "capture.py"
        script.write_text(params + (BOARD_TOOLS / source).read_text(encoding="utf-8"), encoding="utf-8")
        command = board_command(port, "run", script, "--timeout", timeout, "--stream",
                                "--log", log_path)
        signalled = False
        ended = False
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True,
                              encoding="utf-8", errors="replace") as process:
            timer = Timer(timeout + 25, process.kill)
            timer.start()
            try:
                for line in process.stdout:
                    if not signalled and line.startswith(cue):
                        signalled = True
                        tone(high=True)
                        print(f"采集提示 {line.strip()}", flush=True)
                    if ending_cue and not ended and line.startswith(ending_cue):
                        ended = True
                        tone(high=True)
                        print(f"采集结束 {line.strip()}", flush=True)
                if process.wait() or not signalled or (ending_cue and not ended):
                    raise RuntimeError(f"采集中断或缺少提示信号，请保留 {log_path}")
            except BaseException:
                if process.poll() is None:
                    process.kill()
                raise
            finally:
                timer.cancel()


def record(port, directory, transition=False, calibration_path=None, seconds=2, *, config_directory=None, alignment=None):
    params = ("CAPTURE_SECONDS = 9\nLEAD_SECONDS = 1\n" if transition
              else "CAPTURE_SECONDS = %d\nSIGNAL_FRAME = 1\n" % seconds)
    if calibration_path is not None:
        params += "CALIBRATION_PATH = %r\n" % calibration_path
    if config_directory:
        params += f"HCV_M2_CONFIG_DIRECTORY = {config_directory!r}\n"
    if alignment:
        params += f"HCV_M2_RULER_ROWS = {alignment[0]!r}\n"
    countdown(4 if transition else 5)
    run_cued_capture(port, directory, "m1_ball_insertion.py", params, "HCV_FIELD_CUE,", 38,
                     ending_cue="HCV_FIELD_END," if transition else None)
    capture = directory / "capture.bin"
    subprocess.run(board_command(port, "get", REMOTE + "m1-ball-insertion.bin", capture),
                   check=True, timeout=600)
    result = decode_recording(capture, directory, None)
    with (directory / "ball.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not all(int(row["status"]) & CALIB_OK for row in rows):
        raise RuntimeError("K230 did not mark every recorded frame as calibrated")
    if alignment:
        result["ruler_dx_px"] = fetch_ruler_shift(port, directory, alignment)
    return rows, result


def capture_ball_samples(port, directory, fingerprint, *, config_directory=None, alignment=None, search=None):
    countdown()
    params = "HCV_BALL_SAMPLES = True\n"
    if config_directory:
        params += f"HCV_M2_CONFIG_DIRECTORY = {config_directory!r}\n"
    if alignment:
        params += f"HCV_M2_RULER_ROWS = {alignment[0]!r}\n"
    if search is not None:
        params += f"HCV_M2_BALL_SEARCH = {search!r}\n"
    run_cued_capture(port, directory, "m2_reference.py", params,
                     "HCV_M2_CAPTURE_CUE", 24)
    samples_file = directory / "ball-pixels.json"
    subprocess.run(board_command(port, "get", REMOTE + "m2-ball-pixels.json", samples_file),
                   check=True, timeout=120)
    packet = json.loads(samples_file.read_text(encoding="utf-8"))
    if packet["fingerprint"] != fingerprint or len(packet["u_px"]) != 120:
        raise ValueError("ball samples do not match the reference or expected frame count")
    shift = fetch_ruler_shift(port, directory, alignment) if alignment else 0
    return [value - shift if value is not None else None for value in packet["u_px"]]


def collect_ball_points(port, output, fingerprint, *, config_directory=None, alignment=None, search=None):
    output.mkdir()
    config_args = {"config_directory": config_directory} if config_directory else {}
    if alignment:
        config_args["alignment"] = alignment
    if search is not None:
        config_args["search"] = search
    points = {}
    for mm in BALL_POSITIONS_MM:
        for attempt in count(1):
            input(f"把球心对准 {mm / 10:+g} cm 刻线，手移开，放稳后按回车采集。")
            try:
                columns = capture_ball_samples(port, output / f"{mm:+d}mm-{attempt}", fingerprint, **config_args)
                anchor = ball_anchor(mm, columns)
            except ValueError as error:
                print(f"{error}。请重新放球，按回车重测；Ctrl+C 可终止。", flush=True)
                continue
            print(f"{mm:+d} mm，{anchor['n']} 个有效检测，标准差 {anchor['std_px']:.3f} px。",
                  flush=True)
            points[mm] = columns
            break
    return points


def static_result(rows, target_mm, *, corrected=None):
    positions = (corrected if corrected is not None else
                 [int(row["pos_filt"]) / 10 for row in rows if int(row["status"]) & VALID])
    result = {"frames": len(rows), "valid": len(positions), "target_mm": target_mm}
    if target_mm is None:
        return dict(result, passed=len(rows) >= 100 and not positions)
    mean = statistics.mean(positions) if positions else None
    return dict(
        result,
        mean_mm=mean,
        std_mm=statistics.stdev(positions) if len(positions) > 1 else None,
        mean_error_mm=mean - target_mm if mean is not None else None,
        passed=len(positions) >= 100 and abs(mean - target_mm) <= 2,
    )


def transition_result(rows, first_changed, insertion, max_interval_ms, fps):
    if not 1 <= first_changed < len(rows):
        raise ValueError("mark a frame after the start and before the end of the recording")
    valid = [bool(int(row["status"]) & VALID) for row in rows]
    expected = insertion
    change = next((frame for frame in range(first_changed, len(rows))
                   if valid[frame] == expected), None)
    window = 3 if insertion else 9
    frames = None if change is None else change - first_changed + 1
    prior = valid[max(0, first_changed - window):first_changed]
    started_in_state = all(flag != expected for flag in prior)
    stable = False
    if change is not None and len(valid) - change >= window:
        following = valid[change:change + window] if insertion else valid[change:]
        stable = all(flag == expected for flag in following)
    return {
        "first_image_change": first_changed,
        "first_protocol_change": change,
        "frames_including_change": frames,
        "frame_interval_max_ms": max_interval_ms,
        "passed": (
            started_in_state and stable and frames is not None and frames <= window
            and max_interval_ms < 2000 / fps
        ),
    }


def build_ruler_geometry(image, selection, coarse, ball_calibration, config):
    _, _, top, bottom = selection
    search_top, search_stop = max(0, top - 20), min(image.shape[0], bottom + 20)
    ruler_y = ruler_row(image, search_top, search_stop=search_stop)
    marks, rows = locate_marks(image, coarse, search_top, search_stop)
    if not np.all(np.isfinite(marks)) or np.max(np.abs(marks - coarse)) > 5:
        raise ValueError("自动识别与所选粗刻线不符，请重新核对五条刻线")
    slope, intercept = np.polyfit(marks, rows, 1)
    _, first, _ = hybrid_geometry(config)
    positions, corrections = [], []
    for anchor in ball_calibration["anchors"]:
        position = interpolate_lut(anchor["u_px"], marks, MARK_MM)
        positions.append(position)
        corrections.append(anchor["x_mm"] - position)
    return {"marks": marks.tolist(), "ruler_prof": ruler_profile(image, ruler_y).tolist(),
            "u": positions, "corr": corrections, "search_top": search_top, "search_stop": search_stop,
            "band_off": round(intercept + slope * image.shape[1] / 2) - config["roi"]["y"] - first}


def field_run(port, output, strip, level_deg, calib_mode="ruler", compare_with=None, *,
              config_directory=None, method_only=False, hybrid_setup=False, ruler_geometry=False):
    if ruler_geometry and (not hybrid_setup or calib_mode != "ball" or compare_with is not None):
        raise ValueError("动态尺标模式需要搭台和摆球标定")
    output.mkdir(parents=True)
    started = time.monotonic()
    config_args = {"config_directory": config_directory} if config_directory else {}
    setup_options = {"ruler_geometry": True} if ruler_geometry else {}
    configured = setup_hybrid(port, output, config_directory, **setup_options) if hybrid_setup else None
    input("相机和纸尺固定，横尺调平，台灯正常，清空检测区。准备好拍底图再按回车，五声低音后听高音。")
    image, reference = capture_reference(port, output, **config_args)
    config = reference["config"]
    if configured is not None and (reference["fingerprint"] != calibration_fingerprint(configured)
                                   or hybrid_geometry(config) != hybrid_geometry(configured)):
        raise ValueError("板上检测器配置与搭台预览保存的设置不符")
    static_seconds = max(2, ceil(120 / config["sensor"]["fps"]))
    if (config.get("geometry", {}).get("mode") == "ruler") != ruler_geometry:
        raise ValueError("板端尺标模式和本轮标定选项不一致")
    if compare_with is not None:
        runtime_calibration(compare_with, config)
        other_mode = "ball" if calib_mode == "ruler" else "ruler"
        if compare_with.get("method", "ruler") != other_mode:
            raise ValueError(f"comparison file must contain the {other_mode} calibration")
    ruler = None
    if hybrid_setup:
        selection = strip or select_ruler(image)
        _, _, top, bottom = selection
        ruler_rows = (top - 5, bottom + 5)
        coarse = select_coarse_ticks(image, selection)
        centers = [round(coarse[i]) for i in (0, 2, 4)]
        if ruler_rows[0] < 0 or ruler_rows[1] > image.shape[0] or not 22 <= min(centers) < max(centers) <= 617:
            raise ValueError("粗刻线周围须留出取景余量")
        ruler = build_coarse_ruler_calibration(coarse, (top + bottom - 1) / 2, reference, config, level_deg)
        if not confirm_numbering(image, ruler, output):
            raise ValueError("请核对并确认纸尺的 0 点和方向")
        write_json(output / "ruler-calib.json", ruler)
        write_json(output / "ruler-selection.json", {"strip": selection, "centers": centers, "rows": ruler_rows})
        alignment = (ruler_rows, image[ruler_rows[0]:ruler_rows[1]].astype(np.float32), centers)
        config_args["alignment"] = alignment
    if calib_mode == "ball":
        ball_args = dict(config_args)
        if ruler_geometry:
            diameter, _, _ = hybrid_geometry(config)
            ball_args["search"] = ruler_search(coarse, diameter, image.shape[1])
        points = collect_ball_points(port, output / "ball-anchors", reference["fingerprint"], **ball_args)
        calibration = build_ball_calibration(points, reference, config, level_deg)
        if ruler_geometry:
            calibration["ruler_geometry"] = build_ruler_geometry(image, selection, coarse, calibration, config)
            config_args.pop("alignment", None)
    else:
        calibration = build_calibration(image, strip or select_ruler(image), reference, config, level_deg)
        if not confirm_numbering(image, calibration, output):
            raise ValueError("ruler numbering was not confirmed")
    ball_pixels, ball_mm, _ = runtime_calibration(calibration, config) if hybrid_setup else (None, None, None)
    ruler_lut = runtime_calibration(ruler, config)[:2] if ruler and not ruler_geometry else None

    def summarize(rows, target_mm, report):
        result = static_result(rows, target_mm)
        if ruler_geometry or not hybrid_setup or target_mm is None:
            return result
        shift = report["ruler_dx_px"]
        columns = [interpolate_lut(int(row["pos_filt"]) / 10, ball_mm, ball_pixels) - shift
                   for row in rows if int(row["status"]) & VALID]
        corrected = [interpolate_lut(column, ball_pixels, ball_mm) for column in columns]
        row = static_result(rows, target_mm, corrected=corrected)
        row.update(ruler_dx_px=shift, uncorrected_mean_mm=result["mean_mm"])
        if ruler_lut and columns:
            row["ruler_only_mean_mm"] = statistics.mean(interpolate_lut(column, *ruler_lut) for column in columns)
            row["ruler_only_error_mm"] = row["ruler_only_mean_mm"] - target_mm
        return row

    pending = output / "calib.pending.json"
    write_json(pending, calibration)
    calibration_dir = config_directory.rstrip("/") + "/" if ruler_geometry else REMOTE
    remote_pending = calibration_dir + "calib.pending.json"
    subprocess.run(board_command(port, "put", pending, remote_pending), check=True, timeout=120)
    input("把钢球球心对准尺子上实际印刷的 0 刻度。放稳后按回车。")
    zero_case = "zero_check" if hybrid_setup else "normal_+0mm"
    zero_rows, zero_record = record(port, output / zero_case, calibration_path=remote_pending,
                         seconds=static_seconds, **config_args)
    zero = summarize(zero_rows, 0, zero_record)
    zero["zero_check_passed"] = zero["valid"] >= 100 and abs(zero["mean_mm"]) < 3
    zero["passed"] = zero["zero_check_passed"] if hybrid_setup else zero["passed"]
    results = {zero_case: zero}
    save_results(output, results)
    write_json(output / "calibration-timing.json",
               {"seconds": time.monotonic() - started, "zero_passed": zero["zero_check_passed"]})
    if not zero["zero_check_passed"]:
        raise ValueError("zero check failed: put the ball on the physical 0 tick and verify numbering")
    if not method_only and not hybrid_setup:
        subprocess.run(board_command(port, "put", pending, REMOTE + "calib.json"), check=True, timeout=120)
    calibration_file = output / "calib.json"
    pending.replace(calibration_file)

    if compare_with is not None:
        print("请重新摆放七个静态点，两套 LUT 将使用同一批新采集的像素坐标。", flush=True)
        points = collect_ball_points(port, output / "comparison-points", reference["fingerprint"], **config_args)
        ruler, ball = (calibration, compare_with) if calib_mode == "ruler" else (compare_with, calibration)
        write_json(output / "lut-comparison.json", compare_calibrations(ruler, ball, points, config))
        return True
    if method_only:
        return True

    record_args = dict(config_args)
    if hybrid_setup:
        record_args["calibration_path"] = remote_pending

    def measure(label, prompt, target_mm):
        input(prompt + "，放稳后按回车。")
        rows, report = record(port, output / label, seconds=static_seconds, **record_args)
        results[label] = summarize(rows, target_mm, report)
        save_results(output, results)
        print(label, results[label], flush=True)

    for light, prompt in (("normal", "正常照明"), ("off", "关闭台灯"), ("side", "把灯移到一侧")):
        measure(f"{light}_empty", f"{prompt}，取走球并清出检测区", None)
        positions = (STATIC_POSITIONS_MM if hybrid_setup else STATIC_POSITIONS_MM[1:]) if light == "normal" else (0,)
        for position in positions:
            measure(f"{light}_{position:+d}mm",
                    f"{prompt}，把球心对准 {position / 10:+g} cm 刻线", position)
    input("恢复正常照明，拿走球。按回车后，四声低音倒数，第一声高音时把球滚入，第二声高音结束。")
    for label, insertion in (("insertion", True), ("removal", False)):
        if not insertion:
            input("保持球在检测区内。按回车后，四声低音倒数，第一声高音时拿走球，第二声高音结束。")
        directory = output / label
        rows, result = record(port, directory, transition=True, **record_args)
        if result["valid_frames"] in (0, result["frames"]):
            results[label] = dict(result, passed=False, reason="recording did not change VALID")
        else:
            frame = int(input(f"查看 {directory / 'roi.mp4'}，输入球第一次"
                              f"{'进入' if insertion else '离开'}检测区的画面帧号。"))
            results[label] = transition_result(
                rows, frame, insertion, result["frame_interval_max_ms"], config["sensor"]["fps"]
            )
        save_results(output, results)
        print(label, results[label], flush=True)
    if hybrid_setup:
        results["occupied_longrun"] = occupied_longrun(port, output, config_directory,
                                                        calibration["id"], remote_pending)
        save_results(output, results)
    passed = all(item["passed"] for item in results.values())
    if hybrid_setup and passed:
        subprocess.run(board_command(port, "put", calibration_file, calibration_dir + "calib.json"),
                       check=True, timeout=120)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for results and raw recordings")
    parser.add_argument("--port", default="auto")
    parser.add_argument("--level-deg", type=float, required=True, help="measured ruler angle")
    parser.add_argument("--strip", type=int, nargs=4, metavar=("LEFT", "RIGHT", "TOP", "BOTTOM"))
    parser.add_argument("--calib-mode", choices=("ruler", "ball"))
    parser.add_argument("--compare-with", type=Path,
                        help="after the zero check, compare with an existing LUT at seven fresh points")
    parser.add_argument("--config-directory", help="board directory containing config.json")
    parser.add_argument("--hybrid-setup", action="store_true",
                        help="measure hybrid geometry and include the occupied long run")
    parser.add_argument("--ruler-geometry", action="store_true", help="save dynamic ruler geometry and ball corrections")
    parser.add_argument("--method-only", action="store_true",
                        help="archive calibration after the zero check without activating it on the board")
    args = parser.parse_args()
    if not abs(args.level_deg) <= 0.2:
        parser.error("ruler must be level within ±0.2°")
    if args.hybrid_setup and args.calib_mode == "ruler":
        parser.error("the full hybrid workflow uses ball calibration; omit --hybrid-setup for the ruler-only comparison")
    expected_directory = RULER_CONFIG_DIR if args.ruler_geometry else HYBRID_CONFIG_DIR
    if args.hybrid_setup and args.config_directory != expected_directory:
        parser.error(f"--hybrid-setup requires a prepared {expected_directory} board directory")
    other = json.loads(args.compare_with.read_text(encoding="utf-8")) if args.compare_with else None
    method = args.calib_mode or ("ball" if args.hybrid_setup else "ruler")
    return 0 if field_run(args.port, args.output.resolve(), args.strip, args.level_deg,
                          method, other, config_directory=args.config_directory,
                          method_only=args.method_only, hybrid_setup=args.hybrid_setup,
                          ruler_geometry=args.ruler_geometry) else 2


if __name__ == "__main__":
    raise SystemExit(main())
