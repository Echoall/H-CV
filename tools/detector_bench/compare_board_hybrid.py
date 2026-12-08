"""Compare the board implementation's PC adapter against the selected hybrid reference."""

import json

import numpy as np

from bench import CONTEXT, load_all
from detectors.board_hybrid import make as make_board
from detectors.hybrid import make as make_reference


def compare():
    clips, _ = load_all()
    results = {}
    for session, context in CONTEXT.items():
        reference, board = make_reference(context), make_board(context)
        count = mismatches = window_mismatches = 0
        errors = []
        for clip in clips:
            if clip.session != session:
                continue
            first = 60 if clip.kind == "empty" else 0
            for index, frame in enumerate(clip.frames[first:], start=first):
                found, expected_x = reference.detect(frame)
                detected, x = board.detect(frame)
                count += 1
                mismatches += found != detected
                if found and detected:
                    _, proposal = reference.g.detect(frame)
                    window_mismatches += int(proposal) != board.detector._proposal()
                    errors.append((float(abs(x - expected_x)), clip.name, index))
        results[session] = {
            "frames": count,
            "presence_mismatches": mismatches,
            "joint_detections": len(errors),
            "proposal_window_mismatches": window_mismatches,
            "center_over_0_1_px": sum(error > 0.1 for error, _, _ in errors),
            "center_over_1_px": [row for row in errors if row[0] > 1.0],
            "center_p95_px": float(np.percentile([row[0] for row in errors], 95)),
            "worst_centers": sorted(errors, reverse=True)[:10],
        }
    return results


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
