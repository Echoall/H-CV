"""Reference A-2 ruler geometry for the 640 px grayscale detection channel."""

from math import ceil, floor

import numpy as np

from tools.detector_bench.detectors.hybrid import make as hybrid_detector


MARK_MM = np.array([-100.0, -50.0, 0.0, 50.0, 100.0])


def ruler_row(image, search_top=40, center=None, search_stop=None):
    """Locate the ruler's white strip using a five-row box average."""
    left, right = (0, image.shape[1]) if center is None else (
        int(max(0, center - 45)), int(min(image.shape[1], center + 45))
    )
    row_means = image[search_top:search_stop, left:right].astype(np.float32).mean(axis=1)
    return search_top + int(np.argmax(np.convolve(row_means, np.ones(5) / 5, "same")))


def ruler_profile(image, row):
    band = image[max(0, row - 6):row + 7].astype(np.float32).mean(axis=0)
    return band - np.convolve(band, np.ones(41) / 41, "same")


def align_profile(profile, reference):
    profile, reference = profile[::4], reference[::4]
    width = len(profile)
    best, offset = -1.0, 0
    for shift in range(-11, 12):
        a = profile[max(0, shift):width + min(0, shift)]
        b = reference[max(0, -shift):width - max(0, shift)]
        a, b = a - a.mean(), b - b.mean()
        score = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
        if score > best:
            best, offset = score, shift
    return 4 * offset, best


def measure_mark(profile, guess, radius):
    left, right = max(1, int(guess - radius)), min(len(profile) - 2, int(guess + radius + 1))
    if right - left < 5:
        return np.nan
    x = left + int(np.argmin(profile[left:right]))
    a, b, c = profile[x - 1:x + 2]
    if b >= -2.5:
        return np.nan
    den = a - 2 * b + c
    return x + (0.5 * (a - c) / den if den else 0)


def locate_marks(image, guesses, search_top=40, search_stop=None):
    marks, rows = np.empty(len(guesses)), np.empty(len(guesses))
    for index, guess in enumerate(guesses):
        row = rows[index] = ruler_row(image, search_top, guess, search_stop)
        marks[index] = measure_mark(ruler_profile(image, int(row)), guess, 25)
    return marks, rows


def ruler_search(marks, diameter, width):
    """Extend each end by 25 mm on the outer segment and one apparent diameter."""
    left = marks[0] - 0.5 * (marks[1] - marks[0]) - diameter
    right = marks[-1] + 0.5 * (marks[-1] - marks[-2]) + diameter
    return max(0, floor(left)), min(width, ceil(right) + 1)


