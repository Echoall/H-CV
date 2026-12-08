"""List advertised GC2093 modes without starting capture or allocating a media session."""
import os
from media.sensor import Sensor

identity = os.uname()
if identity.machine != "k230_canmv_hiwonder" or identity.release.split("-")[0] != "v1.8":
    raise RuntimeError("Expected Hiwonder v1.8")
name, modes = Sensor.list_mode(id=2)
width, height, fps = globals().get("M1_SENSOR_MODE", (1280, 720, 90))
label = "%dx%d@%d" % (width, height, fps)
supported = "gc2093" in name.lower() and any(
    mode["width"] == width and mode["height"] == height and mode["fps"] == fps for mode in modes)
print("HCV_M1_SENSOR_MODE", identity.release, name, label, int(supported))
if not supported:
    raise RuntimeError("GC2093 mode not advertised: " + label)
