"""Ruler-following strip sampling for the hybrid ball detector."""

from math import ceil, floor

from .compat import np
from .detect_hybrid import HybridDetector, RULER_CENTER_WINDOW_SCALE


MARK_MM = (-100.0, -50.0, 0.0, 50.0, 100.0)


class RulerBand:
    """Copy runs of columns with the same integer vertical offset in C."""

    def __init__(self, width, height, rows):
        self.width, self.height, self.rows = width, height, rows
        self.tiles = []
        self.top = None

    def align(self, top, slope):
        """Set the centre column and the ruler slope in image coordinates."""
        self.top = None
        self.tiles.clear()
        if abs(slope) <= 0.002618:
            row = floor(top + 0.5)
            if 0 <= row <= self.height - self.rows:
                self.top = row
                return True
            return False

        width = self.width
        intercept = top - slope * (width / 2)
        first = floor(intercept + 0.5)
        last = floor(intercept + slope * (width - 1) + 0.5)
        if min(first, last) < 0 or max(first, last) > self.height - self.rows:
            return False

        left, row = 0, first
        while left < width:
            if slope > 0:
                right = ceil((row + 0.5 - intercept) / slope)
            else:
                right = floor((row - 0.5 - intercept) / slope) + 1
            right = max(left + 1, min(width, right))
            while right < width and floor(intercept + slope * right + 0.5) == row:
                right += 1
            while right > left + 1 and floor(intercept + slope * (right - 1) + 0.5) != row:
                right -= 1
            self.tiles.append((left, row, right - left, self.rows))
            left = right
            row = floor(intercept + slope * left + 0.5)
        return True

    def draw(self, frame, dest):
        if self.top is not None:
            dest.draw_image(frame, 0, -self.top)
        else:
            for roi in self.tiles:
                dest.draw_image(frame, roi[0], 0, roi=roi)


