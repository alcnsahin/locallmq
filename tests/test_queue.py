"""Tests for the queue manager — backpressure, job lifecycle, resource gating."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from locallmq.queue.models import Job, JobStatus


# ==========================================================================
# Job Model
# ==========================================================================


class TestJobModel:
    """Job model unit tests."""

    def test_job_creation(self):
        """Job should be created with pending status."""
        job = Job(model="test-model", request_body={"messages": []})
        assert job.status == JobStatus.PENDING
        assert job.model == "test-model"
        assert job.id is not None
        assert len(job.id) == 12

    def test_job_to_dict(self):
        """Job serialization should include all fields."""
        job = Job(model="test-model", request_body={"messages": []})
        d = job.to_dict()
        assert d["id"] == job.id
        assert d["status"] == "pending"
        assert d["model"] == "test-model"
        assert d["created_at"] is not None
        assert d["started_at"] is None
        assert d["duration_seconds"] is None

    def test_job_custom_id(self):
        """Job should accept a custom ID."""
        job = Job(model="m", request_body={}, job_id="custom-id")
        assert job.id == "custom-id"

    def test_job_stream_flag(self):
        """Job should track streaming mode."""
        job_sync = Job(model="m", request_body={}, stream=False)
        job_stream = Job(model="m", request_body={}, stream=True)
        assert job_sync.stream is False
        assert job_stream.stream is True


# ==========================================================================
# Job Store (SQLite)
# ==========================================================================


class TestJobStore:
    """SQLite persistence layer tests."""

    @pytest_asyncio.fixture
    async def store(self):
        from locallmq.queue.models import JobStore

        s = JobStore(":memory:")
        await s.initialize()
        yield s
        await s.close()

    @pytest.mark.asyncio
    async def test_save_and_retrieve(self, store):
        """Should persist and retrieve a job."""
        job = Job(model="test", request_body={"messages": []})
        await store.save_job(job)

        result = await store.get_job(job.id)
        assert result is not None
        assert result["id"] == job.id
        assert result["status"] == "pending"
        assert result["model"] == "test"

    @pytest.mark.asyncio
    async def test_update_job(self, store):
        """Should update existing job fields via upsert."""
        job = Job(model="test", request_body={"messages": []})
        await store.save_job(job)

        job.status = JobStatus.COMPLETED
        job.completed_at = job.created_at + 5.0
        job.tokens_out = 42
        await store.save_job(job)

        result = await store.get_job(job.id)
        assert result["status"] == "completed"
        assert result["tokens_out"] == 42

    @pytest.mark.asyncio
    async def test_get_nonexistent(self, store):
        """Should return None for non-existent job."""
        result = await store.get_job("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_stats(self, store):
        """Should count jobs by status."""
        for i in range(3):
            job = Job(model="test", request_body={})
            job.status = JobStatus.COMPLETED
            await store.save_job(job)

        for i in range(2):
            job = Job(model="test", request_body={})
            job.status = JobStatus.FAILED
            await store.save_job(job)

        stats = await store.get_stats()
        assert stats["completed"] == 3
        assert stats["failed"] == 2
        assert stats["total"] == 5

    @pytest.mark.asyncio
    async def test_recent_jobs_ordering(self, store):
        """Recent jobs should be ordered by created_at DESC."""
        import time

        for i in range(5):
            job = Job(model="model-%d" % i, request_body={})
            job.created_at = time.time() + i
            await store.save_job(job)

        recent = await store.get_recent_jobs(limit=3)
        assert len(recent) == 3
        # First should be most recent (highest created_at)
        assert recent[0]["model"] == "model-4"

    @pytest.mark.asyncio
    async def test_cleanup_old_jobs(self, store):
        """Should delete old completed/failed jobs."""
        import time

        # Old completed job
        old_job = Job(model="old", request_body={})
        old_job.status = JobStatus.COMPLETED
        old_job.created_at = time.time() - 100000  # ~27 hours ago
        await store.save_job(old_job)

        # Recent job
        new_job = Job(model="new", request_body={})
        new_job.status = JobStatus.COMPLETED
        await store.save_job(new_job)

        deleted = await store.cleanup_old_jobs(max_age_hours=24)
        assert deleted == 1

        # New job should remain
        remaining = await store.get_recent_jobs()
        assert len(remaining) == 1
        assert remaining[0]["model"] == "new"


# ==========================================================================
# Queue Manager — Resource gating
# ==========================================================================


class TestQueueManager:
    """Queue manager integration tests."""

    @pytest.mark.asyncio
    async def test_resource_constrained_429(self, client, chat_payload, auth_headers):
        """Memory pressure above threshold should return 429."""
        from locallmq.monitor.resources import SystemMetrics, ThermalState, resource_monitor

        # Directly set the internal _metrics attribute (bypass property)
        original_metrics = resource_monitor._metrics
        resource_monitor._metrics = SystemMetrics(
            memory_percent=99.0,  # Way over the 95% test threshold
            memory_total_gb=16.0,
            memory_used_gb=15.8,
            memory_available_gb=0.2,
            thermal_state=ThermalState.NOMINAL,
        )

        try:
            resp = await client.post(
                "/v1/chat/completions",
                json=chat_payload,
                headers=auth_headers,
            )
            assert resp.status_code == 429
            data = resp.json()
            assert data["error"] == "resource_constrained"
            assert "retry_after" in data
            assert "Retry-After" in resp.headers
        finally:
            resource_monitor._metrics = original_metrics

    @pytest.mark.asyncio
    async def test_thermal_constrained_429(self, client, chat_payload, auth_headers):
        """Thermal throttling (heavy/critical) should return 429."""
        from locallmq.monitor.resources import SystemMetrics, ThermalState, resource_monitor

        original_metrics = resource_monitor._metrics
        resource_monitor._metrics = SystemMetrics(
            memory_percent=50.0,  # Memory OK
            memory_total_gb=16.0,
            memory_used_gb=8.0,
            memory_available_gb=8.0,
            thermal_state=ThermalState.HEAVY,  # Thermal NOT OK
        )

        try:
            resp = await client.post(
                "/v1/chat/completions",
                json=chat_payload,
                headers=auth_headers,
            )
            assert resp.status_code == 429
            data = resp.json()
            assert data["error"] == "resource_constrained"
        finally:
            resource_monitor._metrics = original_metrics

    @pytest.mark.asyncio
    async def test_retry_after_header_values(self, client, chat_payload, auth_headers):
        """429 responses should include correct Retry-After values."""
        from locallmq.monitor.resources import SystemMetrics, ThermalState, resource_monitor

        original_metrics = resource_monitor._metrics

        # Memory pressure → Retry-After: 30
        resource_monitor._metrics = SystemMetrics(
            memory_percent=99.0,
            thermal_state=ThermalState.HEAVY,
        )

        try:
            resp = await client.post(
                "/v1/chat/completions",
                json=chat_payload,
                headers=auth_headers,
            )
            assert resp.status_code == 429
            # Should have Retry-After header
            assert "Retry-After" in resp.headers
        finally:
            resource_monitor._metrics = original_metrics
