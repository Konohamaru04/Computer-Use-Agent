from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from computeruse.agent.loop import LoopControl, StopRequested
from computeruse.schemas.actions import PlannerAction
from computeruse.schemas.elements import ScreenElement
from computeruse.tools import native_uia
from computeruse.tools.executor import execute_action
from computeruse.tools.keyboard import _unicode_loop, unicode_units


def element():
    return ScreenElement("E1", "uia", "Button", "Save", 0, 0, 100, 50, 40, 20,
                         runtime_id=(42, 1), root_hwnd=100, process_id=12)


class NativeTests(unittest.TestCase):
    def test_relocates_matching_runtime_id_and_rejects_stale_target(self):
        control = Mock()
        control.rectangle.return_value = SimpleNamespace(left=0, top=0, right=100, bottom=50)
        control.is_enabled.return_value = True
        control.is_visible.return_value = True
        desktop = Mock()
        desktop.from_point.return_value = control
        with patch.object(native_uia, "_root_window_from_point", return_value=100), \
             patch.object(native_uia, "_runtime_id", return_value=(42, 1)), \
             patch.object(native_uia, "_process_id", return_value=12), \
             patch.object(native_uia, "_wrapper_root_handle", return_value=100), \
             patch.object(native_uia, "_role", return_value="Button"), \
             patch.object(native_uia, "_name", return_value="Save"):
            self.assertIs(native_uia.resolve_at_point(desktop, element(), 40, 20), control)
            control.is_enabled.return_value = False
            self.assertIsNone(native_uia.resolve_at_point(desktop, element(), 40, 20))

    def test_native_success_never_clicks_again(self):
        with patch("computeruse.tools.executor.native_uia.perform_native",
                   return_value=native_uia.NativeResult("success", "invoked", 1)), \
             patch("computeruse.tools.executor.mouse.click") as click:
            result = execute_action(PlannerAction(action="click_element", args={"element_id":"E1"}), elements=[element()])
            self.assertTrue(result.ok)
            click.assert_not_called()

    def test_native_uncertain_never_falls_through(self):
        for status in ("stale", "uncertain"):
            with patch("computeruse.tools.executor.native_uia.perform_native",
                       return_value=native_uia.NativeResult(status, "failed", 1)), \
                 patch("computeruse.tools.executor.mouse.click") as click:
                result = execute_action(PlannerAction(action="click_target", args={"query":"Save"}), elements=[element()])
                self.assertFalse(result.ok)
                self.assertEqual(result.recoverable, status == "stale")
                click.assert_not_called()

    def test_locked_window_refuses_wrong_pointer(self):
        with patch("computeruse.tools.executor._root_window_from_point", return_value=200), \
             patch("computeruse.tools.executor.mouse.click") as click:
            result = execute_action(PlannerAction(action="click", args={"x":5,"y":5}), target_hwnd=100)
            self.assertFalse(result.ok)
            click.assert_not_called()

    def test_unicode_utf16_and_interruption(self):
        self.assertEqual(unicode_units("अ"), (0x905,))
        self.assertEqual(unicode_units("😀"), (0xD83D, 0xDE00))
        sent = []
        with self.assertRaisesRegex(RuntimeError, "after 1 characters"):
            _unicode_loop("अ😀", sent.append, lambda: not sent, lambda: False, pace=0)
        self.assertEqual(sent, [(0x905,)])


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_approval_is_bound_to_request_id(self):
        control = LoopControl()
        events = []
        task = asyncio.create_task(control.request_approval(events.append, {"action":"press"}))
        await asyncio.sleep(0)
        self.assertFalse(control.respond("stale", True))
        self.assertTrue(control.respond(events[0]["approval_id"], True))
        self.assertTrue(await task)
        self.assertIsNone(control.approval)
        self.assertEqual(events[-1]["type"], "approval_resolved")

    async def test_stop_interrupts_approval(self):
        control = LoopControl()
        events = []
        task = asyncio.create_task(control.request_approval(events.append, {"action":"press"}))
        await asyncio.sleep(0)
        control.stop()
        with self.assertRaises(StopRequested):
            await task
        self.assertIsNone(control.approval)
