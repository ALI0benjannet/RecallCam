"""P08 multi-object tracking: ByteTrack (Zhang et al., ECCV 2022) with a serializable state.

The state round-trips through JSON so a resumed job continues with the same track IDs and
Kalman estimates as an uninterrupted run (P03 checkpoint rules). Pure Python: per-frame
object counts in fixed-camera footage are small, and no NumPy/SciPy dependency is needed.

Boxes are normalized ``(x1, y1, x2, y2)`` in the original viewpoint. Tracks only associate
with detections of their own object class.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

Box = tuple[float, float, float, float]

# --- Small dense linear algebra (8x8 at most) -------------------------------------------


def _matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    columns = list(zip(*b, strict=True))
    return [[sum(x * y for x, y in zip(row, col, strict=True)) for col in columns] for row in a]


def _transpose(a: list[list[float]]) -> list[list[float]]:
    return [list(row) for row in zip(*a, strict=True)]


def _solve(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """Solve ``a @ x = b`` by Gauss-Jordan elimination with partial pivoting."""
    size = len(a)
    augmented = [list(a[i]) + list(b[i]) for i in range(size)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-15:
            raise ValueError("Singular innovation covariance.")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        scale = augmented[column][column]
        augmented[column] = [value / scale for value in augmented[column]]
        for row in range(size):
            if row != column and augmented[row][column]:
                factor = augmented[row][column]
                augmented[row] = [
                    value - factor * pivot_value
                    for value, pivot_value in zip(augmented[row], augmented[column], strict=True)
                ]
    return [row[size:] for row in augmented]


class KalmanFilter:
    """Constant-velocity model on (centre x, centre y, aspect ratio, height), as in ByteTrack."""

    position_weight = 1 / 20
    velocity_weight = 1 / 160

    def initiate(self, measurement: Sequence[float]) -> tuple[list[float], list[list[float]]]:
        mean = list(measurement) + [0.0, 0.0, 0.0, 0.0]
        h = measurement[3]
        std = [
            2 * self.position_weight * h,
            2 * self.position_weight * h,
            1e-2,
            2 * self.position_weight * h,
            10 * self.velocity_weight * h,
            10 * self.velocity_weight * h,
            1e-5,
            10 * self.velocity_weight * h,
        ]
        return mean, [[std[i] ** 2 if i == j else 0.0 for j in range(8)] for i in range(8)]

    def predict(
        self, mean: list[float], covariance: list[list[float]], steps: int = 1
    ) -> tuple[list[float], list[list[float]]]:
        for _ in range(max(1, steps)):
            h = mean[3]
            std = [
                self.position_weight * h,
                self.position_weight * h,
                1e-2,
                self.position_weight * h,
                self.velocity_weight * h,
                self.velocity_weight * h,
                1e-5,
                self.velocity_weight * h,
            ]
            motion = [[1.0 if i == j or j == i + 4 else 0.0 for j in range(8)] for i in range(8)]
            mean = [sum(motion[i][j] * mean[j] for j in range(8)) for i in range(8)]
            covariance = _matmul(_matmul(motion, covariance), _transpose(motion))
            for i in range(8):
                covariance[i][i] += std[i] ** 2
        return mean, covariance

    def update(
        self, mean: list[float], covariance: list[list[float]], measurement: Sequence[float]
    ) -> tuple[list[float], list[list[float]]]:
        h = mean[3]
        noise = [self.position_weight * h, self.position_weight * h, 1e-1, self.position_weight * h]
        # Projection keeps the first four state dimensions.
        projected_cov = [row[:4] for row in covariance[:4]]
        for i in range(4):
            projected_cov[i][i] += noise[i] ** 2
        cross = [row[:4] for row in covariance]  # P Hᵀ, 8x4
        # Kalman gain K = P Hᵀ S⁻¹, computed as (S⁻¹ (P Hᵀ)ᵀ)ᵀ since S is symmetric.
        gain = _transpose(_solve(projected_cov, _transpose(cross)))
        innovation = [measurement[i] - mean[i] for i in range(4)]
        new_mean = [mean[i] + sum(gain[i][k] * innovation[k] for k in range(4)) for i in range(8)]
        correction = _matmul(_matmul(gain, projected_cov), _transpose(gain))
        new_cov = [[covariance[i][j] - correction[i][j] for j in range(8)] for i in range(8)]
        return new_mean, new_cov


# --- Assignment -------------------------------------------------------------------------


def _hungarian(cost: list[list[float]]) -> list[int]:
    """Minimum-cost assignment for ``n <= m`` rows; returns the column of each row."""
    n, m = len(cost), len(cost[0])
    inf = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    owner, way = [0] * (m + 1), [0] * (m + 1)
    for row in range(1, n + 1):
        owner[0], column = row, 0
        best = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[column] = True
            current_row, delta, next_column = owner[column], inf, 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                reduced = cost[current_row - 1][j - 1] - u[current_row] - v[j]
                if reduced < best[j]:
                    best[j], way[j] = reduced, column
                if best[j] < delta:
                    delta, next_column = best[j], j
            for j in range(m + 1):
                if used[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    best[j] -= delta
            column = next_column
            if owner[column] == 0:
                break
        while column:
            previous = way[column]
            owner[column] = owner[previous]
            column = previous
    assignment = [-1] * n
    for j in range(1, m + 1):
        if owner[j]:
            assignment[owner[j] - 1] = j - 1
    return assignment


def linear_assignment(
    cost: list[list[float]], threshold: float, columns: int
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Optimal matches with cost at most ``threshold``, plus unmatched rows and columns.

    ``columns`` is explicit because an empty cost matrix cannot carry its column count.
    """
    rows = len(cost)
    if any(len(row) != columns for row in cost):
        raise ValueError("Every cost row needs one entry per column.")
    if not rows or not columns:
        return [], list(range(rows)), list(range(columns))
    # Costs above the gate are capped so they never displace an admissible match.
    capped = [[min(value, threshold + 1.0) for value in row] for row in cost]
    if rows <= columns:
        pairs = [(r, c) for r, c in enumerate(_hungarian(capped))]
    else:
        pairs = [(r, c) for c, r in enumerate(_hungarian(_transpose(capped)))]
    matches = sorted((r, c) for r, c in pairs if c >= 0 and r >= 0 and cost[r][c] <= threshold)
    matched_rows = {r for r, _ in matches}
    matched_columns = {c for _, c in matches}
    return (
        matches,
        [r for r in range(rows) if r not in matched_rows],
        [c for c in range(columns) if c not in matched_columns],
    )


