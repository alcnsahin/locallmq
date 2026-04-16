"""API key authentication middleware.

Simple Bearer token auth — the cloud app sends:
    Authorization: Bearer <LOCALLMQ_API_KEY>
"""

import logging
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from locallmq.config import settings

logger = logging.getLogger("locallmq.auth")

_bearer_scheme = HTTPBearer(auto_error=False)


async def verify_api_key(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> str:
    """Validate the Bearer token against configured API key.

    The web UI (GET /) and health endpoint are excluded from auth.
    """
    # Allow unauthenticated access to monitoring UI and static assets
    path = request.url.path
    if path in ("/", "/api/dashboard", "/v1/health") or path.startswith("/static"):
        return "dashboard"

    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header. Use: Bearer <API_KEY>",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if credentials.credentials != settings.api_key:
        logger.warning(f"Invalid API key attempt from {request.client.host if request.client else 'unknown'}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return credentials.credentials
