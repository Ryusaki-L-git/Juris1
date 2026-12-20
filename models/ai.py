"""
models/ai.py — LED AI provider preference contract.

Defines the AIConfigRequest model used by LED Flutter to optionally express
a provider/model preference to JURIS. Credentials are never carried here.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class AIConfigRequest(BaseModel):
    """
    Optional provider/model preference sent by LED with each request.
    Credentials are never carried here — JURIS resolves provider selection
    server-side using its own credentials.
    """

    provider: Literal["gemini"] = Field(
        default="gemini",
        description="AI provider identifier. Currently only 'gemini' is supported.",
    )
    model: Optional[str] = Field(
        default=None,
        description="Exact Gemini model ID. If omitted, JURIS uses its default model.",
    )
    mode: Literal["managed", "byok"] = Field(
        default="managed",
        description="Billing mode: 'managed' (JURIS credits) or 'byok' (bring-your-own-key).",
    )
