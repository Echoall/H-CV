"""Time isolated ROI filters and side-arc scoring without opening the sensor."""

from array import array
import gc
import math
import micropython
import os
import time

from image import ALLOC_REF, GRAYSCALE, Image


WIDTH = 640
HEIGHT = 48
REPEATS = 60
RADIUS = 13.35
KERNEL = (-1, 0, 1, -2, 0, 2, -1, 0, 1)


def score(buffer, centers, left, right):
    best = 0
    index = 0
    while index < len(centers):
        base = centers[index]
        total = 0
        tap = 0
        while tap < len(left):
            lhs = abs(buffer[base + left[tap]] - 128)
            rhs = abs(buffer[base + right[tap]] - 128)
            total += lhs if lhs < rhs else rhs
            tap += 1
        if total > best:
            best = total
        index += 1
    return best


def probe():
    src = Image(WIDTH, HEIGHT, GRAYSCALE)
    pixels = src.to_numpy_ref()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            shaded = (x - 320) ** 2 + (y - 24) ** 2 <= RADIUS ** 2
            pixels[y, x] = (64 if shaded else 160) + (3 * x + y) % 8
    storage = bytearray(WIDTH * HEIGHT)
    work = Image(WIDTH, HEIGHT, GRAYSCALE, alloc=ALLOC_REF, data=storage)
    copy = work.replace
    smooth = work.gaussian
    difference = work.morph

    centers = array("H", [y * WIDTH + x + delta
                          for x in (100, 320, 540) for y in range(22, 27)
                          for delta in range(-4, 5)])
    left = array("h")
    right = array("h")
    for factor in (0.85, 0.925, 1.0):
        for dy in range(-10, 11):
            dx = round(math.sqrt(RADIUS * RADIUS - dy * dy) * factor)
            left.append(dy * WIDTH - dx)
            right.append(dy * WIDTH + dx)
    left_one = left[-21:]
    right_one = right[-21:]
    measurements = [array("I", [0] * REPEATS) for _ in range(5)]
    stages = ("copy", "gaussian", "horizontal", "arc_one", "arc_three")
    blend = 0.125
    add = 128
    target = (24 * WIDTH + 307, 24 * WIDTH + 333)
    ticks = time.ticks_us
    elapsed = time.ticks_diff
    lock, unlock = micropython.heap_lock, micropython.heap_unlock
    collect, free = gc.collect, gc.mem_free
    collect()
    before = free()
    count = 0
    checksum = 0
    lock()
    try:
        while count < REPEATS:
            begin = ticks()
            copy(src)
            copied = ticks()
            smooth(2)
            blurred = ticks()
            difference(1, KERNEL, mul=blend, add=add)
            filtered = ticks()
            score_one = score(storage, centers, left_one, right_one)
            one = ticks()
            score_three = score(storage, centers, left, right)
            done = ticks()
            measurements[0][count] = elapsed(copied, begin)
            measurements[1][count] = elapsed(blurred, copied)
            measurements[2][count] = elapsed(filtered, blurred)
            measurements[3][count] = elapsed(one, filtered)
            measurements[4][count] = elapsed(done, one)
            checksum += score_one + score_three
            count += 1
    finally:
        unlock()
    delta = before - free()
    print("HCV_CONTOUR_EDGES,%d,%d,checksum=%d" % (storage[target[0]], storage[target[1]], checksum))
    if count != REPEATS or checksum <= 0 or storage[target[0]] >= 128 or storage[target[1]] <= 128:
        raise RuntimeError("unexpected horizontal gradient or empty scores")
    print("HCV_CONTOUR_BOARD", os.uname().release)
    print("HCV_CONTOUR_COST,total=%d,one_side_arc_pairs=%d,three_side_arc_pairs=%d,heap_lock=1,heap_delta=%d" %
          (count, len(centers) * len(left_one), len(centers) * len(left), delta))
    for index, stage in enumerate(stages):
        print("HCV_CONTOUR_US," + stage + "," + ",".join(str(value) for value in measurements[index]))


probe()
