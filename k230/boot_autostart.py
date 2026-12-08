"""USB-recoverable root entry for the H-CV 1080p60 deployment."""

import os
import sys
import time

ROOT = "/sdcard/hcv"
CONFIG = ROOT + "/m4_autostart"
SKIP = ROOT + "/SKIP_AUTOSTART"
ARM_CAPTURE = ROOT + "/run/capture-autostart"
UART_OUTPUT = ROOT + "/run/autostart-uart.bin"


def present(path):
    try:
        os.stat(path)
        return True
    except OSError as error:
        if error.args[0] == 2:
            return False
        raise


def recovery_window():
    if hasattr(os, "EXITPOINT_ENABLE"):
        os.exitpoint(os.EXITPOINT_ENABLE)
    print("HCV_BOOT_WINDOW,5000")
    for _ in range(50):
        os.exitpoint()
        time.sleep_ms(100)


def boot():
    if present(SKIP):
        print("HCV_BOOT_SKIPPED")
        return
    try:
        recovery_window()
    except KeyboardInterrupt:
        print("HCV_BOOT_USB_ESCAPE")
        return

    sys.path.insert(0, CONFIG)
    import hcv  # Bind the isolated package before main_hcv adjusts sys.path.
    from main_hcv import run

    if not present(ARM_CAPTURE):
        run(max_runtime_s=None, config_directory=CONFIG, calibration_path=CONFIG + "/calib.json")
        return

    os.remove(ARM_CAPTURE)
    capture = memoryview(bytearray(96 * 1024))
    used = 0

    def observe(packet, sent):
        nonlocal used
        if sent != len(packet) or used + sent > len(capture):
            raise RuntimeError("HCV_BOOT_UART_CAPTURE_INCOMPLETE")
        capture[used:used + sent] = packet
        used += sent

    run(max_runtime_s=65, config_directory=CONFIG, calibration_path=CONFIG + "/calib.json",
        observe_uart=observe, report_capture_span=True)
    with open(UART_OUTPUT, "wb") as stream:
        stream.write(capture[:used])
    print("HCV_BOOT_UART_CAPTURE,%d" % used)


if __name__ == "__main__":
    boot()
