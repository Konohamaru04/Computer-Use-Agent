from __future__ import annotations

import asyncio
import inspect
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from httpx import HTTPError

from computeruse.agent.metrics import MetricsSampler, append_debug_timing_log
from computeruse.agent.ollama_client import OllamaClient
from computeruse.agent.instant import is_browser, resolve_local_action
from computeruse.agent.perception import PerceptionResult, collect_screen_elements
from computeruse.agent.settling import StableAfterChange, visual_distance
from computeruse.agent.prompts import build_user_prompt
from computeruse.agent.session import SessionManager
from computeruse.config import (
    DEFAULT_ACTION_DELAY_MS,
    SCREENSHOTS_DIR,
    DEFAULT_MAX_STEPS,
    DEFAULT_MOVE_SETTLE_MS,
    DEFAULT_REPAIR_ATTEMPTS,
)
from computeruse.schemas.actions import ActionName, PlannerAction, parse_planner_action
from computeruse.schemas.session import ActiveSession
from computeruse.tools.executor import ToolResult, execute_action
from computeruse.tools.screen import ScreenshotResult
from computeruse.tools.screenshot import CapturedFrame, capture_frame, create_planner_screenshot
from computeruse.tools.window import foreground_window

EventEmitter = Callable[[dict[str, Any]], Awaitable[None] | None]


def _noop_emit(_event: dict[str, Any]) -> None:
    return None


class StopRequested(Exception):
    pass


class ReplanRequested(Exception):
    pass


