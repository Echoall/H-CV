from array import array

import numpy as np
import pytest

from tools.detector_bench.detectors.board_hybrid import ArrayImage, make
from tools.detector_bench.detectors.hybrid import Gradient
from hcv.detect_hybrid import HybridDetector, _even_mad


@pytest.mark.parametrize("width", [639, 640])
def test_hybrid_detects_a_disk_in_offset_band_then_clears_presence(width):
    detector = HybridDetector(width, 40, 26.8, ArrayImage)
    rows, columns = np.ogrid[:54, :width + 11]
    disk = (rows - 25) ** 2 + (columns - 300) ** 2 < 13 ** 2
    roi = np.where(disk, 45, 156).astype(np.uint8)
    detector.update(roi, x=7, y=6)
    assert detector.found
    assert detector.u == pytest.approx(293.5, abs=0.1)
    roi[:] = 156
    detector.update(roi, x=7, y=6)
    assert not detector.found
    assert detector.quality == 0


def test_adapter_ignores_image_rows_outside_the_requested_band():
    rows, columns = np.ogrid[:48, :640]
    disk = (rows - 8) ** 2 + (columns - 320) ** 2 < 6 ** 2
    roi = np.where(disk, 45, 156).astype(np.uint8)
    detector = make({"band": (16, 48), "px_per_mm": 2.68, "ball_diameter_mm": 10})
    assert not detector.detect(roi)[0]


@pytest.mark.parametrize("values", [(1, 1, 20, 20), (2, 2, 2, 20), (2, 2, 20, 40), (0, 0, 0, 255)])
def test_even_profile_mad_uses_both_middle_ranks(values):
    histogram = array("H", [0] * 256)
    for value in values:
        histogram[value] += 1
    median = np.median(values)
    assert _even_mad(histogram, len(values) // 2, int(2 * median)) == 4 * np.median(abs(values - median))


def test_pc_and_board_choose_first_equal_gradient_peak(monkeypatch):
    energy = [0, 0, 2, 2, 1, 0, 1, 2, 2, 2, 1, 1, 1, 19, 2, 1, 0, 2, 2, 2,
              0, 0, 21, 33, 2, 22, 34, 1, 1, 2, 2, 1, 0, 0, 2, 1, 2, 1, 2, 0]
    # The proposal box has the same maximum at indices 22, 26 and 27.
    reference = Gradient({"band": (0, 2), "px_per_mm": 10.5, "ball_diameter_mm": 1})
    monkeypatch.setattr(reference, "energy", lambda _: np.array(energy))
    board = HybridDetector(len(energy) + 1, 2, 10.5, ArrayImage)
    board.energy[:] = bytes(energy)

    assert reference.detect(None) == (True, 19.75)
    assert board._proposal() == 19
