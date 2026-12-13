"""Opt-in local English speech rendering; no audio device or model download."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

PROVIDER = "ffmpeg-flite"
MAX_TEXT = 500
MAX_SECONDS = 60


class SpeechUnavailable(RuntimeError):
    """The optional synthesizer is missing, failed, or timed out."""


def available() -> bool:
    executable = shutil.which("ffmpeg")
    if not executable:
        return False
    try:
        probe = subprocess.run(
            [executable, "-hide_banner", "-h", "filter=flite"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and b"Filter flite" in probe.stdout.splitlines()


def render(text: str) -> bytes:
    if not text.strip() or len(text) > MAX_TEXT or "\x00" in text:
        raise ValueError(f"speech requires 1–{MAX_TEXT} characters without NUL")
    if not any(c.isascii() and c.isalnum() for c in text):
        raise ValueError("the installed English voice requires English words or numbers")
    executable = shutil.which("ffmpeg")
    if not executable:
        raise SpeechUnavailable("ffmpeg not found; use typed text")
    # Private working directory; the operator's text is never a filter, a
    # filename, or a command-line argument. Output targets a file, not a device.
    try:
        workdir = tempfile.TemporaryDirectory(prefix="gaia-speech-")
    except OSError as exc:
        raise SpeechUnavailable("cannot create private working directory for speech") from exc
    with workdir as work:
        path = Path(work)
        try:
            (path / "input.txt").write_text(text, encoding="utf-8")
            subprocess.run(
                [
                    executable,
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "flite=textfile=input.txt:voice=kal",
                    "-t",
                    str(MAX_SECONDS + 1),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    "speech.wav",
                ],
                cwd=path,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=True,
            )
            output = path / "speech.wav"
            with wave.open(str(output), "rb") as wav:
                frames = wav.getnframes()
                if frames > MAX_SECONDS * wav.getframerate():
                    raise ValueError(f"speech exceeds {MAX_SECONDS} seconds; shorten the text")
                if frames == 0 or wav.getparams()[:3] != (1, 2, 16000):
                    raise SpeechUnavailable("speech backend returned invalid PCM audio")
            return output.read_bytes()
        except subprocess.TimeoutExpired as exc:
            raise SpeechUnavailable("speech backend timed out; use typed text") from exc
        except (OSError, subprocess.CalledProcessError, EOFError, wave.Error) as exc:
            raise SpeechUnavailable("ffmpeg Flite speech failed; use typed text") from exc
