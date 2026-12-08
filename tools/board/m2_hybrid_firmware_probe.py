from image import ALLOC_REF, GRAYSCALE, Image
import gc
import micropython
import sys

sys.path.insert(0, "/sdcard/hcv")
from hcv import guard

guard.start(5)
width, height = 639, 40
source = Image(width + 1, height, GRAYSCALE)
buf1 = bytearray(width * height)
buf2 = bytearray(width * height)
pool = bytearray(width)
rect1, rect2 = (0, 0, width, height), (1, 0, width, height)
left = source.crop(roi=rect1, alloc=ALLOC_REF, data=buf1)
right = source.crop(roi=rect2, alloc=ALLOC_REF, data=buf2)

def crop():
    source.crop(roi=rect1, alloc=ALLOC_REF, data=buf1)

def difference():
    left.difference(right)

def mean_pool():
    left.mean_pooled(1, height, alloc=ALLOC_REF, data=pool)

def shifted_draw():
    left.draw_image(source, -1, 0)

for operation in (crop, difference, mean_pool, shifted_draw):
    guard.tick()
    operation()
    gc.collect()
    before = gc.mem_free()
    operation()
    consumed = before - gc.mem_free()
    failed = False
    micropython.heap_lock()
    try:
        operation()
    except MemoryError:
        failed = True
    finally:
        micropython.heap_unlock()
    print("HYBRID_HEAP", operation.__name__, consumed, "MemoryError" if failed else "ok")

small = Image(3, 2, GRAYSCALE)
pixels = small.to_numpy_ref()
pixels[0, 0], pixels[1, 0] = 0, 1
pixels[0, 1], pixels[1, 1] = 1, 2
pixels[0, 2], pixels[1, 2] = 254, 255
out = bytearray(3)
small.mean_pooled(1, 2, alloc=ALLOC_REF, data=out)
print("HYBRID_MEAN", list(out))
