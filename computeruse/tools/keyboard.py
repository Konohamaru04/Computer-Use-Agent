from __future__ import annotations

import time
import sys
from dataclasses import dataclass
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class KeyboardResult:
    ok: bool
    message: str
    execute_ms: int


class _KeyboardGui(Protocol):
    PAUSE: float

    def write(self, message: str, interval: float = 0) -> None: ...

    def press(self, key: str) -> None: ...

    def hotkey(self, *args: str) -> None: ...


def _pyautogui() -> _KeyboardGui:
    import pyautogui

    pyautogui.PAUSE = 0
    return pyautogui  # type: ignore[reportReturnType]


def type_text(text: str, *, allowed: Callable[[], bool] = lambda: True) -> KeyboardResult:
    if sys.platform == "win32":
        return _type_windows(text, allowed=allowed)
    start = time.perf_counter()
    try:
        gui = _pyautogui()
        for character in text:
            if not allowed():
                raise RuntimeError("input interrupted")
            gui.write(character, interval=0)
        return KeyboardResult(True, f"typed {len(text)} characters", int((time.perf_counter() - start) * 1000))
    except Exception as exc:
        return KeyboardResult(False, f"typing stopped: {type(exc).__name__}", int((time.perf_counter() - start) * 1000))


def unicode_units(character: str) -> tuple[int, ...]:
    encoded = character.encode("utf-16-le")
    return tuple(int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2))


def _unicode_loop(text: str, send: Callable[[tuple[int, ...]], None], allowed: Callable[[], bool],
                  modifiers_held: Callable[[], bool], pace: float = 0.01) -> int:
    completed = 0
    for character in text:
        if not allowed() or modifiers_held():
            raise RuntimeError(f"input interrupted after {completed} characters")
        send(unicode_units(character))
        completed += 1
        if pace:
            time.sleep(pace)
    return completed


def _type_windows(text: str, *, allowed: Callable[[], bool]) -> KeyboardResult:
    start = time.perf_counter()
    try:
        import ctypes
        from ctypes import wintypes

        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class KeyboardInput(ctypes.Structure):
            _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class HardwareInput(ctypes.Structure):
            _fields_ = [("msg", wintypes.DWORD), ("param_l", wintypes.WORD), ("param_h", wintypes.WORD)]

        class InputPayload(ctypes.Union):
            _fields_ = [("mouse", MouseInput), ("keyboard", KeyboardInput), ("hardware", HardwareInput)]

        class Input(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("payload", InputPayload)]

        user32 = ctypes.windll.user32
        user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short

        def packet(unit: int, up: bool) -> Input:
            return Input(1, InputPayload(keyboard=KeyboardInput(0, unit, 4 | (2 if up else 0), 0, 0)))

        def send(units: tuple[int, ...]) -> None:
            events = (Input * (2 * len(units)))(*(packet(u, up) for u in units for up in (False, True)))
            sent = user32.SendInput(len(events), events, ctypes.sizeof(Input))
            if sent != len(events):
                # Release a possibly unfinished Unicode down-event. Never retry
                # a partial write: that can duplicate text or submit a command.
                if sent % 2:
                    released = (Input * 1)(packet(units[sent // 2], True))
                    user32.SendInput(1, released, ctypes.sizeof(Input))
                raise RuntimeError("Windows did not accept all input events")

        def modifiers() -> bool:
            return any(user32.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))

        count = _unicode_loop(text, send, allowed, modifiers)
        return KeyboardResult(True, f"typed {count} Unicode characters", int((time.perf_counter() - start) * 1000))
    except Exception as exc:
        return KeyboardResult(False, f"typing stopped: {exc}", int((time.perf_counter() - start) * 1000))


def press(key: str) -> KeyboardResult:
    return _run_keyboard(lambda gui: gui.press(key), f"pressed {key}")


def hotkey(keys: list[str]) -> KeyboardResult:
    return _run_keyboard(lambda gui: gui.hotkey(*keys), f"pressed {'+'.join(keys)}")


def _run_keyboard(operation: Callable[[_KeyboardGui], Any], success_message: str) -> KeyboardResult:
    start = time.perf_counter()
    try:
        operation(_pyautogui())
        return KeyboardResult(True, success_message, int((time.perf_counter() - start) * 1000))
    except Exception as exc:
        return KeyboardResult(False, f"keyboard action failed: {exc}", int((time.perf_counter() - start) * 1000))
