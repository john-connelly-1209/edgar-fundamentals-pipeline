"""The one and only way this project talks to SEC.

Every request: declared User-Agent, `Accept-Encoding: gzip, deflate`, passes the
global rate limiter (retries included), is retried with exponential backoff on
429/5xx/transport errors honoring `Retry-After`, and is logged (URL, status,
bytes, latency, cache hit/miss) to the `fundamentals.edgar` logger and to
`<data_dir>/logs/edgar_requests.jsonl`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from fundamentals.config import Settings, validate_user_agent
from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import CachePolicy, Kind, RawCache
from fundamentals.edgar.ratelimit import DEFAULT_RATE, RateLimiter

log = logging.getLogger("fundamentals.edgar")

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class EdgarError(Exception):
    """Base class for every error the client raises."""


class EdgarHTTPError(EdgarError):
    """Non-retryable HTTP status (e.g. 404)."""

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"HTTP {status} for {url}")
        self.url, self.status = url, status


class RetriesExhausted(EdgarError):
    def __init__(self, url: str, attempts: int, last: str) -> None:
        super().__init__(f"gave up on {url} after {attempts} attempts; last error: {last}")
        self.url, self.attempts, self.last = url, attempts, last


class RetryAfterTooLong(EdgarError):
    """SEC asked us to wait longer than `max_retry_after`; we stop rather than wait less."""

    def __init__(self, url: str, seconds: float) -> None:
        super().__init__(f"SEC asked to retry {url} after {seconds:.0f}s; exceeds the cap")
        self.url, self.seconds = url, seconds


class CircuitOpen(EdgarError):
    def __init__(self, until: float) -> None:
        super().__init__(
            f"circuit breaker open after repeated failures; retry after {time.ctime(until)}"
        )
        self.until = until


class EdgarClient:
    def __init__(
        self,
        user_agent: str | None,
        data_dir: str | Path,
        *,
        limiter: RateLimiter | None = None,
        rate: float = DEFAULT_RATE,
        cache_policy: CachePolicy | None = None,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        backoff_cap: float = 30.0,
        max_retry_after: float = 120.0,
        breaker_threshold: int = 10,
        breaker_cooldown: float = 60.0,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        # Refuse to exist without a valid declared User-Agent.
        self.user_agent = validate_user_agent(user_agent)
        self.data_dir = Path(data_dir)
        self.limiter = limiter or RateLimiter(rate)
        self.cache = RawCache(self.data_dir / "raw", cache_policy)
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.max_retry_after = max_retry_after
        self.breaker_threshold = breaker_threshold
        self.breaker_cooldown = breaker_cooldown
        self._sleep = sleep
        self._consecutive_failures = 0
        self._open_until = 0.0
        self.request_log_path = self.data_dir / "logs" / "edgar_requests.jsonl"
        self.request_log_path.parent.mkdir(parents=True, exist_ok=True)
        self._http = httpx.AsyncClient(
            headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> EdgarClient:
        return cls(settings.sec_user_agent, settings.data_dir, **kwargs)

    async def __aenter__(self) -> EdgarClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---- public endpoints -------------------------------------------------

    async def get_submissions(self, cik: int | str, *, refresh: bool = False) -> dict:
        return json.loads(
            await self.get(endpoints.submissions_url(cik), Kind.JSON, refresh=refresh)
        )

    async def get_companyfacts(self, cik: int | str, *, refresh: bool = False) -> dict:
        url = endpoints.companyfacts_url(cik)
        return json.loads(await self.get(url, Kind.JSON, refresh=refresh))

    async def get_daily_index(self, day: date, *, refresh: bool = False) -> str:
        url = endpoints.daily_form_index_url(day)
        return (await self.get(url, Kind.INDEX, refresh=refresh)).decode("latin-1")

    async def get_quarterly_index(self, year: int, quarter: int, *, refresh: bool = False) -> str:
        url = endpoints.quarterly_form_index_url(year, quarter)
        return (await self.get(url, Kind.INDEX, refresh=refresh)).decode("latin-1")

    async def get_document(self, url: str, filed_date: date, *, refresh: bool = False) -> bytes:
        return await self.get(url, Kind.DOCUMENT, filed_date=filed_date, refresh=refresh)

    async def download_bulk(self, name: str, *, refresh: bool = False) -> Path:
        """Stream a nightly bulk ZIP to the cache; return its path. Never held in memory."""
        url = endpoints.bulk_url(name)
        if not refresh and (hit := self.cache.get(Kind.BULK, url)) is not None:
            self._log(url, hit.meta["status"], hit.meta["bytes"], None, 0.0, "hit", 0)
            return hit.body_path
        body_path, _ = self.cache.paths(Kind.BULK, url)
        body_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = body_path.with_suffix(".body.tmp")

        async def attempt() -> tuple[int, int, int, str]:
            async with self._http.stream("GET", url) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    return resp.status_code, 0, 0, resp.headers.get("Retry-After", "")
                with tmp.open("wb") as f:
                    async for chunk in resp.aiter_bytes(1 << 20):
                        f.write(chunk)
                return 200, tmp.stat().st_size, resp.num_bytes_downloaded, ""

        await self._with_retries(url, attempt)
        os.replace(tmp, body_path)
        return self.cache.commit(Kind.BULK, url, status=200).body_path

    # ---- core -------------------------------------------------------------

    async def get(
        self,
        url: str,
        kind: Kind,
        *,
        filed_date: date | None = None,
        refresh: bool = False,
    ) -> bytes:
        cacheable = self.cache.policy.should_cache(kind, filed_date)
        if cacheable and not refresh and (hit := self.cache.get(kind, url)) is not None:
            self._log(url, hit.meta["status"], hit.meta["bytes"], None, 0.0, "hit", 0)
            return hit.read_bytes()

        content = b""

        async def attempt() -> tuple[int, int, int, str]:
            nonlocal content
            resp = await self._http.get(url)
            content = resp.content
            return (
                resp.status_code,
                len(content),
                resp.num_bytes_downloaded,
                resp.headers.get("Retry-After", ""),
            )

        await self._with_retries(url, attempt, cache_state="miss" if cacheable else "bypass")
        if cacheable:
            self.cache.put(kind, url, content, status=200, filed_date=filed_date)
        return content

    async def _with_retries(
        self,
        url: str,
        attempt: Callable[[], Awaitable[tuple[int, int, int, str]]],
        cache_state: str = "miss",
    ) -> None:
        """Run `attempt` until it returns 200. Each try passes the rate limiter."""
        last = ""
        for n in range(self.max_retries + 1):
            self._check_breaker()
            await self.limiter.acquire_async()
            start = time.perf_counter()
            retry_after = ""
            try:
                status, nbytes, wire, retry_after = await attempt()
            except httpx.TransportError as e:
                status, nbytes, wire, last = 0, 0, 0, f"{type(e).__name__}: {e}"
            latency = time.perf_counter() - start
            self._log(url, status, nbytes, wire, latency, cache_state, n + 1)

            if status == 200:
                self._consecutive_failures = 0
                return
            if status and status not in RETRYABLE_STATUS:
                raise EdgarHTTPError(url, status)

            last = last if status == 0 else f"HTTP {status}"
            self._record_failure()
            if n == self.max_retries:
                break
            delay = self._backoff(n)
            if (ra := parse_retry_after(retry_after)) is not None:
                if ra > self.max_retry_after:
                    raise RetryAfterTooLong(url, ra)
                delay = max(delay, ra)
            log.warning("retrying %s in %.1fs after %s (attempt %d)", url, delay, last, n + 1)
            await self._sleep(delay)
        raise RetriesExhausted(url, self.max_retries + 1, last)

    def _backoff(self, n: int) -> float:
        return min(self.backoff_cap, self.backoff_base * 2**n) * (0.5 + random.random() / 2)

    def _check_breaker(self) -> None:
        if self._open_until and time.time() < self._open_until:
            raise CircuitOpen(self._open_until)
        # Cooldown over: half-open. One more failure re-opens immediately.

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.breaker_threshold:
            self._open_until = time.time() + self.breaker_cooldown
            self._consecutive_failures = self.breaker_threshold - 1
            log.error("circuit breaker opened for %.0fs", self.breaker_cooldown)

    def _log(
        self,
        url: str,
        status: int,
        nbytes: int,
        wire: int | None,
        latency: float,
        cache: str,
        attempt: int,
    ) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(),
            "url": url,
            "status": status,
            "bytes": nbytes,
            "wire_bytes": wire,
            "latency_ms": round(latency * 1000, 1),
            "cache": cache,
            "attempt": attempt,
            "user_agent": None if cache == "hit" else self.user_agent,
        }
        log.info("%s %s %s %dB %.0fms", cache, status, url, nbytes, latency * 1000)
        with self.request_log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After is either delta-seconds or an HTTP-date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
