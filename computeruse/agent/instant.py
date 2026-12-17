"""Conservative, whole-request shortcuts; anything ambiguous uses the planner."""
from __future__ import annotations

import re

from computeruse.schemas.actions import ActionName, PlannerAction

_BROWSER_KEYS = {
    "new tab": ["ctrl", "t"],
    "open a new tab": ["ctrl", "t"],
    "go back": ["alt", "left"],
    "go forward": ["alt", "right"],
    "reload page": ["ctrl", "r"],
    "refresh page": ["ctrl", "r"],
    "open find bar": ["ctrl", "f"],
}
_BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}


def resolve_local_action(task: str, *, browser: bool = False) -> PlannerAction | None:
    phrase = " ".join(task.strip().casefold().split()).removesuffix(".")
    match = re.fullmatch(r"scroll (up|down)(?: (\d{1,2})(?: (?:notches|times))?)?", phrase)
    if match:
        count = int(match[2] or 3)
        if 1 <= count <= 20:
            return PlannerAction(action=ActionName.SCROLL, args={"clicks": count if match[1] == "up" else -count},
                                 thought="Explicit scroll command (local).", confidence=1)
    if phrase in {"page up", "page down"}:
        return PlannerAction(action=ActionName.PRESS, args={"key": "pageup" if phrase == "page up" else "pagedown"},
                             thought="Explicit page key (local).", confidence=1)
    if browser and phrase in _BROWSER_KEYS:
        return PlannerAction(action=ActionName.HOTKEY, args={"keys": _BROWSER_KEYS[phrase]},
                             thought="Explicit shortcut in the active browser (local).", confidence=1)
    return None


def is_browser(window: tuple[int, str] | None) -> bool:
    return window is not None and window[1].casefold() in _BROWSERS
