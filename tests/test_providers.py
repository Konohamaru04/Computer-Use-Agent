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

    async def test_ollama_cloud_omits_unsupported_json_format(self):
        from computeruse.agent.ollama_client import OllamaClient
        from computeruse.schemas.actions import parse_planner_action

        requests = []

        async def handler(request):
            payload = json.loads(request.content)
            requests.append(payload)
            cloud = payload["model"].endswith(":cloud")
            if cloud and "format" in payload:
                return httpx.Response(400, json={"error": "structured outputs not supported"})
            if not cloud and payload.get("format") != "json":
                return httpx.Response(400, json={"error": "local model expected JSON mode"})
            action = '{"action":"press","args":{"key":"tab"}}'
            content = "```json\n" + action + "\n```" if cloud else action
            return httpx.Response(200, text=json.dumps({"message": {"content": content}, "done": True}) + "\n")

        client = OllamaClient(transport=httpx.MockTransport(handler))
        try:
            with tempfile.TemporaryDirectory() as d:
                image = Path(d) / "shot.png"
                image.write_bytes(b"fixture")
                remote = await client.plan_action("deepseek-v4.1-flash:cloud", "Select field", image)
                local = await client.plan_action("llava:7b", "Select field", image)
                self.assertEqual(parse_planner_action(remote.raw).args["key"], "tab")
                self.assertEqual(parse_planner_action(local.raw).args["key"], "tab")
                self.assertNotIn("format", requests[0])
                self.assertIn("images", requests[0]["messages"][1])
                self.assertIn("JSON action", requests[0]["messages"][1]["content"])
                self.assertEqual(requests[1]["format"], "json")
        finally:
            await client.close()

    async def test_cloud_status_error_is_actionable_and_does_not_echo_secrets(self):
        from computeruse.agent.ollama_client import OllamaClient
        from computeruse.agent.provider_errors import PlannerProviderError

        for status, message, expected in [
            (401, "secret-key-here", "ollama signin"),
            (400, "model does not support image input; secret-key-here", "image input"),
            (429, "usage limit exceeded; secret-key-here", "usage or rate limit"),
            (503, "secret-key-here", "unavailable or overloaded"),
        ]:
            client = OllamaClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json={"error": message})))
            try:
                with self.assertRaises(PlannerProviderError) as caught:
                    await client.plan_action("deepseek-v4.1-flash:cloud", "private prompt", None)
                self.assertIn(f"HTTP {status}", str(caught.exception))
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn("secret-key-here", str(caught.exception))
                self.assertNotIn("private prompt", str(caught.exception))
            finally:
                await client.close()

    async def test_compatible_status_and_ollama_stream_error(self):
        from computeruse.agent.ollama_client import OllamaClient
        from computeruse.agent.provider_errors import PlannerProviderError

        client = OpenAICompatibleClient("http://localhost/v1", transport=httpx.MockTransport(
            lambda _: httpx.Response(400, json={"error": {"message": "model does not support vision; token abc"}})))
        try:
            with self.assertRaisesRegex(PlannerProviderError, "HTTP 400.*rejected image input"):
                await client.plan_action("model", "task", None)
        finally:
            await client.close()

        local = OllamaClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, text='{"error":"out of memory; secret"}\n')))
        try:
            with self.assertRaises(PlannerProviderError) as caught:
                await local.plan_action("local-model", "task", None)
            self.assertIn("stream error", str(caught.exception))
            self.assertIn("memory", str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))
        finally:
            await local.close()

    def test_cloud_model_classification(self):
        from computeruse.agent.model_selector import is_cloud_model, rank_models
        self.assertTrue(is_cloud_model("deepseek-v4.1-flash:cloud"))
        self.assertTrue(is_cloud_model("model:123b-cloud"))
        self.assertFalse(is_cloud_model("llava:7b"))
        models = rank_models([{"name": "deepseek-v4.1-flash:cloud"}, {"name": "llama3.2-vision:11b"}])
        self.assertTrue(models[0].vision)
        self.assertEqual(models[0].name, "llama3.2-vision:11b")
        self.assertTrue(models[1].as_dict()["cloud"])
        self.assertTrue(models[1].vision)
