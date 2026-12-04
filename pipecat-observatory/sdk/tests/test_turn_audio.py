from pipecat_observatory_sdk.turn_audio import audio_stage, http_origin, pcm_to_wav


def test_stages_split_tts_output_from_playback_queue():
    assert audio_stage("SpeechStreamTTSService", "PlaybackSyncProcessor") == "tts"
    assert audio_stage("Qwen3OmniTTSService", "PlaybackSyncProcessor") == "tts"
    assert audio_stage("PlaybackSyncProcessor", "SmallWebRTCOutputTransport") == "played"
    assert audio_stage("SmallWebRTCOutputTransport", "LLMAssistantAggregator") is None
    assert audio_stage("SpeechStreamTTSService", "LLMAssistantAggregator") is None


def test_ingest_url_becomes_http_origin():
    assert http_origin("ws://127.0.0.1:8200/api/v1/ingest") == "http://127.0.0.1:8200"
    assert http_origin("wss://obs.example/api/v1/ingest") == "https://obs.example"
    assert http_origin("") == ""


def test_pcm_wraps_as_wav():
    wav = pcm_to_wav(b"\x00\x00" * 8, 24000)
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