def iou(a: Box, b: Box) -> float:
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    intersection = width * height
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return intersection / union if union > 0 else 0.0


def _to_xyah(box: Box) -> list[float]:
    width, height = box[2] - box[0], box[3] - box[1]
    return [box[0] + width / 2, box[1] + height / 2, width / height, height]


def _to_box(mean: Sequence[float]) -> Box:
    cx, cy, aspect, height = mean[:4]
    height = max(height, 1e-6)
    width = max(aspect * height, 1e-6)
    return (cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)


# --- Tracker ----------------------------------------------------------------------------


@dataclass(frozen=True)
class TrackerSettings:
    """ByteTrack defaults, with the lost-track buffer expressed in seconds for any CV rate."""

    high_threshold: float = 0.5
    low_threshold: float = 0.1
    new_track_threshold: float = 0.6
    match_threshold: float = 0.8
    second_match_threshold: float = 0.5
    unconfirmed_match_threshold: float = 0.7
    lost_seconds: float = 3.0

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


@dataclass(frozen=True)
class TrackInput:
    """One detection offered to the tracker for a frame."""

    key: int  # caller's index of the detection within the frame
    object_class: str
    score: float
    box: Box


@dataclass
class _Track:
    track_id: int
    object_class: str
    mean: list[float]
    covariance: list[list[float]]
    score: float
    state: str  # tentative, tracked or lost
    last_frame: int
    hits: int = 1

    @property
    def box(self) -> Box:
        return _to_box(self.mean)


@dataclass(frozen=True)
class FrameAssignment:
    """Tracker output for one frame: detection key → track and whether it is confirmed."""

    key: int
    track_id: int
    confirmed: bool
    newly_confirmed: bool


