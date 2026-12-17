"""Actionable provider errors without exposing tokens, prompts or server bodies."""
from __future__ import annotations

import json
from typing import Any

import httpx


class PlannerProviderError(RuntimeError):
    """A provider rejected the request or returned an error during streaming."""


def _error_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    if isinstance(error, str):
        return error.casefold()
    if isinstance(error, dict):
        return " ".join(str(error.get(key, "")) for key in ("message", "type", "code")).casefold()
    return ""


def provider_error(provider: str, operation: str, status: int | None, data: Any = None) -> PlannerProviderError:
    detail = _error_text(data)
    cloud = "cloud" in provider.casefold()
    ollama = "ollama" in provider.casefold()
    if status == 401:
        hint = ("Sign in to Ollama with 'ollama signin', then retry." if ollama
                else "Check the configured API key.")
    elif status == 402:
        hint = "Check the provider's account usage allowance or billing."
    elif status == 403:
        hint = "Check account permissions and whether cloud access is enabled."
    elif status == 429:
        hint = "Provider usage or rate limit reached. Wait before retrying or check your account."
    elif status == 413:
        hint = "The provider rejected the request size. Try a smaller display resolution."
    elif ("format" in detail or "structured output" in detail or "json mode" in detail or "json schema" in detail) and any(
        word in detail for word in ("unsupported", "not support", "invalid", "not allowed", "not available")
    ):
        hint = "The model or endpoint rejected JSON output mode. Use a supported model or an Ollama :cloud tag for cloud inference."
    elif any(word in detail for word in ("image", "vision", "multimodal")) and any(
        word in detail for word in ("unsupported", "not support", "not capable", "invalid", "cannot")
    ):
        hint = "The provider rejected image input. Check that the selected model supports vision and accepts screenshots."
    elif any(word in detail for word in ("out of memory", "requires more system memory", "insufficient memory", "cuda error", "vram")):
        hint = "The model could not run with available memory. Choose a smaller local model or free RAM/VRAM."
    elif any(word in detail for word in ("context length", "context window", "context limit", "too many tokens")):
        hint = "The request exceeds the model context limit. Choose a model with a larger context window."
    elif status == 404:
        hint = ("Check 'ollama list' and the exact model tag. Pull the model if missing; also verify OLLAMA_BASE_URL."
                if ollama else "Check the exact model ID and the provider's API base URL.")
    elif status in (400, 422):
        hint = "The provider rejected the request. Check model vision support, provider compatibility and service logs."
    elif status in (502, 503, 504):
        hint = "The upstream service is unavailable or overloaded. Retry later; check Ollama Cloud connectivity." if cloud else "The provider is unavailable or overloaded. Retry later and check service logs."
    elif status and status >= 500:
        hint = "The provider failed during inference. Check its service logs and model availability."
    else:
        hint = "Check model availability and provider logs."
    code = f"HTTP {status}" if status is not None else "stream error"
    return PlannerProviderError(f"{provider} {operation} failed ({code}): {hint}")


async def check_provider_status(response: httpx.Response, provider: str, operation: str) -> None:
    if response.is_success:
        return
    data: Any = None
    try:
        # Error bodies may include credentials, echoed prompts or screenshot data.
        # Read at most 16 KiB for fixed-message classification, never display it.
        if response.is_stream_consumed:
            body = response.content[:16384]
        else:
            buffer = bytearray()
            async for chunk in response.aiter_bytes():
                buffer.extend(chunk[:16384 - len(buffer)])
                if len(buffer) >= 16384:
                    break
            body = bytes(buffer)
        data = json.loads(body)
    except (ValueError, httpx.HTTPError):
        pass
    raise provider_error(provider, operation, response.status_code, data)


def describe_http_error(error: httpx.HTTPError) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return str(provider_error("Planner provider", "request", error.response.status_code))
    if isinstance(error, httpx.TimeoutException):
        return "Planner request timed out. Check model load time and provider availability."
    if isinstance(error, httpx.ConnectError):
        return "Could not connect to the planner. Check that Ollama or the configured provider is running and reachable."
    return f"Planner connection failed ({type(error).__name__}). Check the provider connection."