def projective_marks(raw, reference, ball=None):
    good = np.isfinite(raw)
    if ball is not None:
        good &= np.abs(raw - ball) > 40
    accepted = np.flatnonzero(good)
    if accepted.size < 3:
        return None
    indices = np.array([accepted[0], accepted[len(accepted) // 2], accepted[-1]])
    u, x = MARK_MM[indices] / 50, raw[indices]
    design = np.column_stack((u, np.ones(3), -u * x))
    try:
        a, b, c = np.linalg.solve(design, x)
    except np.linalg.LinAlgError:
        return None
    if abs(c) > 0.16:
        return None
    model = (a * (MARK_MM / 50) + b) / (1 + c * (MARK_MM / 50))
    marks = np.where(good, raw, model)
    scale = np.diff(marks) / np.diff(reference)
    return marks if np.all((0.74 < scale) & (scale < 1.31)) else None


class RulerReference:
    def __init__(self, calibration, detector_context=None, search_top=40, update_frames=1):
        context = detector_context or {"band": (0, 40), "px_per_mm": 2.68, "ball_diameter_mm": 10.0}
        self.detector = hybrid_detector(context)
        self.detector.win = 1.15
        self.diameter = context["px_per_mm"] * context["ball_diameter_mm"]
        self.calibration = calibration
        self.reference = np.asarray(calibration["ruler_prof"])
        self.marks = np.asarray(calibration["marks"])
        self.history = []
        self.search_top = calibration.get("search_top", search_top)
        self.search_stop = calibration.get("search_stop")
        if update_frames == 5:
            self.stages = ((0,), (1,), (2, 3), (4, 5), (6, 7))
        else:
            self.stages = tuple(range(8 * i // update_frames, 8 * (i + 1) // update_frames)
                                for i in range(update_frames))
        self.frame = 0
        self.raw = np.empty(5)
        self.rows = np.empty(5)
        self.geometry = self.shift = self.profile = None

    def _invalid(self):
        self.geometry = None
        self.history.clear()
        return None, False

    def _update(self, image):
        tasks = range(8) if not self.frame else self.stages[(self.frame - 1) % len(self.stages)]
        for task in tasks:
            if task == 0:
                row = ruler_row(image, self.search_top, search_stop=self.search_stop)
                self.profile = ruler_profile(image, row)
            elif task == 1:
                shift, score = align_profile(self.profile, self.reference)
                self.shift = shift if score >= 0.20 else None
                if self.shift is None:
                    return False
            elif self.shift is None:
                return False
            elif task < 7:
                idx = task - 2
                marks, rows = locate_marks(image, self.marks[idx:idx + 1] + self.shift,
                                            self.search_top, self.search_stop)
                self.raw[idx], self.rows[idx] = marks[0], rows[0]
            else:
                self.geometry = self._align_band(image, self.raw.copy(), self.rows)
                return self.geometry is not None
        return None

    def _align_band(self, image, raw, rows):
        height, width = image.shape
        curvature = np.abs(np.diff(np.diff(raw) / np.diff(self.marks), n=2))
        if curvature[1] < 0.04 and curvature[0] > 0.09:
            raw[0] = np.nan
        elif curvature[0] < 0.04 and curvature[1] > 0.09:
            raw[4] = np.nan
        real = np.flatnonzero(np.isfinite(raw))
        if real.size < 3:
            return None
        slope, intercept = np.polyfit(raw[real], rows[real], 1)
        residuals = np.abs(rows[real] - (slope * raw[real] + intercept))
        if residuals.max() > 8 and real.size >= 4:
            candidates = []
            for index in real:
                keep = real[real != index]
                fit = np.polyfit(raw[keep], rows[keep], 1)
                error = rows[keep] - np.polyval(fit, raw[keep])
                candidates.append((float(error @ error), index, fit, np.abs(error)))
            _, omit, (slope, intercept), residuals = min(candidates, key=lambda item: item[0])
            raw[omit] = np.nan
        if residuals.max() > 8:
            return None
        partial = projective_marks(raw, self.marks)
        if partial is not None:
            for index in (0, 4):
                if not np.isfinite(raw[index]):
                    y = floor(intercept + slope * partial[index] + 0.5)
                    if 0 <= y < height:
                        raw[index] = measure_mark(ruler_profile(image, y), partial[index], 5)
        if abs(slope) <= 0.002618:
            intercept += slope * width / 2
            slope = 0.0
        top = slope * np.arange(width) + intercept - self.calibration["band_off"]
        first = np.floor(top + 0.5).astype(int)
        if first.min() < 0 or first.max() > height - self.detector.band[1]:
            return None
        allowed = ruler_search(self.marks + self.shift if partial is None else partial, self.diameter, width)
        return first, allowed, slope, raw

    def step(self, image):
        refreshed = self._update(image)
        self.frame += 1
        if refreshed is False:
            return self._invalid()
        if self.geometry is None:
            return None, False
        first, allowed, slope, raw = self.geometry
        strip = image[np.arange(self.detector.band[1])[:, None] + first, np.arange(image.shape[1])]
        found, ball = self.detector.detect(strip, allowed)
        if refreshed:
            marks = projective_marks(raw, self.marks, ball if found else None)
            if marks is None:
                return self._invalid()
            self.history = (self.history + [marks])[-5:]
        if not found:
            return None, True
        marks = np.median(self.history, axis=0)
        ball += slope * (sum(self.detector.band) / 2 - self.calibration["band_off"])
        i = int(np.clip(np.searchsorted(marks, ball) - 1, 0, 3))
        ruler_mm = MARK_MM[i] + 50 * (ball - marks[i]) / (marks[i + 1] - marks[i])
        correction = np.interp(ruler_mm, self.calibration["u"], self.calibration["corr"])
        return float(ruler_mm + correction), True
