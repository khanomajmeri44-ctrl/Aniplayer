from __future__ import annotations

import math

# Must match the clients' near-end rule: a fixed 90-second margin would mark
# every clip shorter than 90 seconds complete at position 0.
_MAX_NEAR_END_SECONDS = 90.0
_SHORT_CLIP_RATIO = 0.2


def watch_progress_completed(position: float, duration: float) -> bool:
    if not math.isfinite(duration) or duration <= 0:
        return False
    if not math.isfinite(position):
        return False
    margin = min(_MAX_NEAR_END_SECONDS, duration * _SHORT_CLIP_RATIO)
    return position >= duration - margin
