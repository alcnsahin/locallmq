"""API route handlers — OpenAI-compatible chat completions + queue management."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from locallmq.api.schemas import (
    ChatCompletionRequest,
    ErrorResponse,
    HealthResponse,
    QueueStatusResponse,
)
from locallmq.config import settings
from locallmq.monitor.resources import resource_monitor
from locallmq.queue.manager import QueueFull, ResourceConstrained, queue_manager
from locallmq.queue.models import Job

logger = logging.getLogger("locallmq.api")

router = APIRouter()

# ---------------------------------------------------------------------------
# Web dashboard
# ---------------------------------------------------------------------------

_STATIC_DIR = Path(__file__).parent.parent / "web" / "static"


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard():
    """Serve the monitoring dashboard."""
    index_path = _STATIC_DIR / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Dashboard not found</h1>", status_code=404)
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@router.get("/api/dashboard", include_in_schema=False)
async def dashboard_data():
    """JSON data feed for the monitoring dashboard."""
    metrics = resource_monitor.metrics
    queue_stats = queue_manager.stats
    db_stats = await queue_manager.store.get_stats()
    recent_jobs = await queue_manager.store.get_recent_jobs(limit=25)
    ollama_healthy = await queue_manager._backend.is_healthy()

    # Format recent jobs for the UI
    formatted_jobs = []
    for job in recent_jobs:
        started = job.get("started_at")
        completed = job.get("completed_at")
        duration = None
        if started and completed:
            duration = round(completed - started, 2)

        formatted_jobs.append({
            "id": job["id"],
            "status": job["status"],
            "model": job["model"],
            "stream": bool(job.get("stream", 0)),
            "created_at": (
                datetime.fromtimestamp(job["created_at"], tz=timezone.utc).isoformat()
                if job.get("created_at")
                else None
            ),
            "duration_seconds": duration,
            "tokens_in": job.get("tokens_in"),
            "tokens_out": job.get("tokens_out"),
            "error": job.get("error"),
        })

    return {
        "system": {
            "memory_total_gb": metrics.memory_total_gb,
            "memory_used_gb": metrics.memory_used_gb,
            "memory_available_gb": metrics.memory_available_gb,
            "memory_percent": metrics.memory_percent,
            "cpu_percent": metrics.cpu_percent,
            "cpu_count": metrics.cpu_count,
            "thermal_state": metrics.thermal_state.value,
            "can_accept_work": metrics.can_accept_work,
        },
        "queue": {
            **queue_stats,
            **db_stats,
        },
        "ollama": {
            "connected": ollama_healthy,
            "url": settings.ollama_url,
            "default_model": settings.default_model,
        },
        "jobs": formatted_jobs,
    }


# ---------------------------------------------------------------------------
# OpenAI-compatible chat completions
# ---------------------------------------------------------------------------


@router.post("/v1/chat/completions")
async def chat_completions(request: ChatCompletionRequest):
    """OpenAI-compatible chat completion endpoint.

    - If stream=false: queues the job, waits for completion, returns full response.
    - If stream=true: queues the job, streams SSE chunks as they arrive.
    - If queue is full or resources constrained: returns 429 immediately.
    """
    model = request.model or settings.default_model

    # Create job
    job = Job(
        model=model,
        request_body=request.to_ollama_payload(),
        stream=request.stream,
    )

    # Try to enqueue
    try:
        await queue_manager.submit_job(job)
    except QueueFull as e:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content=ErrorResponse(
                error="queue_full",
                detail=str(e),
                retry_after=10,
            ).model_dump(),
            headers={"Retry-After": "10"},
        )
    except ResourceConstrained as e:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content=ErrorResponse(
                error="resource_constrained",
                detail=str(e),
                retry_after=30,
            ).model_dump(),
            headers={"Retry-After": "30"},
        )

    # ----- Streaming response -----
    if request.stream:
        async def sse_generator():
            try:
                async for chunk in queue_manager.stream_tokens(job.id):
                    yield chunk
            except Exception as e:
                logger.error(f"SSE stream error for job {job.id}: {e}")
                yield f'data: {{"error": "{e}"}}\n\n'

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Job-ID": job.id,
            },
        )

    # ----- Blocking response -----
    try:
        completed_job = await queue_manager.wait_for_completion(job.id)
    except asyncio.TimeoutError:
        return JSONResponse(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            content=ErrorResponse(
                error="timeout",
                detail=f"Job {job.id} timed out after {settings.job_timeout}s",
            ).model_dump(),
        )

    if completed_job.status.value == "failed":
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content=ErrorResponse(
                error="inference_failed",
                detail=completed_job.error,
            ).model_dump(),
        )

    # Return the full OpenAI-format response from Ollama
    return JSONResponse(
        content=completed_job.response_body,
        headers={"X-Job-ID": job.id},
    )


# ---------------------------------------------------------------------------
# Queue management
# ---------------------------------------------------------------------------


@router.get("/v1/queue/status", response_model=QueueStatusResponse)
async def queue_status():
    """Get current queue status."""
    stats = queue_manager.stats
    return QueueStatusResponse(**stats)


@router.get("/v1/queue/{job_id}")
async def get_job(job_id: str):
    """Get the status and result of a specific job."""
    job_data = await queue_manager.store.get_job(job_id)
    if not job_data:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    result: dict = {
        "id": job_data["id"],
        "status": job_data["status"],
        "model": job_data["model"],
        "error": job_data.get("error"),
    }

    # Include the response body if completed
    if job_data["status"] == "completed" and job_data.get("response_body"):
        result["response"] = json.loads(job_data["response_body"])

    return result


@router.delete("/v1/queue/{job_id}")
async def cancel_job(job_id: str):
    """Cancel a pending job."""
    cancelled = await queue_manager.cancel_job(job_id)
    if not cancelled:
        raise HTTPException(
            status_code=400,
            detail=f"Job {job_id} cannot be cancelled (not found or already processing)",
        )
    return {"status": "cancelled", "job_id": job_id}


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


@router.get("/v1/health", response_model=HealthResponse)
async def health_check():
    """System health endpoint for monitoring and cloud app health checks."""
    metrics = resource_monitor.metrics
    ollama_ok = await queue_manager._backend.is_healthy()

    if not ollama_ok:
        status_str = "unhealthy"
    elif not metrics.can_accept_work:
        status_str = "degraded"
    else:
        status_str = "healthy"

    return HealthResponse(
        status=status_str,
        ollama_connected=ollama_ok,
        memory_percent=metrics.memory_percent,
        memory_available_gb=metrics.memory_available_gb,
        thermal_state=metrics.thermal_state.value,
        cpu_percent=metrics.cpu_percent,
        queue_depth=queue_manager.queue_size,
        can_accept_work=metrics.can_accept_work,
    )
