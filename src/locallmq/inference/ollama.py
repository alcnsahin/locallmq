"""Ollama inference backend.

Communicates with a local Ollama server via its OpenAI-compatible API.
Supports both blocking and streaming inference.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncGenerator

import httpx

from locallmq.config import settings

logger = logging.getLogger("locallmq.inference")


class OllamaBackend:
    """Async HTTP client for Ollama's OpenAI-compatible API."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._base_url = settings.ollama_url

    async def initialize(self) -> None:
        """Create the HTTP client and verify Ollama is reachable."""
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(
                connect=10.0,
                read=settings.job_timeout,
                write=30.0,
                pool=10.0,
            ),
        )
        # Quick health check
        try:
            resp = await self._client.get("/api/version")
            resp.raise_for_status()
            version = resp.json().get("version", "unknown")
            logger.info(f"Connected to Ollama {version} at {self._base_url}")
        except httpx.HTTPError as e:
            logger.warning(
                f"Ollama not reachable at {self._base_url}: {e}. "
                "Make sure Ollama is running."
            )

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()

    async def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Non-streaming chat completion via Ollama's OpenAI-compat endpoint.

        Returns an OpenAI-format response dict.
        """
        assert self._client is not None

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        try:
            resp = await self._client.post(
                "/v1/chat/completions",
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.TimeoutException:
            raise TimeoutError(f"Ollama inference timed out after {settings.job_timeout}s")
        except httpx.HTTPStatusError as e:
            error_detail = e.response.text[:500] if e.response else str(e)
            raise RuntimeError(f"Ollama error ({e.response.status_code}): {error_detail}")
        except httpx.HTTPError as e:
            raise ConnectionError(f"Cannot reach Ollama at {self._base_url}: {e}")

    async def chat_stream(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """Streaming chat completion — yields SSE-formatted chunks.

        Each yielded string is a complete `data: {...}\n\n` SSE event.
        """
        assert self._client is not None

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        try:
            async with self._client.stream(
                "POST",
                "/v1/chat/completions",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith("data: "):
                        data = line[6:]
                        if data == "[DONE]":
                            yield "data: [DONE]\n\n"
                            break
                        # Validate JSON and re-emit as SSE
                        try:
                            json.loads(data)  # validate
                            yield f"data: {data}\n\n"
                        except json.JSONDecodeError:
                            logger.warning(f"Invalid JSON chunk from Ollama: {data[:100]}")
                            continue
        except httpx.TimeoutException:
            yield f'data: {{"error": "Stream timed out after {settings.job_timeout}s"}}\n\n'
        except httpx.HTTPError as e:
            yield f'data: {{"error": "Ollama connection error: {e}"}}\n\n'

    async def list_models(self) -> list[dict[str, Any]]:
        """List available models from Ollama."""
        assert self._client is not None
        try:
            resp = await self._client.get("/api/tags")
            resp.raise_for_status()
            return resp.json().get("models", [])
        except httpx.HTTPError:
            return []

    async def is_healthy(self) -> bool:
        """Check if Ollama is responding."""
        assert self._client is not None
        try:
            resp = await self._client.get("/api/version")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False
