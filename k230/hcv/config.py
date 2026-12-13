"""Read ICD v1.1 configuration on CPython and CanMV."""

import errno
import json
import os


ERR_CONFIG = 10


_FIELDS = {
    "schema": int,
    "sensor": {
        "id": int, "width": int, "height": int, "fps": int,
        "hmirror": bool, "vflip": bool,
    },
    "chn_detect": {"width": int, "height": int, "format": str, "crop": (list, type(None))},
    "chn_stream": {"width": int, "height": int, "format": str},
    "isp": {
        "ae_lock": bool, "exposure_us": (int, float, type(None)), "gain": (int, float, type(None)),
        "awb_lock": bool,
    },
    "roi": {"x": int, "y": int, "w": int, "h": int},
    "markers": {"enabled": bool, "x_mm": list, "search_px": int, "polarity": str},
    "detector": {"name": str, "params": dict},
    "tracker": {
        "q_accel": (int, float), "r_meas": (int, float), "gate_mm": (int, float),
        "coast_max": int, "reacquire_frames": int,
    },
    "uart": {"id": int, "tx_pin": int, "rx_pin": int, "baud": int},
    "status_hz": (int, float),
    "latency_const_ms": int,
    "wifi": {"mode": str, "ssid": str, "channel": int, "password": str},
    "stream": {
        "enabled": bool, "port": int, "path": str, "fps": int,
        "bitrate_kbps": int, "gop": int,
    },
    "telemetry": {"enabled": bool, "hello_port": int, "data_port": int, "batch_ms": int},
    "log": {"level": str, "run_csv": bool},
    "safe_boot": {"button_gpio": (int, type(None)), "skip_file": str},
}


def _read(path, optional=False):
    try:
        if optional:
            os.stat(path)
        with open(path, "r") as source:
            config = json.load(source)
    except OSError as error:
        if optional and error.args and error.args[0] == errno.ENOENT:
            return {}
        raise
    except ValueError:
        raise ValueError("invalid JSON file: " + path) from None
    if not isinstance(config, dict):
        raise ValueError("configuration must be a JSON object: " + path)
    return config


