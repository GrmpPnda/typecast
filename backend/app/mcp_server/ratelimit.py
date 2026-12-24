"""Per-grant call limits for MCP tools (docs/mcp-design.md 13.7, D13).

A sliding window per grant: at most ``per_minute`` calls in any ``window``
seconds (60 unless set; writes use an hour) and ``per_day`` in any 24 hours.
In memory, so best effort: it resets on restart, which the single-replica
deployment accepts (like the sign-in throttle).
Separate from authentication, which refuses bad tokens before any tool runs.

The event loop is single-threaded and check() never awaits, so a check and
its increment cannot interleave with another request's.
"""

from __future__ import annotations

import logging
import math
import time
from collections import OrderedDict, deque

logger = logging.getLogger("typecast.mcp")

MINUTE = 60.0
DAY = 86_400.0
MAX_TRACKED = 10_000


class GrantRateLimiter:
    def __init__(
        self,
        per_minute: int = 60,
        per_day: int = 1000,
        *,
        clock=time.monotonic,
        window: float = MINUTE,
        name: str = "minute",
    ):
        self.per_minute = per_minute
        self.per_day = per_day
        self.clock = clock
        self.window = window
        self.name = name
        self._calls: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, grant_id: str) -> int | None:
        """Record a call and return None, or return seconds to wait without recording."""
        now = self.clock()
        calls = self._calls.get(grant_id)
        if calls is None:
            calls = self._calls[grant_id] = deque()
            if len(self._calls) > MAX_TRACKED:
                self._calls.popitem(last=False)  # bounded: forget the longest-idle grant
        self._calls.move_to_end(grant_id)
        while calls and now - calls[0] >= DAY:
            calls.popleft()
        recent = sum(1 for t in calls if now - t < self.window)
        if recent >= self.per_minute:
            oldest_recent = next(t for t in calls if now - t < self.window)
            return self._wait(oldest_recent + self.window - now, grant_id, self.name)
        if len(calls) >= self.per_day:
            return self._wait(calls[0] + DAY - now, grant_id, "day")
        calls.append(now)
        return None

    @staticmethod
    def _wait(seconds: float, grant_id: str, window: str) -> int:
        wait = max(1, math.ceil(seconds))
        logger.warning("MCP rate limit (%s) for grant %s; retry in %ds", window, grant_id, wait)
        return wait

    def reset(self) -> None:
        self._calls.clear()
