import asyncio
import json
import random
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from fundamentals.config import ConfigError
from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import (
    CircuitOpen,
    EdgarClient,
    EdgarError,
    EdgarHTTPError,
    RetriesExhausted,
    RetryAfterTooLong,
    parse_retry_after,
)
from fundamentals.edgar.ratelimit import RateLimiter

UA = "Test Suite test@example.com"


class Recorder:
    """Mock SEC: replays scripted responses and records every request."""

    def __init__(self, responses=None, default=None):
        self.responses = list(responses or [])
        self.default = default or (lambda req: httpx.Response(200, json={"ok": True}))
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        nxt = self.responses.pop(0) if self.responses else self.default
        if isinstance(nxt, Exception):
            raise nxt
        return nxt(request) if callable(nxt) else nxt


class Sleeps:
    def __init__(self):
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_client(tmp_path, recorder, **kw):
    kw.setdefault("limiter", RateLimiter(10, state_file=tmp_path / "rl.state"))
    kw.setdefault("sleep", Sleeps())
    return EdgarClient(UA, tmp_path / "data", transport=httpx.MockTransport(recorder), **kw)


def run(coro):
    return asyncio.run(coro)


# ---- construction ---------------------------------------------------------


@pytest.mark.parametrize("ua", [None, "", "  ", "No Email Here", "only@example.com"])
def test_client_refuses_to_construct_without_valid_user_agent(ua, tmp_path):
    with pytest.raises(ConfigError):
        EdgarClient(ua, tmp_path)


def test_client_rejects_rate_above_sec_limit(tmp_path):
    with pytest.raises(ValueError):
        EdgarClient(UA, tmp_path, rate=11)


# ---- headers, cache, logging ---------------------------------------------


def test_every_request_carries_user_agent_and_encoding(tmp_path):
    rec = Recorder()

    async def go():
        async with make_client(tmp_path, rec) as c:
            await c.get_submissions(320193)
            await c.get_companyfacts("0000789019")
            await c.get_daily_index(date(2025, 11, 3))

    run(go())
    assert len(rec.requests) == 3
    for req in rec.requests:
        assert req.headers["User-Agent"] == UA
        assert req.headers["Accept-Encoding"] == "gzip, deflate"


def test_second_fetch_is_cache_hit_and_logged(tmp_path):
    rec = Recorder()

    async def go():
        async with make_client(tmp_path, rec) as c:
            a = await c.get_submissions(320193)
            b = await c.get_submissions(320193)
            return c, a, b

    c, a, b = run(go())
    assert a == b == {"ok": True}
    assert len(rec.requests) == 1
    lines = [json.loads(x) for x in c.request_log_path.read_text().splitlines()]
    assert [x["cache"] for x in lines] == ["miss", "hit"]
    first = lines[0]
    assert first["url"] == endpoints.submissions_url(320193)
    assert first["status"] == 200 and first["bytes"] > 0 and first["latency_ms"] >= 0
    assert first["user_agent"] == UA


def test_refresh_bypasses_cache(tmp_path):
    rec = Recorder()

    async def go():
        async with make_client(tmp_path, rec) as c:
            await c.get_submissions(1)
            await c.get_submissions(1, refresh=True)

    run(go())
    assert len(rec.requests) == 2


def test_document_cache_uses_rolling_window(tmp_path):
    rec = Recorder(default=lambda r: httpx.Response(200, content=b"<html/>"))
    old = date.today() - timedelta(days=365 * 6)
    recent = date.today() - timedelta(days=30)
    old_url = "https://www.sec.gov/Archives/edgar/data/1/old.htm"
    new_url = "https://www.sec.gov/Archives/edgar/data/1/new.htm"

    async def go():
        async with make_client(tmp_path, rec) as c:
            for _ in range(2):
                await c.get_document(old_url, old)
                await c.get_document(new_url, recent)
            return c

    c = run(go())
    urls = [str(r.url) for r in rec.requests]
    assert urls.count(old_url) == 2  # outside window: never cached
    assert urls.count(new_url) == 1
    # Prune evicts once the document ages out of the window.
    assert c.cache.prune(today=recent + timedelta(days=365 * 5)) == 1
    assert c.cache.get(Kind.DOCUMENT, new_url) is None


def test_bulk_download_streams_to_disk_and_caches(tmp_path):
    payload = b"PK" + bytes(range(256)) * 5000
    rec = Recorder(default=lambda r: httpx.Response(200, content=payload))

    async def go():
        async with make_client(tmp_path, rec) as c:
            p1 = await c.download_bulk("submissions")
            p2 = await c.download_bulk("submissions")
            return p1, p2

    p1, p2 = run(go())
    assert p1 == p2 and p1.read_bytes() == payload
    assert len(rec.requests) == 1
    assert str(rec.requests[0].url) == endpoints.BULK_ARCHIVES["submissions"]


def test_bulk_download_retries_on_503(tmp_path):
    rec = Recorder([httpx.Response(503)], default=lambda r: httpx.Response(200, content=b"PKzip"))

    async def go():
        async with make_client(tmp_path, rec) as c:
            return await c.download_bulk("companyfacts")

    assert run(go()).read_bytes() == b"PKzip"
    assert len(rec.requests) == 2


# ---- retries / backoff / breaker -----------------------------------------


