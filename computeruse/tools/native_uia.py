"""Windows semantic control with observation-bound identities.

No COM wrapper is retained between observations or threads. Resolve a fresh
element at the observed point and compare identity immediately before action.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from computeruse.agent.perception import (
    _name, _process_id, _role, _root_window_from_point, _runtime_id, _wrapper_root_handle,
)
from computeruse.schemas.elements import ScreenElement


@dataclass(frozen=True)
class NativeResult:
    status: str  # success, fallback (nothing executed), stale, uncertain
    message: str
    execute_ms: int


def resolve_at_point(desktop: Any, element: ScreenElement, x: int, y: int) -> Any | None:
    """A child label/icon may occupy the center of the observed control."""
    if not element.root_hwnd or not element.runtime_id or not element.process_id:
        return None
    if _root_window_from_point(x, y) != element.root_hwnd:
        return None
    wrapper = desktop.from_point(x, y)
    for _ in range(12):
        if wrapper is None:
            break
        if _runtime_id(wrapper) == element.runtime_id:
            if (_process_id(wrapper) != element.process_id or
                    _wrapper_root_handle(wrapper) != element.root_hwnd or
                    _role(wrapper) != element.role or _name(wrapper) != element.name or
                    not wrapper.is_enabled() or not wrapper.is_visible()):
                return None
            rect = wrapper.rectangle()
            if not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
                return None
            return wrapper
        wrapper = wrapper.parent()
    return None


def _pattern(wrapper: Any, name: str) -> Any | None:
    from pywinauto.uia_defines import NoPatternInterfaceError

    try:
        return getattr(wrapper, name)
    except NoPatternInterfaceError:
        return None


def perform_native(
    element: ScreenElement, x: int, y: int, operation: str,
    *, text: str = "", allowed: Callable[[], bool] = lambda: True,
) -> NativeResult:
    started = time.perf_counter()

    def result(status: str, message: str) -> NativeResult:
        return NativeResult(status, message, int((time.perf_counter() - started) * 1000))

    if sys.platform != "win32":
        return result("fallback", "Native UIA is unavailable on this OS")
    if not element.runtime_id or not element.root_hwnd or not element.process_id:
        # Old/non-UIA observations don't have a native identity. Never write a
        # value through an unverified target, but preserve visual fallback.
        if element.root_hwnd and _root_window_from_point(x, y) != element.root_hwnd:
            return result("stale", "Target is no longer visible at its observed point")
        return result("fallback", "No native element identity")
    ole32 = None
    initialized = False
    dispatched = False
    try:
        import ctypes
        ole32 = ctypes.windll.ole32
        initialized = ole32.CoInitializeEx(None, 0) in (0, 1)
        from pywinauto import Desktop
        wrapper = resolve_at_point(Desktop(backend="uia"), element, x, y)
        if wrapper is None:
            return result("stale", "UIA target changed or is obscured; re-observe")
        if not allowed():
            return result("stale", "Input interrupted before native action")
        if operation == "validate":
            return result("fallback", "Verified current element")
        role = element.role.casefold()
        pattern = None
        method = None
        args: tuple[Any, ...] = ()
        if operation == "set_value":
            if role not in {"edit", "combobox"}:
                return result("stale", "Value assignment requires an Edit or ComboBox")
            # Do not write directly to password controls, even if Value is
            # advertised. Do not read the current value for verification.
            if bool(wrapper.element_info.element.CurrentIsPassword):
                return result("stale", "Direct value assignment to a password field is refused")
            pattern = _pattern(wrapper, "iface_value")
            if pattern is not None and not pattern.CurrentIsReadOnly:
                method, args = pattern.SetValue, (text,)
        elif operation == "click":
            if role == "checkbox":
                pattern = _pattern(wrapper, "iface_toggle")
                if pattern is not None:
                    method = pattern.Toggle
            elif role in {"radiobutton", "tabitem", "listitem", "treeitem"}:
                pattern = _pattern(wrapper, "iface_selection_item")
                if pattern is not None:
                    method = pattern.Select
            elif role in {"button", "hyperlink", "menuitem"}:
                pattern = _pattern(wrapper, "iface_invoke")
                if pattern is not None:
                    method = pattern.Invoke
        if method is None:
            return result("fallback", "Verified target has no suitable native pattern")
        if not allowed() or _root_window_from_point(x, y) != element.root_hwnd:
            return result("stale", "Input interrupted or target obscured before dispatch")
        dispatched = True
        method(*args)
        return result("success", f"Native UIA {operation} dispatched for {element.id}")
    except Exception as error:
        # Never fall through to a click when a COM call may already have acted.
        return result("uncertain" if dispatched else "stale",
                      f"Native UIA {'dispatch outcome uncertain' if dispatched else 'target validation failed'}: {type(error).__name__}")
    finally:
        if initialized and ole32 is not None:
            ole32.CoUninitialize()
