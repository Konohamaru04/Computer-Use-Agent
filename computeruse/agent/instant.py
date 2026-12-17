"""Conservative, whole-request shortcuts; anything ambiguous uses the planner."""
from __future__ import annotations

import re

from computeruse.schemas.actions import ActionName, PlannerAction
from computeruse.schemas.elements import ScreenElement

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


def is_semantic_command(task: str) -> bool:
    return bool(re.fullmatch(r'click "[^"\n]{1,200}"', task.strip(), re.IGNORECASE))


def resolve_semantic_action(task: str, elements: list[ScreenElement]) -> PlannerAction | None:
    match = re.fullmatch(r'click "([^"\n]{1,200})"', task.strip(), re.IGNORECASE)
    if not match:
        return None
    matches = [e for e in elements if e.name.strip().casefold() == match[1].strip().casefold()]
    if len(matches) != 1:
        return None
    element = matches[0]
    if element.source != "uia" or not element.runtime_id or not element.root_hwnd or not element.process_id:
        return None
    return PlannerAction(action=ActionName.CLICK_ELEMENT, args={"element_id": element.id},
                         thought="Unique exact UI label (local).", confidence=1)
