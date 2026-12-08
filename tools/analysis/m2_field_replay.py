"""File-backed board and operator doubles for the complete M2 field rehearsal."""

from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import re
import shutil
import sys
from unittest.mock import patch


def emulate(directory, args):
    action, *args = args
    if action == "info":
        print("synthetic M2 board")
    elif action == "get":
        shutil.copyfile(directory / Path(args[0]).name, args[1])
    elif action == "put":
        shutil.copyfile(args[0], directory / Path(args[1]).name)
    elif action == "run":
        log = Path(args[args.index("--log") + 1])
        script = sys.stdin.buffer.read().decode("utf-8") if args[0] == "-" else Path(args[0]).read_text(encoding="utf-8")
        if "HCV_PREVIEW_ONLY = True" in script:
            cues = ["HCV_M2_PREVIEW,width=640,height=360"]
        elif "HCV_BALL_SAMPLES = True" in script:
            point = log.parent.name.split("mm-")[0]
            shutil.copyfile(directory / (point + ".json"), directory / "m2-ball-pixels.json")
            shutil.copyfile(directory / (point + ".raw"), directory / "m2-ruler-strip.raw")
            cues = ["HCV_M2_CAPTURE_CUE"]
        elif "M1_CONFIG_DIRECTORY = " in script:
            baseline = Path(__file__).resolve().parents[2] / "reports/data/M2/hybrid-firmware-gate/hybrid-longrun.log"
            calibration = json.loads((directory / "calib.pending.json").read_text(encoding="utf-8"))
            lines = ["HCV_M2_OFFLINE_REHEARSAL"]
            for line in baseline.read_text(encoding="utf-8").splitlines():
                if line.startswith("HCV_M1_BEGIN,"):
                    line = line.replace("calib_ok=0,calib_id=0", f"calib_ok=1,calib_id={calibration['id']}")
                elif line.startswith(("HCV_M1_ROUND,", "HCV_M1_SUMMARY,")):
                    frames = re.search(r"\bframes=(\d+)", line)[1]
                    line = re.sub(r"\b(valid|found)=0\b", lambda match: match[1] + "=" + frames, line)
                lines.append(line)
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return
        elif "HCV_CAPTURE_CUE = True" in script:
            cues = ["HCV_M2_CAPTURE_CUE"]
        else:
            recording = directory / (log.parent.name + ".bin")
            shutil.copyfile(recording, directory / "m1-ball-insertion.bin")
            if "HCV_M2_RULER_ROWS = " in script:
                shutil.copyfile(recording.with_suffix(".raw"), directory / "m2-ruler-strip.raw")
            with recording.open("rb") as stream:
                frames = int(stream.readline().split()[-1])
            config = directory / "config.json"
            fps = json.loads(config.read_text(encoding="utf-8"))["sensor"]["fps"] if config.is_file() else 90
            begin = fps - 1 if "LEAD_SECONDS = 1\n" in script else 0
            cues = [f"HCV_FIELD_CUE,frame={begin}", f"HCV_FIELD_END,frame={frames - 1}"]
        log.write_text("synthetic USB\n" + "\n".join(cues) + "\n", encoding="utf-8")
        for cue in cues:
            print(cue, flush=True)
    else:
        raise ValueError(action)


