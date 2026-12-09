"""Play captured camera frames through the production loop and the STM32 HAL adapter."""

import importlib.util
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from k230 import hcv
from k230.hcv.calibration import runtime_calibration
from k230.hcv.config import calibration_fingerprint
from k230.hcv.geometry import interpolate_lut
from k230.hcv.tracker import KalmanTracker
from protocol.python.hcv_proto import MSG_BALL, MSG_STATUS, StreamParser, decode_ball, decode_status
from tools.analysis.m4_trial_calibration import TRIAL_ID, generate
from tools.detector_bench.data import CONTEXT, load_all
from tools.detector_bench.detectors.board_hybrid import ArrayImage, BoardHybrid
from test_stm32_vision_adapter import ADAPTER, PROTO, ROOT, HARNESS, MAIN_H, USART_H, PARAM_H, _compiler
import json


RECEIVE = r"""
int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    FILE *file = fopen(argv[1], "rb");
    if (!file) return 2;
    uint8_t f[64];
    Vision_Init();
    while (fread(f, 1, 3, file) == 3) {
        if (f[0] != 0xa5 || f[1] != 0x5a || f[2] >= 60) return 3;
        size_t n = f[2] + 1U;
        if (fread(f + 3, 1, n, file) != n) return 4;
        if (f[3] == 1U) tick = (uint32_t)f[5] + ((uint32_t)f[6] << 8);
        dma(f, (uint16_t)(3U + n), HAL_UART_RXEVENT_IDLE);
        if (f[3] == 1U) {
            printf("%u,%u,%.7f,%.7f\n", (unsigned)Vision_IsBallValid(),
                   (unsigned)Vision_IsReadyToStart(), Vision_GetBallCm(), Vision_GetBallVelCmS());
        }
    }
    Vision_LinkStats_t stats;
    Vision_GetLinkStats(&stats);
    fclose(file);
    return (stats.crc_errors != 0U || failures != 0);
}
"""


def compile_receiver(tmp_path, direction):
    cc = _compiler()
    if cc is None:
        pytest.skip("gcc is required for STM32 adapter replay")
    stub = tmp_path / str(direction)
    stub.mkdir()
    for name, contents in (("main.h", MAIN_H), ("usart.h", USART_H), ("param.h", PARAM_H)):
        (stub / name).write_text(contents)
    source = stub / "receive.c"
    source.write_text(HARNESS[:HARNESS.index("static uint16_t ball(")] + RECEIVE)
    executable = stub / "receive.exe"
    subprocess.run(cc + ["-std=c99", "-Wall", "-Wextra", "-Werror", f"-DPARAM_VISION_DIR={direction}",
                         f"-I{stub}", f"-I{ADAPTER}", f"-I{PROTO}", str(source), str(ADAPTER / "vision.c"),
                         str(PROTO / "hcv_proto.c"), "-lm", "-o", str(executable)], check=True)
    return executable


def run_main(monkeypatch, config_path, calib_path, frames):
    """Replace only hardware and monotonic time. The measurement loop is unchanged."""
    packets = []
    clock = 0
    image = np.zeros((360, 640), dtype=np.uint8)
    y = 150
    iterator = iter([frames[0]] * 8 + list(frames))
    noop = lambda *args, **kwargs: None

    def read_frame(*args, **kwargs):
        nonlocal clock
        clock += 17_500
        frame = next(iterator)
        if frame.shape == image.shape:
            image[:] = frame
        else:
            image[y:y + 48] = frame
        return image

    def write(packet):
        packets.append(bytes(packet))
        return len(packet)

    class Sensor:
        GRAYSCALE = 1
        __init__ = reset = set_framesize = set_pixformat = run = stop = noop
        snapshot = staticmethod(read_frame)

    def image_factory(width, height, _format, *, data, **kwargs):
        model = ArrayImage(width, height, data)
        pool = model.mean_pooled
        model.mean_pooled = lambda width, height, *, data, **kwargs: pool(width, height, data=data)
        return model

    with monkeypatch.context() as patch:
        modules = {
            "image": dict(Image=image_factory, ALLOC_REF=1, GRAYSCALE=1),
            "media": {},
            "media.media": dict(MediaManager=SimpleNamespace(init=noop, deinit=noop)),
            "media.sensor": dict(Sensor=Sensor),
            "ulab": dict(numpy=np),
            "ulab.numpy": vars(np),
            "hcv.link_uart": dict(UART1Link=lambda _baud: SimpleNamespace(uart=SimpleNamespace(write=write), close=noop)),
        }
        patch.setattr(sys, "path", list(sys.path))
        patch.setitem(sys.modules, "hcv", hcv)
        for name, fields in modules.items():
            module = ModuleType(name)
            vars(module).update(fields)
            patch.setitem(sys.modules, name, module)
        spec = importlib.util.spec_from_file_location("m4_board_main", ROOT / "k230/main_hcv.py")
        main = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main)
        main.time = SimpleNamespace(ticks_us=lambda: clock, ticks_diff=lambda a, b: a - b)
        main.gc = SimpleNamespace(mem_free=lambda: 10_000_000, collect=noop, disable=noop, enable=noop)
        main.guard_start = main.guard_tick = noop
        main.run(max_frames=len(frames), max_runtime_s=len(frames) * .025 + 1,
                 config_directory=str(config_path), calibration_path=str(calib_path))
    return b"".join(packets)


