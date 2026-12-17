from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image

from computeruse.agent.history import HistoryStore
from computeruse.agent.instant import is_browser, resolve_local_action
from computeruse.agent.loop import AgentRunner, LoopControl
from computeruse.agent.ollama_client import OllamaClient, PlannerResponse
from computeruse.agent.perception import PerceptionResult, _collect_uia_elements
from computeruse.agent.session import SessionManager
from computeruse.agent.settling import StableAfterChange
from computeruse.schemas.actions import ActionName
from computeruse.schemas.elements import ScreenElement
from computeruse.tools.executor import ToolResult, _find_target_element
from computeruse.tools.screenshot import CapturedFrame, create_planner_screenshot


def frame(color="white"):
    return CapturedFrame(Image.new("RGB", (320, 200), color), -100, 0, 320, 200, 1)


def response(action, **args):
    return PlannerResponse(json.dumps({"action": action, "args": args}), 1, 2)


class RoutingTests(unittest.TestCase):
    def test_strict_local_router(self):
        self.assertEqual(resolve_local_action("Scroll down 4 times").args, {"clicks": -4})
        self.assertEqual(resolve_local_action("Page up").action, ActionName.PRESS)
        self.assertIsNone(resolve_local_action("scroll down and open the file"))
        self.assertIsNone(resolve_local_action("scroll down 99"))
        self.assertIsNone(resolve_local_action("go back"))
        self.assertEqual(resolve_local_action("go back", browser=True).args["keys"], ["alt", "left"])
        self.assertFalse(is_browser((123, "notchrome.exe")))
        self.assertTrue(is_browser((123, "CHROME.EXE")))

    def test_settle_requires_change_and_two_stable_samples(self):
        white = frame().thumbnail()
        blue = frame("blue").thumbnail()
        stability = StableAfterChange(white)
        self.assertFalse(stability.push(white))
        self.assertFalse(stability.push(white))
        self.assertFalse(stability.push(blue))
        self.assertFalse(stability.push(blue))
        self.assertTrue(stability.push(blue))

    def test_ambiguity_requires_explicit_element(self):
        a = ScreenElement("E1", "uia", "Button", "Save", 0, 0, 30, 20, 15, 10)
        b = ScreenElement("E2", "uia", "Button", "Save", 40, 0, 30, 20, 55, 10)
        self.assertIsNone(_find_target_element("Save", [a, b]).element)
        self.assertEqual(_find_target_element("Save", [a]).element, a)

    def test_single_uia_tree_query(self):
        with tempfile.TemporaryDirectory() as d:
            shot = frame().save(Path(d) / "screen.png")
            window = Mock()
            windows = Mock()
            windows.windows.return_value = [window]
            button, edit = Mock(), Mock()
            button.element_info.control_type = "Button"
            edit.element_info.control_type = "Edit"
            window.descendants.return_value = [button, edit]
            desktop = Mock()
            desktop.Desktop.return_value = windows
            with patch("computeruse.agent.perception.import_module", return_value=desktop), \
                 patch("computeruse.agent.perception._wrapper_has_visible_area", return_value=True), \
                 patch("computeruse.agent.perception._wrapper_root_handle", return_value=123), \
                 patch("computeruse.agent.perception._foreground_root_handle", return_value=123), \
                 patch("computeruse.agent.perception._wrapper_to_element", return_value=None):
                _collect_uia_elements(shot)
            window.descendants.assert_called_once_with()

    def test_adaptive_codec_prefers_png_on_flat_ui_and_jpeg_on_noise(self):
        import random
        from computeruse.tools.screenshot import _preferred_extension
        flat = Image.new("RGB", (800, 600), "white")
        noise = Image.frombytes("RGB", flat.size, random.Random(1).randbytes(800 * 600 * 3))
        self.assertEqual(_preferred_extension(flat), ".png")
        self.assertEqual(_preferred_extension(noise), ".jpg")

    def test_jpeg_preserves_ruler_geometry(self):
        with tempfile.TemporaryDirectory() as d:
            shot = frame().save(Path(d) / "screen.png")
            png = create_planner_screenshot(shot, Path(d) / "planner.png")
            jpeg = create_planner_screenshot(shot, Path(d) / "planner.jpg")
            with Image.open(png.path) as a, Image.open(jpeg.path) as b:
                self.assertEqual(a.size, b.size)
                self.assertEqual(b.size, (424, 264))
                self.assertEqual(b.format, "JPEG")
            self.assertEqual(shot.left, -100)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        directory = Path(self.temp.name)
        self.events = []
        self.ollama = Mock()
        self.ollama.plan_action = AsyncMock()
        self.capture = Mock(side_effect=lambda: frame())
        self.perception = Mock(return_value=PerceptionResult([], 1))
        self.execute = Mock(return_value=ToolResult(True, "input sent", 1))
        self.focus = Mock(return_value=(123, "chrome.exe"))
        patches = {
            "SCREENSHOTS_DIR": directory,
            "capture_frame": self.capture,
            "collect_screen_elements": self.perception,
            "execute_action": self.execute,
            "foreground_window": self.focus,
            "_log_step_metrics": Mock(),
        }
        for name, value in patches.items():
            p = patch(f"computeruse.agent.loop.{name}", value)
            p.start()
            self.addCleanup(p.stop)
        self.runner = AgentRunner(ollama=self.ollama, emit=self.events.append,
            sessions=SessionManager(directory / "session.json", HistoryStore(directory / "history.sqlite3")),
            action_delay_ms=0)
        self.runner.metrics.sample_nonblocking = AsyncMock(return_value={})

    async def test_local_route_works_without_model(self):
        result = await self.runner.run_task(task="scroll down", model="")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.step_index, 1)
        self.assertEqual(result.recent_steps[0].timings["planner_calls"], 0)
        self.ollama.plan_action.assert_not_called()
        self.perception.assert_not_called()
        self.execute.assert_called_once()

    async def test_exact_native_label_bypasses_model(self):
        self.perception.return_value = PerceptionResult([
            ScreenElement("E1", "uia", "Button", "Save", 0, 0, 30, 20, 15, 10, (1,), 123, 456)], 1)
        result = await self.runner.run_task(task='click "Save"', model="")
        self.assertEqual(result.status, "done")
        self.ollama.plan_action.assert_not_called()
        self.execute.assert_called_once()

    async def test_text_navigation_and_vision_verification(self):
        self.perception.return_value = PerceptionResult([
            ScreenElement("E1", "uia", "TabItem", "Settings", 0, 0, 30, 20, 15, 10, (1,), 123, 456)], 1)
        self.ollama.plan_action.side_effect = [
            PlannerResponse('{"action":"click_element","args":{"element_id":"E1"},"confidence":0.99}', 0, 1),
            response("done", summary="Verified")]
        result = await self.runner.run_task(task="open Settings tab", model="vision", decision_model="text")
        self.assertEqual(result.status, "done")
        self.assertIsNone(self.ollama.plan_action.call_args_list[0].args[2])
        self.assertEqual(result.recent_steps[0].timings["image_bytes"], 0)
        self.assertIsNotNone(self.ollama.plan_action.call_args_list[1].args[2])

    async def test_provider_rejection_does_not_send_input(self):
        from computeruse.agent.provider_errors import PlannerProviderError
        self.ollama.plan_action.side_effect = PlannerProviderError(
            "Ollama Cloud planner request failed (HTTP 401): Sign in to Ollama.")
        result = await self.runner.run_task(task="Open Settings", model="deepseek-v4.1-flash:cloud")
        self.assertEqual(result.status, "failed")
        self.assertIn("HTTP 401", result.last_observation_summary)
        self.execute.assert_not_called()
        self.ollama.plan_action.assert_awaited_once()

    async def test_reuses_verified_frame(self):
        self.ollama.plan_action.side_effect = [response("press", key="tab"), response("done", summary="Done")]
        result = await self.runner.run_task(task="select field", model="model")
        self.assertEqual(result.status, "done")
        self.assertEqual(self.capture.call_count, 2)
        self.assertTrue(result.recent_steps[1].timings["observation_reused"])
        self.assertEqual(result.recent_steps[1].timings["capture_ms"], 0)

    async def test_dry_run_ends_after_preview(self):
        self.ollama.plan_action.return_value = response("press", key="tab")
        result = await self.runner.run_task(task="select field", model="model", dry_run=True)
        self.assertEqual(result.status, "done")
        self.assertIn("No input was sent", result.last_observation_summary)
        self.assertTrue(self.execute.call_args.kwargs["dry_run"])
        self.assertEqual(self.capture.call_count, 1)

    async def test_stop_cancels_inference(self):
        entered = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow(*args, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()
        self.ollama.plan_action.side_effect = slow
        control = LoopControl()
        task = asyncio.create_task(self.runner.run_task(task="open settings", model="model", control=control))
        await asyncio.wait_for(entered.wait(), 2)
        control.stop()
        result = await asyncio.wait_for(task, 1)
        self.assertEqual(result.status, "cancelled")
        self.assertTrue(cancelled.is_set())
        self.execute.assert_not_called()

    async def test_pause_cancels_and_discards_old_plan(self):
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        calls = 0

        async def plan(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    cancelled.set()
            return response("done", summary="fresh plan")
        self.ollama.plan_action.side_effect = plan
        control = LoopControl()
        task = asyncio.create_task(self.runner.run_task(task="inspect screen", model="model", control=control))
        await asyncio.wait_for(entered.wait(), 2)
        control.pause()
        await asyncio.wait_for(cancelled.wait(), 1)
        control.resume()
        result = await asyncio.wait_for(task, 2)
        self.assertEqual(result.status, "done")
        self.assertEqual(calls, 2)
        self.assertEqual(self.capture.call_count, 2)
        self.execute.assert_not_called()

    async def test_focus_change_does_not_send_input(self):
        async def plan(*args, **kwargs):
            self.focus.return_value = (456, "other.exe")
            return response("press", key="tab")
        self.ollama.plan_action.side_effect = plan
        result = await self.runner.run_task(task="select field", model="model", max_steps=1)
        self.assertEqual(result.status, "failed")
        self.execute.assert_not_called()
        self.assertIn("Foreground window changed", result.recent_steps[0].result)

    async def test_retry_bad_json(self):
        self.ollama.plan_action.side_effect = [PlannerResponse("bad", 1, 1), response("done", summary="done")]
        result = await self.runner.run_task(task="inspect screen", model="model")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.recent_steps[0].timings["planner_calls"], 2)

    async def test_loop_stops_repeating_identical_input(self):
        self.ollama.plan_action.return_value = response("press", key="tab")
        result = await self.runner.run_task(task="select field", model="model", max_steps=10)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.execute.call_count, 3)
        self.assertIn("without visible progress", result.last_observation_summary)


class OllamaStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_truncated_stream_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            shot = frame().save(Path(d) / "screen.png")
            client = OllamaClient()
            await client.close()
            client._client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, text='{"message":{"content":"{}"}}\n')))
            try:
                with self.assertRaisesRegex(RuntimeError, "final stream message"):
                    await client.plan_action("model", "test", shot.path)
            finally:
                await client.close()
