"""High-rate PCM aggregation: merge, RMS, and no raw-byte leakage."""

from __future__ import annotations

import base64
import json
import math

from pipecat_observatory_sdk.aggregator import PCM16_SCALE, AudioAggregator


def _pcm(samples: list[int]) -> bytearray:
    buffer = bytearray()
    for sample in samples:
        buffer.extend(int(sample).to_bytes(2, "little", signed=True))
    return buffer


def _assert_no_audio(payload: dict, audio: bytes) -> None:
    encoded = json.dumps(payload)
    blob = encoded.encode("utf-8")
    assert audio not in blob
    assert base64.b64encode(audio) not in blob
    assert audio.hex() not in encoded
    assert "audio" not in payload

    def walk(value: object) -> None:
        assert not isinstance(value, (bytes, bytearray, memoryview))
        if isinstance(value, dict):
            assert "audio" not in value
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(payload)


def test_one_hundred_frames_merge_with_accurate_rms_and_no_pcm_leak():
    samples = [16384] * 80
    audio = _pcm(samples)
    aggregator = AudioAggregator(window_ms=70)
    emitted: list[dict] = []
    for index in range(100):
        emitted.extend(
            aggregator.add(
                source_id="proc_1",
                dest_id="proc_2",
                direction="downstream",
                frame_class="InputAudioRawFrame",
                frame_id=10_000 + index,
                audio=audio,
                sample_rate=16000,
                num_channels=1,
                category="audio_in",
                first_push=True,
                turn_id=3,
                now_ms=1_000.0,
            )
        )
    assert emitted == []
    batches = aggregator.flush(now_ms=1_010.0)
    assert len(batches) == 1
    batch = batches[0]
    assert batch["count"] == 100
    assert batch["frame_class"] == "InputAudioRawFrame"
    assert batch["category"] == "audio_in"
    assert batch["sample_rate"] == 16000
    assert batch["num_channels"] == 1
    assert batch["total_bytes"] == 100 * len(audio)
    assert batch["audio_duration_ms"] == 500.0
    assert batch["sample_frame_ids"] == list(range(10_000, 10_100))
    assert batch["rms"] == 16384 / PCM16_SCALE
    assert batch["peak"] == 16384 / PCM16_SCALE
    assert batch["window_ms"] == 10.0
    _assert_no_audio(batch, bytes(audio))

    audio[:] = b"\x00" * len(audio)
    assert batch["rms"] == 0.5
    assert batch["peak"] == 0.5


def test_rms_and_peak_follow_pcm16_definition():
    samples = [0, 1000, -2000, 32767, -32768]
    audio = _pcm(samples)
    expected_rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / PCM16_SCALE
    expected_peak = max(abs(sample) for sample in samples) / PCM16_SCALE
    aggregator = AudioAggregator(window_ms=70)
    aggregator.add(
        source_id="proc_a",
        dest_id="proc_b",
        direction="downstream",
        frame_class="TTSAudioRawFrame",
        frame_id=7,
        audio=audio,
        sample_rate=24000,
        num_channels=1,
        category="tts",
        first_push=False,
        turn_id=None,
        now_ms=0.0,
    )
    batch = aggregator.flush(now_ms=5.0)[0]
    assert batch["rms"] == round(expected_rms, 6)
    assert batch["peak"] == round(expected_peak, 6)
    assert batch["turn_id"] is None
    _assert_no_audio(batch, bytes(audio))


def test_window_splits_and_directions_stay_separate():
    audio = _pcm([1000])
    aggregator = AudioAggregator(window_ms=70)
    for stamp in (0.0, 30.0, 69.9):
        assert (
            aggregator.add(
                source_id="s",
                dest_id="d",
                direction="downstream",
                frame_class="OutputAudioRawFrame",
                frame_id=int(stamp),
                audio=audio,
                sample_rate=8000,
                num_channels=1,
                category="tts",
                first_push=True,
                turn_id=1,
                now_ms=stamp,
            )
            == []
        )
    split = aggregator.add(
        source_id="s",
        dest_id="d",
        direction="downstream",
        frame_class="OutputAudioRawFrame",
        frame_id=70,
        audio=audio,
        sample_rate=8000,
        num_channels=1,
        category="tts",
        first_push=True,
        turn_id=1,
        now_ms=70.0,
    )
    assert len(split) == 1
    assert split[0]["count"] == 3
    assert split[0]["window_ms"] == 70.0

    aggregator.add(
        source_id="s",
        dest_id="d",
        direction="upstream",
        frame_class="OutputAudioRawFrame",
        frame_id=71,
        audio=audio,
        sample_rate=8000,
        num_channels=1,
        category="tts",
        first_push=True,
        turn_id=1,
        now_ms=70.0,
    )
    flushed = aggregator.flush(now_ms=80.0)
    by_direction = {batch["direction"]: batch["count"] for batch in flushed}
    assert by_direction == {"downstream": 1, "upstream": 1}
