"""Offline fixture benchmark; no live screen, OS input, GPU or model calls.

Run from repository root: python -m scripts.benchmark_efficiency
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from computeruse.agent.instant import resolve_local_action
from computeruse.tools.screenshot import CapturedFrame, create_planner_screenshot


def fixture(width: int, height: int) -> Image.Image:
    image = Image.new("RGB", (width, height), "#f5f5f5")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    draw.rectangle((0, 0, width, 84), fill="#202a39")
    draw.text((20, 20), "ComputerUse | Offline fixture workspace", font=font, fill="white")
    for index in range(10):
        x = 15 + index * 135
        draw.rounded_rectangle((x, 45, x + 120, 75), radius=5, fill="#64748b")
        draw.text((x + 6, 49), f"Tab {index + 1}", font=font, fill="white")
    for idx, y in enumerate(range(110, height - 50, 38)):
        draw.rectangle((8, y, width - 8, y + 35), fill="#ffffff" if idx % 2 == 0 else "#e1e7ef")
        for x in range(25, width - 100, 240):
            draw.text((x, y + 5), f"Item {idx:02d} / Record {x:04d}", font=font, fill="#18232e")
    return image


def summary(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {"p50": round(statistics.median(ordered), 2),
            "p95": round(ordered[math.ceil(len(ordered) * .95) - 1], 2)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    options = parser.parse_args()
    if options.runs <= 0:
        parser.error("--runs must be positive")
    report = {"method": "Synthetic 1920x1080 UI and deterministic RGB noise; same coordinate grid; PNG, JPEG and adaptive selection. No model or live desktop.", "runs": options.runs}
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        import random
        rng = random.Random(42)
        width, height = 1920, 1080
        texture = Image.frombytes("RGB", (width, height), rng.randbytes(width * height * 3))
        for name, image in (("flat_ui", fixture(width, height)), ("high_entropy", texture)):
            shot = CapturedFrame(image, 0, 0, width, height, 0).save(path / "screen.png")
            report[name] = {}
            for codec in ("png", "jpg", "adaptive"):
                timings, sizes = [], []
                for _ in range(options.runs):
                    start = time.perf_counter()
                    result = create_planner_screenshot(shot, path / f"planner.{codec if codec != 'adaptive' else 'png'}",
                                                       adaptive=codec == "adaptive")
                    timings.append((time.perf_counter() - start) * 1000)
                    sizes.append(result.path.stat().st_size)
                report[name][codec] = {"render_and_encode_ms": summary(timings),
                    "image_bytes": int(statistics.median(sizes)), "selected": result.path.suffix}
    # Deterministic routing counts, not a comparison of live inference latency.
    commands = ["scroll down", "page up", "new tab", "go back", "scroll down and click settings"]
    report["route_fixture"] = {"requests": len(commands), "bypassed": sum(resolve_local_action(c, browser=True) is not None for c in commands)}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
