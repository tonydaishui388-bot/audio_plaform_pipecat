"""70ms aggregator for high-rate 16-bit PCM frames.

The bucket stores energy statistics only. The PCM buffer is read once and
never retained, copied into the event, or returned to the caller.
"""

from __future__ import annotations

import math
import sys
import time
from array import array
from dataclasses import dataclass, field

PCM16_SCALE = 32768.0
DEFAULT_WINDOW_MS = 70.0


def pcm16_energy(audio: bytes | bytearray | memoryview) -> tuple[int, float, int]:
    """Return ``(sample_count, sum_of_squares, peak_abs)`` for little-endian PCM16."""
    if not audio:
        return 0, 0.0, 0
    view = memoryview(audio)
    usable = len(view) - (len(view) % 2)
    if usable <= 0:
        return 0, 0.0, 0
    samples = array("h")
    samples.frombytes(view[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    peak = 0
    sum_squares = 0
    for sample in samples:
        value = int(sample)
        magnitude = value if value >= 0 else -value
        if magnitude > peak:
            peak = magnitude
        sum_squares += value * value
    return len(samples), float(sum_squares), peak


@dataclass
class _Bucket:
    source_id: str
    dest_id: str
    direction: str
    frame_class: str
    category: str
    started_ms: float
    first_push: bool
    turn_id: int | None
    sample_rate: int = 0
    num_channels: int = 0
    count: int = 0
    total_bytes: int = 0
    sample_count: int = 0
    sum_squares: float = 0.0
    peak_abs: int = 0
    duration_ms: float = 0.0
    sample_frame_ids: list[int] = field(default_factory=list)


class AudioAggregator:
    """Fold audio hops that share source, destination, direction, and class."""

    def __init__(self, window_ms: float = DEFAULT_WINDOW_MS):
        if window_ms <= 0:
            raise ValueError("window_ms must be positive")
        self.window_ms = float(window_ms)
        self._buckets: dict[tuple, _Bucket] = {}

    def add(
        self,
        *,
        source_id: str,
        dest_id: str,
        direction: str,
        frame_class: str,
        frame_id: int,
        audio: bytes | bytearray | memoryview,
        sample_rate: int,
        num_channels: int,
        category: str,
        first_push: bool,
        turn_id: int | None,
        now_ms: float,
    ) -> list[dict]:
        emitted = self._flush_expired(now_ms)
        key = (source_id, dest_id, direction, frame_class)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(
                source_id=source_id,
                dest_id=dest_id,
                direction=direction,
                frame_class=frame_class,
                category=category,
                started_ms=now_ms,
                first_push=bool(first_push),
                turn_id=turn_id,
                sample_rate=int(sample_rate or 0),
                num_channels=int(num_channels or 0),
            )
            self._buckets[key] = bucket

        sample_count, sum_squares, peak = pcm16_energy(audio)
        size = len(audio)
        bucket.count += 1
        bucket.total_bytes += size
        bucket.sample_count += sample_count
        bucket.sum_squares += sum_squares
        if peak > bucket.peak_abs:
            bucket.peak_abs = peak
        bucket.first_push = bucket.first_push or bool(first_push)
        if turn_id is not None:
            bucket.turn_id = turn_id
        bucket.sample_frame_ids.append(int(frame_id))
        if sample_rate and num_channels:
            bucket.duration_ms += (size / (sample_rate * num_channels * 2)) * 1000.0
        return emitted

    def flush(self, now_ms: float | None = None) -> list[dict]:
        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        emitted = [self._to_event(bucket, now) for bucket in self._buckets.values()]
        self._buckets.clear()
        return emitted

    def _flush_expired(self, now_ms: float) -> list[dict]:
        expired = [
            key
            for key, bucket in self._buckets.items()
            if now_ms - bucket.started_ms >= self.window_ms
        ]
        emitted = []
        for key in expired:
            emitted.append(self._to_event(self._buckets.pop(key), now_ms))
        return emitted

    def _to_event(self, bucket: _Bucket, now_ms: float) -> dict:
        if bucket.sample_count > 0:
            rms = math.sqrt(bucket.sum_squares / bucket.sample_count) / PCM16_SCALE
            peak = bucket.peak_abs / PCM16_SCALE
        else:
            rms = 0.0
            peak = 0.0
        return {
            "frame_class": bucket.frame_class,
            "category": bucket.category,
            "direction": bucket.direction,
            "source_id": bucket.source_id,
            "dest_id": bucket.dest_id,
            "first_push": bucket.first_push,
            "turn_id": bucket.turn_id,
            "window_ms": round(max(0.0, now_ms - bucket.started_ms), 2),
            "count": bucket.count,
            "sample_rate": bucket.sample_rate,
            "num_channels": bucket.num_channels,
            "total_bytes": bucket.total_bytes,
            "audio_duration_ms": round(bucket.duration_ms, 2),
            "rms": round(rms, 6),
            "peak": round(peak, 6),
            "sample_frame_ids": list(bucket.sample_frame_ids),
        }
