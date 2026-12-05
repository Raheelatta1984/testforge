"""Memory guard: the real ceiling for parallel execution.

A bounded pool width is a promise the machine may not be able to keep. Two
workers may fit the width, but two Chromium processes may not fit the memory
budget, and an OOM kill takes the whole service down. The memory guard samples
resident memory before each unit starts and *holds the unit back* — without
cancelling it — until the process is back under the ceiling. The unit still
runs, the ceiling is what decides how many run at once, and every block is
counted so the batch report can say exactly what the guard did.

The guard is deliberately simple and dependency-free: a sampler, a threshold
and a wait loop. It never kills anything; the batch's own fair cancellation is
the only way work leaves the pool.
"""

from __future__ import annotations

import asyncio
import os

# Resident memory ceiling for the parallel path, in MiB. Same default as the
# sequential batch's circuit breaker so a deployment that sets one sets both.
DEFAULT_MAX_RSS_MB = float(os.environ.get("TF_BATCH_MAX_RSS_MB", "420") or 420)
# How long a held unit waits before re-checking, and how often the report is
# refreshed. Small on purpose: the guard only samples between units.
DEFAULT_POLL_SECONDS = 0.1


def sample_resources() -> dict:
    """Resident memory and CPU time of this process. Two /proc reads, no psutil."""
    sample: dict = {"rss_mb": None, "cpu_seconds": None}
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    sample["rss_mb"] = round(int(line.split()[1]) / 1024, 1)
                    break
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/self/stat", "r", encoding="utf-8") as handle:
            fields = handle.read().split()
        ticks = os.sysconf("SC_CLK_TCK") or 100
        sample["cpu_seconds"] = round((int(fields[13]) + int(fields[14])) / ticks, 2)
    except (OSError, ValueError, IndexError):
        pass
    return sample


class MemoryGuard:
    """Hold units at the memory ceiling instead of cancelling them.

    ``acquire()`` waits until the sampled resident memory is at or below the
    ceiling (or ``None`` when the sample is unavailable, so a platform without
    /proc degrades to the pool width alone). Callers that cancel while waiting
    get ``False`` immediately.
    """

    def __init__(self, max_rss_mb: float = DEFAULT_MAX_RSS_MB,
                 sampler=sample_resources, poll_seconds: float = DEFAULT_POLL_SECONDS):
        self.max_rss_mb = max(0.0, float(max_rss_mb))
        self._sampler = sampler
        self.poll_seconds = max(0.0, float(poll_seconds))
        self.blocked = 0
        self.releases = 0
        self.peak_blocked = 0
        self._blocked = 0

    def _under_ceiling(self) -> bool:
        sample = self._sampler()
        rss = sample.get("rss_mb")
        if rss is None or not self.max_rss_mb:
            return True
        return float(rss) <= self.max_rss_mb

    async def acquire(self) -> bool:
        """Return True when the unit may start; False when cancelled meanwhile."""
        if self._under_ceiling():
            self.releases += 1
            return True
        self._blocked += 1
        self.blocked += 1
        self.peak_blocked = max(self.peak_blocked, self._blocked)
        try:
            while not self._under_ceiling():
                await asyncio.sleep(self.poll_seconds)
            return True
        except asyncio.CancelledError:
            return False
        finally:
            self._blocked -= 1

    def report(self) -> dict:
        return {
            "ceiling_mb": self.max_rss_mb,
            "blocked": self.blocked,
            "peak_blocked": self.peak_blocked,
            "releases": self.releases,
            "sample_available": self._sampler().get("rss_mb") is not None,
        }