class LoopControl:
    def __init__(self) -> None:
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self.stop_requested = False
        self.revision = 0
        self._stop_event = asyncio.Event()
        self._pause_event = asyncio.Event()

    def pause(self) -> None:
        if self._resume_event.is_set():
            self.revision += 1
            self._pause_event.set()
        self._resume_event.clear()

    def resume(self) -> None:
        self._pause_event = asyncio.Event()
        self._resume_event.set()

    def stop(self) -> None:
        self.stop_requested = True
        self._stop_event.set()
        self._resume_event.set()

    async def checkpoint(self) -> None:
        if self.stop_requested:
            raise StopRequested()
        await self._resume_event.wait()
        if self.stop_requested:
            raise StopRequested()


    async def interruptible(self, awaitable: Awaitable[Any], *, replan_on_pause: bool = False) -> Any:
        """Cancel async inference/waits promptly; never cancel an in-flight OS input."""
        task = asyncio.ensure_future(awaitable)
        stopped = asyncio.create_task(self._stop_event.wait())
        paused = asyncio.create_task(self._pause_event.wait()) if replan_on_pause else None
        tasks = {task, stopped}
        if paused is not None:
            tasks.add(paused)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if self.stop_requested:
                raise StopRequested()
            if paused is not None and paused.done():
                raise ReplanRequested()
            return await task
        finally:
            for pending in tasks:
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class AgentRunner:
    def __init__(
        self,
        *,
        ollama: OllamaClient | None = None,
        sessions: SessionManager | None = None,
        emit: EventEmitter | None = None,
        action_delay_ms: int = DEFAULT_ACTION_DELAY_MS,
        repair_attempts: int = DEFAULT_REPAIR_ATTEMPTS,
    ) -> None:
        self._owns_ollama = ollama is None
        self.ollama = ollama or OllamaClient()
        self.sessions = sessions or SessionManager()
        self.emit: EventEmitter = emit or _noop_emit
        self.action_delay_ms = action_delay_ms
        self.repair_attempts = repair_attempts
        self.metrics = MetricsSampler()

    async def run_task(
        self,
        *,
        task: str,
        model: str,
        dry_run: bool = False,
        max_steps: int = DEFAULT_MAX_STEPS,
        control: LoopControl | None = None,
    ) -> ActiveSession:
        control = control or LoopControl()
        session = self.sessions.start(task=task, selected_model=model)
        await self._emit({"type": "session_started", "session_id": session.session_id})

        # One rolling frame serves verification and, when still fresh, the next
        # observation. The agent files are isolated from manual/MCP captures.
        cached: tuple[CapturedFrame, ScreenshotResult, float, int, tuple[int, str] | None] | None = None
        step_index = 1
        repeated, last_stall = 0, ""
        try:
            while step_index <= max_steps:
                await control.checkpoint()
                revision = control.revision
                await self._emit({"type": "step_started", "step_index": step_index})
                foreground = foreground_window()

                reused = bool(cached and time.monotonic() - cached[2] <= 0.5
                              and cached[3] == revision and foreground == cached[4])
                if reused and cached is not None:
                    frame, observe = cached[:2]
                else:
                    frame = await asyncio.to_thread(capture_frame)
                    observe = await asyncio.to_thread(frame.save, SCREENSHOTS_DIR / "agent-current.png")
                    await self._emit_screenshot(observe)
                cached = None
                before_thumbnail = frame.thumbnail()
                await control.checkpoint()
                if revision != control.revision:
                    continue

                direct = resolve_local_action(task, browser=is_browser(foreground)) if step_index == 1 else None
                if direct is not None:
                    perception = PerceptionResult([], 0, "Explicit local command")
                    action, model_timing = direct, {"planner_calls": 0, "local_route": 1}
                else:
                    if not model:
                        raise ValueError("Select an Ollama vision model for this task. Only explicit local shortcuts work without one.")
                    perception = await asyncio.to_thread(collect_screen_elements, observe)
                    await control.checkpoint()
                    if revision != control.revision:
                        continue
                    prompt = build_user_prompt(
                        task=task, step_index=step_index, screenshot_width=observe.width,
                        screenshot_height=observe.height, recent_steps=session.recent_steps,
                        elements=perception.elements, perception_message=perception.message,
                    )
                    try:
                        action, model_timing = await control.interruptible(self._get_valid_action(
                            model=model, prompt=prompt, screenshot=observe,
                            elements=perception.elements, step_index=step_index,
                        ), replan_on_pause=True)
                    except ReplanRequested:
                        continue

                await control.checkpoint()
                if revision != control.revision:
                    # Never act on an observation made before a pause/resume.
                    continue
                action_payload = action.model_dump(mode="json")
                await self._emit({"type": "model_action", "action": action_payload})

                verify = observe
                verify_ms = settle_ms = 0
                settled_early = False
                status: str | None = None
                if action.action == ActionName.DONE:
                    if foreground is not None and foreground_window() != foreground:
                        result = ToolResult(False, "Foreground changed before completion; re-observing.", 0, True)
                    else:
                        result = ToolResult(True, action.args["summary"], 0)
                        status = "done"
                elif action.action == ActionName.FAIL:
                    result = ToolResult(False, action.args["reason"], 0)
                    status = "failed"
                else:
                    await control.checkpoint()
                    if revision != control.revision:
                        continue
                    if not dry_run and foreground is not None and foreground_window() != foreground:
                        result = ToolResult(False, "Foreground window changed during planning. Re-observing before input.", 0, True)
                    elif action.action == ActionName.WAIT and not dry_run:
                        start = time.perf_counter()
                        await control.interruptible(asyncio.sleep(action.args["ms"] / 1000))
                        result = ToolResult(True, f"waited {action.args['ms']} ms",
                                            int((time.perf_counter() - start) * 1000))
                    else:
                        # Keep the worker responsive; a started OS operation is
                        # allowed to finish before another operation can start.
                        if dry_run and action.action == ActionName.WAIT:
                            result = ToolResult(True, "dry run: skipped wait", 0)
                        else:
                            def guarded_input() -> ToolResult:
                                if not dry_run and foreground is not None and foreground_window() != foreground:
                                    return ToolResult(False, "Foreground window changed before input; re-observing.", 0, True)
                                return execute_action(action, dry_run=dry_run, screenshot=observe,
                                                      elements=perception.elements)
                            result = await asyncio.to_thread(guarded_input)
                    await self._emit({"type": "tool_result", "ok": result.ok, "message": result.message,
                                      "recoverable": result.recoverable})
                    await control.checkpoint()

                    if not dry_run:
                        frame, settle_ms, settled_early = await self._observe_after_action(
                            before=frame, action=action, action_ok=result.ok, control=control,
                            quick=direct is not None)
                        captured_at = time.monotonic()
                        verify = await asyncio.to_thread(frame.save, SCREENSHOTS_DIR / "agent-current.png")
                        if revision == control.revision:
                            cached = (frame, verify, captured_at, revision, foreground_window())
                        verify_ms = verify.capture_ms + verify.encode_ms
                        await self._emit_screenshot(verify)
                    if not result.ok and (not result.recoverable or direct is not None):
                        status = "failed"
                    elif result.ok and (direct is not None or dry_run):
                        status = "done"

                timings = _timings(
                    observe, model_timing, result.execute_ms, verify_ms, settle_ms,
                    perception_ms=perception.perception_ms, element_count=len(perception.elements),
                    metrics=await self.metrics.sample_nonblocking(),
                )
                if not dry_run and direct is None and action.action not in {ActionName.DONE, ActionName.FAIL, ActionName.WAIT, ActionName.SCREENSHOT}:
                    # A repeated identical action on an unchanged screen is a
                    # common failure mode for local vision models.
                    signature = action.model_dump_json(include={"action", "args"})
                    if not result.ok or visual_distance(before_thumbnail, frame.thumbnail()) < 0.05:
                        repeated = repeated + 1 if signature == last_stall else 1
                        last_stall = signature
                        if repeated >= 3:
                            status = "failed"
                            result = ToolResult(False, "Stopped after three identical actions without visible progress. Refine the task or check the target.", result.execute_ms)
                    else:
                        repeated, last_stall = 0, ""
                else:
                    repeated, last_stall = 0, ""
                timings.update({"observation_reused": reused, "adaptive_settle_early": settled_early,
                                "planner_calls": model_timing.get("planner_calls", 0),
                                "local_route": bool(model_timing.get("local_route", 0)),
                                "image_bytes": model_timing.get("image_bytes", 0)})
                if reused:
                    timings["capture_ms"] = 0
                    timings["encode_ms"] = model_timing.get("encode_ms", 0)
                session = self.sessions.append_step(
                    session, step_index=step_index, action=action.action.value,
                    thought=action.thought, confidence=action.confidence, result=result.message,
                    ok=result.ok, screenshot_path=str(verify.path), timings=timings, last_action=action_payload,
                )
                _log_step_metrics(session_id=session.session_id, step_index=step_index, task=task,
                                  model=model, action_payload=action_payload, ok=result.ok,
                                  result=result.message, timings=timings)
                await self._emit({"type": "timing", "step_index": step_index, **timings})
                await control.checkpoint()

                if status:
                    summary = result.message
                    if status == "done" and direct is not None and not dry_run:
                        summary = f"Local command sent: {summary}."
                    elif status == "done" and dry_run and action.action != ActionName.DONE:
                        summary = f"Preview complete: {summary}. No input was sent."
                    session = self.sessions.mark_status(session, status, summary=summary, last_action=action_payload)
                    if status == "done":
                        await self._emit({"type": "session_done", "summary": summary})
                    else:
                        await self._emit({"type": "session_failed", "reason": summary})
                    return session
                step_index += 1

            reason = f"Reached max_steps={max_steps} without completion."
            session = self.sessions.mark_status(session, "failed", summary=reason)
            await self._emit({"type": "session_failed", "reason": reason})
            return session
        except StopRequested:
            session = self.sessions.mark_status(session, "cancelled", summary="Cancelled by user.")
            await self._emit({"type": "session_cancelled", "reason": "Cancelled by user."})
            return session
        except HTTPError as exc:
            reason = f"Ollama request failed: {exc}"
            session = self.sessions.mark_status(session, "failed", summary=reason)
            await self._emit({"type": "session_failed", "reason": reason})
            return session
        except Exception as exc:
            reason = f"Agent loop failed: {exc}"
            session = self.sessions.mark_status(session, "failed", summary=reason)
            await self._emit({"type": "session_failed", "reason": reason})
            return session
        finally:
            if self._owns_ollama:
                await self.ollama.close()

    async def _get_valid_action(
        self,
        *,
        model: str,
        prompt: str,
        screenshot: ScreenshotResult,
        elements: list[Any],
        step_index: int,
    ) -> tuple[PlannerAction, dict[str, int]]:
        # Shield the short file-write operation so cancellation cannot leave a
        # late writer replacing the next turn's planner image.
        image_task = asyncio.create_task(asyncio.to_thread(
            create_planner_screenshot, screenshot, SCREENSHOTS_DIR / "agent-planner.png", elements, adaptive=True
        ))
        try:
            planner_screenshot = await asyncio.shield(image_task)
        except asyncio.CancelledError:
            await image_task
            raise
        timing = {"encode_ms": 0, "grid_ms": planner_screenshot.grid_ms,
                  "ollama_ms": 0, "planner_calls": 0, "image_bytes": 0}
        repair_context = None
        for attempt in range(max(0, self.repair_attempts) + 1):
            response = await self.ollama.plan_action(
                model, prompt, planner_screenshot.path, repair_context=repair_context,
                stream_callback=self._planner_stream_callback(step_index=step_index,
                    phase="repair" if attempt else "plan"),
            )
            timing["encode_ms"] += response.encode_ms
            timing["ollama_ms"] += response.ollama_ms
            timing["planner_calls"] += 1
            timing["image_bytes"] += planner_screenshot.path.stat().st_size
            try:
                return parse_planner_action(response.raw), timing
            except ValueError as error:
                if attempt >= self.repair_attempts:
                    raise
                repair_context = f"Invalid response: {response.raw[:4000]}\nValidation error: {error}"
        raise RuntimeError("Planner produced no action")

    def _planner_stream_callback(self, *, step_index: int, phase: str) -> EventEmitter:
        async def emit_stream(chunk: dict[str, Any]) -> None:
            await self._emit(
                {
                    "type": "planner_stream",
                    "step_index": step_index,
                    "phase": phase,
                    "delta": chunk.get("delta", ""),
                    "text": chunk.get("text", ""),
                    "done": bool(chunk.get("done")),
                }
            )

        return emit_stream

    async def _emit_screenshot(self, screenshot: ScreenshotResult) -> None:
        await self._emit(
            {
                "type": "screenshot",
                "path": str(screenshot.path),
                "width": screenshot.width,
                "height": screenshot.height,
                "left": screenshot.left,
                "top": screenshot.top,
                "monitor_width": screenshot.monitor_width,
                "monitor_height": screenshot.monitor_height,
            }
        )

    async def _emit(self, event: dict[str, Any]) -> None:
        result = self.emit(event)
        if inspect.isawaitable(result):
            await result

    async def _observe_after_action(
        self, *, before: CapturedFrame, action: PlannerAction, action_ok: bool, control: LoopControl,
        quick: bool = False,
    ) -> tuple[CapturedFrame, int, bool]:
        budget = _settle_delay_ms(action, self.action_delay_ms, dry_run=False, action_ok=action_ok)
        if quick:
            # Explicit keyboard/scroll commands report dispatch, not task-state
            # completion, so a brief preview is enough.
            budget = min(budget, 250)
        start = time.perf_counter()
        if budget <= 0:
            return await asyncio.to_thread(capture_frame), 0, False
        stable = StableAfterChange(before.thumbnail())
        deadline = start + budget / 1000
        while True:
            await control.interruptible(asyncio.sleep(max(0, min(0.12, deadline - time.perf_counter()))))
            await control.checkpoint()
            frame = await asyncio.to_thread(capture_frame)
            await control.checkpoint()
            elapsed = int((time.perf_counter() - start) * 1000)
            if time.perf_counter() >= deadline:
                return frame, max(0, elapsed - frame.capture_ms), False
            if stable.push(frame.thumbnail()) and elapsed >= 360:
                return frame, max(0, elapsed - frame.capture_ms), True


