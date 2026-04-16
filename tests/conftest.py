"""Shared test fixtures for LocalLMQ test suite."""

from __future__ import annotations

import asyncio
import os
from typing import AsyncGenerator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Override settings BEFORE importing anything from locallmq
os.environ["LOCALLMQ_API_KEY"] = "test-key"
os.environ["LOCALLMQ_DB_PATH"] = ":memory:"
os.environ["LOCALLMQ_MAX_QUEUE_SIZE"] = "3"
os.environ["LOCALLMQ_JOB_TIMEOUT"] = "10"
os.environ["LOCALLMQ_MEMORY_PRESSURE_THRESHOLD"] = "95"
os.environ["LOCALLMQ_OLLAMA_URL"] = "http://localhost:99999"


# --------------------------------------------------------------------------
# Mock Ollama responses
# --------------------------------------------------------------------------

MOCK_CHAT_RESPONSE = {
    "id": "chatcmpl-mock",
    "object": "chat.completion",
    "created": 1700000000,
    "model": "test-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello from mock!"},
            "finish_reason": "stop",
        }
    ],
    "usage": {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    },
}

MOCK_STREAM_CHUNKS = [
    'data: {"id":"chatcmpl-mock","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":"Hello"}}]}\n\n',
    'data: {"id":"chatcmpl-mock","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":" world"}}]}\n\n',
    "data: [DONE]\n\n",
]


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture(scope="session")
def event_loop():
    """Create a single event loop for the entire test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    """Create a test client with mocked Ollama backend.

    We reinitialize the queue manager's internal asyncio.Queue to avoid
    'attached to a different loop' errors on Python 3.9.
    """

    async def mock_stream_fn(*args, **kwargs):
        for chunk in MOCK_STREAM_CHUNKS:
            yield chunk

    with patch("locallmq.inference.ollama.OllamaBackend.initialize", new_callable=AsyncMock), \
         patch("locallmq.inference.ollama.OllamaBackend.is_healthy", new_callable=AsyncMock, return_value=True), \
         patch("locallmq.inference.ollama.OllamaBackend.chat", new_callable=AsyncMock, return_value=MOCK_CHAT_RESPONSE), \
         patch("locallmq.inference.ollama.OllamaBackend.chat_stream", side_effect=mock_stream_fn), \
         patch("locallmq.inference.ollama.OllamaBackend.close", new_callable=AsyncMock), \
         patch("locallmq.inference.ollama.OllamaBackend.list_models", new_callable=AsyncMock, return_value=[]):

        from locallmq.config import settings
        from locallmq.main import app
        from locallmq.monitor.resources import resource_monitor
        from locallmq.queue.manager import queue_manager

        # Reinitialize asyncio.Queue in the CURRENT event loop
        queue_manager._queue = asyncio.Queue(maxsize=settings.max_queue_size)
        queue_manager._completion_events = {}
        queue_manager._token_streams = {}
        queue_manager._active_jobs = {}

        await resource_monitor.start()
        await queue_manager.initialize()

        # Override metrics so tests don't fail due to real system memory pressure
        from locallmq.monitor.resources import SystemMetrics, ThermalState
        resource_monitor._metrics = SystemMetrics(
            memory_total_gb=16.0,
            memory_used_gb=8.0,
            memory_available_gb=8.0,
            memory_percent=50.0,  # Well under the 95% test threshold
            cpu_percent=20.0,
            cpu_count=8,
            thermal_state=ThermalState.NOMINAL,
        )

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
                timeout=15.0,
            ) as ac:
                yield ac
        finally:
            # Stop services — suppress errors from cross-loop issues
            queue_manager._running = False
            if queue_manager._worker_task:
                queue_manager._worker_task.cancel()
                try:
                    await queue_manager._worker_task
                except (asyncio.CancelledError, RuntimeError):
                    pass
                queue_manager._worker_task = None
            await queue_manager._store.close()
            await resource_monitor.stop()


@pytest.fixture
def auth_headers():
    return {"Authorization": "Bearer test-key"}


@pytest.fixture
def bad_auth_headers():
    return {"Authorization": "Bearer wrong-key"}


@pytest.fixture
def chat_payload():
    return {
        "model": "test-model",
        "messages": [{"role": "user", "content": "Hello!"}],
    }


@pytest.fixture
def chat_payload_stream():
    return {
        "model": "test-model",
        "messages": [{"role": "user", "content": "Hello!"}],
        "stream": True,
    }
