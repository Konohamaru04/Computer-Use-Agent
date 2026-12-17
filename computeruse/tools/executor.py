from __future__ import annotations

import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable

from computeruse.schemas.actions import ActionName, PlannerAction
from computeruse.schemas.elements import ScreenElement
from computeruse.tools import keyboard, mouse, native_uia
from computeruse.tools.screen import ScreenshotResult
from computeruse.tools.window import cursor_position
from computeruse.agent.perception import _root_window_from_point


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    message: str
    execute_ms: int
    recoverable: bool = False


POINTER_ACTIONS = {
    ActionName.CLICK,
    ActionName.DOUBLE_CLICK,
    ActionName.RIGHT_CLICK,
    ActionName.MOVE,
}

OPTIONAL_POINTER_ACTIONS = {
    ActionName.SCROLL,
}

DRAG_POINTER_ACTIONS = {
    ActionName.DRAG,
}

ELEMENT_POINTER_ACTIONS = {
    ActionName.CLICK_ELEMENT,
    ActionName.DOUBLE_CLICK_ELEMENT,
    ActionName.MOVE_ELEMENT,
}

TARGET_POINTER_ACTIONS = {
    ActionName.CLICK_TARGET,
    ActionName.MOVE_TARGET,
}

LONG_NAME_TARGET_ROLES = {
    "dataitem",
    "hyperlink",
    "listitem",
    "menuitem",
    "tabitem",
}


