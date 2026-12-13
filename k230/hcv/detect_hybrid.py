"""Reference-free gradient proposal and local-background ball centre."""

from array import array

from .compat import np


FLANK = 6
SUBPIXEL = 10000


def _median_bin(histogram, rank, center=None):
    total = 0
    for value in range(256):
        if center is None:
            total += histogram[value]
        else:
            low, high = center - value, center + value
            total += histogram[low] if low >= 0 else 0
            total += histogram[high] if value and high < 256 else 0
        if total > rank:
            return value
    return 0


def _even_mad(histogram, rank, doubled_median):
    """Return four times the MAD without interpolating the histogram."""
    total = 0
    lower_distance = None
    for distance in range(doubled_median % 2, max(doubled_median, 510 - doubled_median) + 1, 2):
        left = (doubled_median - distance) // 2
        right = (doubled_median + distance) // 2
        total += histogram[left] if left >= 0 else 0
        total += histogram[right] if distance and right < 256 else 0
        if lower_distance is None and total >= rank:
            lower_distance = distance
        if total > rank:
            return lower_distance + distance
    return 0


def _interpolated(values, count, fixed_position):
    if fixed_position <= 0:
        return values[0] * SUBPIXEL
    if fixed_position >= (count - 1) * SUBPIXEL:
        return values[count - 1] * SUBPIXEL
    x = fixed_position // SUBPIXEL
    fraction = fixed_position - x * SUBPIXEL
    return values[x] * (SUBPIXEL - fraction) + values[x + 1] * fraction


