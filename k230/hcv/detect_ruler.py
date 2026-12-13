"""Per-frame measurement against the 10 mm scale on the competition rail.

All coordinates are in the incoming 640 x 360 frame. The painted zero,
pitch and perspective are estimated afresh, including after a lost frame.
No reference image, saved camera pose or previous ball location is used.
"""

from array import array
from math import ceil, floor, sqrt


def _middle(values, n):
    # Sort only the populated prefix of a reusable 12-value scratch buffer.
    for i in range(1, n):
        item = values[i]
        j = i
        while j and values[j - 1] > item:
            values[j] = values[j - 1]
            j -= 1
        values[j] = item
    return (values[n // 2] + values[(n - 1) // 2]) * 0.5


class RulerDetector:
    def __init__(self, params, image_factory=None):
        self.params = params
        self.options = {}
        if image_factory is None:
            from image import Image, GRAYSCALE, ALLOC_REF
            self.options = {"alloc": ALLOC_REF}

            def image_factory(w, h, buf):
                return Image(w, h, GRAYSCALE, alloc=ALLOC_REF, data=buf)

        self.probe = image_factory(480, 160, bytearray(480 * 160))
        self.rows = bytearray(12 * 80)
        self.edge_y = [0.0] * 12
        self.slopes = [0.0] * 12
        self.band = image_factory(640, 32, bytearray(640 * 32))
        self.upper = image_factory(640, 19, bytearray(640 * 19))
        self.lower = image_factory(640, 19, bytearray(640 * 19))
        self.ticks = image_factory(640, 4, bytearray(640 * 4))
        self.energy = bytearray(640)
        self.across = bytearray(640)
        self.channel = bytearray(640)
        self.profile = bytearray(640)
        self.weight = bytearray(640)
        self.marks = array("f", [0.0] * 25)
        self.found = self.geometry_valid = False
        self.u = self.v = self.position_mm = 0.0
        self.zero = self.edge = self.slope = 0.0
        self.pitch = self.bend = 0.0
        self.quality = self.support = 0

    def _line(self, frame):
        # Pool 40x2 cells in native code, then search for a dark-to-light
        # transition with a dark channel above it, in 12 separate columns.
        rows = self.rows
        self.probe.draw_image(frame, -80, -104)
        self.probe.mean_pooled(40, 2, data=rows, **self.options)
        heights = self.edge_y
        for j in range(12):
            best = self.params["min_edge_rise"]
            index = 0
            for i in range(96 + j, 924 + j, 12):
                rise = rows[i + 12] - rows[i - 12]
                if rise > best and rows[i + 12] - rows[i - 72] > 12:
                    best, index = rise, i
            if not index:
                heights[j] = 0.0
                continue
            left = rows[index] - rows[index - 24]
            right = rows[index + 24] - rows[index]
            den = 2 * best - left - right
            delta = (right - left) / den if den > 0 else 0.0
            heights[j] = 104.5 + 2 * (index // 12) + max(-1.0, min(1.0, delta))

        # Median long-baseline slope followed by a fit of the inliers.
        work = self.slopes
        count = 0
        for j in range(6):
            if heights[j] and heights[j + 6]:
                work[count] = (heights[j + 6] - heights[j]) / 240.0
                count += 1
        if count < 3:
            return False
        slope = _middle(work, count)
        count = 0
        for j in range(12):
            if heights[j]:
                work[count] = heights[j] - slope * (40 * j - 220.5)
                count += 1
        edge = _middle(work, count)
        n = sx = sy = sxx = sxy = 0
        lo, hi = 12, -1
        for j in range(12):
            x, y = 40 * j - 220.5, heights[j]
            if y and abs(y - edge - slope * x) < 3.0:
                n += 1
                sx += x
                sy += y
                sxx += x * x
                sxy += x * y
                if j < lo:
                    lo = j
                hi = j
        if n < 6 or hi - lo < 6:
            return False
        slope = (n * sxy - sx * sy) / (n * sxx - sx * sx)
        edge = (sy - slope * sx) / n
        if abs(slope) > 0.24 or edge - 320 * abs(slope) < 24 or edge + 320 * abs(slope) > 351:
            return False
        self.edge, self.slope = edge, slope
        return True

    def _align(self, frame):
        # A single 32-row strip contains both the ball and the printed scale.
        # Draw each run of identically shifted columns in the C image library.
        slope = self.slope
        top = self.edge - 23.0 - 320.0 * slope
        left = 0
        while left < 640:
            row = floor(top + slope * left + 0.5)
            if slope > 0:
                right = ceil((row + 0.5 - top) / slope)
            elif slope < 0:
                right = floor((row - 0.5 - top) / slope) + 1
            else:
                right = 640
            right = min(640, max(left + 1, right))
            self.band.draw_image(frame, left, 0, roi=(left, row, right - left, 32))
            left = right
        self.ticks.draw_image(self.band, 0, -25)
        self.ticks.mean_pooled(1, 4, data=self.profile, **self.options)

    def _mark(self, first, last, minimum, check_zero=False):
        # Four times the contrast against the two shoulders of each dark tick.
        p = self.profile
        peak = 0
        best = minimum - 1
        for x in range(max(5, first), min(635, last)):
            value = (p[x - 5] + p[x - 4] + p[x + 4] + p[x + 5]
                     - p[x - 1] - 2 * p[x] - p[x + 1])
            if value > best:
                peak, best = x, value
        if not peak:
            return 0.0
        if check_zero:
            # The zero is bolder than the ordinary centimetre ticks. If two
            # are equally plausible, a one-tick origin error is unacceptable.
            for x in range(first, last):
                if abs(x - peak) > 6:
                    value = (p[x - 5] + p[x - 4] + p[x + 4] + p[x + 5]
                             - p[x - 1] - 2 * p[x] - p[x + 1])
                    if value * 9 > best * 8:
                        return 0.0
        left, here, right = p[peak - 1], p[peak], p[peak + 1]
        den = left + right - 2 * here
        frac = 0.5 * (left - right) / den if den > 0 else 0.0
        return peak + max(-0.5, min(0.5, frac))

    def _fit_ticks(self, zero):
        marks = self.marks
        marks[12] = zero
        for sign in (-1, 1):
            prev = zero
            step = 20.0 * sign
            gap = 0
            for j in range(1, 13):
                gap += 1
                guess = int(prev + gap * step + 0.5)
                tick = self._mark(guess - 4, guess + 5, self.params["min_tick_contrast"])
                if tick:
                    measured = (tick - prev) / gap
                    if 15.0 < sign * measured < 26.0:
                        step = 0.5 * (step + measured)
                        prev, gap = tick, 0
                    else:
                        tick = 0.0
                marks[12 + j * sign] = tick

        # Fit x(t) = zero + pitch*t + bend*t*t, t in centimetres.
        # Discard inconsistent fine ticks, then check coverage and orientation.
        for iteration in range(2):
            s2 = s3 = s4 = sx = sxx = 0
            neg = pos = 0
            left = right = 0
            for i in range(-12, 13):
                if i == 0 or not marks[i + 12]:
                    continue
                dx = marks[i + 12] - zero
                if iteration and abs(dx - i * (pitch + i * bend)) > 2.8:
                    marks[i + 12] = 0.0
                    continue
                if i < 0:
                    neg += 1
                    if not left:
                        left = i
                else:
                    pos += 1
                    right = i
                ii = i * i
                s2 += ii
                s3 += ii * i
                s4 += ii * ii
                sx += i * dx
                sxx += ii * dx
            if neg < 5 or pos < 5 or left > -7 or right < 7:
                return False
            den = s2 * s4 - s3 * s3
            pitch = (s4 * sx - s3 * sxx) / den
            bend = (s2 * sxx - s3 * sx) / den
        if not (16.0 < pitch < 24.5) or pitch - 25 * abs(bend) < 12.0:
            return False
        self.zero, self.pitch, self.bend = zero, pitch, bend
        self.support = neg + pos + 1
        return True

    def _end(self, side, span):
        # Cross-check the centimetre numbering against the physical mouths.
        # A good fit to equally spaced ticks alone cannot exclude a whole-cm slip.
        t = side * 12.75
        expected = int(self.zero + t * (self.pitch + t * self.bend) + 0.5)
        p = self.channel
        best, offset = self.params["min_end_contrast"], None
        for x in range(max(10, expected - span), min(630, expected + span + 1)):
            value = side * (p[x + 3] - p[x - 3] + p[x + 10] - p[x - 10])
            if value > best:
                best, offset = value, x - expected
        return offset

    def _scale(self):
        zero = self._mark(264, 377, self.params["min_zero_contrast"], True)
        if not zero or not self._fit_ticks(zero):
            return False
        self.upper.draw_image(self.band, 0, 0)
        self.upper.mean_pooled(1, 19, data=self.channel, **self.options)
        if self._end(1, 10) is not None:
            return True
        # A partially covered bold line can make an ordinary mark win. Only
        # renumber the grid when BOTH visible ends agree on the same shift.
        left, right = self._end(-1, 54), self._end(1, 54)
        if left is None or right is None or abs(left - right) > 11:
            return False
        step = round((left + right) / (2 * self.pitch))
        if not step or abs(step) > 2:
            return False
        a, b = self.marks[11 + step], self.marks[13 + step]
        if not a or not b or abs(b - a - 2 * self.pitch) > 4:
            return False
        if not self._fit_ticks((a + b) * 0.5 - self.bend):
            return False
        return self._end(1, 9) is not None and self._end(-1, 13) is not None

    def _ball(self):
        # Look down each column. A vertical bracket edge can be strong from
        # left to right but lacks the dark rim and glints of the steel ball.
        self.lower.draw_image(self.band, 0, -1)
        self.upper.difference(self.lower)
        e = self.energy
        self.upper.mean_pooled(1, 19, data=e, **self.options)
        # A long shiny patch of tape can have a vertical response but
        # usually lacks horizontal texture. Its contribution is bounded.
        self.upper.draw_image(self.band, 0, 0)
        self.lower.draw_image(self.band, -1, 0)
        self.upper.difference(self.lower)
        across = self.across
        self.upper.mean_pooled(1, 19, data=across, **self.options)
        z, a, b = self.zero, self.pitch, self.bend
        lo = max(11, int(z - 12.4 * (a - 12.4 * b)))
        hi = min(628, int(z + 12.4 * (a + 12.4 * b)))
        params = self.params
        low, cap = params["gradient_floor"], params["gradient_cap"]
        w = self.weight
        total = best = 0
        mid = lo
        for i in range(lo - 9, hi + 10):
            value = e[i] - low
            if value > 0:
                w[i] = min(cap, value) + min(cap, max(0, across[i] - low))
            else:
                w[i] = 0
            total += w[i]
            if i >= lo + 10:
                total -= w[i - 19]
            if i >= lo + 9 and total > best:
                mid, best = i - 9, total
        if best < params["min_score"]:
            return
        mass = moment = active = textured = 0
        for x in range(mid - 10, mid + 11):
            if e[x] > low:
                active += 1
                if across[x] > low:
                    textured += 1
            weight = e[x] - params["center_floor"]
            if weight > 0:
                weight = min(params["center_cap"], weight)
                mass += weight
                moment += x * weight
        if (active < params["min_columns"] or textured < params["min_texture"]
                or mass < params["min_mass"]):
            return
        u = moment / mass
        v = self.edge + self.slope * (u - 320.0) - 13.0
        # Project the ball onto the scale along its local normal. The scale
        # sampling line is 16.5 pixels below the centre of the ball band.
        dx = u - z - 16.5 * self.slope / (1.0 + self.slope * self.slope)
        radicand = a * a + 4 * b * dx
        if radicand <= 0:
            return
        mm = 20.0 * dx / (a + sqrt(radicand))
        if abs(mm) > 125.0:
            return
        self.u, self.v, self.position_mm = u, v, mm
        self.quality, self.found = 255, True

    def update(self, frame, x=0, y=0):
        self.found = self.geometry_valid = False
        self.quality = self.support = 0
        if not self._line(frame):
            return
        self._align(frame)
        if not self._scale():
            self.support = 0
            return
        self.geometry_valid = True
        self._ball()
