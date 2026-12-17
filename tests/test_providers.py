from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from computeruse.agent.instant import resolve_semantic_action
from computeruse.agent.providers import OpenAICompatibleClient, create_planner
from computeruse.schemas.elements import ScreenElement


def element(name="Save", id="E1", source="uia"):
    return ScreenElement(id, source, "Button", name, 0, 0, 30, 20, 15, 10, (1, 2), 123, 456)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_remote_requires_consent_and_https(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleClient("https://example.com/v1")
        with self.assertRaises(ValueError):
            OpenAICompatibleClient("http://example.com/v1", allow_remote=True)
        with self.assertRaises(ValueError):
            OpenAICompatibleClient("http://user:password@localhost/v1")
        with patch.dict("os.environ", {"COMPUTERUSE_OPENAI_BASE_URL": "https://example.com/v1", "COMPUTERUSE_ALLOW_REMOTE": "0"}):
            with self.assertRaises(ValueError):
                create_planner("openai-compatible")

    async def test_sse_text_and_image(self):
        requests = []
        async def handler(request):
            payload = json.loads(request.content)
            requests.append(payload)
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"{}"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        client = OpenAICompatibleClient("http://localhost:1234/v1", transport=httpx.MockTransport(handler))
        try:
            self.assertEqual((await client.plan_action("text", "task", None)).raw, "{}")
            self.assertEqual(requests[0]["messages"][1]["content"], "task")
            with tempfile.TemporaryDirectory() as directory:
                shot = Path(directory) / "a.jpg"
                shot.write_bytes(b"image")
                await client.plan_action("vision", "task", shot)
                self.assertTrue(requests[1]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        finally:
            await client.close()

    async def test_truncated_stream_fails(self):
        client = OpenAICompatibleClient("http://localhost/v1", transport=httpx.MockTransport(
            lambda _: httpx.Response(200, text='data: {"choices":[{"delta":{"content":"{}"}}]}\n')))
        try:
            with self.assertRaises(RuntimeError):
                await client.plan_action("model", "task", None)
        finally:
            await client.close()

    def test_semantic_exact_only(self):
        self.assertEqual(resolve_semantic_action('click "Save"', [element()]).args, {"element_id": "E1"})
        self.assertIsNone(resolve_semantic_action('click "Save"', [element(), element(id="E2")]))
        self.assertIsNone(resolve_semantic_action('click "Save"', [element(source="ocr")]))
        self.assertIsNone(resolve_semantic_action('click "Save" then close', [element()]))