@dataclass
class ByteTracker:
    settings: TrackerSettings
    frame_rate: float
    next_id: int = 0
    tracks: list[_Track] = field(default_factory=list)
    previous_frame: int | None = None
    removed: list[int] = field(default_factory=list)  # track IDs removed since last drain

    @property
    def max_lost_frames(self) -> int:
        return max(1, round(self.settings.lost_seconds * self.frame_rate))

    def update(self, frame_index: int, detections: Sequence[TrackInput]) -> list[FrameAssignment]:
        """Advance to ``frame_index`` (CV slot number) and associate its detections."""
        kalman = KalmanFilter()
        steps = 1 if self.previous_frame is None else frame_index - self.previous_frame
        if steps < 1:
            raise ValueError("Frames must be processed in increasing order.")
        first_frame = self.previous_frame is None
        self.previous_frame = frame_index
        settings = self.settings

        for track in self.tracks:
            if track.state == "lost":
                track.mean[7] = 0.0  # ByteTrack freezes the height velocity of lost tracks
            track.mean, track.covariance = kalman.predict(track.mean, track.covariance, steps)

        high = [d for d in detections if d.score >= settings.high_threshold]
        low = [d for d in detections if settings.low_threshold <= d.score < settings.high_threshold]
        confirmed = [t for t in self.tracks if t.state in ("tracked", "lost")]
        tentative = [t for t in self.tracks if t.state == "tentative"]
        assignments: list[FrameAssignment] = []

        def cost(tracks: list[_Track], dets: list[TrackInput], fuse: bool) -> list[list[float]]:
            matrix = []
            for track in tracks:
                row = []
                for det in dets:
                    if det.object_class != track.object_class:
                        row.append(1.0)
                        continue
                    similarity = iou(track.box, det.box)
                    row.append(1.0 - (similarity * det.score if fuse else similarity))
                matrix.append(row)
            return matrix

        def apply(track: _Track, det: TrackInput) -> None:
            was_confirmed = track.state != "tentative"
            track.mean, track.covariance = kalman.update(
                track.mean, track.covariance, _to_xyah(det.box)
            )
            track.score, track.last_frame, track.hits = det.score, frame_index, track.hits + 1
            track.state = "tracked"
            assignments.append(
                FrameAssignment(det.key, track.track_id, True, newly_confirmed=not was_confirmed)
            )

        # 1. High-score detections against tracked and recently lost tracks.
        matches, free_tracks, free_high = linear_assignment(
            cost(confirmed, high, fuse=True), settings.match_threshold, len(high)
        )
        for t, d in matches:
            apply(confirmed[t], high[d])
        remaining = [confirmed[t] for t in free_tracks if confirmed[t].state == "tracked"]

        # 2. Low-score detections recover occluded tracks that were tracked last frame.
        matches, still_free, _ = linear_assignment(
            cost(remaining, low, fuse=False), settings.second_match_threshold, len(low)
        )
        for t, d in matches:
            apply(remaining[t], low[d])
        for t in still_free:
            remaining[t].state = "lost"

        # 3. Tentative tracks need a second high-score detection to be confirmed.
        unmatched_high = [high[d] for d in free_high]
        matches, free_tentative, free_new = linear_assignment(
            cost(tentative, unmatched_high, fuse=True),
            settings.unconfirmed_match_threshold,
            len(unmatched_high),
        )
        for t, d in matches:
            apply(tentative[t], unmatched_high[d])
        dropped = {tentative[t].track_id for t in free_tentative}

        # 4. New tracks. On the first frame of a recording they are confirmed immediately.
        for d in free_new:
            det = unmatched_high[d]
            if det.score < settings.new_track_threshold:
                continue
            mean, covariance = kalman.initiate(_to_xyah(det.box))
            state = "tracked" if first_frame else "tentative"
            track = _Track(
                self.next_id, det.object_class, mean, covariance, det.score, state, frame_index
            )
            self.next_id += 1
            self.tracks.append(track)
            assignments.append(
                FrameAssignment(det.key, track.track_id, state == "tracked", state == "tracked")
            )

        # 5. Expire tentative tracks without a match and lost tracks beyond the buffer.
        # Unconfirmed tracks are discarded silently; expired confirmed tracks become final.
        kept = []
        for track in self.tracks:
            if track.track_id in dropped:
                continue
            if track.state == "lost" and frame_index - track.last_frame > self.max_lost_frames:
                self.removed.append(track.track_id)
                continue
            kept.append(track)
        self.tracks = kept
        return sorted(assignments, key=lambda item: item.key)

    def drain_removed(self) -> list[int]:
        removed, self.removed = self.removed, []
        return removed

    def finish(self) -> list[int]:
        """End of recording: every confirmed track is final."""
        final = [t.track_id for t in self.tracks if t.state != "tentative"]
        self.tracks = []
        return sorted(self.drain_removed() + final)

    def to_state(self) -> dict[str, Any]:
        return {
            "settings": self.settings.as_dict(),
            "frame_rate": self.frame_rate,
            "next_id": self.next_id,
            "previous_frame": self.previous_frame,
            "removed": list(self.removed),
            "tracks": [asdict(track) for track in self.tracks],
        }

    @classmethod
    def from_state(cls, state: dict[str, Any], settings: TrackerSettings) -> ByteTracker:
        if state["settings"] != settings.as_dict():
            raise ValueError("Tracker settings changed since the checkpoint.")
        return cls(
            settings=settings,
            frame_rate=state["frame_rate"],
            next_id=state["next_id"],
            tracks=[_Track(**track) for track in state["tracks"]],
            previous_frame=state["previous_frame"],
            removed=list(state["removed"]),
        )
