"""Live integration test against SEC. Skipped when SEC_USER_AGENT is not configured.

Run alone with: python -m pytest -m live -s
"""

import asyncio
import json
import time
from datetime import date
from pathlib import Path

import httpx
import pytest

from fundamentals.config import ConfigError, load_settings
from fundamentals.edgar.client import EdgarClient
from fundamentals.edgar.ratelimit import max_in_window

REPO = Path(__file__).resolve().parent.parent
CIKS = {"AAPL": 320193, "MSFT": 789019, "PANW": 1327567}
INDEX_DAY = date(2025, 11, 3)

pytestmark = pytest.mark.live


class RecordingTransport(httpx.AsyncBaseTransport):
    """Real network transport that records what actually goes on the wire."""

    def __init__(self):
        self.inner = httpx.AsyncHTTPTransport()
        self.sent: list[tuple[float, str, str | None]] = []

    async def handle_async_request(self, request):
        self.sent.append((time.time(), str(request.url), request.headers.get("User-Agent")))
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


@pytest.fixture(scope="module")
def settings():
    try:
        return load_settings(
            next((p for n in (".env", "myenv.env") if (p := REPO / n).is_file()), None)
        )
    except ConfigError as e:
        pytest.skip(f"live SEC test needs SEC_USER_AGENT: {e}")


def test_live_fetch_and_cache(settings, tmp_path):
    transport = RecordingTransport()

    async def fetch_all(c):
        jobs = []
        for cik in CIKS.values():
            jobs += [c.get_submissions(cik), c.get_companyfacts(cik)]
        jobs.append(c.get_daily_index(INDEX_DAY))
        return await asyncio.gather(*jobs)

    async def go():
        async with EdgarClient(settings.sec_user_agent, tmp_path, transport=transport) as c:
            first = await fetch_all(c)
            n_network = len(transport.sent)
            second = await fetch_all(c)
            return c, first, second, n_network

    c, first, second, n_network = asyncio.run(go())

    # Content sanity
    subs = {name: first[2 * i] for i, name in enumerate(CIKS)}
    facts = {name: first[2 * i + 1] for i, name in enumerate(CIKS)}
    for name, cik in CIKS.items():
        assert int(subs[name]["cik"]) == cik
        assert int(facts[name]["cik"]) == cik
        assert "us-gaap" in facts[name]["facts"]
    assert "Form Type" in first[-1]

    # Second pass entirely from cache
    assert first == second
    assert n_network == len(transport.sent) == 7
    log = [json.loads(x) for x in c.request_log_path.read_text().splitlines()]
    assert [x["cache"] for x in log[-7:]] == ["hit"] * 7

    # Every request on the wire carried the declared User-Agent
    assert all(ua == settings.sec_user_agent for _, _, ua in transport.sent)
    peak = max_in_window([t for t, _, _ in transport.sent])
    assert peak <= 10

    print("\nLIVE RESULTS")
    print(
        f"network requests: {len(transport.sent)}, with User-Agent: "
        f"{sum(ua == settings.sec_user_agent for *_, ua in transport.sent)}"
    )
    print(f"peak requests in any 1s window: {peak}")
    for x in log:
        print(
            f"  {x['cache']:<5} {x['status']} {x['bytes']:>10}B {x['latency_ms']:>8}ms {x['url']}"
        )
