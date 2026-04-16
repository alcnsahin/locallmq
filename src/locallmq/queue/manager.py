"""Queue manager — the heart of LocalLMQ.

Combines asyncio.Queue (runtime scheduling) with SQLite (persistence)
to provide a resource-aware job queue with backpressure.

Design principles:
- Single inference worker (M1 GPU cannot parallelize efficiently)
- Fast 429 rejection when capacity is exceeded
- Graceful handling of streaming vs blocking requests
"""

from __future__ import annotations

import asyncio
import logging
from time import time
from typing import Any, AsyncGenerator

from locallmq.config import settings
from locallmq.inference.ollama import OllamaBackend
from locallmq.monitor.resources import resource_monitor
from locallmq.queue.models import Job, JobStatus, JobStore

logger = logging.getLogger("locallmq.queue")


class QueueFull(Exception):
    """Raised when queue cannot accept more jobs."""


class ResourceConstrained(Exception):
    """Raised when system resources are insufficient."""


class QueueManager:
    """Manages the lifecycle of inference jobs.

    Flow:
    1. Request arrives → submit_job() checks capacity → enqueues
    2. Worker loop picks up jobs one at a time
    3. For blocking: caller awaits a completion Event
    4. For streaming: caller reads from a per-job token Queue
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Job] = asyncio.Queue(
            maxsize=settings.max_queue_size
        )
        self._store = JobStore(settings.db_path)
        self._backend = OllamaBackend()
        self._worker_task: asyncio.Task | None = None
        self._running = False

        # Per-job synchronization primitives
        # job_id → asyncio.Event (signals completion for blocking requests)
        self._completion_events: dict[str, asyncio.Event] = {}
        # job_id → asyncio.Queue (token stream for SSE requests)
        self._token_streams: dict[str, asyncio.Queue[str | None]] = {}
        # job_id → Job (in-flight reference)
        self._active_jobs: dict[str, Job] = {}

        # Stats
        self._total_processed: int = 0
        self._total_rejected: int = 0

    @property
    def store(self) -> JobStore:
        return self._store

    @property
    def queue_size(self) -> int:
        return self._queue.qsize()

    @property
    def max_size(self) -> int:
        return settings.max_queue_size

    @property
    def stats(self) -> dict[str, Any]:
        return {
            "queue_depth": self._queue.qsize(),
            "max_queue_size": settings.max_queue_size,
            "total_processed": self._total_processed,
            "total_rejected": self._total_rejected,
            "active_jobs": len(
                [j for j in self._active_jobs.values() if j.status == JobStatus.PROCESSING]
            ),
        }

    async def initialize(self) -> None:
        """Start the queue manager and worker."""
        await self._store.initialize()
        await self._backend.initialize()
        self._running = True
        self._worker_task = asyncio.create_task(self._worker_loop())
        logger.info(
            f"Queue manager started (max_size={settings.max_queue_size}, "
            f"timeout={settings.job_timeout}s)"
        )

    async def shutdown(self) -> None:
        """Graceful shutdown — finish current job, reject new ones."""
        self._running = False
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        await self._backend.close()
        await self._store.close()
        logger.info("Queue manager stopped")

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    async def submit_job(self, job: Job) -> Job:
        """Submit a job to the queue. Raises QueueFull or ResourceConstrained."""
        # Check system resources
        metrics = resource_monitor.metrics
        if not metrics.can_accept_work:
            self._total_rejected += 1
            if not metrics.is_memory_ok:
                raise ResourceConstrained(
                    f"Memory pressure too high: {metrics.memory_percent:.1f}% "
                    f"(threshold: {settings.memory_pressure_threshold}%)"
                )
            if not metrics.is_thermal_ok:
                raise ResourceConstrained(
                    f"Thermal throttling active: {metrics.thermal_state.value}"
                )

        # Check queue capacity
        if self._queue.full():
            self._total_rejected += 1
            raise QueueFull(
                f"Queue full ({self._queue.qsize()}/{settings.max_queue_size}). "
                "Try again later or use cloud fallback."
            )

        # Set up synchronization
        self._completion_events[job.id] = asyncio.Event()
        if job.stream:
            self._token_streams[job.id] = asyncio.Queue()
        self._active_jobs[job.id] = job

        # Persist and enqueue
        await self._store.save_job(job)
        await self._queue.put(job)

        logger.info(
            f"Job {job.id} enqueued (model={job.model}, stream={job.stream}, "
            f"queue_depth={self._queue.qsize()})"
        )
        return job

    async def wait_for_completion(self, job_id: str) -> Job:
        """Block until the job completes. Used for non-streaming requests."""
        event = self._completion_events.get(job_id)
        if not event:
            raise ValueError(f"No active job with id {job_id}")

        try:
            await asyncio.wait_for(event.wait(), timeout=settings.job_timeout)
        except asyncio.TimeoutError:
            job = self._active_jobs.get(job_id)
            if job:
                job.status = JobStatus.FAILED
                job.error = "Job timed out"
                job.completed_at = time()
                await self._store.save_job(job)
            raise

        return self._active_jobs[job_id]

    async def stream_tokens(self, job_id: str) -> AsyncGenerator[str, None]:
        """Yield token chunks as they arrive. Used for streaming requests."""
        token_queue = self._token_streams.get(job_id)
        if not token_queue:
            raise ValueError(f"No streaming job with id {job_id}")

        try:
            while True:
                chunk = await asyncio.wait_for(
                    token_queue.get(), timeout=settings.job_timeout
                )
                if chunk is None:
                    # Sentinel — stream done
                    break
                yield chunk
        except asyncio.TimeoutError:
            yield 'data: {"error": "Stream timed out"}\n\n'

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a pending job. Returns True if cancelled."""
        job = self._active_jobs.get(job_id)
        if not job:
            return False
        if job.status != JobStatus.PENDING:
            return False

        job.status = JobStatus.CANCELLED
        job.completed_at = time()
        await self._store.save_job(job)

        # Signal completion so any waiters unblock
        event = self._completion_events.get(job_id)
        if event:
            event.set()

        self._cleanup_job(job_id)
        logger.info(f"Job {job_id} cancelled")
        return True

    # -----------------------------------------------------------------------
    # Worker
    # -----------------------------------------------------------------------

    async def _worker_loop(self) -> None:
        """Single worker processing jobs sequentially."""
        logger.info("Inference worker started")

        while self._running:
            try:
                # Wait for next job (blocks until available)
                job = await asyncio.wait_for(self._queue.get(), timeout=5.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            # Skip cancelled jobs
            if job.status == JobStatus.CANCELLED:
                self._queue.task_done()
                continue

            # Check resources before processing
            metrics = resource_monitor.metrics
            if not metrics.can_accept_work:
                logger.warning(
                    f"Resources constrained, delaying job {job.id} "
                    f"(mem={metrics.memory_percent}%, thermal={metrics.thermal_state.value})"
                )
                # Wait and requeue
                await asyncio.sleep(10)
                await self._queue.put(job)
                self._queue.task_done()
                continue

            # Process the job
            await self._process_job(job)
            self._queue.task_done()

        logger.info("Inference worker stopped")

    async def _process_job(self, job: Job) -> None:
        """Execute a single inference job."""
        job.status = JobStatus.PROCESSING
        job.started_at = time()
        await self._store.save_job(job)
        logger.info(f"Processing job {job.id} (model={job.model})")

        try:
            if job.stream:
                await self._process_streaming(job)
            else:
                await self._process_blocking(job)

            job.status = JobStatus.COMPLETED
            job.completed_at = time()
            self._total_processed += 1
            duration = round(job.completed_at - job.started_at, 2)
            logger.info(
                f"Job {job.id} completed in {duration}s "
                f"(tokens_in={job.tokens_in}, tokens_out={job.tokens_out})"
            )

        except asyncio.CancelledError:
            job.status = JobStatus.CANCELLED
            job.completed_at = time()
            logger.info(f"Job {job.id} cancelled during processing")
        except Exception as e:
            job.status = JobStatus.FAILED
            job.error = str(e)
            job.completed_at = time()
            logger.error(f"Job {job.id} failed: {e}")

        await self._store.save_job(job)

        # Signal completion
        event = self._completion_events.get(job.id)
        if event:
            event.set()

        # Close token stream if streaming
        token_queue = self._token_streams.get(job.id)
        if token_queue:
            await token_queue.put(None)  # sentinel

        # Delayed cleanup (give client time to read)
        asyncio.get_event_loop().call_later(30, self._cleanup_job, job.id)

    async def _process_blocking(self, job: Job) -> None:
        """Process a non-streaming job — call Ollama and get full response."""
        response = await self._backend.chat(
            model=job.model,
            messages=job.request_body.get("messages", []),
            temperature=job.request_body.get("temperature"),
            max_tokens=job.request_body.get("max_tokens"),
        )
        job.response_body = response
        # Extract token counts from Ollama response
        usage = response.get("usage", {})
        job.tokens_in = usage.get("prompt_tokens")
        job.tokens_out = usage.get("completion_tokens")

    async def _process_streaming(self, job: Job) -> None:
        """Process a streaming job — push chunks to the token queue."""
        token_queue = self._token_streams[job.id]
        total_tokens_out = 0

        async for chunk in self._backend.chat_stream(
            model=job.model,
            messages=job.request_body.get("messages", []),
            temperature=job.request_body.get("temperature"),
            max_tokens=job.request_body.get("max_tokens"),
        ):
            await token_queue.put(chunk)
            total_tokens_out += 1

        job.tokens_out = total_tokens_out

    def _cleanup_job(self, job_id: str) -> None:
        """Remove in-memory references for a completed job."""
        self._completion_events.pop(job_id, None)
        self._token_streams.pop(job_id, None)
        self._active_jobs.pop(job_id, None)


# Singleton
queue_manager = QueueManager()
