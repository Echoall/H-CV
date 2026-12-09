"""Measure the A-2 core and the fixed detector on identical archived frames on K230."""

import argparse
from copy import deepcopy
import json
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from mpremote.transport import TransportExecError

from station.bench.m1_v18 import MODULES, RULER_MODULES
from tools.board.board import require_backup, upload
from tools.board.m4_autostart import connect, verify_continuous_boot


ROOT = Path(__file__).resolve().parents[2]
REMOTE = "/sdcard/hcv/a2_probe"
RUN = """
import gc, json, sys, time
from array import array
from image import ALLOC_REF, GRAYSCALE, Image

sys.path.insert(0, REMOTE)
for name in list(sys.modules):
    if name == 'hcv' or name.startswith('hcv.'):
        del sys.modules[name]
from hcv.detect_hybrid import HybridDetector
from hcv.detect_ruler import RulerDetector
from hcv.guard import start, tick

start(40)
with open(REMOTE + '/calibration.json') as stream:
    cal = json.load(stream)
with open(REMOTE + '/frames.bin', 'rb') as stream:
    frames = [bytearray(stream.read(640 * HEIGHT)) for _ in range(3)]
images = [Image(640, HEIGHT, GRAYSCALE, alloc=ALLOC_REF, data=data) for data in frames]
count = 160
times = array('I', [0] * count)
warmup = 10

for cadence in (0, 1, 5):
    for label, image in zip(('empty', 'occupied', 'tilted'), images):
        tick()
        if cadence == 0:
            detector = HybridDetector(640, 40, 26.8)
        else:
            detector = RulerDetector(640, HEIGHT, 40, 26.8, cal, cadence)
        for _ in range(warmup):
            tick()
            if cadence == 0:
                detector.update(image, y=20)
            else:
                detector.update(image)
        gc.collect()
        before = gc.mem_free()
        valid, found = 0, 0
        for i in range(count):
            tick()
            began = time.ticks_us()
            if cadence == 0:
                detector.update(image, y=20)
            else:
                detector.update(image)
            times[i] = time.ticks_diff(time.ticks_us(), began)
            valid += cadence == 0 or detector.geometry_valid
            found += detector.found
        allocated = before - gc.mem_free()
        ordered = sorted(times)
        print('HCV_A2_PROBE,%s,cadence=%d,frames=%d,geometry_valid=%d,found=%d,p50_us=%d,p95_us=%d,max_us=%d,heap_delta=%d' %
              (label, cadence, count, valid, found, ordered[count // 2], ordered[151], ordered[-1], allocated))
        if cadence > 1:
            for phase in range(cadence):
                phase_times = sorted(times[i] for i in range(phase, count, cadence))
                print('HCV_A2_PROBE_PHASE,%s,index=%d,p50_us=%d,p95_us=%d' %
                      (label, phase, phase_times[len(phase_times) // 2], phase_times[len(phase_times) * 95 // 100]))
"""


PROCESS = """
import sys, time
from array import array
from image import ALLOC_REF, GRAYSCALE, Image

sys.path.insert(0, REMOTE)
for name in list(sys.modules):
    if name in ('main_hcv', 'hcv') or name.startswith('hcv.'):
        del sys.modules[name]
from hcv.config import load_config
import main_hcv

inputs = []
with open(REMOTE + '/frames.bin', 'rb') as stream:
    for _ in range(3):
        pixels = bytearray(stream.read(640 * HEIGHT))
        crop = Image(640, HEIGHT, GRAYSCALE, alloc=ALLOC_REF, data=pixels)
        full = Image(640, 360, GRAYSCALE)
        full.draw_image(crop, 0, 130)
        inputs.append(full)
del crop, pixels


class Fixture:
    def __init__(self, directory):
        self.config = load_config(directory)
        self.output = directory + '/process-us.bin'
        self.timings = array('I', [0] * (SECONDS * 60 + 120))
        self.sensor = self
        self.n = 0
        self.last = time.ticks_us()

    def snapshot(self, **_options):
        next_image = time.ticks_add(self.last, 16667)
        left = time.ticks_diff(next_image, time.ticks_us())
        if left > 0:
            time.sleep_us(left)
        self.last = time.ticks_us()
        image = inputs[self.n % (3 * 180) // 180]
        self.n += 1
        return image

    def begin(self, *_values):
        pass

    def end_frame(self, number, elapsed, _captured):
        self.timings[number - 1] = elapsed

    def report(self, count):
        with open(self.output, 'wb') as stream:
            stream.write(memoryview(self.timings)[:count])


class DisconnectedUART:
    def __init__(self, _baud):
        self.uart = self

    def any(self):
        return 0

    def write(self, packet):
        return len(packet)

    def close(self):
        pass


main_hcv.UART1Link = DisconnectedUART
for name in ('fixed', 'ruler'):
    root = REMOTE + '/' + name
    print('HCV_A2_PROCESS_BEGIN,' + name)
    main_hcv.run(max_runtime_s=SECONDS, shared=Fixture(root), report_capture_span=True,
                 calibration_path=root + '/calib.json')
    print('HCV_A2_PROCESS_RETURNED,' + name)
"""


