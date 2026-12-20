"""Authentication dependencies for the JURIS billing API.

Verifies Firebase ID tokens presented by JURIS clients. This dependency never
issues tokens; it only attests that a bearer token is a valid, unexpired,
non-revoked Firebase ID token and extracts the trusted uid.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from core.identity import RequestIdentity
from fastapi import HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger("juris_api")

security = HTTPBearer(auto_error=False)

__all__ = ["get_request_identity", "JurisUser", "security"]


@dataclass(frozen=True)
class JurisUser:
    """A user authenticated via a Firebase ID token."""

    user_id: str
    email: Optional[str] = None
    email_verified: bool = False


async def get_request_identity(
    credentials: HTTPAuthorizationCredentials | None = Security(security),
) -> RequestIdentity:
    """Verify the bearer Firebase ID token and return the resolved request identity.

    Raises 401 for missing, malformed, expired, or revoked tokens.
    """
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Imported inside the function so tests can patch firebase_admin.auth.
    from firebase_admin import auth as firebase_auth

    try:
        decoded = firebase_auth.verify_id_token(
            credentials.credentials, check_revoked=True
        )
    except Exception as exc:  # noqa: BLE001 - any token failure is 401
        logger.warning("JURIS ID token verification failed: %r", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid JURIS session token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    uid = decoded.get("uid")
    if not uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing user id",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return RequestIdentity(
        user=JurisUser(
            user_id=str(uid),
            email=decoded.get("email"),
            email_verified=bool(decoded.get("email_verified", False)),
        ),
        session_id="",
        request_id="",
        source="firebase",
    )
