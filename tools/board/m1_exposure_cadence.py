"""Measure GC2093 snapshot cadence without detection, UART or video encoding."""

from array import array
import sys
import time

from media.media import MediaManager
from media.sensor import Sensor

sys.path.insert(0, "/sdcard/hcv")
from hcv.config import load_config
from hcv.guard import start, tick
from main_hcv import configure_detector_sensor


EXPOSURE_US = globals().get("EXPOSURE_US")
DURATION_US = 60_000_000


def report_exposure(sensor, phase):
    ae = sensor.auto_exposure()
    exposure_us = sensor.exposure()
    print("HCV_EXPOSURE,%s,%s,%s" % (phase, ae, exposure_us))
    return exposure_us


def run():
    start(74)
    config = load_config("/sdcard/hcv/m1_v18_1080p60")
    mode = config["sensor"]
    intervals = array("I", [0] * (mode["fps"] * 65))
    sensor = Sensor(width=mode["width"], height=mode["height"], fps=mode["fps"])
    media_ready = running = False
    try:
        configure_detector_sensor(sensor, config)
        if EXPOSURE_US is not None:
            sensor.auto_exposure(False)
        MediaManager.init()
        media_ready = True
        sensor.run()
        running = True
        if EXPOSURE_US is not None:
            sensor.exposure(EXPOSURE_US)
        for _ in range(mode["fps"] * 2):
            tick()
            sensor.snapshot(chn=0, timeout=1000)
        observed = report_exposure(sensor, "start")
        if EXPOSURE_US is not None and (sensor.auto_exposure() or observed is None or not 0 < observed <= 8000):
            raise RuntimeError("fixed-exposure readback does not meet the 8 ms cap")
        sensor.snapshot(chn=0, timeout=1000)
        first = previous = time.ticks_us()
        count = 0
        while time.ticks_diff(previous, first) < DURATION_US:
            tick()
            sensor.snapshot(chn=0, timeout=1000)
            current = time.ticks_us()
            intervals[count] = time.ticks_diff(current, previous)
            previous = current
            count += 1
        report_exposure(sensor, "end")
        print("HCV_CADENCE,%d,%d" % (count, time.ticks_diff(previous, first)))
    finally:
        if running:
            sensor.stop()
        if media_ready:
            MediaManager.deinit()
    for base in range(0, count, 32):
        print("HCV_INTERVALS," + ",".join(str(intervals[i]) for i in range(base, min(base + 32, count))))
    print("HCV_CADENCE_RELEASED")


run()
