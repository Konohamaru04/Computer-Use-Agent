from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from computeruse.voice import MAX_BYTES, SAMPLE_RATE, transcribe, voice_setup
from computeruse.worker import Worker


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_voice_requires_explicit_setup(self):
        with patch("computeruse.voice.importlib.util.find_spec", return_value=None):
            ready, message = voice_setup()
        self.assertFalse(ready)
        self.assertIn("pip install", message)
        self.assertEqual(MAX_BYTES, SAMPLE_RATE * 30 * 2)
        self.assertEqual(transcribe(b""), "")

    async def test_worker_voice_does_not_run_task(self):
        with patch("computeruse.worker.ensure_runtime_dirs"), patch("computeruse.worker.SessionManager"):
            worker = Worker()
        worker.emit = AsyncMock()
        worker.voice = Mock()
        worker.voice.stream = object()
        worker.voice.finish.side_effect = lambda: (setattr(worker.voice, "stream", None) or b"audio")
        with patch("computeruse.worker.transcribe", return_value="Open Settings"):
            await worker.finish_voice()
            await worker.voice_task
        self.assertIsNone(worker.current_task)
        self.assertTrue(any(call.args[0] == {"type": "voice_text", "text": "Open Settings"} for call in worker.emit.call_args_list))

    async def test_cancel_discards_in_progress_transcription(self):
        with patch("computeruse.worker.ensure_runtime_dirs"), patch("computeruse.worker.SessionManager"):
            worker = Worker()
        worker.emit = AsyncMock()
        worker.voice = Mock()
        worker.voice.stream = object()
        worker.voice.finish.side_effect = lambda: (setattr(worker.voice, "stream", None) or b"audio")
        import threading
        started, release = threading.Event(), threading.Event()
        def transcribe_slow(_):
            started.set()
            release.wait(2)
            return "Do not run this"
        with patch("computeruse.worker.transcribe", side_effect=transcribe_slow):
            await worker.finish_voice()
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                await worker.cancel_voice()
            finally:
                release.set()
            await worker.voice_task
        self.assertFalse(any(call.args[0]["type"] == "voice_text" for call in worker.emit.call_args_list))
        self.assertIsNone(worker.current_task)
