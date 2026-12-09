from array import array

import numpy as np
import pytest

from tools.detector_bench.detectors.board_hybrid import ArrayImage, make
from tools.detector_bench.detectors.hybrid import Gradient
from tools.detector_bench.ruler_reference import RulerReference, ruler_profile, ruler_row
from hcv.detect_hybrid import HybridDetector, _even_mad
from hcv.detect_ruler import RulerBand, RulerDetector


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


def test_ruler_bounds_exclude_edge_energy_before_proposing_a_ball():
    rows, cols = np.ogrid[:40, :640]
    frame = np.full((40, 640), 156, np.uint8)
    frame[:, 502:] = 0
    context = {"band": (0, 40), "px_per_mm": 2.68, "ball_diameter_mm": 10}
    reference = Gradient(context)
    board = HybridDetector(640, 40, 26.8, ArrayImage)
    board.update(frame)
    assert board.found
    assert reference.detect(frame)[0]

    # The dark edge is inside the proposal box of an allowed x, but outside the search.
    limits = (50, 499)
    board.update(frame, search=limits)
    assert not board.found
    assert not reference.detect(frame, limits)[0]

    frame[(rows - 20) ** 2 + (cols - 300) ** 2 < 13 ** 2] = 45
    board.update(frame, search=limits)
    assert board.found
    assert board.u == pytest.approx(300.5, abs=0.1)
    assert reference.detect(frame, limits)[0]


@pytest.mark.parametrize("slope", [-0.02625, -0.025, 0, 0.025, 0.02625])
def test_ruler_band_matches_nearest_column_sampling(slope):
    columns = np.arange(640)
    rows = np.arange(40)[:, None]
    src = ((np.arange(360)[:, None] * 31 + columns * 17) % 256).astype(np.uint8)
    band = RulerBand(640, 360, 40)
    dest = ArrayImage(640, 40, bytearray(640 * 40))

    assert band.align(150.25, slope)
    band.draw(src, dest)
    first = np.floor((150.25 - 320 * slope) + columns * slope + 0.5).astype(int)
    np.testing.assert_array_equal(dest.pixels, src[rows + first, columns])
    assert not band.align(-10, slope)


def test_ruler_discards_positions_after_reference_loss_and_reacquires():
    marks = [40, 175, 310, 445, 580]
    frame = np.full((91, 640), 170, np.uint8)
    frame[63:79] = 230
    for x in marks:
        frame[63:79, x - 1:x + 2] = 40
    row = ruler_row(frame, 48)
    calibration = {"marks": marks, "ruler_prof": ruler_profile(frame, row).tolist(),
                   "u": [-120, 120], "corr": [0, 0], "band_off": row - 20,
                   "search_top": 48, "search_stop": 90}
    board = RulerDetector(640, 91, 40, 26.8, calibration, image_factory=ArrayImage)
    reference = RulerReference(calibration)
    rows, cols = np.ogrid[:91, :640]
    frame[(rows - 40) ** 2 + (cols - 309.5) ** 2 < 13 ** 2] = 25
    board.update(frame)
    assert board.geometry_valid and board.found
    expected, valid = reference.step(frame)
    assert valid and expected == pytest.approx(0, abs=0.3)
    assert board.position == pytest.approx(expected, abs=0.05)

    hidden_ruler = frame.copy()
    hidden_ruler[48:] = 170
    board.update(hidden_ruler)
    assert not board.geometry_valid and not board.found and not board.quality
    assert board.sample_count == 0
    assert reference.step(hidden_ruler) == (None, False)

    board.update(frame)
    assert board.geometry_valid and board.found
    assert board.sample_count == 1
