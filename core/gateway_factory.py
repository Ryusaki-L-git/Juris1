"""Gateway factory for creating and caching provider gateways."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_gateway_cache: dict[str, object] = {}

__all__ = ["get_gateway", "reset_gateway_cache"]


def get_gateway(provider: str = "gemini", *, model: str | None = None, **kwargs):
    """Return a cached provider gateway instance."""
    if provider != "gemini":
        raise ValueError(f"Unsupported provider: {provider}")

    if provider in _gateway_cache:
        return _gateway_cache[provider]

    from gateway.gemini_gateway import GeminiGateway

    from core.config import settings

    api_key = kwargs.get("api_key", settings.gemini_api_key)
    gateway = GeminiGateway(
        api_key=api_key,
        model=model or settings.gemini_model,
        timeout_seconds=settings.model_timeout,
    )
    logger.info("Created gateway for provider %s", provider)
    _gateway_cache[provider] = gateway
    return gateway


def reset_gateway_cache() -> None:
    """Clear the gateway cache."""
    _gateway_cache.clear()