def _settle_delay_ms(action: PlannerAction, default_delay_ms: int, *, dry_run: bool, action_ok: bool) -> int:
    if dry_run or not action_ok or default_delay_ms <= 0:
        return 0
    if action.action in {ActionName.SCREENSHOT, ActionName.WAIT}:
        return 0
    if action.action in {ActionName.MOVE, ActionName.MOVE_ELEMENT, ActionName.MOVE_TARGET}:
        return min(default_delay_ms, DEFAULT_MOVE_SETTLE_MS)
    return default_delay_ms


def _timings(
    observe: ScreenshotResult,
    model_timing: dict[str, int],
    execute_ms: int,
    verify_ms: int,
    settle_ms: int = 0,
    perception_ms: int = 0,
    element_count: int = 0,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    timings: dict[str, Any] = {
        "capture_ms": observe.capture_ms,
        "encode_ms": observe.encode_ms + model_timing.get("encode_ms", 0),
        "grid_ms": model_timing.get("grid_ms", 0),
        "perception_ms": perception_ms,
        "element_count": element_count,
        "ollama_ms": model_timing.get("ollama_ms", 0),
        "execute_ms": execute_ms,
        "settle_ms": settle_ms,
        "verify_ms": verify_ms,
    }
    if metrics:
        timings.update(metrics)
    return timings


def _log_step_metrics(
    *,
    session_id: str,
    step_index: int,
    task: str,
    model: str,
    action_payload: dict[str, Any],
    ok: bool,
    result: str,
    timings: dict[str, Any],
) -> None:
    record = {
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "step_index": step_index,
        "task": task,
        "model": model,
        "action": action_payload,
        "ok": ok,
        "result": result,
        "timings": timings,
    }
    try:
        append_debug_timing_log(record)
    except Exception:
        pass
