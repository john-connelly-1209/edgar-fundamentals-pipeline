"""Global token-bucket rate limiter shared by every coroutine, thread and process.

SEC fair access allows at most 10 requests/second per client, across everything
we run. The bucket state lives in a small file guarded by a file lock, so all
processes on this machine draw from the same bucket.

The bucket holds a single token that refills every 1/rate seconds; its state is
one timestamp, the earliest time the next grant is allowed. A caller takes the
lock, and if that time has passed it records "now + 1/rate" and proceeds;
otherwise it sleeps until then and tries again. Grants are decided against the
clock at grant time, never reserved in advance, so a stalled event loop cannot
release a backlog of slots at once: any two grants are >= 1/rate apart and any
1-second window holds at most `rate` grants.
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
import time
from pathlib import Path

from filelock import FileLock

SEC_MAX_RATE = 10.0
DEFAULT_RATE = 8.0
DEFAULT_STATE_FILE = Path(tempfile.gettempdir()) / "fundamentals_sec_ratelimit.state"


class RateLimiter:
    def __init__(
        self,
        rate: float = DEFAULT_RATE,
        *,
        state_file: str | Path = DEFAULT_STATE_FILE,
    ) -> None:
        if not 0 < rate <= SEC_MAX_RATE:
            raise ValueError(f"rate must be in (0, {SEC_MAX_RATE}] req/s for SEC; got {rate}")
        self.rate = rate
        self.interval = 1.0 / rate
        self.state_file = Path(state_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._file_lock = FileLock(str(self.state_file) + ".lock")
        self._thread_lock = threading.Lock()

    def try_acquire(self) -> tuple[float | None, float]:
        """One attempt. Returns (grant_time, 0.0) on success or (None, seconds_to_wait)."""
        with self._thread_lock, self._file_lock:
            now = time.time()
            next_allowed = self._read_next()
            if now >= next_allowed:
                self._write_next(now + self.interval)
                return now, 0.0
            return None, next_allowed - now

    def acquire(self) -> float:
        """Block until this caller may send one request; return the grant time."""
        while True:
            granted, wait = self.try_acquire()
            if granted is not None:
                return granted
            time.sleep(wait)

    async def acquire_async(self) -> float:
        """Await until this caller may send one request; return the grant time."""
        while True:
            granted, wait = self.try_acquire()
            if granted is not None:
                return granted
            await asyncio.sleep(wait)

    def _read_next(self) -> float:
        try:
            return float(self.state_file.read_text(encoding="ascii").strip() or 0.0)
        except (FileNotFoundError, ValueError):
            return 0.0

    def _write_next(self, t: float) -> None:
        self.state_file.write_text(repr(t), encoding="ascii")


def max_in_window(timestamps: list[float], window: float = 1.0) -> int:
    """Largest number of timestamps falling in any half-open window [t, t + window)."""
    ts = sorted(timestamps)
    best = start = 0
    for end, t in enumerate(ts):
        while t - ts[start] >= window:
            start += 1
        best = max(best, end - start + 1)
    return best