@pytest.fixture(scope="module")
def replay_source():
    config, lut = generate()
    clips, _ = load_all()
    selected = [clip for clip in clips if clip.name.startswith(("bracket/anchor-", "bracket/independent-"))
                or clip.session == "dorm" and clip.kind == "motion"]
    assert len(selected) == 15
    return config, lut, selected


def test_production_camera_to_uart_to_stm32(tmp_path, monkeypatch, replay_source):
    config, lut, clips = replay_source
    (tmp_path / "config.json").write_text(json.dumps(config))
    calib_path = tmp_path / "calib.json"
    calib_path.write_text(json.dumps(lut))
    receivers = {direction: compile_receiver(tmp_path, direction) for direction in (1, -1)}
    x_px, x_mm, _ = runtime_calibration(lut, config)
    changes = set()
    speed_signs = set()
    for clip in clips:
        uart = run_main(monkeypatch, tmp_path, calib_path, clip.frames)
        parser = StreamParser()
        packets = parser.feed(uart)
        balls = [decode_ball(packet) for packet in packets if packet.msgid == MSG_BALL]
        status = [decode_status(packet) for packet in packets if packet.msgid == MSG_STATUS]
        assert len(balls) == len(clip.frames) and status
        assert all(frame["calib_id"] == TRIAL_ID for frame in status)
        assert status[0]["fps_x10"] == 0
        assert all(frame["fps_x10"] == 571 for frame in status[1:])
        assert (parser.crc_errors, parser.length_errors, parser.lost_frames, parser.sync_drops) == (0, 0, 0, 0)
        wire = tmp_path / "uart.bin"
        wire.write_bytes(uart)
        c_rows = {d: subprocess.check_output([str(exe), str(wire)], text=True).splitlines()
                  for d, exe in receivers.items()}
        assert all(len(rows) == len(balls) for rows in c_rows.values())
        detector = BoardHybrid(CONTEXT["bracket"])
        tracker = KalmanTracker(config["tracker"])
        streak = 0
        prev = False
        last_true = None
        for index, (frame, ball) in enumerate(zip(clip.frames, balls)):
            found, x = detector.detect(frame)
            streak = streak + 1 if found else 0
            position = interpolate_lut(x, x_px, x_mm) if streak >= 2 else None
            if position is not None and not -125 <= position <= 125:
                position = None
            t_us = (index + 9) * 17_500
            expected = tracker.step(position, t_us, quality=255 if found else 0)
            predicted = expected["predicted"] and expected["valid"]
            valid = expected["valid"] and not predicted
            assert bool(ball["status"] & 1) == valid, (clip.name, index, expected, ball)
            assert bool(ball["status"] & 2) == predicted
            assert ball["status"] & 4
            if valid != prev:
                changes.add((clip.name, valid))
                prev = valid
            if valid:
                last_true = t_us
            valid_adapter = (valid or predicted) and last_true is not None and t_us - last_true <= 150_000
            for direction, rows in c_rows.items():
                c_valid, c_ready, cm, cm_s = map(float, rows[index].split(","))
                assert bool(c_valid) == valid_adapter, (clip.name, index, expected, ball)
                assert c_ready == 1
                if valid or predicted:
                    assert abs(cm * 10 - direction * expected["position_mm"]) <= 0.1
                    assert abs(cm_s * 10 - direction * expected["velocity_mm_s"]) <= 0.1
            if valid and abs(expected["velocity_mm_s"]) > 5 and clip.kind == "motion":
                speed_signs.add(expected["velocity_mm_s"] > 0)
    assert {("dorm/enter-exit", True), ("dorm/enter-exit", False)} <= changes
    assert speed_signs == {True, False}


def test_ruler_loss_clears_ball_flags_and_reports_status_error(tmp_path, monkeypatch):
    from tools.calib.m2_field import build_ruler_geometry

    config, calibration = generate()
    config["geometry"] = {"mode": "ruler", "update_frames": 1}
    calibration["fingerprint"] = calibration_fingerprint(config)
    marks = [40, 175, 310, 445, 580]
    background = np.full((360, 640), 170, np.uint8)
    background[193:209] = 230
    for x in marks:
        background[193:209, x - 1:x + 2] = 40
    calibration["ruler_geometry"] = build_ruler_geometry(background, (4, 638, 193, 209),
                                                        marks, calibration, config)
    (tmp_path / "config.json").write_text(json.dumps(config))
    calib_path = tmp_path / "calib.json"
    calib_path.write_text(json.dumps(calibration))

    rows, cols = np.ogrid[:360, :640]
    occupied = background.copy()
    occupied[(rows - 170) ** 2 + (cols - 309.5) ** 2 < 13 ** 2] = 25
    hidden = occupied.copy()
    hidden[193:209] = 170
    packets = StreamParser().feed(run_main(monkeypatch, tmp_path, calib_path,
                                          [occupied] * 36 + [hidden] * 36 + [occupied] * 36))
    balls = [decode_ball(packet) for packet in packets if packet.msgid == MSG_BALL]
    statuses = [decode_status(packet) for packet in packets if packet.msgid == MSG_STATUS]
    assert balls[35]["status"] & 0x07 == 0x05
    assert all(ball["status"] & 0x07 == 0 for ball in balls[36:72])
    assert all(ball["pos_raw"] == ball["pos_filt"] == ball["vel"] == -32768 for ball in balls[36:72])
    assert balls[-1]["status"] & 0x07 == 0x05
    assert any(status["err"] == 11 and status["state"] == 1 for status in statuses)
    assert statuses[-1]["err"] == 0 and statuses[-1]["state"] == 2