def execute_action(
    action: PlannerAction,
    *,
    dry_run: bool = False,
    screenshot: ScreenshotResult | None = None,
    elements: list[ScreenElement] | None = None,
    continue_input: Callable[[], bool] = lambda: True,
    target_hwnd: int | None = None,
) -> ToolResult:
    if dry_run and action.action in POINTER_ACTIONS:
        mapped = _map_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        return ToolResult(
            True,
            (
                f"dry run: skipped {action.action.value}; "
                f"screenshot ({mapped.source_x}, {mapped.source_y}) maps to screen ({mapped.x}, {mapped.y})"
            ),
            0,
        )

    if dry_run and action.action == ActionName.SET_ELEMENT_VALUE:
        element = _find_element(str(action.args["element_id"]).upper(), elements)
        if element is None or not element.runtime_id or element.role.casefold() not in {"edit", "combobox"}:
            return ToolResult(False, "No identified editable native element", 0, True)
        return ToolResult(True, f"dry run: would set value of {element.id}", 0)

    if dry_run and action.action in ELEMENT_POINTER_ACTIONS:
        mapped = _map_element_args(action, elements, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        return ToolResult(
            True,
            (
                f"dry run: skipped {action.action.value} {action.args['element_id']}; "
                f"element click point ({mapped.source_x}, {mapped.source_y}) maps to screen ({mapped.x}, {mapped.y})"
            ),
            0,
        )

    if dry_run and action.action in OPTIONAL_POINTER_ACTIONS:
        mapped = _map_optional_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        if mapped is None:
            return ToolResult(
                True,
                f"dry run: skipped {action.action.value} {action.args['clicks']} clicks at current pointer",
                0,
            )
        return ToolResult(
            True,
            (
                f"dry run: skipped {action.action.value} {action.args['clicks']} clicks; "
                f"screenshot ({mapped.source_x}, {mapped.source_y}) maps to screen ({mapped.x}, {mapped.y})"
            ),
            0,
        )

    if dry_run and action.action in DRAG_POINTER_ACTIONS:
        mapped_drag = _map_drag_args(action, screenshot)
        if isinstance(mapped_drag, ToolResult):
            return mapped_drag
        return ToolResult(
            True,
            f"dry run: skipped drag; {_drag_mapping_message(mapped_drag)}",
            0,
        )

    if dry_run and action.action in TARGET_POINTER_ACTIONS:
        mapped = _map_target_args(action, elements, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        return ToolResult(
            True,
            (
                f"dry run: skipped {action.action.value} '{action.args['query']}'; "
                f"{mapped.message}; target click point ({mapped.source_x}, {mapped.source_y}) "
                f"maps to screen ({mapped.x}, {mapped.y})"
            ),
            0,
        )

    if dry_run and action.action not in {ActionName.WAIT, ActionName.SCREENSHOT, ActionName.DONE, ActionName.FAIL}:
        return ToolResult(True, f"dry run: skipped {action.action.value}", 0)

    if target_hwnd is not None and not dry_run:
        scope_error = _scope_pointer_error(action, screenshot, elements, target_hwnd)
        if scope_error:
            return ToolResult(False, scope_error, 0, True)

    if not dry_run and not continue_input():
        return ToolResult(False, "Input interrupted before dispatch", 0, True)

    if action.action == ActionName.CLICK:
        mapped = _map_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        result = mouse.click(mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms, mapped)
    if action.action == ActionName.DOUBLE_CLICK:
        mapped = _map_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        result = mouse.double_click(mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms, mapped)
    if action.action == ActionName.RIGHT_CLICK:
        mapped = _map_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        result = mouse.right_click(mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms, mapped)
    if action.action == ActionName.MOVE:
        mapped = _map_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        result = mouse.move(mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms, mapped)
    if action.action == ActionName.SCROLL:
        mapped = _map_optional_pointer_args(action, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        if mapped is None:
            result = mouse.scroll(action.args["clicks"])
            return ToolResult(result.ok, result.message, result.execute_ms)
        result = mouse.scroll(action.args["clicks"], mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms, mapped)
    if action.action == ActionName.DRAG:
        mapped_drag = _map_drag_args(action, screenshot)
        if isinstance(mapped_drag, ToolResult):
            return mapped_drag
        result = mouse.drag(
            mapped_drag.start.x,
            mapped_drag.start.y,
            mapped_drag.end.x,
            mapped_drag.end.y,
            action.args["duration_ms"],
            allowed=continue_input,
        )
        message = f"{result.message}; {_drag_mapping_message(mapped_drag)}"
        return ToolResult(result.ok, message, result.execute_ms)
    if action.action in ELEMENT_POINTER_ACTIONS | TARGET_POINTER_ACTIONS | {ActionName.SET_ELEMENT_VALUE}:
        if action.action in TARGET_POINTER_ACTIONS:
            match = _find_target_element(str(action.args["query"]), elements, role=str(action.args.get("role") or ""))
            element = match.element
            if element is None:
                return ToolResult(False, match.message, 0, True)
        else:
            element = _find_element(str(action.args["element_id"]).upper(), elements)
            if element is None:
                return ToolResult(False, "Element no longer exists; re-observe", 0, True)
        mapped = _map_pointer_point(action.action.value, element.click_x, element.click_y, screenshot)
        if isinstance(mapped, ToolResult):
            return mapped
        operation = (
            "set_value" if action.action == ActionName.SET_ELEMENT_VALUE else
            "click" if action.action in {ActionName.CLICK_ELEMENT, ActionName.CLICK_TARGET} else "validate"
        )
        native = native_uia.perform_native(element, mapped.x, mapped.y, operation,
                                          text=str(action.args.get("text", "")), allowed=continue_input)
        if native.status == "success":
            return ToolResult(True, native.message, native.execute_ms)
        if native.status != "fallback" or operation == "set_value":
            return ToolResult(False, native.message, native.execute_ms, native.status != "uncertain")
        if not continue_input():
            return ToolResult(False, "Input interrupted before pointer fallback", native.execute_ms, True)
        if action.action == ActionName.DOUBLE_CLICK_ELEMENT:
            result = mouse.double_click(mapped.x, mapped.y)
        elif action.action in {ActionName.MOVE_ELEMENT, ActionName.MOVE_TARGET}:
            result = mouse.move(mapped.x, mapped.y)
        else:
            result = mouse.click(mapped.x, mapped.y)
        return _with_mapping(result.ok, result.message, result.execute_ms + native.execute_ms, mapped)
    if action.action == ActionName.TYPE_TEXT:
        result = keyboard.type_text(action.args["text"], allowed=continue_input)
        return ToolResult(result.ok, result.message, result.execute_ms)
    if action.action == ActionName.PRESS:
        result = keyboard.press(action.args["key"])
        return ToolResult(result.ok, result.message, result.execute_ms)
    if action.action == ActionName.HOTKEY:
        result = keyboard.hotkey(action.args["keys"])
        return ToolResult(result.ok, result.message, result.execute_ms)
    if action.action == ActionName.WAIT:
        start = time.perf_counter()
        time.sleep(action.args["ms"] / 1000)
        return ToolResult(True, f"waited {action.args['ms']} ms", int((time.perf_counter() - start) * 1000))
    if action.action == ActionName.SCREENSHOT:
        return ToolResult(True, "fresh screenshot requested", 0)
    if action.action == ActionName.DONE:
        return ToolResult(True, action.args["summary"], 0)
    if action.action == ActionName.FAIL:
        return ToolResult(False, action.args["reason"], 0)
    return ToolResult(False, f"unsupported action: {action.action}", 0)


def _scope_pointer_error(action: PlannerAction, screenshot: ScreenshotResult | None,
                         elements: list[ScreenElement] | None, target_hwnd: int) -> str | None:
    mapped = None
    if action.action in POINTER_ACTIONS:
        mapped = _map_pointer_args(action, screenshot)
    elif action.action in OPTIONAL_POINTER_ACTIONS:
        mapped = _map_optional_pointer_args(action, screenshot)
        if mapped is None:
            point = cursor_position()
            return None if point and _root_window_from_point(*point) == target_hwnd else "Scroll pointer is outside the locked window"
    elif action.action in DRAG_POINTER_ACTIONS:
        mapped = _map_drag_args(action, screenshot)
    elif action.action in ELEMENT_POINTER_ACTIONS | {ActionName.SET_ELEMENT_VALUE}:
        mapped = _map_element_args(action, elements, screenshot)
    elif action.action in TARGET_POINTER_ACTIONS:
        mapped = _map_target_args(action, elements, screenshot)
    else:
        return None
    if isinstance(mapped, ToolResult):
        return mapped.message
    points = (mapped.start, mapped.end) if isinstance(mapped, MappedDrag) else (mapped,)
    if not all(point is not None and _root_window_from_point(point.x, point.y) == target_hwnd for point in points):
        return "Pointer target is outside or obscured in the locked window"
    return None


@dataclass(frozen=True)
class MappedPointer:
    ok: bool
    x: int
    y: int
    source_x: int
    source_y: int
    message: str = ""
    execute_ms: int = 0


@dataclass(frozen=True)
class MappedDrag:
    start: MappedPointer
    end: MappedPointer


def _map_pointer_args(action: PlannerAction, screenshot: ScreenshotResult | None) -> MappedPointer | ToolResult:
    source_x = int(action.args["x"])
    source_y = int(action.args["y"])
    return _map_pointer_point(action.action.value, source_x, source_y, screenshot)


def _map_drag_args(action: PlannerAction, screenshot: ScreenshotResult | None) -> MappedDrag | ToolResult:
    start = _map_pointer_point(
        "drag start",
        int(action.args["start_x"]),
        int(action.args["start_y"]),
        screenshot,
    )
    if isinstance(start, ToolResult):
        return start
    end = _map_pointer_point(
        "drag end",
        int(action.args["end_x"]),
        int(action.args["end_y"]),
        screenshot,
    )
    if isinstance(end, ToolResult):
        return end
    return MappedDrag(start=start, end=end)


def _map_optional_pointer_args(
    action: PlannerAction,
    screenshot: ScreenshotResult | None,
) -> MappedPointer | ToolResult | None:
    if "x" not in action.args and "y" not in action.args:
        return None
    source_x = int(action.args["x"])
    source_y = int(action.args["y"])
    return _map_pointer_point(action.action.value, source_x, source_y, screenshot)


def _map_element_args(
    action: PlannerAction,
    elements: list[ScreenElement] | None,
    screenshot: ScreenshotResult | None,
) -> MappedPointer | ToolResult:
    element_id = str(action.args["element_id"]).upper()
    element = _find_element(element_id, elements)
    if element is None:
        known = ", ".join(element.id for element in (elements or [])[:20])
        suffix = f" Known element ids: {known}" if known else " No elements were detected for this screenshot."
        return ToolResult(False, f"{action.action.value} target {element_id} was not found.{suffix}", 0, True)
    return _map_pointer_point(action.action.value, element.click_x, element.click_y, screenshot)


def _map_target_args(
    action: PlannerAction,
    elements: list[ScreenElement] | None,
    screenshot: ScreenshotResult | None,
) -> MappedPointer | ToolResult:
    query = str(action.args["query"])
    role = str(action.args.get("role") or "")
    match = _find_target_element(query, elements, role=role)
    if match.element is None:
        return ToolResult(False, match.message, 0, True)
    mapped = _map_pointer_point(action.action.value, match.element.click_x, match.element.click_y, screenshot)
    if isinstance(mapped, MappedPointer):
        return MappedPointer(
            mapped.ok,
            mapped.x,
            mapped.y,
            mapped.source_x,
            mapped.source_y,
            message=f"{match.message}; score={match.score:.1f}",
        )
    return mapped


@dataclass(frozen=True)
class TargetMatch:
    element: ScreenElement | None
    score: float
    message: str


def _find_element(element_id: str, elements: list[ScreenElement] | None) -> ScreenElement | None:
    for element in elements or []:
        if element.id.upper() == element_id:
            return element
    return None


def _find_target_element(
    query: str,
    elements: list[ScreenElement] | None,
    *,
    role: str = "",
) -> TargetMatch:
    candidates = list(elements or [])
    if not candidates:
        return TargetMatch(None, 0.0, "No visible elements were detected for target matching.")

    scored = sorted(
        ((_target_score(query, element, role=role), element) for element in candidates),
        key=lambda item: item[0],
        reverse=True,
    )
    best_score, best_element = scored[0]
    if best_score >= 55:
        # Close competitors are not safe to resolve by incidental enumeration order.
        if len(scored) > 1 and best_score - scored[1][0] < 12:
            runner_up = scored[1][1]
            return TargetMatch(None, best_score,
                f"Ambiguous target '{query}': {best_element.id} and {runner_up.id}; "
                "select the correct visible element ID or refine the query.")
        return TargetMatch(best_element, best_score, f"matched {best_element.id}")

    role_only = _role_only_input_match(query, candidates, role=role)
    if role_only.element is not None:
        return role_only

    top_matches = [(score, element) for score, element in scored if score > 0][:5]
    if top_matches:
        top = "; ".join(f"{element.id} {element.role} '{element.name}' score={score:.1f}" for score, element in top_matches)
    else:
        top = "none with textual evidence"
    return TargetMatch(
        None,
        best_score,
        f"No visible target confidently matched query '{query}'. Top candidates: {top}",
    )


def _target_score(query: str, element: ScreenElement, *, role: str = "") -> float:
    query_norm = _normalize(query)
    name_norm = _normalize(element.name)
    role_norm = _normalize(element.role)
    role_hint = _normalize(role)
    haystack = " ".join(part for part in (name_norm, role_norm) if part)
    if not query_norm or not haystack:
        return 0.0
    if role_hint and role_hint not in role_norm:
        return 0.0
    if len(name_norm) > 80 and role_norm not in LONG_NAME_TARGET_ROLES:
        return 0.0
    if role_norm == "text" and len(name_norm) > 80 and len(query_norm) < 15:
        return 0.0

    name_ratio = SequenceMatcher(None, query_norm, name_norm).ratio() if name_norm else 0.0
    haystack_ratio = SequenceMatcher(None, query_norm, haystack).ratio()
    query_tokens = set(query_norm.split())
    haystack_tokens = set(haystack.split())
    overlap_fraction = (len(query_tokens & haystack_tokens) / len(query_tokens)) if query_tokens else 0.0
    substring = bool(name_norm and query_norm in name_norm)
    haystack_substring = query_norm in haystack

    if not substring and overlap_fraction == 0 and name_ratio < 0.72:
        return 0.0

    score = haystack_ratio * 35
    if name_norm:
        score = max(score, name_ratio * 65)
    if substring:
        score += 45
    elif haystack_substring:
        score += 25

    score += 35 * overlap_fraction

    if role_hint:
        score += 20
    if element.name:
        score += 5
    if element.width * element.height > 250_000:
        score -= 15
    return score


def _role_only_input_match(
    query: str,
    elements: list[ScreenElement],
    *,
    role: str,
) -> TargetMatch:
    role_hint = _normalize(role)
    query_tokens = set(_normalize(query).split())
    if role_hint not in {"combobox", "edit"}:
        return TargetMatch(None, 0.0, "")
    if not query_tokens & {"address", "field", "find", "input", "omnibox", "search", "text", "url"}:
        return TargetMatch(None, 0.0, "")

    candidates = [
        element
        for element in elements
        if role_hint in _normalize(element.role)
        and element.width >= 120
        and element.height >= 18
        and len(_normalize(element.name)) <= 100
    ]
    if len(candidates) == 1:
        element = candidates[0]
        return TargetMatch(element, 56.0, f"role-only input match {element.id}")

    top_region = [
        element
        for element in candidates
        if element.y <= 220 and element.width >= 180
    ]
    if len(top_region) == 1:
        element = top_region[0]
        return TargetMatch(element, 56.0, f"role-only top input match {element.id}")

    return TargetMatch(None, 0.0, "")


def _normalize(value: str) -> str:
    return " ".join("".join(char.lower() if char.isalnum() else " " for char in value).split())


def _map_pointer_point(
    action_name: str,
    source_x: int,
    source_y: int,
    screenshot: ScreenshotResult | None,
) -> MappedPointer | ToolResult:
    if screenshot is None:
        return MappedPointer(True, source_x, source_y, source_x, source_y)

    if not (0 <= source_x < screenshot.width and 0 <= source_y < screenshot.height):
        return ToolResult(
            False,
            (
                f"{action_name} coordinate ({source_x}, {source_y}) is outside "
                f"the latest screenshot bounds {screenshot.width}x{screenshot.height}"
            ),
            0,
            True,
        )

    mapped_x = screenshot.left + _scale_pixel(source_x, screenshot.width, screenshot.monitor_width)
    mapped_y = screenshot.top + _scale_pixel(source_y, screenshot.height, screenshot.monitor_height)

    return MappedPointer(True, mapped_x, mapped_y, source_x, source_y)


def _scale_pixel(value: int, source_size: int, target_size: int) -> int:
    if source_size <= 1 or target_size <= 1:
        return 0
    scaled = round(value * (target_size / source_size))
    return max(0, min(target_size - 1, scaled))


def _with_mapping(ok: bool, message: str, execute_ms: int, mapped: MappedPointer) -> ToolResult:
    prefix = f"{mapped.message}; " if mapped.message else ""
    if mapped.x == mapped.source_x and mapped.y == mapped.source_y:
        return ToolResult(ok, f"{prefix}{message}; used screenshot coordinates directly", execute_ms)
    return ToolResult(
        ok,
        f"{prefix}{message}; mapped screenshot ({mapped.source_x}, {mapped.source_y}) to screen ({mapped.x}, {mapped.y})",
        execute_ms,
    )


def _drag_mapping_message(mapped: MappedDrag) -> str:
    if (
        mapped.start.x == mapped.start.source_x
        and mapped.start.y == mapped.start.source_y
        and mapped.end.x == mapped.end.source_x
        and mapped.end.y == mapped.end.source_y
    ):
        return "used screenshot coordinates directly"
    return (
        f"mapped screenshot start ({mapped.start.source_x}, {mapped.start.source_y}) "
        f"to screen ({mapped.start.x}, {mapped.start.y}) and screenshot end "
        f"({mapped.end.source_x}, {mapped.end.source_y}) to screen ({mapped.end.x}, {mapped.end.y})"
    )
