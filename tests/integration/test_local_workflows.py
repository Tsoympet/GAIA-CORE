import base64
import io
import json
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from gaia.cli import app
from gaia.multimodal.documents import MAX_BYTES
from gaia.server.app import create_app
from gaia.voice import flite


def test_ingest_cli_and_upload_match_without_server_paths(tmp_path: Path) -> None:
    source = tmp_path / "field-notes.txt"
    source.write_bytes(b"Rainfall\r\n2 mm\r\n")
    receipt = tmp_path / "receipt.json"
    runner = CliRunner()
    args = ["local", "ingest", str(source), "--output", str(receipt)]
    assert runner.invoke(app, args).exit_code == 0
    before = receipt.read_bytes()
    assert runner.invoke(app, args).exit_code == 1
    assert receipt.read_bytes() == before
    client = TestClient(create_app())
    route = "/local/documents"
    headers = {"Content-Type": "application/octet-stream"}
    response = client.post(
        route, params={"name": source.name}, content=source.read_bytes(), headers=headers
    )
    assert response.status_code == 200 and response.json() == json.loads(before)
    assert response.json()["segments"][1] == {"locator": "line=2", "text": "2 mm"}
    assert (
        client.post(route, params={"name": str(source)}, content=b"x", headers=headers).status_code
        == 422
    )
    assert client.post(route + "?name=x.txt", json={"path": str(source)}).status_code == 415
    assert client.post(route + "?name=x.pdf", content=b"%PDF", headers=headers).status_code == 415
    assert (
        client.post(
            route + "?name=x.txt", content=b"x" * (MAX_BYTES + 1), headers=headers
        ).status_code
        == 413
    )


@pytest.mark.skipif(not flite.available(), reason="FFmpeg with Flite not installed")
def test_real_speech_via_voice_route() -> None:
    client = TestClient(create_app())
    assert client.get("/voice/status").json()["speech_provider"] == flite.PROVIDER
    lengths = []
    for text in ("One.", "The garden report is ready. Rainfall measured two millimeters."):
        response = client.post("/voice/synthesize", json={"provider": flite.PROVIDER, "text": text})
        assert response.status_code == 200
        result = response.json()
        assert result["status"] == "speech"
        with wave.open(io.BytesIO(base64.b64decode(result["audio_base64"]))) as output:
            assert output.getparams()[:3] == (1, 2, 16000)
            assert any(output.readframes(output.getnframes()))
            lengths.append(output.getnframes())
    assert lengths[1] > 2 * lengths[0]


def test_missing_speech_is_not_success_or_tone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(flite.shutil, "which", lambda _: None)
    client = TestClient(create_app())
    status = client.get("/local/status").json()["voice"]
    assert status["local_tts_supported"] is False and status["speech_provider"] is None
    assert status["stt_supported"] is False
    voice = "/voice/synthesize"
    fail = client.post(voice, json={"provider": flite.PROVIDER, "text": "Rainfall"})
    assert fail.status_code == 503 and "audio_base64" not in fail.json()
    assert client.post(voice, json={"text": "Rainfall"}).json()["status"] == "text-only-fallback"
    assert client.post(voice, json={"provider": "unknown", "text": "Rainfall"}).status_code == 400
    assert client.post("/voice/transcribe", json={}).json()["status"] == "unavailable"
    assert client.post("/voice/transcribe", json={"audio_path": "/file"}).status_code == 422
    out = tmp_path / "speech.wav"
    assert CliRunner().invoke(app, ["local", "speak", "rainfall", str(out)]).exit_code == 1
    assert not out.exists()


def test_speech_backend_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("speech", 15)

    monkeypatch.setattr(flite.shutil, "which", lambda _: "/unused")
    monkeypatch.setattr(flite.subprocess, "run", timeout)
    with pytest.raises(flite.SpeechUnavailable, match="timed out"):
        flite.render("Hello")
