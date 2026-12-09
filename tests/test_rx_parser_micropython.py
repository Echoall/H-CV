"""K230 RxParser must work with MicroPython's bytearray (no item/slice deletion) and survive noise."""
import random
import struct

import k230.hcv.proto as proto
from protocol.python.hcv_proto import encode_cmd, encode_run_info


class MPBytearray(bytearray):
    """bytearray that refuses deletion, like MicroPython's."""

    def __delitem__(self, key):
        raise TypeError("'bytearray' object doesn't support item deletion")

    def __getitem__(self, key):
        value = bytearray.__getitem__(self, key)
        return MPBytearray(value) if isinstance(key, slice) else value


def make_parser():
    parser = proto.RxParser()
    parser.buffer = MPBytearray()
    return parser


def test_noise_then_valid_frames_without_deletion():
    parser = make_parser()
    rng = random.Random(7)
    noise = bytes(rng.getrandbits(8) for _ in range(500))
    out = []
    for i in range(0, len(noise), 7):
        out += parser.feed(noise[i:i + 7])
    assert len(parser.buffer) <= proto.RxParser.MAX_PENDING
    frames = encode_cmd(3, 1, 0) + encode_run_info(4, 2, 1, 12345, -100, 25, 1)
    for i in range(0, len(frames), 5):
        out += parser.feed(frames[i:i + 5])
    cmd = [m for m in out if m[0] == proto.MSG_CMD and m[1] == 3]
    run = [m for m in out if m[0] == proto.MSG_RUN_INFO and m[1] == 4]
    assert cmd and cmd[-1][2:] == (1, 0)
    assert run and run[-1][2:] == (2, 1, 12345, -100, 25, 1)


def test_corrupted_crc_is_skipped():
    parser = make_parser()
    bad = bytearray(encode_cmd(9, 1, 0))
    bad[-1] ^= 0xFF
    out = parser.feed(bytes(bad) + encode_cmd(10, 1, 0))
    assert [m[1] for m in out] == [10]
    assert parser.crc_errors == 1
