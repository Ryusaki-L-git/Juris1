"""Gemini gateway for token-aware generative AI calls.

Wraps the Google Generative AI (Gemini) generateContent API and extracts
complete usage metadata, including cached content tokens, tool-use prompt
tokens, and thinking tokens, without double-counting cached tokens.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("ecourts_gateway")

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

_PROVIDER_FIELDS = ("modelVersion", "responseModality", "serviceTier", "promptFeedback")


class GeminiGatewayError(Exception):
    """Raised when the Gemini gateway cannot complete a request."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class GeminiGateway:
    api_key: str
    model: str
    base_url: str = GEMINI_BASE_URL
    timeout_seconds: int = 60

    def generate(
        self,
        *,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_config: dict[str, Any] | None = None,
        system_instruction: dict[str, Any] | None = None,
        generation_config: dict[str, Any] | None = None,
        safety_settings: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Call Gemini generateContent and return candidates plus raw metadata."""
        url = "{0}/models/{1}:generateContent".format(
            self.base_url.rstrip("/"), self.model
        )
        payload: dict[str, Any] = {"contents": contents}
        if system_instruction is not None:
            payload["systemInstruction"] = system_instruction
        if tools is not None:
            payload["tools"] = _convert_tools(tools)
        if tool_config is not None:
            payload["toolConfig"] = tool_config
        if generation_config is not None:
            payload["generationConfig"] = generation_config
        if safety_settings is not None:
            payload["safetySettings"] = safety_settings

        headers = {"Content-Type": "application/json"}
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(
                    url, params={"key": self.api_key}, json=payload, headers=headers
                )
        except httpx.TimeoutException as exc:
            raise GeminiGatewayError(504, "The Gemini API timed out.") from exc
        except httpx.RequestError as exc:
            raise GeminiGatewayError(502, "The Gemini API is unavailable.") from exc

        if response.status_code != 200:
            _raise_gemini_http_error(response.status_code)

        try:
            data = response.json()
        except (ValueError, TypeError) as exc:
            raise GeminiGatewayError(
                502, "The Gemini API returned malformed JSON."
            ) from exc
        if not isinstance(data, dict):
            raise GeminiGatewayError(502, "The Gemini API returned an unexpected response.")

        usage = extract_usage_metadata(data.get("usageMetadata"))

        raw_metadata: dict[str, Any] = {"usage": usage}
        for field in _PROVIDER_FIELDS:
            if field in data:
                raw_metadata[field] = data[field]

        return {
            "candidates": data.get("candidates", []),
            "raw_metadata": raw_metadata,
            "model": self.model,
        }

    def convert_tools(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert tool definitions to Gemini function declarations."""
        return _convert_tools(tools)


def extract_usage_metadata(usage_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Extract and validate all token categories from Gemini usageMetadata.

    Google API semantics: cachedContentTokenCount is a subset of promptTokenCount
    (never additive); thoughtsTokenCount is separate from candidatesTokenCount;
    totalTokenCount is a cross-check only and is never used for billing.
    """
    if not isinstance(usage_metadata, dict):
        logger.warning("Gemini usageMetadata is missing or not an object.")
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "cached_tokens": 0,
            "tool_use_prompt_tokens": 0,
            "total_tokens": 0,
            "usage_reported": False,
        }

    prompt_tokens = _coerce_int(usage_metadata.get("promptTokenCount"))
    candidates_tokens = _coerce_int(usage_metadata.get("candidatesTokenCount"))
    cached_tokens = _coerce_int(usage_metadata.get("cachedContentTokenCount"), 0)
    thoughts_tokens = _coerce_int(usage_metadata.get("thoughtsTokenCount"), 0)
    tool_use_prompt_tokens = _coerce_int(
        usage_metadata.get("toolUsePromptTokenCount"), 0
    )
    total_tokens = _coerce_int(usage_metadata.get("totalTokenCount"), 0)

    prompt_present = "promptTokenCount" in usage_metadata
    candidates_present = "candidatesTokenCount" in usage_metadata

    usage_reported = prompt_present and candidates_present

    if cached_tokens < 0 or cached_tokens > prompt_tokens:
        logger.warning(
            "Gemini cachedContentTokenCount %s is outside [0, promptTokenCount %s]; "
            "usage metadata is invalid.",
            cached_tokens,
            prompt_tokens,
        )
        usage_reported = False

    input_tokens = max(prompt_tokens - cached_tokens, 0)

    return {
        "input_tokens": input_tokens,
        "output_tokens": candidates_tokens,
        "thinking_tokens": thoughts_tokens,
        "cached_tokens": cached_tokens,
        "tool_use_prompt_tokens": tool_use_prompt_tokens,
        "total_tokens": total_tokens,
        "usage_reported": usage_reported,
    }


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if "functionDeclarations" in tool:
            converted.append(tool)
            continue
        function = tool.get("function") or tool
        if not isinstance(function, dict):
            continue
        name = function.get("name") or function.get("function_name")
        if not name:
            continue
        converted.append(
            {
                "functionDeclarations": [
                    {
                        "name": str(name),
                        "description": function.get("description", ""),
                        "parameters": function.get(
                            "parameters", {"type": "object", "properties": {}}
                        ),
                    }
                ]
            }
        )
    return converted


def _raise_gemini_http_error(status_code: int) -> None:
    if status_code == 400:
        raise GeminiGatewayError(400, "The Gemini API rejected this request.")
    if status_code in (401, 403):
        logger.error("Gemini API rejected server authentication.")
        raise GeminiGatewayError(
            403, "The Gemini API rejected its configured credentials."
        )
    if status_code == 404:
        raise GeminiGatewayError(404, "The Gemini model was not found.")
    if status_code == 429:
        raise GeminiGatewayError(429, "The Gemini API rate limit was reached.")
    if status_code >= 500:
        logger.warning("Gemini API returned a server error.")
        raise GeminiGatewayError(502, "The Gemini API is unavailable.")
    raise GeminiGatewayError(502, "The Gemini API could not complete the request.")
