"""Run M1 with an in-memory polarity override and record packed STATUS bytes."""

import binascii
import sys

sys.path.insert(0, "/sdcard/hcv")
for name in list(sys.modules):
    if name == "main_hcv" or name == "hcv" or name.startswith("hcv."):
        del sys.modules[name]

import main_hcv


load_config = main_hcv.load_config
pack_status = main_hcv.pack_status_into


def load_both(directory):
    config = load_config(directory)
    config["detector"]["params"]["polarity"] = "both"
    return config


def record_status(buffer, *fields):
    result = pack_status(buffer, *fields)
    print("HCV_STATUS_HEX," + binascii.hexlify(buffer).decode())
    return result


main_hcv.load_config = load_both
main_hcv.pack_status_into = record_status
try:
    main_hcv.run(max_runtime_s=3, config_directory="/sdcard/hcv/m1_v18")
finally:
    main_hcv.load_config = load_config
    main_hcv.pack_status_into = pack_status
