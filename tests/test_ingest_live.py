"""Live: ingest one real company into a temporary store, twice."""

import asyncio
from pathlib import Path

import pytest

from fundamentals.config import ConfigError, load_settings
from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.companyfacts import ACCEPTANCE
from fundamentals.ingest.run import ingest
from fundamentals.store.facts import FactStore
from fundamentals.universe.build import UniverseMember

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.live


def test_live_ingest_aapl_is_idempotent_with_full_provenance(tmp_path):
    try:
        settings = load_settings(
            next((p for n in (".env", "myenv.env") if (p := REPO / n).is_file()), None)
        )
    except ConfigError as e:
        pytest.skip(f"live SEC test needs SEC_USER_AGENT: {e}")
    member = UniverseMember("AAPL", "0000320193", None, "large_cap")
    store = FactStore(tmp_path)

    async def go():
        async with EdgarClient(settings.sec_user_agent, tmp_path) as c:
            return await ingest(c, store, [member]), await ingest(c, store, [member])

    first, second = asyncio.run(go())
    assert first[0].inserted == first[0].source_rows > 10_000
    assert second[0].inserted == 0
    t = store.read()
    for col in ("accession", "filed_at", "form", "filed_date", "value"):
        assert t[col].null_count == 0, col
    assert set(t["filed_at_source"].to_pylist()) == {ACCEPTANCE}
    assert "EntityCommonStockSharesOutstanding" in set(t["tag"].to_pylist())
