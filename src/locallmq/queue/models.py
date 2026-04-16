"""Job model and SQLite persistence layer.

Uses aiosqlite for non-blocking database operations.
Jobs are the core unit of work flowing through the queue.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from time import time
from typing import Any

import aiosqlite


class JobStatus(str, Enum):
    """Lifecycle states for a queue job."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Job:
    """Represents a single inference job."""

    __slots__ = (
        "id",
        "status",
        "model",
        "stream",
        "request_body",
        "response_body",
        "error",
        "created_at",
        "started_at",
        "completed_at",
        "tokens_in",
        "tokens_out",
    )

    def __init__(
        self,
        model: str,
        request_body: dict[str, Any],
        stream: bool = False,
        job_id: str | None = None,
    ) -> None:
        self.id: str = job_id or uuid.uuid4().hex[:12]
        self.status: JobStatus = JobStatus.PENDING
        self.model: str = model
        self.stream: bool = stream
        self.request_body: dict[str, Any] = request_body
        self.response_body: dict[str, Any] | None = None
        self.error: str | None = None
        self.created_at: float = time()
        self.started_at: float | None = None
        self.completed_at: float | None = None
        self.tokens_in: int | None = None
        self.tokens_out: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize job for API responses."""
        return {
            "id": self.id,
            "status": self.status.value,
            "model": self.model,
            "stream": self.stream,
            "error": self.error,
            "created_at": datetime.fromtimestamp(
                self.created_at, tz=timezone.utc
            ).isoformat(),
            "started_at": (
                datetime.fromtimestamp(self.started_at, tz=timezone.utc).isoformat()
                if self.started_at
                else None
            ),
            "completed_at": (
                datetime.fromtimestamp(self.completed_at, tz=timezone.utc).isoformat()
                if self.completed_at
                else None
            ),
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "duration_seconds": (
                round(self.completed_at - self.started_at, 2)
                if self.completed_at and self.started_at
                else None
            ),
        }


# ---------------------------------------------------------------------------
# SQLite persistence
# ---------------------------------------------------------------------------

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    model TEXT NOT NULL,
    stream INTEGER NOT NULL DEFAULT 0,
    request_body TEXT NOT NULL,
    response_body TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    completed_at REAL,
    tokens_in INTEGER,
    tokens_out INTEGER
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
"""


class JobStore:
    """Async SQLite-backed job persistence."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        """Open connection and create tables."""
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(CREATE_TABLE_SQL)
        await self._db.commit()

    async def close(self) -> None:
        """Close the database connection."""
        if self._db:
            await self._db.close()

    async def save_job(self, job: Job) -> None:
        """Insert or update a job."""
        assert self._db is not None
        await self._db.execute(
            """
            INSERT INTO jobs (id, status, model, stream, request_body, response_body,
                              error, created_at, started_at, completed_at,
                              tokens_in, tokens_out)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,
                response_body=excluded.response_body,
                error=excluded.error,
                started_at=excluded.started_at,
                completed_at=excluded.completed_at,
                tokens_in=excluded.tokens_in,
                tokens_out=excluded.tokens_out
            """,
            (
                job.id,
                job.status.value,
                job.model,
                int(job.stream),
                json.dumps(job.request_body),
                json.dumps(job.response_body) if job.response_body else None,
                job.error,
                job.created_at,
                job.started_at,
                job.completed_at,
                job.tokens_in,
                job.tokens_out,
            ),
        )
        await self._db.commit()

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Fetch a single job by ID."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT * FROM jobs WHERE id = ?", (job_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return dict(row)
        return None

    async def get_recent_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch most recent jobs."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def get_stats(self) -> dict[str, int]:
        """Get counts by status."""
        assert self._db is not None
        stats: dict[str, int] = {
            "pending": 0,
            "processing": 0,
            "completed": 0,
            "failed": 0,
            "cancelled": 0,
            "total": 0,
        }
        async with self._db.execute(
            "SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status"
        ) as cursor:
            async for row in cursor:
                status_val = row["status"]
                count = row["cnt"]
                if status_val in stats:
                    stats[status_val] = count
                stats["total"] += count
        return stats

    async def cleanup_old_jobs(self, max_age_hours: int = 24) -> int:
        """Delete completed/failed jobs older than max_age_hours."""
        assert self._db is not None
        cutoff = time() - (max_age_hours * 3600)
        cursor = await self._db.execute(
            """
            DELETE FROM jobs
            WHERE status IN ('completed', 'failed', 'cancelled')
            AND created_at < ?
            """,
            (cutoff,),
        )
        await self._db.commit()
        return cursor.rowcount