def probe(port, output, process_seconds=0):
    require_backup()
    sys.path.insert(0, str(ROOT / "tools/a2_sim"))
    from a2sim import CONFIG, LUT, STRIP_TOP, calibrate_a2, load_clips, warp
    from k230.hcv.config import calibration_fingerprint
    from rate import ruler_calibration

    data = load_clips()
    calibration = ruler_calibration(data, dict(calibrate_a2(data), search_top=40, search_stop=91))
    empty = next(frames[0] for name, _, _, frames in data if name == "empty-diffuse")
    occupied = next(frames[0] for name, _, _, frames in data if name == "anchor-0-diffuse")
    tilted = warp(occupied, rot_deg=1.5)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as directory:
        directory = Path(directory)
        frames = directory / "frames.bin"
        frames.write_bytes(b"".join(frame.tobytes() for frame in (empty, occupied, tilted)))
        config = directory / "calibration.json"
        config.write_text(json.dumps({key: value.tolist() if hasattr(value, "tolist") else value
                                      for key, value in calibration.items()}), encoding="utf-8")
        extras = []
        if process_seconds:
            geometry = json.loads(config.read_text(encoding="utf-8"))
            geometry["search_top"] += STRIP_TOP
            geometry["search_stop"] += STRIP_TOP
            extras.append((ROOT / "k230/main_hcv.py", REMOTE + "/main_hcv.py"))
            for mode in ("fixed", "ruler"):
                runtime_config, runtime_calibration = deepcopy(CONFIG), deepcopy(LUT)
                if mode == "ruler":
                    runtime_config["geometry"] = {"mode": "ruler", "update_frames": 5}
                    runtime_calibration["fingerprint"] = calibration_fingerprint(runtime_config)
                    runtime_calibration["ruler_geometry"] = geometry
                for name, doc in (("config.json", runtime_config), ("calib.json", runtime_calibration)):
                    path = directory / (mode + "-" + name)
                    path.write_text(json.dumps(doc), encoding="utf-8")
                    extras.append((path, f"{REMOTE}/{mode}/{name}"))
        try:
            with connect(port) as board:
                files = [(ROOT / f"k230/hcv/{name}.py", f"{REMOTE}/hcv/{name}.py")
                         for name in MODULES + RULER_MODULES]
                files.extend((path, f"{REMOTE}/{path.name}") for path in (frames, config))
                files.extend(extras)
                for path, target in files:
                    digest = sha256(path.read_bytes()).digest()
                    if not board.fs_exists(target) or board.fs_hashfile(target, "sha256") != digest:
                        upload(board, path, target)
                try:
                    board.exec("import os; os.exitpoint(os.EXITPOINT_ENABLE); os.exitpoint()")
                except TransportExecError as error:
                    if "KeyboardInterrupt" not in str(error):
                        raise
                source = PROCESS if process_seconds else RUN
                context = f"REMOTE={REMOTE!r}\nHEIGHT={occupied.shape[0]}\nSECONDS={process_seconds}\n"
                raw, err = board.exec_raw(context + source, timeout=2 * process_seconds + 90)
                log_name = "process-replay.log" if process_seconds else "geometry-probe.log"
                (output / log_name).write_bytes(raw + err)
                if err:
                    raise RuntimeError(err.decode("utf-8", errors="replace"))
                if process_seconds:
                    for mode in ("fixed", "ruler"):
                        samples = board.fs_readfile(f"{REMOTE}/{mode}/process-us.bin", chunk_size=4096)
                        (output / f"{mode}-process-us.bin").write_bytes(samples)
                    prefixes = ("HCV_A2_", "HCV_M1_CAPTURE_SPAN_US", "HCV_M1_SUMMARY")
                    print("\n".join(line for line in raw.decode("utf-8", errors="replace").splitlines()
                                    if line.startswith(prefixes)), flush=True)
                else:
                    print(raw.decode("utf-8", errors="replace"), end="")
        finally:
            verify_continuous_boot(port, output / "a1-restored.log")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="auto")
    parser.add_argument("output", type=Path)
    parser.add_argument("--process-seconds", default=0, type=int,
                        help="also time the full measurement loop for this duration per mode using fixture input")
    args = parser.parse_args()
    if not 0 <= args.process_seconds <= 610:
        parser.error("process duration must be between 0 and 610 seconds per mode")
    probe(args.port, args.output, args.process_seconds)
