"""Validate USB escape, install the audited root entry, and record an automatic boot."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import time

from mpremote.transport import TransportError

from station.bench.m1_v18 import MODULES
from tools.board.board import (CanMVSerialTransport, image_matches, require_backup,
                               select_port, send_interrupt, upload)


ROOT = Path(__file__).resolve().parents[2]
REMOTE = "/sdcard/hcv/"
DEPLOYMENT = REMOTE + "m4_autostart/"
SKIP = REMOTE + "SKIP_AUTOSTART"
ROOT_ENTRY = "/sdcard/main.py"
ARM = REMOTE + "run/capture-autostart"
CAPTURE = REMOTE + "run/autostart-uart.bin"
ASSETS = ROOT / "reports/data/M4/autostart"


@contextmanager
def connect(port, *, interrupt=True):
    board = CanMVSerialTransport(select_port(port), timeout=1)
    try:
        if interrupt:
            board.enter_raw_repl(timeout_overall=5)
            identity = board.exec("import os; print(os.uname())").decode()
            if not image_matches(identity, "v1.8"):
                raise ValueError("expected Hiwonder v1.8")
        yield board
    finally:
        if board.in_raw_repl:
            try:
                board.exit_raw_repl()
            except OSError:
                pass
        board.close()


def expect(board, marker, seconds):
    data = board.read_until(1, marker, timeout=seconds, timeout_overall=seconds)
    if not data.endswith(marker):
        raise RuntimeError(f"missing USB marker {marker!r}: {data[-220:]!r}")
    print(data.decode("utf-8", errors="replace").strip(), flush=True)


def preflight(port):
    require_backup()
    local = ROOT / "k230/boot_autostart.py"
    digest = sha256(local.read_bytes()).digest()
    staged = REMOTE + "run/boot-preflight-" + digest.hex()[:12] + ".py"
    source = f"with open({staged!r}) as stream:\n    code = stream.read()\nexec(code, {{'__name__':'__main__'}})"
    with connect(port) as board:
        if not board.fs_exists(staged):
            upload(board, local, staged)
        if board.fs_hashfile(staged, "sha256") != digest:
            raise RuntimeError("preflight script digest mismatch")
        already = board.fs_exists(SKIP)
        if not already:
            board.fs_writefile(SKIP, b"")
        try:
            evidence = board.exec(source)
            if b"HCV_BOOT_SKIPPED" not in evidence:
                raise RuntimeError("skip file did not bypass camera initialization")
            print(evidence.decode().strip(), flush=True)
        finally:
            if not already:
                board.fs_rmfile(SKIP)
        if already:
            raise RuntimeError("maintenance switch active; leave it in place")
        board.exec_raw_no_follow(source)
        expect(board, b"HCV_BOOT_WINDOW,5000\r\n", 5)
        send_interrupt(board.serial)
        expect(board, b"HCV_BOOT_USB_ESCAPE\r\n", 4)
        board.enter_raw_repl(timeout_overall=3)
        print(board.exec("print('HCV_USB_RECOVERED')").decode().strip(), flush=True)


def install(port):
    preflight(port)
    with connect(port) as board:
        code = (ROOT / "k230/boot_autostart.py").read_bytes()
        digest = sha256(code).digest()
        if board.fs_exists(ROOT_ENTRY) and board.fs_hashfile(ROOT_ENTRY, "sha256") != digest:
            raise RuntimeError("existing /sdcard/main.py needs separate backup and review")
        files = [(ROOT / f"k230/hcv/{name}.py", DEPLOYMENT + f"hcv/{name}.py") for name in MODULES]
        files.append((ROOT / "k230/main_hcv.py", DEPLOYMENT + "main_hcv.py"))
        files.extend((ASSETS / name, DEPLOYMENT + name) for name in ("config.json", "calib.json"))
        for source, destination in files:
            digest_local = sha256(source.read_bytes()).digest()
            if not board.fs_exists(destination) or board.fs_hashfile(destination, "sha256") != digest_local:
                upload(board, source, destination)
        if not board.fs_exists(ROOT_ENTRY):
            staged = "/sdcard/.hcv-main-staged.py"
            board.fs_writefile(staged, code, chunk_size=256)
            if board.fs_hashfile(staged, "sha256") != digest:
                raise RuntimeError("staged root entry digest mismatch")
            board.exec(f"import os; os.rename({staged!r}, {ROOT_ENTRY!r})")
        if board.fs_hashfile(ROOT_ENTRY, "sha256") != digest:
            raise RuntimeError("root entry digest mismatch")
        print("HCV_ROOT_VERIFIED", digest.hex(), flush=True)


def reset(board):
    board.exec_raw_no_follow("import machine, time; print('HCV_REBOOTING'); time.sleep_ms(250); machine.reset()")
    expect(board, b"HCV_REBOOTING\r\n", 3)
    board.in_raw_repl = False


def capture(port, output):
    require_backup()
    with connect(port) as board:
        if board.fs_exists(SKIP):
            raise RuntimeError("maintenance switch active")
        if board.fs_exists(CAPTURE):
            board.fs_rmfile(CAPTURE)
        board.fs_writefile(ARM, b"")
        reset(board)
    print("Awaiting autonomous UART capture.", flush=True)
    time.sleep(78)
    with connect(port) as board:
        if board.fs_exists(ARM):
            raise RuntimeError("root entry did not consume the capture arm")
        output.write_bytes(board.fs_readfile(CAPTURE, chunk_size=4096))
        print("HCV_UART_READBACK", len(output.read_bytes()), flush=True)


def verify_continuous_boot(port, output):
    with connect(port) as board:
        reset(board)
    deadline = time.monotonic() + 28
    log = bytearray()
    while time.monotonic() < deadline:
        try:
            with connect(port, interrupt=False) as board:
                while time.monotonic() < deadline and log.count(b"HCV_M1_SAMPLE,") < 4:
                    log.extend(board.serial.read(4096))
            break
        except (OSError, ValueError, TransportError):
            time.sleep(0.2)
    output.write_bytes(log)
    expected = (b"detector=hybrid", b"mode=1920x1080x60", b"calib_id=61441")
    if log.count(b"HCV_M1_SAMPLE,") < 4 or not all(marker in log for marker in expected):
        raise RuntimeError("USB did not confirm the normal autonomous startup")
    print("HCV_NORMAL_BOOT_CONFIRMED", len(log), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("preflight", "install", "capture", "verify-boot", "reboot", "disable", "enable"))
    parser.add_argument("--port", default="auto")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.operation == "capture":
        capture(args.port, args.output or ASSETS / "uart.bin")
    elif args.operation == "verify-boot":
        verify_continuous_boot(args.port, args.output or ASSETS / "continuous-start.log")
    elif args.operation in ("reboot", "disable", "enable"):
        with connect(args.port) as board:
            if args.operation == "disable":
                board.fs_writefile(SKIP, b"")
                print("HCV_MAINTENANCE_ENABLED")
            elif args.operation == "enable":
                if board.fs_exists(SKIP):
                    board.fs_rmfile(SKIP)
                reset(board)
            else:
                reset(board)
    else:
        {"preflight": preflight, "install": install}[args.operation](args.port)
