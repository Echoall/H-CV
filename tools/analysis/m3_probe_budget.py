"""Compare startup and display age on a local GOP-10 stream with in-band H.264 parameters."""
import argparse
import json
import os
from pathlib import Path
import re
import time
from unittest.mock import patch

from station.bench import low_delay, rtp_trace
from tools.analysis.m3_player_timing import collect_bitmaps, identify, marked_source, summarize


BUDGETS = ((32768, 1), (131072, 250000), (262144, 1000000))


def nal_types(packet):
    offset = 12 + 4 * (packet[0] & 15)
    if packet[0] & 16:
        offset += 4 + 4 * int.from_bytes(packet[offset + 2:offset + 4], "big")
    payload = packet[offset:len(packet) - (packet[-1] if packet[0] & 32 else 0)]
    if not payload:
        return []
    kind = payload[0] & 31
    if kind == 28:
        return [payload[1] & 31] if len(payload) >= 2 and payload[1] & 128 else []
    if kind == 24:
        result = []
        index = 1
        while index + 2 < len(payload):
            size = int.from_bytes(payload[index:index + 2], "big")
            if size <= 0 or index + 2 + size > len(payload):
                break
            result.append(payload[index + 2] & 31)
            index += 2 + size
        return result
    return [kind]


def trial(url, folder, stamps, seconds, size, duration, sdp_parameters):
    samples, rtp, descriptions = [], [], []
    original_commands = low_delay.commands

    def commands(*args):
        ingest, display = original_commands(*args)
        ingest[ingest.index("-probesize") + 1] = str(size)
        ingest[ingest.index("-analyzeduration") + 1] = str(duration)
        return ingest, display

    def describe(body):
        original = b"sprop-parameter-sets=" in body
        if not sdp_parameters:
            body = re.sub(rb";[ \t]*sprop-parameter-sets=[^;\r\n]+", b"", body)
            body = re.sub(rb"(?im)(^a=fmtp:\d+[ \t]+)sprop-parameter-sets=[^;\r\n]+;[ \t]*", rb"\1", body)
            body = re.sub(rb"(?im)^a=fmtp:\d+[ \t]+sprop-parameter-sets=[^;\r\n]+\r?\n", b"", body)
        descriptions.append([original, b"sprop-parameter-sets=" in body])
        return body

    def packet(data, stamp):
        number = int.from_bytes(data[4:8], "big")
        for kind in nal_types(data):
            if kind in (1, 5, 7, 8):
                rtp.append([number, kind, stamp])

    def trace(endpoint, stats, redact, **kwargs):
        return rtp_trace.trace(endpoint, stats, redact, describe_body=describe, on_video_packet=packet, **kwargs)

    def observe(frame, stamp):
        code = identify(frame)
        if code in stamps:
            index, sent = stamps[code]
            samples.append((index, sent, stamp))

    started = time.time_ns()
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_VIDEO_DRIVER="dummy",
               SDL_VIDEO_DUMMY_SAVE_FRAMES="1", SDL_RENDER_DRIVER="software")
    tick = lambda: collect_bitmaps(folder, observe)
    with patch.object(low_delay, "commands", commands), patch.object(low_delay, "trace", trace):
        result = low_delay.receive(url, folder, *low_delay.binaries(), seconds, False,
                                   diagnostic=True, env=env, tick=tick)
    tick()
    idr = list(dict.fromkeys(stamp for stamp, kind, _ in rtp if kind == 5))
    sps = {stamp for stamp, kind, _ in rtp if kind == 7}
    pps = {stamp for stamp, kind, _ in rtp if kind == 8}
    if (len(idr) < 2 or sps != set(idr) or pps != sps
            or any((b - a) % (2**32) != 15000 for a, b in zip(idr, idr[1:]))):
        raise RuntimeError("RTSP fixture did not deliver SPS and PPS at each GOP-10 IDR")
    if descriptions != [[True, sdp_parameters]]:
        raise RuntimeError("RTSP fixture did not deliver the expected SDP")
    age = summarize(samples, started, 0) if len(samples) > 140 else None
    if age:
        age.pop("rows")
    result.update(probesize=size, analyzeduration_us=duration, sdp=descriptions, idrs=len(idr),
                  parameter_timestamps=len(sps), display=age,
                  passed=bool(age and result["reason"] == "deadline" and result["recorder_exit"] == 0
                              and result["player_exit"] == 0 and result["mp4_ready"]))
    (folder / "samples.json").write_text(json.dumps(dict(started_ns=started, rtp=rtp, display=samples)))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("mediamtx", type=Path)
    parser.add_argument("--seconds", default=7, type=int)
    parser.add_argument("--rounds", default=3, type=int)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir()
    records = {}
    encoder = ("-x264-params", "repeat-headers=1:keyint=10:min-keyint=10:scenecut=0")
    with marked_source(output, low_delay.binaries()[0], args.mediamtx, encoder_options=encoder) as (url, stamps):
        for round_number in range(args.rounds):
            budgets = BUDGETS if round_number % 2 == 0 else reversed(BUDGETS)
            for size, duration in budgets:
                name = f"{round_number + 1}-{size}-{duration}"
                result = trial(url, output / name, stamps, args.seconds, size, duration, False)
                records[name] = result
                (output / "summary.json").write_text(json.dumps(records, indent=2))
                print(name, result["passed"], result["sdp"], result["idrs"], result["display"], flush=True)
        result = trial(url, output / "sdp-control", stamps, args.seconds, *BUDGETS[0], True)
        records["sdp-control"] = result
        (output / "summary.json").write_text(json.dumps(records, indent=2))
        print("sdp-control", result["passed"], result["sdp"], result["display"], flush=True)


if __name__ == "__main__":
    main()
