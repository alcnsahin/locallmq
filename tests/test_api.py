"""Tests for API endpoints — auth, health, dashboard, queue management."""

from __future__ import annotations

import pytest


# ==========================================================================
# Authentication
# ==========================================================================


class TestAuth:
    """API key authentication middleware tests."""

    @pytest.mark.asyncio
    async def test_public_health_no_auth(self, client):
        """Health endpoint should be accessible without auth."""
        resp = await client.get("/v1/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] in ("healthy", "degraded", "unhealthy")

    @pytest.mark.asyncio
    async def test_public_dashboard_no_auth(self, client):
        """Dashboard HTML should be accessible without auth."""
        resp = await client.get("/")
        assert resp.status_code == 200
        assert "LocalLMQ" in resp.text

    @pytest.mark.asyncio
    async def test_public_dashboard_api_no_auth(self, client):
        """Dashboard JSON feed should be accessible without auth."""
        resp = await client.get("/api/dashboard")
        assert resp.status_code == 200
        data = resp.json()
        assert "system" in data
        assert "queue" in data

    @pytest.mark.asyncio
    async def test_reject_no_auth(self, client, chat_payload):
        """Protected endpoints should reject requests without auth."""
        resp = await client.post("/v1/chat/completions", json=chat_payload)
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_reject_bad_key(self, client, chat_payload, bad_auth_headers):
        """Protected endpoints should reject requests with wrong key."""
        resp = await client.post(
            "/v1/chat/completions",
            json=chat_payload,
            headers=bad_auth_headers,
        )
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_accept_valid_key(self, client, chat_payload, auth_headers):
        """Protected endpoints should accept requests with valid key."""
        resp = await client.post(
            "/v1/chat/completions",
            json=chat_payload,
            headers=auth_headers,
        )
        # Should succeed (200) not 401
        assert resp.status_code != 401


# ==========================================================================
# Health Endpoint
# ==========================================================================


class TestHealth:
    """System health check endpoint tests."""

    @pytest.mark.asyncio
    async def test_health_response_schema(self, client):
        """Health response should contain all required fields."""
        resp = await client.get("/v1/health")
        data = resp.json()

        required_fields = [
            "status",
            "ollama_connected",
            "memory_percent",
            "memory_available_gb",
            "thermal_state",
            "cpu_percent",
            "queue_depth",
            "can_accept_work",
        ]
        for field in required_fields:
            assert field in data, f"Missing field: {field}"

    @pytest.mark.asyncio
    async def test_health_ollama_connected(self, client):
        """Health should report Ollama as connected (mocked)."""
        resp = await client.get("/v1/health")
        data = resp.json()
        assert data["ollama_connected"] is True

    @pytest.mark.asyncio
    async def test_health_memory_values(self, client):
        """Memory values should be sensible numbers."""
        resp = await client.get("/v1/health")
        data = resp.json()
        assert 0 <= data["memory_percent"] <= 100
        assert data["memory_available_gb"] >= 0


# ==========================================================================
# Dashboard
# ==========================================================================


class TestDashboard:
    """Monitoring dashboard endpoint tests."""

    @pytest.mark.asyncio
    async def test_dashboard_html_served(self, client):
        """Root should serve the monitoring dashboard HTML."""
        resp = await client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "LocalLMQ" in resp.text

    @pytest.mark.asyncio
    async def test_dashboard_data_structure(self, client):
        """Dashboard data API should return complete structure."""
        resp = await client.get("/api/dashboard")
        assert resp.status_code == 200
        data = resp.json()

        # Top-level keys
        assert "system" in data
        assert "queue" in data
        assert "ollama" in data
        assert "jobs" in data

        # System metrics
        sys = data["system"]
        assert "memory_total_gb" in sys
        assert "memory_percent" in sys
        assert "thermal_state" in sys
        assert "can_accept_work" in sys

        # Queue stats
        q = data["queue"]
        assert "queue_depth" in q
        assert "max_queue_size" in q
        assert "total_processed" in q
        assert "total_rejected" in q

        # Ollama info
        oll = data["ollama"]
        assert "connected" in oll
        assert "url" in oll
        assert "default_model" in oll


# ==========================================================================
# Chat Completions
# ==========================================================================


class TestChatCompletions:
    """OpenAI-compatible chat completions endpoint tests."""

    @pytest.mark.asyncio
    async def test_successful_completion(self, client, chat_payload, auth_headers):
        """Successful chat completion should return OpenAI-format response."""
        resp = await client.post(
            "/v1/chat/completions",
            json=chat_payload,
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()

        assert "choices" in data
        assert len(data["choices"]) > 0
        assert data["choices"][0]["message"]["content"] == "Hello from mock!"
        assert "usage" in data

    @pytest.mark.asyncio
    async def test_completion_with_job_id_header(self, client, chat_payload, auth_headers):
        """Response should include X-Job-ID header for tracking."""
        resp = await client.post(
            "/v1/chat/completions",
            json=chat_payload,
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert "x-job-id" in resp.headers

    @pytest.mark.asyncio
    async def test_completion_invalid_payload(self, client, auth_headers):
        """Invalid request body should return 422."""
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "test"},  # missing messages
            headers=auth_headers,
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_completion_empty_messages(self, client, auth_headers):
        """Empty messages array should return 422."""
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "test", "messages": []},
            headers=auth_headers,
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_completion_default_model(self, client, auth_headers):
        """Request without model should use default model."""
        resp = await client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "Hi"}]},
            headers=auth_headers,
        )
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_streaming_completion(self, client, chat_payload_stream, auth_headers):
        """Streaming request should return SSE event stream."""
        resp = await client.post(
            "/v1/chat/completions",
            json=chat_payload_stream,
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]

        # Body should contain SSE data lines
        body = resp.text
        assert "data: " in body

    @pytest.mark.asyncio
    async def test_temperature_validation(self, client, auth_headers):
        """Temperature must be between 0.0 and 2.0."""
        resp = await client.post(
            "/v1/chat/completions",
            json={
                "model": "test",
                "messages": [{"role": "user", "content": "Hi"}],
                "temperature": 3.0,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_max_tokens_validation(self, client, auth_headers):
        """max_tokens must be >= 1."""
        resp = await client.post(
            "/v1/chat/completions",
            json={
                "model": "test",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 0,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 422


# ==========================================================================
# Queue Management
# ==========================================================================


class TestQueueManagement:
    """Queue status and job management endpoint tests."""

    @pytest.mark.asyncio
    async def test_queue_status(self, client, auth_headers):
        """Queue status endpoint should return correct shape."""
        resp = await client.get("/v1/queue/status", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()

        assert "queue_depth" in data
        assert "max_queue_size" in data
        assert data["max_queue_size"] == 3  # from test env

    @pytest.mark.asyncio
    async def test_get_nonexistent_job(self, client, auth_headers):
        """Getting a non-existent job should return 404."""
        resp = await client.get("/v1/queue/nonexistent", headers=auth_headers)
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_job(self, client, auth_headers):
        """Cancelling a non-existent job should return 400."""
        resp = await client.delete("/v1/queue/nonexistent", headers=auth_headers)
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_job_appears_in_history(self, client, chat_payload, auth_headers):
        """Completed jobs should appear in job history."""
        # Submit a job
        await client.post(
            "/v1/chat/completions",
            json=chat_payload,
            headers=auth_headers,
        )

        # Check dashboard data for the job
        resp = await client.get("/api/dashboard")
        data = resp.json()
        assert data["queue"]["completed"] > 0 or len(data["jobs"]) > 0

    @pytest.mark.asyncio
    async def test_queue_status_requires_auth(self, client):
        """Queue status should require authentication."""
        resp = await client.get("/v1/queue/status")
        assert resp.status_code == 401
