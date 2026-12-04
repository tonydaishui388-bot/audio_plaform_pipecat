"""Custom frame subclasses are classified from their MRO, never by a hardcoded name."""

from __future__ import annotations

import json
from dataclasses import dataclass

from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    OutputAudioRawFrame,
    SystemFrame,
    TextFrame,
    TranscriptionFrame,
    TTSTextFrame,
)

from pipecat_observatory_sdk.serializer import classify_frame, describe_frame, should_aggregate


@dataclass
class CustomEmotionAudioFrame(OutputAudioRawFrame):
    emotion: str = "calm"


@dataclass
class CustomNoteFrame(TextFrame):
    api_key: str = "super-secret-value"
    note: str = "n"


@dataclass
class CustomGuardFrame(SystemFrame):
    reason: str = "ok"


@dataclass
class AlienFrame(Frame):
    label: str = "alien"


def test_custom_subclasses_follow_mro_and_redact_secrets():
    marker = b"\xab\xcd" * 16
    audio = CustomEmotionAudioFrame(audio=marker, sample_rate=16000, num_channels=1)
    described = describe_frame(audio)
    assert described["frame_class"] == "CustomEmotionAudioFrame"
    assert described["mro"][0] == "CustomEmotionAudioFrame"
    assert "OutputAudioRawFrame" in described["mro"]
    assert "AudioRawFrame" in described["mro"]
    assert "Frame" in described["mro"]
    assert described["category"] == "tts"
    assert described["fields"]["emotion"] == "calm"
    assert "audio" not in described["fields"]
    blob = json.dumps(described).encode("utf-8")
    assert marker not in blob
    assert marker.hex() not in json.dumps(described)
    assert should_aggregate(audio) is True

    note = CustomNoteFrame(text="测" * 600)
    note_doc = describe_frame(note)
    assert note_doc["category"] == "llm"
    assert "TextFrame" in note_doc["mro"]
    assert note_doc["fields"]["api_key"] == "***"
    assert "super-secret-value" not in json.dumps(note_doc)
    assert len(note_doc["fields"]["text"]) == 512
    assert len(note_doc["summary"]) <= 120
    assert should_aggregate(note) is False

    guard = describe_frame(CustomGuardFrame())
    assert guard["category"] == "control"
    assert "SystemFrame" in guard["mro"]

    alien = describe_frame(AlienFrame())
    assert alien["category"] == "custom"
    assert alien["fields"]["label"] == "alien"

    assert classify_frame(InterruptionFrame()) == "control"
    transcript = TranscriptionFrame(text="你好", user_id="u", timestamp="2026-12-03T00:00:00Z")
    assert classify_frame(transcript) == "stt"
    spoken = TTSTextFrame(text="你好", text_type="sentence")
    assert classify_frame(spoken) == "tts"
    assert should_aggregate(spoken) is False
