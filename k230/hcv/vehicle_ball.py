"""The 19-byte, one-way vehicle profile. No camera, UART or USB side effects."""

import binascii
from .proto import INV, pack_ball_into
from .tracker import KalmanTracker

PERIOD_MS = 20
MAX_SAMPLE_GAP_MS = 100
# Internal diagnostic reasons, never sent as extra bytes to the MCU.
MEASURED = 0
NO_SCALE = 1
NO_BALL = 2
CONFIRMING = 3
REJECTED = 4
STALE = 5
LIMIT = 6

# Byte-for-byte references from the electrical control team. They cover a
# valid zero and a positive position with negative velocity.
VECTORS = (
    ((0, 1000, 5, 255, 0, 0, 0, 3, INV),
     b"a55a0f0100e80305ff0000000000000300807e"),
    ((0x84, 0x83da, 5, 255, 409, 409, -24, 4, INV),
     b"a55a0f0184da8305ff99019901e8ff04008064"),
)


def self_test(emit=None):
    packet = bytearray(19)
    for fields, reference in VECTORS:
        pack_ball_into(packet, *fields)
        encoded = binascii.hexlify(packet)
        if emit is not None:
            emit(encoded.decode())
        if encoded != reference:
            raise RuntimeError("BALL golden vector mismatch")


def units(mm):
    """0.1 mm or 0.1 mm/s, reserving INT16_MIN for the unknown tilt."""
    return min(32767, max(-32767, round(mm * 10.0)))


class Measurement:
    """One new sensor sample per step. Predictions never stand in for the ball."""

    def __init__(self, params, lut):
        self.tracker = KalmanTracker(params)
        self.output = [False, False, True, False, 0.0, 0.0, None]
        self.lut = lut
        self.elapsed_us = 0
        self.streak = 0
        self.reason = CONFIRMING
        self.raw = self.filtered = self.velocity = 0
        self.detected = INV

    def update(self, detector, delta_ms):
        # Step by measured frame intervals, including across ticks_ms wrap.
        if not 0 < delta_ms < MAX_SAMPLE_GAP_MS:
            self.tracker.reset()
            self.streak = 0
            delta_ms = PERIOD_MS
        self.elapsed_us = (self.elapsed_us + delta_ms * 1000) & 0xffffffff
        self.raw = self.filtered = self.velocity = 0
        self.detected = INV
        mm = None
        if not detector.geometry_valid:
            self.reason = NO_SCALE
        elif not detector.found:
            self.reason = NO_BALL
        else:
            value = self.lut.map(detector.position_mm)
            if -125.0 <= value <= 125.0:
                self.detected = units(value)
                self.streak = min(2, self.streak + 1)
                self.reason = CONFIRMING
                if self.streak == 2:
                    mm = value
            else:
                self.reason = LIMIT
        if self.detected == INV:
            self.streak = 0
        state = self.tracker.step_into(self.output, mm, self.elapsed_us,
                                       255 if mm is not None else 0)
        if mm is not None:
            if not state[0] or state[1] or not -125.0 <= state[4] <= 125.0:
                self.reason = REJECTED
            else:
                self.reason = MEASURED
                self.raw = self.detected
                self.filtered = units(state[4])
                self.velocity = units(state[5])

    def pack(self, buf, seq, t_cap_ms, age_ms):
        if age_ms < 0 or age_ms >= MAX_SAMPLE_GAP_MS:
            self.reason = STALE
            self.raw = self.filtered = self.velocity = 0
        good = self.reason == MEASURED
        # Explicit team convention for this link: status 0 makes all three
        # zero motion fields invalid. No stale, guessed or sentinel positions.
        pack_ball_into(buf, seq, t_cap_ms, 5 if good else 0, 255 if good else 0,
                       self.raw if good else 0, self.filtered if good else 0,
                       self.velocity if good else 0, max(0, min(255, age_ms)), INV)
        return buf


class Sender:
    """A single write per observed tick. Only counted after all 19 bytes are accepted."""

    def __init__(self, make_link):
        self.make_link = make_link
        self.link = None
        self.packet = bytearray(19)
        self.count = self.valid = self.errors = 0

    def enable(self):
        if self.link is None:
            self.link = self.make_link()

    def disable(self):
        link = self.link
        self.link = None
        if link is not None:
            link.close()

    def send(self, sample, captured_ms, age_ms):
        if self.link is None:
            return False
        sample.pack(self.packet, self.count & 255, captured_ms, age_ms)
        try:
            if self.link.uart.write(self.packet) != 19:
                raise OSError("UART short write")
        except Exception:
            self.errors += 1
            self.disable()
            raise
        self.count += 1
        if self.packet[7] == 5:
            self.valid += 1
        return True