def _merge(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def _validate_fields(config, fields, prefix=""):
    for key in config:
        if key not in fields:
            raise ValueError("unknown key " + prefix + key)
    for key, rule in fields.items():
        path = prefix + key
        if key not in config:
            raise ValueError("missing field " + path)
        value = config[key]
        if isinstance(rule, dict):
            if not isinstance(value, dict):
                raise ValueError("expected object at " + path)
            _validate_fields(value, rule, path + ".")
        elif type(value) not in (rule if isinstance(rule, tuple) else (rule,)):
            raise ValueError("invalid type for " + path)


def _require(condition, field):
    if not condition:
        raise ValueError("invalid value for " + field)


def _inside(box, width, height):
    x, y, w, h = box
    return x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= width and y + h <= height


def _validate(config):
    _validate_fields(config, _FIELDS)
    _require(config["schema"] == 1, "schema")
    sensor = config["sensor"]
    width, height, fps = sensor["width"], sensor["height"], sensor["fps"]
    _require(sensor["id"] in (0, 1, 2), "sensor.id")
    _require((width, height, fps) in (
        (1280, 720, 90), (1920, 1080, 30), (1920, 1080, 60),
    ), "sensor.width/height/fps")

    detect = config["chn_detect"]
    stream_channel = config["chn_stream"]
    for name, channel in (("chn_detect", detect), ("chn_stream", stream_channel)):
        w, h = channel["width"], channel["height"]
        _require(0 < w <= width and w % 16 == 0, name + ".width")
        _require(0 < h <= height and h % 2 == 0, name + ".height")
    _require(detect["format"] in ("GRAYSCALE", "RGB565", "RGB888", "YUV420SP"),
             "chn_detect.format")
    _require(stream_channel["format"] == "YUV420SP", "chn_stream.format")
    crop = detect["crop"]
    if crop is not None:
        _require(len(crop) == 4 and all(type(value) is int for value in crop)
                 and _inside(crop, width, height), "chn_detect.crop")
    roi = config["roi"]
    _require(_inside((roi["x"], roi["y"], roi["w"], roi["h"]),
                     detect["width"], detect["height"]), "roi")

    for field, value in (("isp.exposure_us", config["isp"]["exposure_us"]),
                         ("isp.gain", config["isp"]["gain"])):
        _require(value is None or 0 < value < float("inf"), field)

    markers = config["markers"]
    positions = markers["x_mm"]
    _require(len(positions) == 3 and all(type(value) in (int, float) for value in positions)
             and -125 <= positions[0] < positions[1] < positions[2] <= 125, "markers.x_mm")
    _require(markers["polarity"] in ("dark", "bright"), "markers.polarity")
    _require(config["detector"]["name"] in ("blob", "profile", "hybrid", "ruler"), "detector.name")
    if config["detector"]["name"] == "hybrid":
        hybrid_geometry(config)
    elif config["detector"]["name"] == "ruler":
        _require((detect["width"], detect["height"], detect["format"], detect["crop"])
                 == (640, 360, "GRAYSCALE", None), "chn_detect for ruler")
        _require(roi == {"x": 0, "y": 0, "w": 640, "h": 360}, "roi for ruler")
        _require(not sensor["hmirror"] and not sensor["vflip"], "sensor orientation for ruler")
        params = config["detector"]["params"]
        field = "detector.params for ruler"
        limits = (("min_edge_rise", 254), ("min_zero_contrast", 1020),
                  ("min_tick_contrast", 1020), ("min_end_contrast", 510),
                  ("gradient_floor", 254), ("gradient_cap", 127), ("min_score", 4826),
                  ("center_floor", 254), ("center_cap", 255),
                  ("min_columns", 21), ("min_texture", 21), ("min_mass", 5355))
        _require(params.get("profile") == "competition-10mm-v1"
                 and len(params) == len(limits) + 1, field)
        for key, high in limits:
            value = params.get(key)
            _require(type(value) is int and 1 <= value <= high, field + "." + key)
        _require(params["center_floor"] >= params["gradient_floor"]
                 and params["min_score"] <= 38 * params["gradient_cap"]
                 and params["min_mass"] <= 21 * params["center_cap"], field)

    tracker = config["tracker"]
    for name in ("q_accel", "r_meas", "gate_mm"):
        _require(0 < tracker[name] < float("inf"), "tracker." + name)
    for name in ("coast_max", "reacquire_frames"):
        _require(1 <= tracker[name] <= 10, "tracker." + name)

    uart = config["uart"]
    _require(uart["id"] in (1, 2, 4), "uart.id")
    _require((uart["id"], uart["tx_pin"], uart["rx_pin"]) == (1, 3, 4),
             "uart.id/tx_pin/rx_pin")
    _require(uart["baud"] in (115200, 230400, 460800, 921600), "uart.baud")
    _require(0.5 <= config["status_hz"] <= 10, "status_hz")
    _require(0 <= config["latency_const_ms"] <= 255, "latency_const_ms")

    wifi = config["wifi"]
    _require(wifi["mode"] in ("ap", "sta", "off"), "wifi.mode")
    _require(1 <= wifi["channel"] <= 13, "wifi.channel")
    if wifi["mode"] != "off":
        _require(wifi["password"] != "SEE_LOCAL" and 8 <= len(wifi["password"]) <= 63,
                 "wifi.password (value: ***)")

    stream = config["stream"]
    telemetry = config["telemetry"]
    _require(0 < stream["fps"] <= fps, "stream.fps")
    ports = (("stream.port", stream["port"]),
             ("telemetry.hello_port", telemetry["hello_port"]),
             ("telemetry.data_port", telemetry["data_port"]))
    seen = {}
    for field, value in ports:
        _require(1 <= value <= 65535, field)
        _require(value not in seen, field + " (conflicts with " + seen.get(value, "") + ")")
        seen[value] = field
    _require(config["log"]["level"] in ("debug", "info", "warn", "error"), "log.level")


def format_config_for_log(config):
    """Return a JSON string safe for logs without modifying the config."""
    redacted = dict(config)
    if "wifi" in redacted:
        redacted["wifi"] = dict(redacted["wifi"])
        if "password" in redacted["wifi"]:
            redacted["wifi"]["password"] = "***"
    return json.dumps(redacted)


def load_config(directory="."):
    """Read config.json, overlay local fields, validate and return the result."""
    prefix = str(directory).rstrip("/") + "/"
    config = _read(prefix + "config.json")
    _merge(config, _read(prefix + "config.local.json", optional=True))
    _validate(config)
    return config


def hybrid_geometry(config):
    """Resolve the configured ball width and active row band inside the detection ROI."""
    params = config["detector"]["params"]
    roi = config["roi"]
    diameter = params.get("hybrid_diameter_px", 26.8)
    first = params.get("hybrid_first_row", 0)
    height = params.get("hybrid_rows", min(40, roi["h"]))
    _require(type(diameter) in (int, float) and 5 <= diameter <= (roi["w"] - 12) / 2,
             "detector.params.hybrid_diameter_px")
    _require(type(first) is int and 0 <= first < roi["h"], "detector.params.hybrid_first_row")
    _require(type(height) is int and 0 < height <= min(255, roi["h"] - first),
             "detector.params.hybrid_rows")
    if "hybrid_refinement" in params:
        rule = params["hybrid_refinement"]
        field = "detector.params.hybrid_refinement"
        _require(isinstance(rule, dict) and len(rule) == 5 and type(diameter) is int, field)
        for name in ("radius", "floor", "cap", "end_zone", "min_columns"):
            _require(type(rule.get(name)) is int, field + "." + name)
        _require(1 <= rule["radius"] <= roi["w"] // 2, field + ".radius")
        _require(0 <= rule["floor"] < 255, field + ".floor")
        _require(1 <= rule["cap"] <= 255, field + ".cap")
        _require(1 <= rule["end_zone"] <= roi["w"] // 2, field + ".end_zone")
        _require(1 <= rule["min_columns"] <= 2 * rule["radius"] + 1, field + ".min_columns")
    return diameter, first, height


def runtime_config_warning(config):
    """Return a startup warning and ICD error for an uncalibrated polarity."""
    if config["detector"]["name"] in ("hybrid", "ruler"):
        return None, 0
    polarity = config["detector"]["params"].get("polarity")
    if polarity == "both":
        return (
            "detector.polarity=both; run P2-T03 polarity calibration",
            ERR_CONFIG,
        )
    return None, 0


def _canonical_json(value):
    if isinstance(value, dict):
        pairs = [json.dumps(key) + ":" + _canonical_json(value[key]) for key in sorted(value)]
        return "{" + ",".join(pairs) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical_json(item) for item in value) + "]"
    if value is None or type(value) in (int, bool, str):
        return json.dumps(value)
    raise ValueError("calibration fingerprint supports integer, boolean, string and null values")


def calibration_fingerprint(config):
    """Return the ICD v1.1 16-hex-character calibration fingerprint."""
    import binascii
    import hashlib

    sensor = config["sensor"]
    payload = {
        "sensor": sensor,
        "chn_detect": config["chn_detect"],
        "roi": config["roi"],
        "hmirror": sensor["hmirror"],
        "vflip": sensor["vflip"],
        "detector.name": config["detector"]["name"],
    }
    params = config["detector"]["params"]
    if config["detector"]["name"] == "hybrid" and "hybrid_refinement" in params:
        # A different center estimator must never silently reuse an old LUT.
        payload["hybrid_geometry"] = hybrid_geometry(config)
        payload["hybrid_refinement"] = params["hybrid_refinement"]
    if config["detector"]["name"] == "ruler":
        payload["ruler_profile"] = params
    digest = hashlib.sha256()
    digest.update(_canonical_json(payload).encode("utf-8"))
    return binascii.hexlify(digest.digest()).decode("ascii")[:16]
