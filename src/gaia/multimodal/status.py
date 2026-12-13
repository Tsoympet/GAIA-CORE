"""Observed capabilities for the local operator; a catalog is not readiness."""

from __future__ import annotations

import asyncio

from gaia.models import ModelRouter
from gaia.multimodal.documents import FORMATS, MAX_BYTES, MAX_CHARACTERS, MAX_SEGMENTS
from gaia.voice.voice_manager import VoiceManager


async def local_status(models: ModelRouter) -> dict[str, object]:
    model_health, voice = await asyncio.gather(
        models.health(),
        asyncio.to_thread(VoiceManager().status),
    )
    return {
        "models": model_health,
        "documents": {
            "available": True,
            "extensions": FORMATS,
            "max_source_bytes": MAX_BYTES,
            "max_characters": MAX_CHARACTERS,
            "max_segments": MAX_SEGMENTS,
            "retained_on_server": False,
        },
        "voice": voice.model_dump(),
        "unavailable": [
            "speech recognition",
            "wake word",
            "microphone capture",
            "speaker playback",
            "full duplex and interruption",
            "vision",
            "image recognition",
            "OCR",
            "voice model export",
            "biometrics",
        ],
    }
