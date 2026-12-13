"""A-1.3-LINK USB-controlled vehicle link for the Hiwonder CanMV K230.

Install the matching runtime under ROOT. UART1 TX IO3 goes to STM32 PB11
(USART3_RX). Use a common ground. No MCU RX reads and no retries.
The host requests individual previews. Only an explicit '+' may open UART.
"""
import binascii
import gc
import select
import sys
import time

ROOT = "/sdcard/hcv/k230_a13_link"
if sys.path[0] != ROOT:
    sys.path.insert(0, ROOT)
from hcv.config import load_config
from hcv.guard import start, tick
from hcv.vehicle_ball import Measurement, Sender, PERIOD_MS, self_test
from hcv.proto import FW_VER, INV
from main_hcv import _load_lut, configure_detector_sensor, make_frame_detector

LEASE_MS = 400
IDLE_MS = 3000
VERSION = "A-1.3-LINK"


def _hardware_uart():
    from hcv.link_uart import UART1Link
    return UART1Link(115200)


def _test_line(h):
    print("HLCC," + h)


def prepare():
    if FW_VER != 0x0103:
        raise RuntimeError("Incorrect vehicle firmware version")
    self_test(_test_line)
    cfg = load_config(ROOT)
    if (cfg["detector"]["name"] != "ruler"
            or cfg["uart"] != {"id": 1, "tx_pin": 3, "rx_pin": 4, "baud": 115200}):
        raise RuntimeError("Unexpected vehicle configuration")
    detector, origin = make_frame_detector(cfg)
    lut, ok, cid, err, unused = _load_lut(cfg, cfg["roi"]["w"], ROOT + "/calib.json")
    if not ok or not cid:
        cid = 0
    return cfg, detector, Measurement(cfg["tracker"], lut), cid


class Session:
    """Shared camera and replay loop. An inactive controller never re-arms itself."""

    def __init__(self, detector, measurement, calib_id, make_link, clock=time, emit=print):
        self.detector = detector
        self.measurement = measurement
        self.calib_id = calib_id
        self.sender = Sender(make_link)
        self.clock, self.emit = clock, emit
        self.last_contact = clock.ticks_ms()
        self.last_capture = None
        self.stopped = self.want_image = False
        self.frames = self.views = 0

    def state(self, reason):
        tx = self.sender
        self.emit("HLCS,%d,%d,%d,%d,%s" %
                  (int(tx.link is not None), tx.count, tx.valid, tx.errors, reason))

    def off(self, reason):
        self.sender.disable()
        self.state(reason)

    def check_contact(self):
        elapsed = self.clock.ticks_diff(self.clock.ticks_ms(), self.last_contact)
        if self.sender.link is not None and elapsed >= LEASE_MS:
            self.off("timeout")
        if elapsed >= IDLE_MS:
            self.stopped = True

    def command(self, cmd):
        self.check_contact()
        if self.stopped:
            return
        if cmd == "q":
            self.stopped = True
            self.off("quit")
        elif cmd == "-":
            self.off("off")
        elif cmd == "f":
            self.want_image = True
            self.last_contact = self.clock.ticks_ms()
        elif cmd == "+":
            if not self.calib_id:
                self.state("calibration")
            elif not self.views or self.clock.ticks_diff(
                    self.clock.ticks_ms(), self.last_contact) >= LEASE_MS:
                self.state("stale")
            else:
                self.sender.enable()
                self.state("on")

    def commands(self, poller, reader):
        self.check_contact()
        # Bound control processing even when the host sends malformed input.
        for _ in range(12):
            if self.stopped or not poller.poll(0):
                return
            self.command(reader(1))

    def measure(self, image, captured):
        self.frames += 1
        delta = PERIOD_MS if self.last_capture is None else self.clock.ticks_diff(
            captured, self.last_capture)
        self.last_capture = captured
        self.detector.update(image)
        self.measurement.update(self.detector, delta)

    def transmit(self, captured):
        self.check_contact()
        if self.stopped or self.sender.link is None:
            return
        now = self.clock.ticks_ms()
        tx = self.sender
        try:
            tx.send(self.measurement, captured, self.clock.ticks_diff(now, captured))
        except Exception:
            self.state("write_error")
            raise
        # Use the very same bytes accepted by write(). USB telemetry and
        # preview metadata NEVER travel on the motor controller's UART.
        self.emit("HLCT,%d,%d,%s" %
                  (tx.count, now, binascii.hexlify(tx.packet).decode()))

    def preview(self, image, detect_us):
        if self.stopped or not self.want_image:
            return
        self.views += 1
        self.want_image = False
        d, m, tx = self.detector, self.measurement, self.sender
        x = y = INV
        zero = edge = slope = pitch = bend = support = 0
        if d.geometry_valid:
            zero = round(d.zero * 100)
            edge = round(d.edge * 100)
            slope = round(d.slope * 1000000)
            pitch = round(d.pitch * 100)
            bend = round(d.bend * 10000)
            support = d.support
            if d.found:
                x = round(d.u * 100)
                y = round(d.v * 100)
        self.emit("HLCV,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d" %
                  (self.views, self.frames, self.last_capture, x, y, m.detected,
                   m.filtered, m.velocity, m.reason, zero, edge, slope, pitch,
                   bend, support, detect_us, int(tx.link is not None), tx.count,
                   tx.valid, tx.errors))
        image.compress_for_ide(quality=78)


