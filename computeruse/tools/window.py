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
