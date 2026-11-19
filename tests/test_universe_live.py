"""Live: run the real builder on the ticker-reuse reference companies."""

import asyncio
from pathlib import Path

import pytest

from fundamentals.config import ConfigError, load_settings
from fundamentals.edgar.client import EdgarClient
from fundamentals.universe.build import REUSE_CASES, build_universe, load_reference_ciks
from fundamentals.universe.history import resolve

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def build():
    try:
        settings = load_settings(
            next((p for n in (".env", "myenv.env") if (p := REPO / n).is_file()), None)
        )
    except ConfigError as e:
        pytest.skip(f"live SEC test needs SEC_USER_AGENT: {e}")
    refs = load_reference_ciks(REPO / "config" / "reference_ciks.csv")

    async def go():
        # Repo data dir so the (immutable) cover pages come from the shared cache.
        async with EdgarClient.from_settings(settings) as c:
            return await build_universe(c, [], refs, with_float=False)

    return asyncio.run(go())


@pytest.mark.parametrize("ticker, on, want", REUSE_CASES)
def test_reused_ticker_resolves_by_date(build, ticker, on, want):
    assert resolve(build.ticker_history, ticker, on) == {want}
