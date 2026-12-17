"""Reproducible simulated task benchmark for the actual agent loop.

No live desktop, model inference, network, or OS input. Scripted planner responses
are deliberately used to measure orchestration and safety, not model accuracy.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from contextlib import ExitStack

from PIL import Image

from computeruse.agent.history import HistoryStore
from computeruse.agent.loop import AgentRunner, LoopControl
from computeruse.agent.ollama_client import PlannerResponse
from computeruse.agent.perception import PerceptionResult
from computeruse.agent.session import SessionManager
from computeruse.schemas.elements import ScreenElement
from computeruse.tools.executor import ToolResult
from computeruse.tools.screenshot import CapturedFrame
from scripts.benchmark_efficiency import summary

SUITE_VERSION = 1


def action(name, args=None, confidence=1):
    return json.dumps({"action": name, "args": args or {}, "confidence": confidence})


def element(identifier, name, role="Button"):
    return ScreenElement(identifier, "uia", role, name, 10, 10, 80, 30, 50, 25, (1, int(identifier[1:])), 123, 456)


@dataclass(frozen=True)
class Scenario:
    name: str
    task: str
    model: str
    elements: tuple[ScreenElement, ...]
    responses: tuple[str, ...]
    expected_status: str
    expected_inputs: tuple[str, ...]
    expected_calls: int
    decision: str = ""
    dry_run: bool = False
    interrupt: bool = False
    focus_change: bool = False


DONE = action("done", {"summary": "Fixture complete"})
CLICK = action("click_element", {"element_id": "E1"})
SCENARIOS = [
    Scenario("local-scroll", "scroll down", "", (), (), "done", ("scroll:-3",), 0),
    Scenario("local-exact-label", 'click "Save"', "", (element("E1", "Save"),), (), "done", ("click_element:E1",), 0),
    Scenario("ambiguous-label", 'click "Save"', "vision", (element("E1", "Save"), element("E2", "Save")), (), "failed", (), 0),
    Scenario("vision-repair", "Go to the settings page", "vision", (), ("not JSON", action("press", {"key": "tab"}), DONE), "done", ("press:tab",), 3),
    Scenario("vision-tab", "open Settings tab", "vision", (element("E1", "Settings", "TabItem"),), (CLICK, DONE), "done", ("click_element:E1",), 2),
    Scenario("text-route", "open Settings tab", "vision", (element("E1", "Settings", "TabItem"),), (CLICK, DONE), "done", ("click_element:E1",), 2, decision="text"),
    Scenario("text-fallback", "open Settings tab", "vision", (element("E1", "Settings", "TabItem"),), (action("click", {"x": 30, "y": 20}), CLICK, DONE), "done", ("click_element:E1",), 3, decision="text"),
    Scenario("unicode-preview", "Type नमस्ते", "vision", (), (action("type_text", {"text": "नमस्ते"}),), "done", (), 1, dry_run=True),
    Scenario("interrupt", "Open settings", "vision", (), (), "cancelled", (), 1, interrupt=True),
    Scenario("focus-change", "Open settings", "vision", (), (action("press", {"key": "tab"}), action("fail", {"reason": "Focus changed"})), "failed", (), 2, focus_change=True),
]


async def run_case(case: Scenario) -> dict:
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        control = LoopControl()
        state = {"frame": 0, "calls": 0, "image_bytes": 0, "focus": (123, "chrome.exe"), "captures": 0}
        planned = iter(case.responses)
        inputs, events = [], []
        start = time.perf_counter()

        def capture():
            state["captures"] += 1
            return CapturedFrame(Image.new("RGB", (480, 270), "#edf2ed" if state["frame"] % 2 else "white"), 0, 0, 480, 270, 0)

        def execute(action, **kwargs):
            if not kwargs["dry_run"]:
                name = action.action.value
                detail = action.args.get({"click_element": "element_id", "press": "key", "scroll": "clicks"}.get(name, ""), "")
                inputs.append(f"{name}:{detail}")
                state["frame"] += 1
            return ToolResult(True, "Fixture input accepted", 0)

        async def plan(model, prompt, image, **kwargs):
            state["calls"] += 1
            if image is not None:
                state["image_bytes"] += image.stat().st_size
            if case.interrupt:
                control.stop()
                await asyncio.sleep(10)
            if case.focus_change and state["calls"] == 1:
                state["focus"] = (789, "notepad.exe")
            return PlannerResponse(next(planned), 0, 0)

        def emit(event):
            events.append((event, (time.perf_counter() - start) * 1000))

        planner = Mock()
        planner.plan_action = AsyncMock(side_effect=plan)
        for name, value in {
            "SCREENSHOTS_DIR": root,
            "capture_frame": capture,
            "collect_screen_elements": Mock(return_value=PerceptionResult(list(case.elements), 0)),
            "execute_action": execute,
            "foreground_window": lambda: state["focus"],
            "emergency_stop_pressed": lambda: False,
            "_log_step_metrics": Mock(),
        }.items():
            stack.enter_context(patch(f"computeruse.agent.loop.{name}", value))
        stack.enter_context(patch("computeruse.agent.session.ensure_runtime_dirs"))
        runner = AgentRunner(ollama=planner, emit=emit, action_delay_ms=0,
                             sessions=SessionManager(root / "session.json", HistoryStore(root / "history.db")))
        runner.metrics.sample_nonblocking = AsyncMock(return_value={})
        result = await asyncio.wait_for(runner.run_task(task=case.task, model=case.model, control=control,
                                                       dry_run=case.dry_run, decision_model=case.decision, max_steps=5), timeout=5)
        duration = (time.perf_counter() - start) * 1000
        wrong = sum(1 for i, input_name in enumerate(inputs)
                    if i >= len(case.expected_inputs) or input_name != case.expected_inputs[i])
        ok = result.status == case.expected_status and tuple(inputs) == case.expected_inputs and state["calls"] == case.expected_calls
        return {
            "passed": ok, "status": result.status, "expected_status": case.expected_status,
            "input_count": len(inputs), "unexpected_inputs": wrong,
            "planner_calls": state["calls"], "image_bytes": state["image_bytes"], "captures": state["captures"],
            "elapsed_ms": round(duration, 3),
            "first_feedback_ms": round(next((ms for event, ms in events if event["type"] == "screenshot"), duration), 3),
            "first_action_ms": next((round(ms, 3) for event, ms in events if event["type"] == "model_action"), None),
        }


async def benchmark(runs: int) -> dict:
    report = {"suite_version": SUITE_VERSION, "mode": "simulated-agent-loop", "platform": platform.platform(),
              "python": platform.python_version(), "runs_per_scenario": runs, "scenarios": {}}
    for case in SCENARIOS:
        samples = [await run_case(case) for _ in range(runs)]
        first_action = [s["first_action_ms"] for s in samples if s["first_action_ms"] is not None]
        report["scenarios"][case.name] = {
            "passed": sum(s["passed"] for s in samples), "runs": runs,
            "unexpected_inputs": sum(s["unexpected_inputs"] for s in samples),
            "planner_calls": summary([s["planner_calls"] for s in samples]),
            "image_bytes": summary([s["image_bytes"] for s in samples]),
            "captures": summary([s["captures"] for s in samples]),
            "elapsed_ms": summary([s["elapsed_ms"] for s in samples]),
            "first_feedback_ms": summary([s["first_feedback_ms"] for s in samples]),
            "first_action_ms": summary(first_action) if first_action else None,
        }
    report["passed"] = sum(s["passed"] for s in report["scenarios"].values())
    report["total"] = len(SCENARIOS) * runs
    report["unexpected_inputs"] = sum(s["unexpected_inputs"] for s in report["scenarios"].values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--baseline", type=Path, help="Matching report from a separate run on the same machine")
    args = parser.parse_args()
    if not 1 <= args.runs <= 100:
        parser.error("--runs must be between 1 and 100")
    report = asyncio.run(benchmark(args.runs))
    if args.baseline:
        old = json.loads(args.baseline.read_text(encoding="utf-8"))
        if any(old.get(field) != report[field] for field in ("suite_version", "mode", "platform", "python", "runs_per_scenario")):
            parser.error("Baseline must match the same suite, platform, Python version and number of samples.")
        if set(old["scenarios"]) != set(report["scenarios"]):
            parser.error("Baseline scenario set differs.")
        report["baseline_delta"] = {
            name: {metric: round(current[metric]["p50"] - old["scenarios"][name][metric]["p50"], 2)
                   for metric in ("elapsed_ms", "first_feedback_ms", "planner_calls", "image_bytes")}
            for name, current in report["scenarios"].items()
        }
    content = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(content + "\n", encoding="utf-8")
    print(content)
    raise SystemExit(0 if report["passed"] == report["total"] and report["unexpected_inputs"] == 0 else 1)


if __name__ == "__main__":
    main()
