"""PROGRESS lines for long steps: the web page's Steps page draws a bar from the latest one.

    PROGRESS phase=<word> done=<n> total=<n> [expect=<seconds>] what=<text>

total=0 is a phase with no count (the bar only shows it is busy, e.g. a long external tool);
with expect= (how long it took last times) the bar fills over that time instead.
A Progress prints its first line at once, then at most one a second and always the last, so a
long run adds a few hundred lines to its log, not one per item.
"""
from __future__ import annotations

import threading
import time

INTERVAL_S = 1.0


class Progress:
    def __init__(self, phase: str, total: int, what: str) -> None:
        self.phase, self.total, self.what = phase, total, what
        self.done = 0
        self.lock = threading.Lock()
        self.last = 0.0
        self._print()

    def _print(self) -> None:
        self.last = time.monotonic()
        print(f"PROGRESS phase={self.phase} done={self.done} total={self.total} what={self.what}", flush=True)

    def step(self, n: int = 1) -> None:
        """n more items done (safe from worker threads)."""
        with self.lock:
            self.done += n
            if self.done >= self.total or time.monotonic() - self.last >= INTERVAL_S:
                self._print()


def busy(phase: str, what: str, expect: float | None = None) -> None:
    """A phase with no count: the bar shows it is working, or fills over expect seconds when known."""
    timed = f" expect={expect:.1f}" if expect else ""
    print(f"PROGRESS phase={phase} done=0 total=0{timed} what={what}", flush=True)