@contextmanager
def rehearsal(output):
    import cv2
    import numpy as np
    from k230.hcv.config import calibration_fingerprint
    from protocol.python.hcv_proto import encode_ball
    from tools.calib import m2_field as field
    from tools.synth.ruler import generate_ruler

    remote = output / "synthetic-board"
    remote.mkdir()
    config = json.loads((field.ROOT / "reports/data/M1/m1-config.json").read_text())
    image, truth = generate_ruler(0.4, seed=12, scale_px_per_mm=1.4)
    cv2.imencode(".pgm", image)[1].tofile(remote / "m2-ruler.pgm")
    field.write_json(remote / "m2-reference.json", dict(samples=60, config=config, bg_profile=[150] * 640,
                                                        fingerprint=calibration_fingerprint(config)))
    cases = {"normal_%+dmm" % mm: mm for mm in field.STATIC_POSITIONS_MM}
    cases.update(normal_empty=None, off_empty=None, side_empty=None, insertion=0, removal=0)
    cases.update({"off_+0mm": 0, "side_+0mm": 0})
    for label, target in cases.items():
        transition = label in ("insertion", "removal")
        frames = 810 if transition else 180
        with (remote / (label + ".bin")).open("wb") as binary:
            binary.write(f"HCV1 160 12 {frames}\n".encode())
            for i in range(frames):
                present = valid = target is not None
                if transition:
                    present = (i >= 92) == (label == "insertion")
                    valid = i >= 94 if label == "insertion" else i < 100
                position = int(target * 10) if valid else -32768
                packet = encode_ball(i % 256, round(i * 1000 / 90), 4 | int(valid), 200 if valid else 0,
                                     position, position, 0, 1, -32768)
                pixels = np.full((12, 160), 80 if label.startswith("off") else 192, np.uint8)
                if label.startswith("side"):
                    pixels[:, :80] = 112
                if present:
                    cv2.circle(pixels, (round(truth[target] / 4), 6), 3, 8, -1)
                binary.write(packet + pixels.tobytes())

    prompts, tones = [], []

    def operator(prompt):
        prompts.append(prompt.replace(str(output), "<run>"))
        if "实测角度" in prompt:
            return "0"
        if "画面帧号" in prompt:
            # Inspect the same decoded, numbered video that the operator would see.
            insertion = "进入" in prompt
            name = "insertion" if insertion else "removal"
            reader = cv2.VideoCapture(str(output / "measurements" / name / "roi.mp4"))
            try:
                for i in range(180):
                    ok, frame = reader.read()
                    if not ok:
                        break
                    if bool(frame[12, 160].mean() < 60) == insertion:
                        return str(i)
            finally:
                reader.release()
            raise ValueError("synthetic video never changed state")
        return ""

    left, right = round(truth[-120]), round(truth[120])
    with ExitStack() as stack:
        for module, name, value in [
            (field, "board_command", lambda port, *args: [sys.executable, __file__, str(remote), *map(str, args)]),
            (field, "tone", lambda high=False: tones.append("H" if high else "L")),
            (field.time, "sleep", lambda _: None),
            (cv2, "selectROI", lambda *args: (left * 2, 204, (right - left) * 2, 18)),
            (cv2, "imshow", lambda *args: None), (cv2, "waitKey", lambda _: ord("y")),
            (cv2, "destroyAllWindows", lambda: None),
        ]:
            stack.enter_context(patch.object(module, name, value))
        stack.enter_context(patch("builtins.input", operator))
        try:
            yield
        finally:
            field.write_json(output / "operator.json", dict(prompts=prompts, cues="".join(tones)))


