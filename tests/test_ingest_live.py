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


def test_live_filing_xbrl_adds_dimensional_and_extension_facts(tmp_path):
    """README D8/D13: newest 2 AAPL periodic filings, ingested twice."""
    from datetime import UTC, datetime

    from fundamentals.ingest.filing_xbrl import SOURCE, ingest_company_filings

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
            await ingest(c, store, [member])
            now = datetime.now(UTC)
            a = await ingest_company_filings(c, store, "AAPL", member.cik, now, limit=2)
            b = await ingest_company_filings(c, store, "AAPL", member.cik, now, limit=2)
            return a, b

    first, second = asyncio.run(go())
    assert first.parsed == 2 and not first.failed and not first.conflicts
    assert first.buckets["confirmed_exact"] > 500
    assert first.buckets["inserted_dimensional"] > 500
    assert first.buckets["inserted_extension"] > 10
    assert second.inserted == 0
    t = store.read(columns=["source", "taxonomy", "dimensions", "accession", "filed_at"])
    assert SOURCE in set(t["source"].to_pylist()) and "aapl" in set(t["taxonomy"].to_pylist())
    assert t["accession"].null_count == 0 and t["filed_at"].null_count == 0
