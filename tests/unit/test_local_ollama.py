"""Protocol fixtures only: these tests do not claim neural inference."""

import json

import httpx
import pytest

from gaia.models import CloudFallbackClient, CloudModelConfig, ModelRegistry, ModelRouter
from gaia.models.ollama_client import OllamaClient


@pytest.mark.parametrize("generate_ok", [True, False])
async def test_local_model_discovery_and_generation(
    monkeypatch: pytest.MonkeyPatch,
    generate_ok: bool,
) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or "{}")
        calls.append((request.url.path, body))
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": name}
                        for name in ("tiny:q4", "remote:latest", "embeddings", "broken")
                    ]
                },
            )
        if request.url.path == "/api/show":
            extra = {}
            caps = ["completion"]
            if body["model"] == "embeddings":
                caps = ["embedding"]
            elif body["model"] == "remote:latest":
                extra["remote_host"] = "https://example.invalid"
            elif body["model"] == "broken":
                return httpx.Response(500)
            return httpx.Response(
                200,
                json={
                    "capabilities": caps,
                    "model_info": {"general.architecture": "llama"},
                    **extra,
                },
            )
        assert request.url.path == "/api/generate"
        assert body == {"model": "tiny:q4", "prompt": "garden note", "stream": False}
        return httpx.Response(
            200, json={"done": True, "response": "mock text" if generate_ok else ""}
        )

    monkeypatch.setattr(
        OllamaClient,
        "_client",
        lambda self, timeout: httpx.AsyncClient(
            base_url="http://127.0.0.1",
            transport=httpx.MockTransport(handle),
        ),
    )
    registry = ModelRegistry()
    registry.add_defaults()
    router = ModelRouter.default(registry, CloudFallbackClient(CloudModelConfig()))
    status = await router.health()
    assert status["ready_chat_models"] == ["tiny:q4"]
    assert status["working_model"] == "tiny:q4"
    assert not any("prompt" in body for _, body in calls)
    with pytest.raises(LookupError):
        await router.complete("never disclose", model_id="remote:latest")
    result = await router.complete("garden note")
    assert result.local_fallback is not generate_ok
    assert result.deterministic is not generate_ok
    if generate_ok:
        assert result.text == "mock text"
        assert result.model_id == "tiny:q4"
    else:
        assert result.fallback_reason and "generation failed" in result.fallback_reason
    assert [path for path, _ in calls][-2:] == ["/api/show", "/api/generate"]


async def test_rechecks_remote_metadata_before_disclosing(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/show"
        assert "prompt" not in json.loads(request.content)
        return httpx.Response(200, json={"remote_model": "cloud-model"})

    monkeypatch.setattr(
        OllamaClient,
        "_client",
        lambda self, timeout: httpx.AsyncClient(
            base_url="http://127.0.0.1",
            transport=httpx.MockTransport(handle),
        ),
    )
    with pytest.raises(ValueError, match="remote-backed"):
        await OllamaClient().generate("keep local", "garden")


async def test_rejects_non_loopback_before_network() -> None:
    client = OllamaClient(base_url="http://example.invalid")
    assert (await client.health())["available"] is False
    with pytest.raises(ValueError, match="loopback"):
        await client.generate("keep local", "anything")
