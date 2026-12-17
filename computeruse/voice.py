"""Explicit, bounded, offline microphone capture. No audio is written to disk."""
from __future__ import annotations

import importlib.util
from functools import lru_cache
import os
from pathlib import Path
from typing import Any

SAMPLE_RATE = 16000
MAX_SECONDS = 30
MAX_BYTES = SAMPLE_RATE * MAX_SECONDS * 2


def voice_setup() -> tuple[bool, str]:
    if not all(importlib.util.find_spec(name) is not None for name in ("sounddevice", "numpy", "faster_whisper")):
        return False, 'Install optional voice dependencies: pip install -e ".[voice]"'
    model = os.environ.get("COMPUTERUSE_WHISPER_MODEL", "")
    if not model or not (Path(model) / "model.bin").is_file():
        return False, "Set COMPUTERUSE_WHISPER_MODEL to a downloaded local faster-whisper model directory."
    return True, "Offline voice ready. Microphone availability is checked when recording starts."


class VoiceRecorder:
    def __init__(self) -> None:
        self.stream: Any = None
        self.buffer = bytearray()

    def start(self) -> None:
        ready, message = voice_setup()
        if not ready:
            raise RuntimeError(message)
        import sounddevice as sd
        self.buffer.clear()

        def capture(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            remaining = MAX_BYTES - len(self.buffer)
            self.buffer.extend(bytes(indata)[:remaining])
            if len(self.buffer) >= MAX_BYTES:
                raise sd.CallbackStop()

        stream = sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=capture)
        try:
            stream.start()
            self.stream = stream
        except Exception:
            stream.close()
            raise

    def finish(self) -> bytes:
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        audio = bytes(self.buffer)
        self.buffer.clear()
        return audio

    def cancel(self) -> None:
        self.finish()


@lru_cache(maxsize=1)
def _local_model(path: str) -> Any:
    from faster_whisper import WhisperModel
    return WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)


def transcribe(audio: bytes) -> str:
    if len(audio) < SAMPLE_RATE // 2:
        return ""
    import numpy as np
    # A local directory is required; local_files_only prevents implicit downloads.
    model = _local_model(os.environ["COMPUTERUSE_WHISPER_MODEL"])
    samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
    segments, _info = model.transcribe(samples, vad_filter=True, beam_size=1)
    return " ".join(segment.text.strip() for segment in segments).strip()
