from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WindowInfo:
    title: str
    active: bool = False


def list_windows() -> list[WindowInfo]:
    try:
        import pywinctl
    except Exception:
        return []

    windows: list[WindowInfo] = []
    for window in pywinctl.getAllWindows():
        title = getattr(window, "title", "") or ""
        if title.strip():
            windows.append(WindowInfo(title=title, active=bool(getattr(window, "isActive", False))))
    return windows


def foreground_window() -> tuple[int, str] | None:
    """Return the real foreground HWND and executable; never infer from title."""
    try:
        import ctypes
        from ctypes import wintypes

        import psutil

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(hwnd), psutil.Process(pid.value).name()
    except Exception:
        return None



def emergency_stop_pressed() -> bool:
    """Poll only the dedicated Ctrl+Alt+F12 emergency chord while an agent runs."""
    try:
        import ctypes
        key_state = ctypes.windll.user32.GetAsyncKeyState
        key_state.argtypes = [ctypes.c_int]
        key_state.restype = ctypes.c_short
        return all(key_state(key) & 0x8000 for key in (0x11, 0x12, 0x7B))
    except Exception:
        return False


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Visible window bounds in physical desktop pixels (left, top, right, bottom)."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return None
        rect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return None


def cursor_position() -> tuple[int, int] | None:
    try:
        import ctypes
        from ctypes import wintypes
        point = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return point.x, point.y
    except Exception:
        pass
    return None
