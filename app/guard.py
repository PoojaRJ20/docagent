"""
Small in-memory guardrails for a public demo: per-IP rate limit, a global
daily cap, and a concurrency cap. In-memory is fine for a single-instance
free-tier deployment; use Redis if you ever scale horizontally.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import date

from . import config


class RunGuard:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque] = defaultdict(deque)
        self._day = date.today()
        self._day_count = 0
        self.slots = threading.BoundedSemaphore(config.MAX_CONCURRENT_RUNS)

    def check(self, ip: str) -> str | None:
        """Return an error message if this run must be refused, else None (and record it)."""
        now = time.time()
        with self._lock:
            if date.today() != self._day:
                self._day, self._day_count = date.today(), 0
            if self._day_count >= config.DAILY_RUN_CAP:
                return "The demo has reached its daily run limit. Please try again tomorrow."
            q = self._hits[ip]
            while q and now - q[0] > config.RATE_LIMIT_WINDOW_SECONDS:
                q.popleft()
            if len(q) >= config.RATE_LIMIT_RUNS:
                wait = int(config.RATE_LIMIT_WINDOW_SECONDS - (now - q[0])) + 1
                return f"Rate limit reached ({config.RATE_LIMIT_RUNS} runs per {config.RATE_LIMIT_WINDOW_SECONDS // 60} min). Try again in about {max(wait // 60, 1)} min."
            q.append(now)
            self._day_count += 1
        return None