def test_503_then_success_retries_with_backoff(tmp_path):
    rec = Recorder([httpx.Response(503), httpx.Response(503)])
    sleeps = Sleeps()

    async def go():
        async with make_client(tmp_path, rec, sleep=sleeps, backoff_base=1.0) as c:
            return await c.get_submissions(1)

    assert run(go()) == {"ok": True}
    assert len(rec.requests) == 3
    assert len(sleeps.calls) == 2
    assert 0.5 <= sleeps.calls[0] <= 1.0 and 1.0 <= sleeps.calls[1] <= 2.0  # exponential + jitter


def test_429_honors_retry_after_seconds(tmp_path):
    rec = Recorder([httpx.Response(429, headers={"Retry-After": "7"})])
    sleeps = Sleeps()

    async def go():
        async with make_client(tmp_path, rec, sleep=sleeps) as c:
            return await c.get_submissions(1)

    assert run(go()) == {"ok": True}
    assert sleeps.calls == [7.0]


def test_retry_after_http_date():
    when = datetime.now(UTC) + timedelta(seconds=30)
    assert 25 <= parse_retry_after(format_datetime(when, usegmt=True)) <= 31
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after("") is None
    assert parse_retry_after("garbage") is None


def test_retry_after_longer_than_cap_raises_clean_error(tmp_path):
    rec = Recorder([httpx.Response(429, headers={"Retry-After": "600"})])

    async def go():
        async with make_client(tmp_path, rec, max_retry_after=120) as c:
            await c.get_submissions(1)

    with pytest.raises(RetryAfterTooLong):
        run(go())


def test_persistent_503_raises_retries_exhausted(tmp_path):
    rec = Recorder(default=lambda r: httpx.Response(503))

    async def go():
        async with make_client(tmp_path, rec, max_retries=3) as c:
            await c.get_submissions(1)

    with pytest.raises(RetriesExhausted) as ei:
        run(go())
    assert ei.value.attempts == 4 and len(rec.requests) == 4
    assert "503" in str(ei.value)


def test_404_is_not_retried(tmp_path):
    rec = Recorder(default=lambda r: httpx.Response(404))

    async def go():
        async with make_client(tmp_path, rec) as c:
            await c.get_daily_index(date(2025, 11, 1))  # a Saturday

    with pytest.raises(EdgarHTTPError) as ei:
        run(go())
    assert ei.value.status == 404 and len(rec.requests) == 1


def test_transport_error_is_retried(tmp_path):
    rec = Recorder([httpx.ConnectError("boom")])

    async def go():
        async with make_client(tmp_path, rec) as c:
            return await c.get_submissions(1)

    assert run(go()) == {"ok": True}
    assert len(rec.requests) == 2


def test_circuit_breaker_opens_and_stops_calling_sec(tmp_path):
    rec = Recorder(default=lambda r: httpx.Response(503))

    async def go():
        async with make_client(
            tmp_path, rec, max_retries=0, breaker_threshold=3, breaker_cooldown=60
        ) as c:
            for _ in range(3):
                with pytest.raises(RetriesExhausted):
                    await c.get_submissions(1)
            with pytest.raises(CircuitOpen):
                await c.get_submissions(1)

    run(go())
    assert len(rec.requests) == 3  # the 4th never reached the network


def test_circuit_breaker_half_opens_after_cooldown(tmp_path):
    rec = Recorder([httpx.Response(503)] * 2)

    async def go():
        async with make_client(
            tmp_path, rec, max_retries=0, breaker_threshold=2, breaker_cooldown=0.05
        ) as c:
            for _ in range(2):
                with pytest.raises(RetriesExhausted):
                    await c.get_submissions(1)
            with pytest.raises(CircuitOpen):
                await c.get_submissions(1)
            await asyncio.sleep(0.1)
            return await c.get_submissions(1)

    assert run(go()) == {"ok": True}


def test_storm_of_429_and_503_produces_no_unhandled_exceptions(tmp_path):
    rng = random.Random(42)

    def flaky(request):
        roll = rng.random()
        if roll < 0.3:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if roll < 0.6:
            return httpx.Response(503)
        return httpx.Response(200, json={"url": str(request.url)})

    rec = Recorder(default=flaky)

    async def go():
        async with make_client(tmp_path, rec, max_retries=6, breaker_threshold=1000) as c:
            return await asyncio.gather(
                *(c.get_submissions(i, refresh=True) for i in range(1, 31)),
                return_exceptions=True,
            )

    results = run(go())
    unhandled = [
        r for r in results if isinstance(r, BaseException) and not isinstance(r, EdgarError)
    ]
    assert unhandled == []
    assert sum(isinstance(r, dict) for r in results) >= 25


# ---- endpoints -------------------------------------------------------------


def test_endpoint_urls():
    assert endpoints.normalize_cik("CIK320193") == "0000320193"
    assert endpoints.submissions_url(320193) == (
        "https://data.sec.gov/submissions/CIK0000320193.json"
    )
    assert endpoints.companyfacts_url("789019") == (
        "https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json"
    )
    assert endpoints.daily_form_index_url(date(2025, 11, 3)) == (
        "https://www.sec.gov/Archives/edgar/daily-index/2025/QTR4/form.20251103.idx"
    )
    assert endpoints.quarterly_form_index_url(2024, 1) == (
        "https://www.sec.gov/Archives/edgar/full-index/2024/QTR1/form.idx"
    )
    with pytest.raises(ValueError):
        endpoints.normalize_cik("12345678901")
    with pytest.raises(ValueError):
        endpoints.bulk_url("nope")