class RulerDetector:
    """Locate ruler geometry and run the hybrid detector against the aligned band."""

    def __init__(self, width, height, rows, diameter, calibration, update_frames=1, image_factory=None):
        self.hybrid = HybridDetector(width, rows, diameter, image_factory,
                                     window_scale=RULER_CENTER_WINDOW_SCALE)
        self.band = RulerBand(width, height, rows)
        self.width, self.diameter = width, diameter
        self.search_top, self.search_stop = calibration["search_top"], calibration["search_stop"]
        self.band_off = calibration["band_off"]
        self.reference_marks = calibration["marks"]
        self.correction_x, self.correction_y = calibration["u"], calibration["corr"]
        self.reference = np.array(calibration["ruler_prof"][::4])
        self.reversed_reference = self.reference[::-1]
        self.reference_totals = self._overlap_stats(self.reference)
        self.row_kernel = np.ones(5) / 5
        self.profile_kernel = np.ones(41) / 41
        self.samples = [[0.0] * 5 for _ in range(5)]
        self.sort_buffer = [0.0] * 5
        self.median_marks = [0.0] * 5
        self.raw_marks, self.mark_rows = [None] * 5, [0] * 5
        self.sample_index = self.sample_count = self.phase = 0
        self.update_frames = update_frames
        self.schedule = ((0, 1), (1, 2), (2, 4), (4, 6), (6, 8)) if update_frames == 5 else tuple(
            (8 * i // update_frames, 8 * (i + 1) // update_frames) for i in range(update_frames))
        self.pending_profile = None
        self.pending_shift = None
        self.initial = True
        self.geometry_valid = self.found = False
        self.quality = 0
        self.u = self.position = 0.0
        self.extrapolated = False
        self.search = None
        self.x_correction = 0.0

    def update(self, image):
        if self.initial:
            # Qualify geometry on the first captured image before distributing updates.
            first, stop = 0, 8
            self.initial = False
        else:
            first, stop = self.schedule[self.phase]
            self.phase = (self.phase + 1) % self.update_frames
        self.found = self.extrapolated = False
        self.quality = 0
        view = image.to_numpy_ref() if hasattr(image, "to_numpy_ref") else image
        result = self._update_geometry(view, first, stop)
        if result is not None:
            self.geometry_valid = result
            if not result:
                self.sample_index = self.sample_count = 0
        if not self.geometry_valid:
            return

        self.band.draw(image, self.hybrid.band_image)
        self.hybrid.update_band(self.search)
        detected = self.hybrid.found
        ball = self.hybrid.u if detected else None
        if result is True and not self._remember(ball):
            self.geometry_valid = False
            self.sample_index = self.sample_count = 0
            return
        if not detected:
            return

        self.found, self.u, self.quality = True, ball, self.hybrid.quality
        ball += self.x_correction
        marks = self.median_marks
        ruler_mm = _lookup(ball, marks, MARK_MM)
        correction_mm = _lookup(ruler_mm, self.correction_x, self.correction_y, clamp=True)
        self.position = ruler_mm + correction_mm
        self.extrapolated = ball < marks[0] or ball > marks[-1]

    def _row(self, image, left, right):
        means = np.mean(image[self.search_top:self.search_stop, left:right], axis=1)
        smooth = np.convolve(means, self.row_kernel)
        return self.search_top + int(np.argmax(smooth[2:2 + len(means)]))

    def _profile(self, image, row, left, right):
        start, stop = max(0, row - 6), min(len(image), row + 7)
        means = np.mean(image[start:stop, left:right], axis=0)
        smooth = np.convolve(means, self.profile_kernel)
        return means - smooth[20:20 + len(means)]

    def _update_geometry(self, image, first, stop):
        for task in range(first, stop):
            if task == 0:
                row = self._row(image, 0, self.width)
                self.pending_profile = self._profile(image, row, 0, self.width)[::4]
            elif task == 1:
                shift, score = self._align(self.pending_profile)
                self.pending_profile = None
                if score < 0.20:
                    self.pending_shift = None
                    return False
                self.pending_shift = shift
            elif self.pending_shift is None:
                return False
            elif task < 7:
                self._locate_mark(image, task - 2, self.pending_shift)
            else:
                return self._prepare_band(image, self.pending_shift)
        return None

    def _locate_mark(self, image, index, shift):
        guess = self.reference_marks[index] + shift
        row = self.mark_rows[index] = self._row(image, max(0, int(guess - 45)), min(self.width, int(guess + 45)))
        self.raw_marks[index] = self._measure_mark(image, row, guess, 25)

    def _measure_mark(self, image, row, guess, radius):
        left = max(1, int(guess - radius))
        right = min(self.width - 2, int(guess + radius + 1))
        if right - left < 5 or not 0 <= row < len(image):
            return None
        start = max(0, left - 21)
        stop = min(self.width, right + 21)
        local = self._profile(image, row, start, stop)
        low, high = left - start, right - start
        x = low + int(np.argmin(local[low:high]))
        a, b, c = float(local[x - 1]), float(local[x]), float(local[x + 1])
        curvature = a - 2 * b + c
        if b < -2.5:
            return start + x + (0.5 * (a - c) / curvature if curvature else 0.0)
        return None

    def _prepare_band(self, image, shift):
        self._reject_endpoint()
        line = self._fit_line()
        if line is None:
            return False
        center, slope = line
        fitted = self._fit_marks(None)
        if fitted is not None:
            for index in (0, 4):
                if self.raw_marks[index] is None:
                    x = fitted[index]
                    y = floor(center + slope * (x - self.width / 2) + 0.5)
                    measured = self._measure_mark(image, y, x, 5)
                    if measured is not None:
                        self.raw_marks[index] = measured
        if fitted is None:
            # A real ball can spoil one candidate mark before its position is known.
            fitted = [x + shift for x in self.reference_marks]
        left = floor(fitted[0] - 0.5 * (fitted[1] - fitted[0]) - self.diameter)
        right = ceil(fitted[4] + 0.5 * (fitted[4] - fitted[3]) + self.diameter) + 1
        self.search = (max(0, left), min(self.width, right))
        self.x_correction = (slope * (self.band.rows / 2 - self.band_off)
                             if abs(slope) > 0.002618 else 0.0)
        return self.band.align(center - self.band_off, slope)

    def _reject_endpoint(self):
        marks, reference = self.raw_marks, self.reference_marks
        if any(x is None for x in marks):
            return
        scales = [(marks[i + 1] - marks[i]) / (reference[i + 1] - reference[i]) for i in range(4)]
        a, b, c, d = scales
        # A neighbouring fine tick can replace an outer coarse tick under a large shift.
        # Only discard an endpoint when the three remaining spans follow one trend.
        if abs(d - 2 * c + b) < 0.04 and abs(a - 2 * b + c) > 0.09:
            marks[0] = None
        elif abs(c - 2 * b + a) < 0.04 and abs(d - 2 * c + b) > 0.09:
            marks[4] = None

    def _fit_line(self):
        marks, rows = self.raw_marks, self.mark_rows
        for attempt in range(2):
            count = x_sum = y_sum = xx = xy = yy = 0
            for x, y in zip(marks, rows):
                if x is not None:
                    count += 1
                    x_sum += x
                    y_sum += y
                    xx += x * x
                    xy += x * y
                    yy += y * y
            denominator = count * xx - x_sum * x_sum
            if count < 3 or denominator <= 0:
                return None
            slope = (count * xy - x_sum * y_sum) / denominator
            center = y_sum / count + slope * (self.width / 2 - x_sum / count)
            max_error = max(abs(y - center - slope * (x - self.width / 2))
                            for x, y in zip(marks, rows) if x is not None)
            if max_error <= 8:
                return center, slope
            if attempt == 0 and count >= 4:
                best_error, omit = float("inf"), None
                other_count = count - 1
                for index, x in enumerate(marks):
                    if x is None:
                        continue
                    y = rows[index]
                    sx, sy = x_sum - x, y_sum - y
                    vx = xx - x * x - sx * sx / other_count
                    if vx > 0:
                        vy = yy - y * y - sy * sy / other_count
                        cov = xy - x * y - sx * sy / other_count
                        error = vy - cov * cov / vx
                        if error < best_error:
                            best_error, omit = error, index
                if omit is None:
                    return None
                marks[omit] = None
        return None

    @staticmethod
    def _overlap_stats(profile):
        count = len(profile)
        entire_sum, entire_square = float(np.sum(profile)), float(np.dot(profile, profile))
        data = [(entire_sum, entire_square)] * 23
        for direction in (-1, 1):
            total, squares = entire_sum, entire_square
            for cut in range(1, 12):
                index = count - cut if direction < 0 else cut - 1
                pixel = float(profile[index])
                total, squares = total - pixel, squares - pixel * pixel
                data[11 + direction * cut] = (total, squares)
        return data

    def _align(self, profile):
        count = len(profile)
        corr = np.convolve(profile, self.reversed_reference)
        stats = self._overlap_stats(profile)
        best_shift, best_score = 0, -1.0
        for index, (total_a, squares_a) in enumerate(stats):
            shift = index - 11
            total_b, squares_b = self.reference_totals[22 - index]
            overlap = count - abs(shift)
            variance_a = squares_a - total_a * total_a / overlap
            variance_b = squares_b - total_b * total_b / overlap
            if min(variance_a, variance_b) > 0:
                score = (float(corr[count - 1 + shift]) - total_a * total_b / overlap)
                score /= (variance_a * variance_b) ** 0.5
                if score > best_score:
                    best_shift, best_score = shift, score
        return 4 * best_shift, best_score

    def _fit_marks(self, ball):
        measured = self.raw_marks
        usable = [i for i, x in enumerate(measured) if x is not None and (ball is None or abs(x - ball) > 40)]
        count = len(usable)
        if count < 3:
            return None
        # With no missing marks the pixel fit only supplies its perspective consistency check.
        origin, middle, end = usable[0], usable[count // 2], usable[-1]
        x0, x1, x2 = measured[origin], measured[middle], measured[end]
        if not x0 < x1 < x2:
            return None
        # For t = i - origin, a projective transform has t / (x - x0) linear in t.
        t1, t2 = middle - origin, end - origin
        ratio1, ratio2 = t1 / (x1 - x0), t2 / (x2 - x0)
        slope = (ratio2 - ratio1) / (t2 - t1)
        intercept = ratio1 - slope * t1
        denominator = intercept + slope * (2 - origin)
        if denominator <= 0 or abs(slope) > 0.16 * denominator:
            return None
        marks = measured
        if count < 5:
            marks = [measured[i] if i in usable else x0 + (i - origin) / (intercept + slope * (i - origin))
                     for i in range(5)]
        reference = self.reference_marks
        for i in range(4):
            step, expected = marks[i + 1] - marks[i], reference[i + 1] - reference[i]
            if not 0.74 * expected < step < 1.31 * expected:
                return None
        return marks

    def _remember(self, ball):
        marks = self._fit_marks(ball)
        if marks is None:
            return False
        index = self.sample_index
        self.sample_count = count = min(5, self.sample_count + 1)
        self.sample_index = (index + 1) % 5
        scratch = self.sort_buffer
        for i, samples in enumerate(self.samples):
            samples[index] = marks[i]
            for j in range(count):
                value = samples[j]
                k = j
                while k and scratch[k - 1] > value:
                    scratch[k] = scratch[k - 1]
                    k -= 1
                scratch[k] = value
            self.median_marks[i] = (scratch[(count - 1) // 2] + scratch[count // 2]) * 0.5
        return True


def _lookup(value, keys, values, clamp=False):
    index = 0
    last = len(keys) - 1
    if clamp:
        value = max(keys[0], min(keys[last], value))
    while index + 1 < last and value > keys[index + 1]:
        index += 1
    fraction = (value - keys[index]) / (keys[index + 1] - keys[index])
    return values[index] + fraction * (values[index + 1] - values[index])
