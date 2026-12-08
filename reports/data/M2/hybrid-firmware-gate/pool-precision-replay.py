import subprocess
import sys
from types import ModuleType
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path('tools/detector_bench').resolve()))
from data import CONTEXT, load_all
# Keep this experiment on the old floating-point reference. The current
# production reference already includes the truncation being measured here.
reference_path = "5a711ae:tools/detector_bench/detectors/hybrid.py"
historical = ModuleType("historical_hybrid")
source = subprocess.check_output(["git", "show", reference_path])
exec(compile(source, reference_path, "exec"), historical.__dict__)
Hybrid = historical.Hybrid


class RoundedHybrid(Hybrid):
    def __init__(self, ctx, transform):
        super().__init__(ctx)
        exact = self.g.energy
        self.g.energy = lambda roi: transform(exact(roi))
clips, _ = load_all()
for transform in (np.floor, np.round):
    for session in CONTEXT:
        ctx = CONTEXT[session]
        reference, proxy = Hybrid(ctx), RoundedHybrid(ctx, transform)
        count = disagreement = centre_outside = 0
        offsets = []
        for clip in clips:
            if clip.session != session:
                continue
            for frame in clip.frames[60:] if clip.kind == 'empty' else clip.frames:
                found, center = reference.detect(frame)
                detected, approx = proxy.detect(frame)
                count += 1
                disagreement += found != detected
                if found and detected:
                    delta = abs(center - approx)
                    centre_outside += delta > 0.1
                    offsets.append(delta)
        print(transform.__name__, session, count, disagreement, len(offsets), centre_outside, max(offsets), flush=True)