class HybridDetector:
    def __init__(self, width, height, diameter_px, image_factory=None, refinement=None):
        self.pool_options = {}
        self.refine = refinement is not None
        if self.refine:
            self.edge_radius = refinement["radius"]
            self.edge_floor = refinement["floor"]
            self.edge_cap = refinement["cap"]
            self.edge_zone = refinement["end_zone"]
            self.edge_support = refinement["min_columns"]
        if image_factory is None:
            from image import ALLOC_REF, GRAYSCALE, Image

            self.pool_options = {"alloc": ALLOC_REF}

            def image_factory(w, h, storage):
                return Image(w, h, GRAYSCALE, alloc=ALLOC_REF, data=storage)

        self.width, self.height = width, height
        self.gradient_count = width - 1
        self.gradient_half_box = max(3, round(diameter_px) | 1) // 2
        self.rim_radius = int(diameter_px * SUBPIXEL / 2 + 0.5)
        self.local_radius = int(1.5 * diameter_px)
        self.center_half_box = max(3, round(diameter_px / 2) | 1) // 2
        self.window_width = min(2 * self.local_radius, width - 2 * FLANK)
        self.band_pixels = bytearray(width * height)
        self.band_image = image_factory(width, height, self.band_pixels)
        self.left_image = image_factory(width - 1, height, bytearray((width - 1) * height))
        self.right_image = image_factory(width - 1, height, bytearray((width - 1) * height))
        self.energy = bytearray(width - 1)
        self.histogram = array("H", [0] * 256)
        self.rim = array("H", [0] * (width - 1))
        self.local_pixels = bytearray(self.window_width * height)
        self.local_image = image_factory(self.window_width, height, self.local_pixels)
        self.background_pixels = bytearray(self.window_width * height)
        self.background_image = image_factory(self.window_width, height, self.background_pixels)
        self.local_view = np.frombuffer(self.local_pixels, dtype=np.uint8).reshape((height, self.window_width))
        self.profile_scale = np.array([height * 1.000001])
        self.sums = array("H", [0] * self.window_width)
        self.sum_view = np.frombuffer(self.sums, dtype=np.uint16)
        self.smoothed = array("I", [0] * self.window_width)
        self.found = False
        self.u = 0.0
        self.quality = 0

    def update(self, image, x=0, y=0):
        self.band_image.draw_image(image, -x, -y)
        self.left_image.draw_image(self.band_image, 0, 0)
        self.right_image.draw_image(self.band_image, -1, 0)
        self.left_image.difference(self.right_image)
        self.left_image.mean_pooled(1, self.height, data=self.energy, **self.pool_options)
        proposal = self._proposal()
        self.found = proposal >= 0
        if not self.found:
            self.quality = 0
            return
        center = self._center(proposal)
        if self.refine:
            center = self._edge_center(center)
            if center is None:
                self.found = False
                self.quality = 0
                return
        self.u = center
        # The selected reference reports a binary gate and no confidence score.
        self.quality = 255

    def _edge_center(self, center):
        # energy[i] is the gradient between pixels i and i + 1. Limit glints
        # and reject narrow end-cap edges instead of returning a false ball.
        mid = round(center)
        radius, energy = self.edge_radius, self.energy
        floor, cap = self.edge_floor, self.edge_cap
        mass = moment = active = 0
        for i in range(max(0, mid - radius), min(len(energy), mid + radius + 1)):
            weight = min(cap, energy[i] - floor)
            if weight > 0:
                mass += weight
                moment += (2 * i + 1) * weight
                active += 1
        if mass:
            center = moment / (2 * mass)
        if min(center, len(energy) - center) < self.edge_zone and active < self.edge_support:
            return None
        return center

    def _proposal(self):
        n, hist, energy = self.gradient_count, self.histogram, self.energy
        for k in range(256):
            hist[k] = 0
        half = self.gradient_half_box
        total = 0
        for k in range(half):
            total += energy[k]
        peak, best = 0, -1
        for x in range(n):
            value = energy[x]
            hist[value] += 1
            if x + half < n:
                total += energy[x + half]
            if x > half:
                total -= energy[x - half - 1]
            if total > best:
                peak, best = x, total

        kernel = 2 * half + 1
        center = _median_bin(hist, n // 2)
        if n % 2:
            median_twice = 2 * center
            mad_four = 4 * _median_bin(hist, n // 2, center)
        else:
            median_twice = center + _median_bin(hist, n // 2 - 1)
            mad_four = _even_mad(hist, n // 2, median_twice)
        energy_twice = 2 * best - median_twice * kernel
        if energy_twice < 5 * kernel or energy_twice * 20000 < 148260 * mad_four * kernel:
            return -1

        radius = self.rim_radius
        first = max(0, peak * SUBPIXEL - radius)
        last = min((n - 1) * SUBPIXEL, peak * SUBPIXEL + radius) + SUBPIXEL // 100
        rim = self.rim
        start = max(0, (first - radius) // SUBPIXEL)
        stop = min(n, (last + radius) // SUBPIXEL + 2)
        for x in range(start, stop):
            rim[x] = energy[x] + (energy[x - 1] if x else 0) + (energy[x + 1] if x + 1 < n else 0)

        best, proposal = -1, first
        for position in range(first, last, SUBPIXEL // 4):
            score = _interpolated(rim, n, position - radius) + _interpolated(rim, n, position + radius)
            # Visit left to right and keep the first maximum, like NumPy argmax.
            if score > best:
                best, proposal = score, position
        return (proposal + SUBPIXEL // 2) // SUBPIXEL

    def _center(self, proposal):
        a = max(FLANK, proposal - self.local_radius)
        b = min(self.width - FLANK, proposal + self.local_radius)
        count = b - a
        pixels, stride = self.band_pixels, self.width
        background = self.background_pixels
        span = count + FLANK
        scale = span * FLANK
        target = 0
        for y in range(self.height):
            left, right = y * stride + a - FLANK, y * stride + b
            left_sum = (pixels[left] + pixels[left + 1] + pixels[left + 2]
                        + pixels[left + 3] + pixels[left + 4] + pixels[left + 5])
            right_sum = (pixels[right] + pixels[right + 1] + pixels[right + 2]
                         + pixels[right + 3] + pixels[right + 4] + pixels[right + 5])
            slope = right_sum - left_sum
            level = left_sum * span + slope * (FLANK // 2) + scale // 2
            for index in range(target, target + count):
                background[index] = level // scale
                level += slope
            target += self.window_width
        self.local_image.draw_image(self.band_image, -a, 0)
        self.local_image.difference(self.background_image)
        averages = np.mean(self.local_view, axis=0)
        # The reduction is float32 on CanMV. A positive relative bias less
        # than 0.1 of a gray-column sum preserves exact integer sums on casting.
        averages *= self.profile_scale
        self.sum_view[:] = averages
        return self._half_height(a, count)

    def _half_height(self, start, count):
        half, values, smoothed = self.center_half_box, self.sums, self.smoothed
        total = 0
        for k in range(min(half, count)):
            total += values[k]
        best = 0
        for x in range(count):
            if x + half < count:
                total += values[x + half]
            if x > half:
                total -= values[x - half - 1]
            if total > best:
                best = total
            q = values[x]
            if x:
                q += values[x - 1]
            if x + 1 < count:
                q += values[x + 1]
            smoothed[x] = q * 2 * (2 * half + 1)
        level = best * 3
        lo, hi = 0, count - 1
        while lo < count and smoothed[lo] <= level:
            lo += 1
        if lo == count:
            return start + count / 2
        while smoothed[hi] <= level:
            hi -= 1
        center = (2 * start + lo + hi + 1) * SUBPIXEL
        if lo:
            center -= (smoothed[lo] - level) * SUBPIXEL // (smoothed[lo] - smoothed[lo - 1])
        if hi + 1 < count:
            center += (smoothed[hi] - level) * SUBPIXEL // (smoothed[hi] - smoothed[hi + 1])
        return center / (2 * SUBPIXEL)
