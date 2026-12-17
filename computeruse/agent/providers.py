"""Provider-neutral planner transport; local Ollama remains the default."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from computeruse.agent.model_selector import ModelInfo, rank_models
from computeruse.agent.ollama_client import OllamaClient, PlannerResponse, PlannerStreamCallback, encode_png_base64, _maybe_await, _display_reasoning
from computeruse.agent.prompts import PLANNER_SYSTEM_PROMPT
from computeruse.agent.provider_errors import check_provider_status, provider_error


class PlannerClient(Protocol):
    async def list_models(self) -> list[ModelInfo]: ...
    async def close(self) -> None: ...
    async def plan_action(self, model: str, user_prompt: str, screenshot_path: Path | None,
                          repair_context: str | None = None,
                          stream_callback: PlannerStreamCallback | None = None,
                          system_prompt: str = PLANNER_SYSTEM_PROMPT) -> PlannerResponse: ...


class OpenAICompatibleClient:
    def __init__(self, base_url: str, api_key: str = "", *, allow_remote: bool = False,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        parsed = urlsplit(base_url)
        loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Invalid OpenAI-compatible base URL.")
        if parsed.scheme not in {"http", "https"} or (not loopback and (parsed.scheme != "https" or not allow_remote)):
            raise ValueError("Remote providers require HTTPS and COMPUTERUSE_ALLOW_REMOTE=1; screenshots and UI labels may leave your computer.")
        self.base_url = base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(headers=headers, timeout=180, trust_env=False,
                                         follow_redirects=False, transport=transport)

    async def close(self) -> None:
        await self._client.aclose()

    async def list_models(self) -> list[ModelInfo]:
        response = await self._client.get(f"{self.base_url}/models", timeout=5)
        await check_provider_status(response, "OpenAI-compatible", "model listing")
        return rank_models([{"name": model["id"]} for model in response.json().get("data", [])
                            if isinstance(model, dict) and isinstance(model.get("id"), str)])

    async def plan_action(self, model: str, user_prompt: str, screenshot_path: Path | None,
                          repair_context: str | None = None,
                          stream_callback: PlannerStreamCallback | None = None,
                          system_prompt: str = PLANNER_SYSTEM_PROMPT) -> PlannerResponse:
        started = time.perf_counter()
        content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt +
            (f"\nReturn corrected JSON only.\n{repair_context}" if repair_context else "")}]
        if screenshot_path is not None:
            image = await asyncio.to_thread(encode_png_base64, screenshot_path)
            mime = "image/jpeg" if screenshot_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image}"}})
        encode_ms = int((time.perf_counter() - started) * 1000)
        request_started = time.perf_counter()
        payload = {"model": model, "stream": True, "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content if screenshot_path is not None else content[0]["text"]},
        ]}
        parts: list[str] = []
        finished = False
        last_emit = 0.0
        async with self._client.stream("POST", f"{self.base_url}/chat/completions", json=payload) as response:
            await check_provider_status(response, "OpenAI-compatible", "planner request")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    finished = True
                    break
                item = json.loads(data)
                if item.get("error"):
                    raise provider_error("OpenAI-compatible", "planner request", None, item)
                choices = item.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                finish = choice.get("finish_reason")
                if finish not in (None, "stop"):
                    raise RuntimeError("Planner response did not finish normally.")
                delta = choice.get("delta", {}).get("content") or ""
                if isinstance(delta, str) and delta:
                    parts.append(delta)
                    now = time.perf_counter()
                    if stream_callback and now - last_emit >= 0.075:
                        raw = "".join(parts)
                        await _maybe_await(stream_callback({"delta": delta, "raw": raw, "text": _display_reasoning(raw), "done": False}))
                        last_emit = now
                if finish == "stop":
                    finished = True
        if not finished:
            raise RuntimeError("Provider stream ended before completion.")
        raw = "".join(parts)
        if stream_callback:
            await _maybe_await(stream_callback({"delta": "", "raw": raw, "text": _display_reasoning(raw), "done": True}))
        return PlannerResponse(raw, encode_ms, int((time.perf_counter() - request_started) * 1000))


def create_planner(provider: str = "ollama") -> PlannerClient:
    if provider == "ollama":
        return OllamaClient()
    if provider == "openai-compatible":
        return OpenAICompatibleClient(
            os.environ.get("COMPUTERUSE_OPENAI_BASE_URL", "http://127.0.0.1:1234/v1"),
            os.environ.get("COMPUTERUSE_OPENAI_API_KEY", ""),
            allow_remote=os.environ.get("COMPUTERUSE_ALLOW_REMOTE") == "1",
        )
    raise ValueError("Unknown planner provider.")
