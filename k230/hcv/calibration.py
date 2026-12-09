"""Validate a calibration against the live camera and detector configuration."""

import math

from .config import calibration_fingerprint


def runtime_calibration(calibration, config, *, require_ruler_geometry=True):
    if calibration.get("schema") != 1 or calibration.get("interp") != "linear":
        raise ValueError("unsupported calibration format")
    if calibration.get("fingerprint") != calibration_fingerprint(config):
        raise ValueError("calibration belongs to another camera configuration")
    roi = config["roi"]
    anchors = calibration["anchors"]
    pixels = [float(anchor["u_px"]) - roi["x"] for anchor in anchors]
    physical = [float(anchor["x_mm"]) for anchor in anchors]
    if len(anchors) < 2 or any(not 0 <= pixel < roi["w"] for pixel in pixels):
        raise ValueError("calibration anchors are outside the detector ROI")
    if any(not -125 <= value <= 125 for value in physical):
        raise ValueError("calibration positions are outside the measurement span")
    if any(a >= b for a, b in zip(pixels, pixels[1:])) or any(
        a >= b for a, b in zip(physical, physical[1:])
    ):
        raise ValueError("calibration anchors must increase on both axes")
    background = calibration.get("bg_profile")
    if background is not None and (
        len(background) != roi["w"]
        or any(type(value) is not int or not 0 <= value <= 255 for value in background)
    ):
        raise ValueError("invalid saved empty-slot background")
    if require_ruler_geometry and config.get("geometry", {}).get("mode") == "ruler":
        ruler_calibration(calibration, config)
    return pixels, physical, background


def ruler_calibration(calibration, config):
    geometry = calibration.get("ruler_geometry")
    if not isinstance(geometry, dict):
        raise ValueError("ruler mode needs calibrated marks, reference profile and ball corrections")

    def samples(key, count=None):
        data = geometry.get(key)
        if (not isinstance(data, list) or (count is not None and len(data) != count)
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in data)):
            raise ValueError("invalid ruler calibration field: " + key)
        return data

    width = config["chn_detect"]["width"]
    height = config["chn_detect"]["height"]
    marks = samples("marks", 5)
    samples("ruler_prof", width)
    positions = samples("u")
    corrections = samples("corr", len(positions))
    top, stop, offset = (geometry.get(key) for key in ("search_top", "search_stop", "band_off"))
    if (not 0 <= marks[0] < marks[-1] < width or any(b - a < 10 for a, b in zip(marks, marks[1:]))
            or len(positions) < 2 or any(a >= b for a, b in zip(positions, positions[1:]))
            or any(abs(delta) > 25 for delta in corrections)
            or not all(type(value) is int for value in (top, stop, offset))
            or not 0 <= top <= stop - 5 < height or stop > height or not 0 < offset < height):
        raise ValueError("ruler calibration geometry is inconsistent")
    return geometry
