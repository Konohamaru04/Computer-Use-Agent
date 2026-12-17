from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from computeruse.agent.loop import AgentRunner, LoopControl
from computeruse.agent.providers import create_planner, PlannerClient
from computeruse.agent.session import SessionManager
from computeruse.config import DEFAULT_MAX_STEPS, ensure_runtime_dirs
from computeruse.tools.screenshot import capture_screenshot


TERMINAL_HISTORY_EVENTS = {"session_started", "session_done", "session_failed", "session_cancelled"}


class Worker:
    def __init__(self) -> None:
        ensure_runtime_dirs()
        self.planners: dict[str, PlannerClient] = {}
        self.sessions = SessionManager()
        self.control: LoopControl | None = None
        self.current_task: asyncio.Task[Any] | None = None
        self.models_task: asyncio.Task[None] | None = None

    async def run(self) -> None:
        await self.emit({"type": "ready"})
        while True:
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                await self.stop_current_task()
                if self.current_task:
                    await asyncio.gather(self.current_task, return_exceptions=True)
                if self.models_task:
                    self.models_task.cancel()
                    await asyncio.gather(self.models_task, return_exceptions=True)
                for planner in self.planners.values():
                    await planner.close()
                return

            try:
                command = json.loads(line)
            except json.JSONDecodeError as exc:
                await self.emit({"type": "error", "message": f"invalid command JSON: {exc}"})
                continue

            if not isinstance(command, dict):
                await self.emit({"type": "error", "message": "Command must be a JSON object."})
                continue
            await self.handle_command(command)

    async def handle_command(self, command: dict[str, Any]) -> None:
        command_type = command.get("type")

        if command_type == "list_models":
            if self.models_task and not self.models_task.done():
                self.models_task.cancel()
                await asyncio.gather(self.models_task, return_exceptions=True)
            self.models_task = asyncio.create_task(self.emit_models(str(command.get("provider") or "ollama")))
            return

        if command_type == "take_screenshot":
            try:
                shot = await asyncio.to_thread(capture_screenshot)
                await self.emit(
                    {
                        "type": "screenshot",
                        "path": str(shot.path),
                        "width": shot.width,
                        "height": shot.height,
                        "left": shot.left,
                        "top": shot.top,
                        "monitor_width": shot.monitor_width,
                        "monitor_height": shot.monitor_height,
                    }
                )
            except Exception as exc:
                await self.emit({"type": "error", "message": f"failed to capture screenshot: {exc}"})
            return

        if command_type == "list_history":
            await self.emit_history(limit=_int_option(command.get("limit"), default=50))
            return

        if command_type == "get_history_session":
            session_id = str(command.get("session_id") or "").strip()
            if not session_id:
                await self.emit({"type": "error", "message": "get_history_session requires session_id"})
                return
            session = self.sessions.get_history_session(session_id)
            await self.emit(
                {
                    "type": "history_session",
                    "session": session.model_dump(mode="json") if session else None,
                }
            )
            return

        if command_type == "start_task":
            await self.start_task(command)
            return

        if command_type == "pause":
            if self.control and self.current_task and not self.current_task.done() and not self.control.stop_requested:
                self.control.pause()
                await self.emit({"type": "status", "status": "paused"})
            return

        if command_type == "resume":
            if self.control and self.current_task and not self.current_task.done() and not self.control.stop_requested:
                self.control.resume()
                await self.emit({"type": "status", "status": "running"})
            return

        if command_type in {"approve_action", "reject_action"}:
            approval_id = str(command.get("approval_id") or "")
            if self.control and self.control.respond(approval_id, command_type == "approve_action"):
                return
            await self.emit({"type": "error", "message": "No matching pending action approval."})
            return

        if command_type == "stop":
            await self.stop_current_task()
            return

        await self.emit({"type": "error", "message": f"unknown command type: {command_type}"})

    async def start_task(self, command: dict[str, Any]) -> None:
        if self.current_task and not self.current_task.done():
            await self.emit({"type": "error", "message": "a task is already running"})
            return

        task = str(command.get("task") or "").strip()
        model = str(command.get("model") or "").strip()
        if not task:
            await self.emit({"type": "error", "message": "start_task requires task"})
            return
        max_steps = _int_option(command.get("max_steps"), default=DEFAULT_MAX_STEPS)
        if not 1 <= max_steps <= 200:
            await self.emit({"type": "session_failed", "reason": "Max steps must be between 1 and 200."})
            return

        try:
            planner = self.planner(str(command.get("provider") or "ollama"))
        except ValueError as exc:
            await self.emit({"type": "session_failed", "reason": str(exc)})
            return
        self.control = LoopControl()
        runner = AgentRunner(ollama=planner, sessions=self.sessions, emit=self.emit)
        self.current_task = asyncio.create_task(
            runner.run_task(
                task=task,
                model=model,
                dry_run=bool(command.get("dry_run", False)),
                max_steps=max_steps,
                control=self.control,
                window_only=command.get("window_only") is True,
                confirm_actions=command.get("confirm_actions") is True,
                decision_model=str(command.get("decision_model") or "").strip(),
            )
        )

    def planner(self, provider: str) -> PlannerClient:
        if provider not in self.planners:
            self.planners[provider] = create_planner(provider)
        return self.planners[provider]

    async def emit_models(self, provider: str) -> None:
        try:
            models = await self.planner(provider).list_models()
            await self.emit({"type": "models", "provider": provider, "models": [model.as_dict() for model in models]})
        except Exception as exc:
            await self.emit({"type": "models", "provider": provider, "models": []})
            message = str(exc) if isinstance(exc, ValueError) else "Provider unavailable. Check its URL, credentials and service."
            await self.emit({"type": "model_warning", "provider": provider, "message": message})

    async def emit_history(self, *, limit: int = 50) -> None:
        sessions = self.sessions.list_history(limit=limit)
        await self.emit(
            {
                "type": "history",
                "sessions": [session.model_dump(mode="json") for session in sessions],
            }
        )

    async def stop_current_task(self) -> None:
        if self.control:
            self.control.stop()
        if self.current_task and not self.current_task.done():
            await self.emit({"type": "status", "status": "stopping"})
            return
        await self.emit({"type": "status", "status": "idle"})

    async def emit(self, event: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
        sys.stdout.flush()
        if event.get("type") in TERMINAL_HISTORY_EVENTS:
            await self.emit_history()


def _int_option(value: object, *, default: int) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if not isinstance(value, str):
        return default
    try:
        return int(value)
    except ValueError:
        return default


def main() -> None:
    asyncio.run(Worker().run())


if __name__ == "__main__":
    main()
