"""Installed CLI for the same local-only services used by the API."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from dataclasses import asdict
from pathlib import Path

import typer

from gaia.models import CloudFallbackClient, CloudModelConfig, ModelRegistry, ModelRouter
from gaia.multimodal.documents import MAX_BYTES, extract
from gaia.multimodal.status import local_status
from gaia.voice import flite
from gaia.voice.voice_manager import VoiceManager

app = typer.Typer(help="User-initiated local model, document and speech processing.")


def _models() -> ModelRouter:
    registry = ModelRegistry()
    registry.add_defaults()
    return ModelRouter.default(registry, CloudFallbackClient(CloudModelConfig(enabled=False)))


def _save_new(path: Path, data: bytes) -> None:
    # Create only after processing has finished. Exclusive creation also works
    # on mounts without hard-link support and never follows an existing symlink.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _error(exc: Exception) -> typer.Exit:
    typer.echo(str(exc), err=True)
    return typer.Exit(1)


@app.command()
def status() -> None:
    """Report observed model, speech and extraction availability."""
    typer.echo(json.dumps(asyncio.run(local_status(_models())), indent=2))


@app.command()
def ask(prompt: str, model: str | None = None) -> None:
    """Use a ready local model, or report a labeled deterministic fallback."""
    try:
        result = asyncio.run(_models().complete(prompt, model_id=model))
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc
    typer.echo(json.dumps(asdict(result), indent=2))


@app.command()
def ingest(source: Path, output: Path | None = None) -> None:
    """Extract one local file; print its receipt or explicitly save a new one."""
    try:
        if not source.is_file():
            raise ValueError("input must be a regular file")
        with source.open("rb") as file:
            data = file.read(MAX_BYTES + 1)
        receipt = extract(source.name, data)
        serialized = receipt.model_dump_json(indent=2)
        if output is None:
            typer.echo(serialized)
        else:
            _save_new(output, (serialized + "\n").encode())
            typer.echo(json.dumps({"receipt": str(output), "source_sha256": receipt.source_sha256}))
    except (OSError, ValueError) as exc:
        raise _error(exc) from exc


@app.command()
def speak(text: str, output: Path) -> None:
    """Render English speech to a new WAV file. No microphone or speaker access."""
    try:
        result = asyncio.run(VoiceManager().synthesize(text, flite.PROVIDER))
        if not result.audio_base64 or result.status != "speech":
            raise flite.SpeechUnavailable("no speech was rendered")
        wav = base64.b64decode(result.audio_base64, validate=True)
        _save_new(output, wav)
    except (OSError, ValueError, flite.SpeechUnavailable) as exc:
        raise _error(exc) from exc
    typer.echo(
        json.dumps(
            {
                "provider": result.provider,
                "status": result.status,
                "path": str(output),
                "wav_bytes": len(wav),
            }
        )
    )
