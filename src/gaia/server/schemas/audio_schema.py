"""Pydantic schemas for GAIA audio routes."""
from pydantic import BaseModel


class AudioStatusResponse(BaseModel):
    microphone_enabled: bool = False
    speaker_enabled: bool = False
    text_fallback: bool = True
    synthetic_tone: bool = True
    capture: str = "unavailable"
    playback: str = "unavailable"
    detail: str = (
        "No audio devices are attached. A synthetic tone is not speech. "
        "See /voice/status for optional speech-to-WAV support."
    )
