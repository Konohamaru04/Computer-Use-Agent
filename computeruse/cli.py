from __future__ import annotations

import asyncio
from typing import Any

import typer
from rich.console import Console
from rich.json import JSON
from rich.table import Table

from computeruse.config import DEFAULT_MAX_STEPS

app = typer.Typer(help="Run the ComputerUse local desktop-control agent.")
console = Console()


@app.command("models")
def models(provider: str = typer.Option("ollama", "--provider")) -> None:
    """List installed Ollama models, with known vision models first."""

    async def _run() -> None:
        from computeruse.agent.providers import create_planner

        client = create_planner(provider)
        try:
            model_list = await client.list_models()
        finally:
            await client.close()

        table = Table(title=f"{provider} models")
        table.add_column("Model")
        table.add_column("Vision", justify="center")
        table.add_column("Size", justify="right")
        table.add_column("Execution")
        for model in model_list:
            table.add_row(model.name, "yes" if model.vision else "unknown", str(model.size or ""), "Cloud" if provider == "ollama" and model.as_dict()["cloud"] else "Provider")
        console.print(table)

    asyncio.run(_run())


@app.command("screenshot")
def screenshot() -> None:
    """Capture the current screen to the configured screenshot directory."""

    from computeruse.tools.screenshot import capture_screenshot

    shot = capture_screenshot()
    console.print(f"Captured {shot.width}x{shot.height}: {shot.path}")


@app.command("mcp")
def mcp() -> None:
    """Run the built-in stdio MCP server for external agents."""

    from computeruse.mcp_server import main

    main()


@app.command("run")
def run(
    task: str = typer.Argument(..., help="Natural-language computer task to run."),
    model: str | None = typer.Option(None, "--model", "-m", help="Vision model to use."),
    provider: str = typer.Option("ollama", "--provider"),
    decision_model: str = typer.Option("", "--decision-model", help="Optional text-only tab-navigation model."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate actions but do not execute mouse/keyboard."),
    window_only: bool = typer.Option(False, "--window-only", help="Crop to and lock the initial foreground window."),
    max_steps: int = typer.Option(DEFAULT_MAX_STEPS, "--max-steps", help="Maximum agent steps."),
    debug_timing: bool = typer.Option(False, "--debug-timing", help="Print per-phase timing events."),
) -> None:
    """Run a task through the observe-plan-act loop."""

    async def _run() -> None:
        from computeruse.agent.loop import AgentRunner
        from computeruse.agent.model_selector import is_cloud_model
        from computeruse.agent.instant import is_browser, resolve_local_action, is_semantic_command
        from computeruse.tools.window import foreground_window
        from computeruse.agent.providers import create_planner

        client = create_planner(provider)
        selected_model = model
        try:
            if not selected_model and not is_semantic_command(task) and resolve_local_action(task, browser=is_browser(foreground_window())) is None:
                models = await client.list_models()
                if not models:
                    raise typer.BadParameter("Provider returned no models.")
                candidates = [candidate for candidate in models if provider != "ollama" or not is_cloud_model(candidate.name)]
                if not candidates:
                    raise typer.BadParameter("Only Ollama cloud models found. Select one explicitly with --model; screenshots may be sent to the cloud.")
                selected_model = candidates[0].name
                console.print(f"Using model: [bold]{selected_model}[/bold]")

            async def emit(event: dict[str, Any]) -> None:
                event_type = event.get("type")
                if event_type == "model_action":
                    console.print("[bold]model_action[/bold]")
                    console.print(JSON.from_data(event["action"]))
                elif event_type == "tool_result":
                    console.print(f"tool_result ok={event.get('ok')}: {event.get('message')}")
                elif event_type == "screenshot":
                    console.print(f"screenshot {event.get('width')}x{event.get('height')} {event.get('path')}")
                elif event_type == "timing" and debug_timing:
                    console.print(JSON.from_data(event))
                elif event_type in {"session_done", "session_failed", "session_cancelled"}:
                    console.print(JSON.from_data(event))
                elif event_type == "step_started":
                    console.print(f"\n[bold]step {event.get('step_index')}[/bold]")

            runner = AgentRunner(ollama=client, emit=emit)
            await runner.run_task(task=task, model=selected_model or "", dry_run=dry_run, max_steps=max_steps, window_only=window_only, decision_model=decision_model)
        finally:
            await client.close()

    asyncio.run(_run())


if __name__ == "__main__":
    app()
