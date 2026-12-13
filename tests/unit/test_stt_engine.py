import pytest

from gaia.voice.stt_engine import STTEngine, STTRequest


@pytest.mark.asyncio
async def test_stt_engine_fallback_without_audio() -> None:
    result = await STTEngine().transcribe(STTRequest())
    assert result.status == "unavailable"
    assert result.text == ""  # An explanatory message is not a transcript.
    assert result.confidence == 0
