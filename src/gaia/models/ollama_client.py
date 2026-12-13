"""Ollama-first local model client."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx


async def _unavailable_reason(client: httpx.AsyncClient, model: str) -> str | None:
    """Tags alone can include remote aliases and embedding-only models."""
    meta = await client.post("/api/show", json={"model": model})
    meta.raise_for_status()
    data = meta.json()
    if not isinstance(data, dict):
        return "invalid model metadata"
    if data.get("remote_model") or data.get("remote_host") or model.endswith(("-cloud", ":cloud")):
        return "remote-backed model is not a local capability"
    info = data.get("model_info")
    if not isinstance(info, dict) or not info.get("general.architecture"):
        return "local weight metadata unavailable"
    caps = data.get("capabilities")
    if not isinstance(caps, list) or "completion" not in caps:
        return "text completion not advertised"
    return None


@dataclass(slots=True)
class OllamaClient:
    base_url: str = "http://127.0.0.1:11434"
    timeout_seconds: float = 120.0
    health_timeout_seconds: float = 0.4

    def _client(self, timeout: float) -> httpx.AsyncClient:
        url = httpx.URL(self.base_url)
        if url.scheme != "http" or url.host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Ollama requires a loopback HTTP address")
        # Pin the conventional localhost alias and ignore proxy environment variables.
        if url.host == "localhost":
            url = url.copy_with(host="127.0.0.1")
        return httpx.AsyncClient(base_url=url, timeout=timeout, trust_env=False)

    async def health(self) -> dict[str, object]:
        """Probe the daemon and local completion metadata, without sending a prompt."""
        try:
            async with self._client(self.health_timeout_seconds) as client:
                response = await client.get("/api/tags")
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
                    raise ValueError("invalid tags response")
                tags = {
                    item["name"]: item
                    for item in payload["models"]
                    if isinstance(item, dict) and isinstance(item.get("name"), str)
                }
                names = sorted(tags)

                async def inspect(name: str) -> str | None:
                    if tags[name].get("remote_model") or tags[name].get("remote_host"):
                        return "remote-backed model is not a local capability"
                    try:
                        return await _unavailable_reason(client, name)
                    except (httpx.HTTPError, ValueError):
                        return "could not verify local model metadata"

                # Bound each concurrent batch; failures are per model, not daemon outages.
                reasons: dict[str, str | None] = {}
                for start in range(0, len(names), 4):
                    batch = names[start : start + 4]
                    reasons.update(
                        zip(batch, await asyncio.gather(*map(inspect, batch)), strict=True)
                    )
        except Exception as exc:  # noqa: BLE001
            return {
                "provider": "ollama",
                "available": False,
                "models": [],
                "detail": type(exc).__name__,
            }
        return {
            "provider": "ollama",
            "available": True,
            "detail": "ok",
            "models": [name for name, why in reasons.items() if why is None],
            "unavailable_models": {name: why for name, why in reasons.items() if why},
        }

    async def generate(
        self,
        prompt: str,
        model_id: str,
        **kwargs: object,
    ) -> str:
        payload = {
            **kwargs,
            "model": model_id,
            "prompt": prompt,
            "stream": False,
        }
        async with self._client(self.timeout_seconds) as client:
            # Recheck the selected tag before disclosing the operator's prompt.
            reason = await _unavailable_reason(client, model_id)
            if reason:
                raise ValueError(reason)
            response = await client.post("/api/generate", json=payload)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("done") is not True:
                raise ValueError("Ollama did not complete generation")
            text = data.get("response")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Ollama returned no text")
            return text
