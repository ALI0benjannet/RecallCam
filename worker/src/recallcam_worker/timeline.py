"""Finite recording bounds for sampled observations and their support intervals."""

import math


def recording_bound(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("The recording end must be a positive finite number of seconds.")
    return float(value)


def observation_end(last_seen: float, period: float, recording_end: float) -> float:
    """Cap estimated support, never move or hide an out-of-recording observation."""
    if not math.isfinite(last_seen) or not 0 <= last_seen < recording_end:
        raise ValueError("The observation is outside the recording timeline.")
    if not math.isfinite(period) or period <= 0:
        raise ValueError("The observation period must be positive and finite.")
    return min(last_seen + period, recording_end)
