"""OpenAI-compatible request/response schemas for the chat completions API."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


class ChatMessage(BaseModel):
    role: str = Field(..., description="Role: system, user, or assistant")
    content: str = Field(..., description="Message content")


class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible chat completion request."""

    model: Optional[str] = Field(
        None,
        description="Model name. Falls back to LOCALLMQ_DEFAULT_MODEL if not set.",
    )
    messages: List[ChatMessage] = Field(..., min_length=1)
    temperature: Optional[float] = Field(None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(None, ge=1, le=32768)
    stream: bool = Field(False, description="Enable SSE streaming")

    def to_ollama_payload(self) -> Dict[str, Any]:
        """Convert to dict suitable for Ollama backend."""
        return {
            "messages": [m.model_dump() for m in self.messages],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }


# ---------------------------------------------------------------------------
# Response
# ---------------------------------------------------------------------------


class JobResponse(BaseModel):
    """Returned when a job is submitted or queried."""

    id: str
    status: str
    model: str
    stream: bool = False
    error: Optional[str] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    duration_seconds: Optional[float] = None


class QueueStatusResponse(BaseModel):
    """Queue overview for monitoring."""

    queue_depth: int
    max_queue_size: int
    total_processed: int
    total_rejected: int
    active_jobs: int


class HealthResponse(BaseModel):
    """System health check response."""

    status: str  # healthy, degraded, unhealthy
    ollama_connected: bool
    memory_percent: float
    memory_available_gb: float
    thermal_state: str
    cpu_percent: float
    queue_depth: int
    can_accept_work: bool


class ErrorResponse(BaseModel):
    """Standard error response."""

    error: str
    detail: Optional[str] = None
    retry_after: Optional[int] = Field(
        None, description="Seconds to wait before retrying (for 429)"
    )