@contextmanager
def bracket_rehearsal(output):
    """Use bracket pixels, with explicitly simulated edge positions, transitions and long-run log."""
    import cv2
    import numpy as np
    from k230.hcv.calibration import runtime_calibration
    from k230.hcv.config import calibration_fingerprint
    from k230.hcv.detect_hybrid import HybridDetector
    from k230.hcv.geometry import interpolate_lut
    from protocol.python.hcv_proto import encode_ball
    from tools.calib import m2_field as field
    from tools.calib.ruler_lut import build_ball_calibration
    import io
    import zipfile
    from tools.detector_bench.data import BRACKET, _bracket
    from tools.detector_bench.detectors.board_hybrid import ArrayImage

    remote = output / "replay-board"
    remote.mkdir()
    clips = {clip.name.removeprefix("bracket/"): clip.frames for clip in _bracket()}
    top, rows, diameter = 150, 40, 23
    ruler_top, ruler_bottom = 196, 221
    ruler_selection = (41, 584, ruler_top + 5, ruler_bottom - 5)
    archive_rows = json.loads((BRACKET / "manifest.json").read_text(encoding="utf-8"))
    rulers = {}
    for row in archive_rows:
        label = row["label"]
        group = row["placement"]
        if group == "fixed":
            group += "-" + row["light"]
        if label in rulers:
            continue
        with zipfile.ZipFile(BRACKET / f"{group}.zip") as archive:
            data = archive.read(row["session_dir"] + "/track-frames.npz")
        with np.load(io.BytesIO(data)) as capture:
            strip = capture["frames"][58:63, ruler_top - 130:ruler_bottom - 130]
            rulers[label] = np.stack([cv2.warpAffine(frame, np.float32([[0.85, 0, 48], [0, 1, 0]]),
                                                      (640, ruler_bottom - ruler_top),
                                                      borderMode=cv2.BORDER_REPLICATE) for frame in strip])
    coarse = (79, 194, 308, 422, 533)
    centers = [coarse[index] for index in (0, 2, 4)]
    ruler_reference = np.median(rulers["empty-diffuse"], axis=0).astype(np.float32)

    config = json.loads((field.ROOT / "reports/data/M1/m1-config-1080p60.json").read_text())
    config["roi"] = dict(x=0, y=top, w=640, h=rows)
    config["detector"]["name"] = "hybrid"
    config["detector"]["params"].update(hybrid_diameter_px=diameter, hybrid_first_row=0, hybrid_rows=rows)

    def with_margin(frames, shift=0):
        # Fit the existing take into a wider synthetic view to exercise the missing ±120 mm positions.
        transform = np.float32([[0.85, 0, 48 + shift], [0, 1, 0]])
        return [cv2.warpAffine(frame[:rows], transform, (640, rows), borderMode=cv2.BORDER_REPLICATE)
                for frame in frames]

    def columns(frames):
        detector = HybridDetector(640, rows, diameter, ArrayImage)
        values = []
        for frame in frames:
            detector.update(frame)
            values.append(float(detector.u) if detector.found else None)
        return values

    reference = {
        "samples": 60,
        "config": config,
        "fingerprint": calibration_fingerprint(config),
        "bg_profile": np.mean(clips["empty-diffuse"][:60], axis=(0, 1)).round().astype(int).tolist(),
    }
    field.write_json(remote / "m2-reference.json", reference)
    for filename, label in (("m2-rehearsal-preview.pgm", "anchor-0-diffuse"), ("m2-ruler.pgm", "empty-diffuse")):
        photo = np.zeros((360, 640), dtype=np.uint8)
        photo[top:top + rows] = with_margin(clips[label][:1])[0]
        photo[ruler_top:ruler_bottom] = ruler_reference.round().astype(np.uint8)
        cv2.imencode(".pgm", photo)[1].tofile(remote / filename)

    anchors = {}
    cases = {
        "normal_empty": with_margin(clips["empty-diffuse"][10:130]),
        "off_empty": with_margin(clips["empty-off"][10:130]),
        "side_empty": with_margin(clips["empty-side"][10:130]),
        "off_+0mm": with_margin(clips["fixed-0-off"][:120]),
        "side_+0mm": with_margin(clips["fixed-0-side"][:120]),
        "zero_check": with_margin(clips["fixed-0-diffuse"][:120]),
    }
    strip_sources = {"normal_empty": "empty-diffuse", "off_empty": "empty-off", "side_empty": "empty-side",
                     "off_+0mm": "fixed-0-off", "side_+0mm": "fixed-0-side", "zero_check": "fixed-0-diffuse",
                     "insertion": "empty-diffuse", "removal": "independent-0-diffuse"}
    names = {0: "0", -50: "minus5", 50: "plus5", -100: "minus10", 100: "plus10"}
    for point in field.STATIC_POSITIONS_MM:
        source = max(-100, min(100, point))
        shift = round((point - source) * 2.68 * 0.85)
        take = names[source]
        anchor_label = f"anchor-{take}-diffuse"
        values = columns(with_margin(clips[anchor_label][:120], shift))
        ruler_samples = rulers[anchor_label]
        result = field.measure_ruler_shift(ruler_reference, np.median(ruler_samples, axis=0).astype(np.float32), centers)
        anchors[point] = [value - result["dx_px"] if value is not None else None for value in values]
        field.write_json(remote / f"{point:+d}.json",
                         {"fingerprint": reference["fingerprint"], "u_px": values})
        ruler_samples.tofile(remote / f"{point:+d}.raw")
        case_label = f"normal_{point:+d}mm"
        strip_sources[case_label] = f"independent-{take}-diffuse"
        cases[case_label] = with_margin(clips[strip_sources[case_label]][:120], shift)
    calibration = build_ball_calibration(anchors, reference, config, 0)
    pixels, positions, _ = runtime_calibration(calibration, config)
    empty, occupied = cases["normal_empty"], cases["normal_+0mm"]
    cases.update(insertion=empty[:92] + occupied, removal=occupied[:92] + empty)
    for label, frames in cases.items():
        rulers[strip_sources[label]].tofile(remote / f"{label}.raw")
        with (remote / f"{label}.bin").open("wb") as binary:
            binary.write(f"HCV1 160 {rows // 4} {len(frames)}\n".encode())
            for index, (frame, column) in enumerate(zip(frames, columns(frames))):
                if label == "insertion" and 92 <= index < 94:
                    column = None
                if label == "removal" and 92 <= index < 100:
                    column = anchors[0][0]
                valid = column is not None
                position = round(10 * interpolate_lut(column, pixels, positions)) if valid else -32768
                packet = encode_ball(index % 256, round(index * 1000 / 60), 4 | int(valid),
                                     200 if valid else 0, position, position, 0, 1, -32768)
                preview = cv2.resize(frame, (160, rows // 4), interpolation=cv2.INTER_AREA)
                binary.write(packet + preview.tobytes())

    prompts = []

    def operator(prompt):
        prompts.append(prompt.replace(str(output), "<run>"))
        return "0" if "实测角度" in prompt else ("92" if "画面帧号" in prompt else "")

    field.write_json(output / "replay-provenance.json", {
        "simulation": True,
        "input": "reports/data/M2/bracket-20261208",
        "positions_mm": list(field.STATIC_POSITIONS_MM),
        "synthetic_endpoints_mm": [-120, 120],
        "frame_transform": "0.85 horizontal scale and center padding, with positional shifts for endpoints",
        "operator_selected_ruler_columns": coarse,
        "transition": "spliced recorded empty and occupied pixels with scripted VALID delays",
        "longrun": "historical empty timing with synthetic occupancy and calibration metadata",
    })
    def select_roi(title, *_args):
        if title.startswith("Box the steel"):
            return 300, 155, diameter, 27
        if title.startswith("Box the track"):
            return 0, top, 640, rows
        left, right, first, last = ruler_selection
        return 2 * left, 2 * first, 2 * (right - left), 2 * (last - first)

    with ExitStack() as stack:
        for module, name, value in (
            (field, "board_command", lambda port, *args: [sys.executable, __file__, str(remote), *map(str, args)]),
            (field, "tone", lambda high=False: None),
            (field.time, "sleep", lambda _: None),
            (field.power, "reconnect", lambda ask: None),
            (field, "select_coarse_ticks", lambda *_args: coarse),
            (cv2, "selectROI", select_roi),
            (cv2, "imshow", lambda *_args: None),
            (cv2, "waitKey", lambda _: ord("y")),
            (cv2, "destroyAllWindows", lambda: None),
        ):
            stack.enter_context(patch.object(module, name, value))
        stack.enter_context(patch("builtins.input", operator))
        try:
            yield
        finally:
            field.write_json(output / "operator.json", {"prompts": prompts})


if __name__ == "__main__":
    emulate(Path(sys.argv[1]), sys.argv[2:])
