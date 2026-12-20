"""
models/context.py — LED conversation context contract.

Defines the RequestContext model used by LED Flutter to provide optional
conversation context (screen, case, item, history) to JURIS.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class RequestContext(BaseModel):
    """
    Optional structured context attached to a JURIS request.
    JURIS functions with or without context; accuracy improves when provided.
    """

    screen: Optional[str] = Field(
        default=None,
        description="LED screen or page where the request originated.",
    )
    case_id: Optional[str] = Field(
        default=None,
        description="LED case identifier, if the request is case-scoped.",
    )
    item_id: Optional[str] = Field(
        default=None,
        description="LED item identifier, if the request targets a specific item.",
    )
    history_summary: Optional[str] = Field(
        default=None,
        description="Brief summary of prior conversation turns, if available.",
    )