def serve(session, get_frame, seconds, poller, reader, checkpoint=tick):
    """20 ms absolute schedule. Never replay stale samples to catch up."""
    clock = session.clock
    due = clock.ticks_ms()
    end = clock.ticks_add(due, seconds * 1000)
    previous_write = None
    session.emit("HCV_PREVIEW_READY " + VERSION + ",%d" % session.calib_id)
    try:
        while not session.stopped and clock.ticks_diff(end, clock.ticks_ms()) > 0:
            checkpoint()
            session.commands(poller, reader)
            if session.stopped:
                break
            wait = clock.ticks_diff(due, clock.ticks_ms())
            if wait > 0:
                clock.sleep_ms(min(4, wait))
                continue
            image = get_frame()
            captured = clock.ticks_ms()
            then = clock.ticks_us()
            session.measure(image, captured)
            elapsed = clock.ticks_diff(clock.ticks_us(), then)
            # A stop request received during snapshot/detection wins over TX.
            session.commands(poller, reader)
            if session.stopped:
                break
            now = clock.ticks_ms()
            if (previous_write is None or clock.ticks_diff(now, previous_write) >= 10):
                if session.sender.link is not None:
                    session.transmit(captured)
                    previous_write = now
            session.preview(image, elapsed)
            image = None
            due = clock.ticks_add(due, PERIOD_MS)
            late = clock.ticks_diff(clock.ticks_ms(), due)
            if late >= PERIOD_MS:
                due = clock.ticks_add(due, (late // PERIOD_MS + 1) * PERIOD_MS)
            if gc.mem_free() < 950000:
                gc.collect()
    finally:
        session.sender.disable()


def run(seconds=1800):
    """USB session only. Neither importing this module nor opening the PC app starts TX."""
    from media.sensor import Sensor
    if not 1 <= seconds <= 3600:
        raise ValueError("Invalid session length")
    start(seconds + 25)
    camera = None
    try:
        cfg, detector, measurement, cid = prepare()
        mode = cfg["sensor"]
        camera = Sensor(width=mode["width"], height=mode["height"], fps=mode["fps"])
        configure_detector_sensor(camera, cfg)
        camera.run()
        for _ in range(8):
            tick()
            camera.snapshot(chn=0, timeout=1000)
        poller = select.poll()
        poller.register(sys.stdin, select.POLLIN)
        session = Session(detector, measurement, cid, _hardware_uart)

        def snapshot():
            return camera.snapshot(chn=0, timeout=250)

        gc.collect()
        serve(session, snapshot, seconds, poller, sys.stdin.read)
    finally:
        try:
            if camera is not None:
                camera.stop()
        finally:
            camera = None
            gc.collect()
            print("HCV_PREVIEW_RELEASED")


if __name__ == "__main__":
    run()
