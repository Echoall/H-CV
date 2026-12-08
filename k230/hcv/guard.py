"""CanMV board-side deadline and interrupt checkpoints."""

import os
import time


_deadline = None
_started = False


def start(deadline_s):
    """Enable CanMV exit points and set a deadline in seconds."""
    global _deadline, _started
    if deadline_s is not None and deadline_s <= 0:
        raise ValueError("deadline_s must be positive")
    _deadline = None if deadline_s is None else time.ticks_add(time.ticks_ms(), int(1000 * deadline_s))
    _started = True
    if hasattr(os, "EXITPOINT_ENABLE"):
        os.exitpoint(os.EXITPOINT_ENABLE)


def tick():
    """Run inside loops so the script can stop independently of the host."""
    if not _started:
        raise RuntimeError("guard.start must be called before guard.tick")
    if hasattr(os, "exitpoint"):
        os.exitpoint()
    if _deadline is not None and time.ticks_diff(_deadline, time.ticks_ms()) <= 0:
        raise RuntimeError("board-side guard deadline exceeded")
