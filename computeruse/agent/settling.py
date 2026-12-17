"""Adaptive visual settling: only shorten the budget after observed change."""
from __future__ import annotations

from PIL import Image, ImageChops, ImageStat


def visual_distance(a: Image.Image, b: Image.Image) -> float:
    """Mean absolute RGB difference in [0, 255] for same-size thumbnails."""
    if a.size != b.size or a.mode != b.mode:
        return 255.0
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / len(a.getbands())


class StableAfterChange:
    """Avoid early exit on a slow-loading UI that has not changed yet."""
    def __init__(self, before: Image.Image, threshold: float = 0.8) -> None:
        self.before = before
        self.last = before
        self.threshold = threshold
        self.changed = False
        self.stable_samples = 0

    def push(self, sample: Image.Image) -> bool:
        self.changed |= visual_distance(self.before, sample) >= self.threshold
        self.stable_samples = self.stable_samples + 1 if visual_distance(self.last, sample) < self.threshold else 0
        self.last = sample
        return self.changed and self.stable_samples >= 2
