"""FastAPI application entry point with lifespan management."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from locallmq.api.auth import verify_api_key
from locallmq.api.routes import router
from locallmq.config import settings
from locallmq.monitor.resources import resource_monitor
from locallmq.queue.manager import queue_manager

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(name)-20s │ %(levelname)-7s │ %(message)s",
    datefmt="%H:%M:%S",
)
# Quieten noisy libraries
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("locallmq")


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start and stop background services."""
    logger.info("=" * 60)
    logger.info("  LocalLMQ — Cloud-to-Local LLM Gateway")
    logger.info(f"  Ollama:  {settings.ollama_url}")
    logger.info(f"  Model:   {settings.default_model}")
    logger.info(f"  Queue:   max {settings.max_queue_size} jobs")
    logger.info(f"  Timeout: {settings.job_timeout}s")
    logger.info("=" * 60)

    # Start services
    await resource_monitor.start()
    await queue_manager.initialize()

    yield

    # Shutdown
    logger.info("Shutting down...")
    await queue_manager.shutdown()
    await resource_monitor.stop()
    logger.info("Goodbye!")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="LocalLMQ",
    description=(
        "Cloud-to-local LLM inference queue with resource-aware scheduling. "
        "OpenAI-compatible API backed by Ollama on Apple Silicon."
    ),
    version="0.1.0",
    lifespan=lifespan,
    dependencies=[Depends(verify_api_key)],
)

app.include_router(router)


# ---------------------------------------------------------------------------
# CLI runner
# ---------------------------------------------------------------------------

def main():
    """Run the server via `python -m locallmq.main`."""
    import uvicorn

    uvicorn.run(
        "locallmq.main:app",
        host=settings.host,
        port=settings.port,
        workers=1,  # Single worker — critical for M1 resource management
        log_level="info",
        access_log=False,  # We handle our own logging
    )


if __name__ == "__main__":
    main()
