"""Ingest companyfacts and filing-level XBRL for a universe into facts_raw; Stage 3 checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.compute as pc

from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.companyfacts import build_company_table
from fundamentals.ingest.filing_xbrl import FilingIngest, ingest_company_filings
from fundamentals.store.facts import FactStore
from fundamentals.store.tables import connect
from fundamentals.universe.build import UniverseMember

# Standard (non-company) taxonomy names, as facts_raw stores them. Anything else
# is a company extension prefix.
STANDARD_TAXONOMIES = (
    "us-gaap", "us-gaap-sup", "dei", "srt", "ecd", "ffd", "invest", "rxp", "cyd", "country",
    "currency", "exch", "naics", "sic", "stpr", "ifrs-full",
)  # fmt: skip
STANDARD_SQL = "(" + ",".join(f"'{t}'" for t in STANDARD_TAXONOMIES) + ")"


@dataclass(frozen=True)
class IngestResult:
    ticker: str
    cik: str
    source_rows: int
    inserted: int


async def ingest(
    client: EdgarClient, store: FactStore, members: list[UniverseMember]
) -> list[IngestResult]:
    ingested_at = datetime.now(UTC)
    out = []
    for m in members:  # sequential: parsing is CPU-bound and inputs are cached
        table = await build_company_table(client, m.cik, ingested_at)
        out.append(IngestResult(m.ticker, m.cik, table.num_rows, store.append(m.cik, table)))
    return out


async def ingest_filings(
    client: EdgarClient, store: FactStore, members: list[UniverseMember]
) -> list[FilingIngest]:
    """Filing-level XBRL (extension + dimensional facts). Run after companyfacts."""
    ingested_at = datetime.now(UTC)
    return [
        await ingest_company_filings(client, store, m.ticker, m.cik, ingested_at) for m in members
    ]


def null_provenance(store: FactStore) -> dict[str, int]:
    t = store.read(columns=["accession", "filed_at", "form", "filed_date"])
    return {c: t[c].null_count for c in t.column_names}


def counts_by_company(data_dir: str | Path) -> list[tuple]:
    sql = f"""
        select cik, count(*) rows,
               count(*) filter (where source = 'companyfacts') companyfacts,
               count(*) filter (where source = 'filing_xbrl') filing_xbrl,
               count(*) filter (where dimensions is not null) dimensional,
               count(*) filter (where taxonomy not in {STANDARD_SQL}) extension,
               count(*) filter (where form = '10-K') k10,
               count(*) filter (where form = '10-Q') q10,
               count(*) filter (where form in ('10-K/A', '10-Q/A')) amend,
               count(*) filter (where form not in ('10-K','10-Q','10-K/A','10-Q/A')) other,
               count(distinct accession) filings,
               count(distinct tag) tags,
               min(period_end) first_period, max(period_end) last_period
        from facts_raw group by cik order by cik
    """
    return connect(data_dir).execute(sql).fetchall()


def form_distribution(data_dir: str | Path) -> list[tuple]:
    return (
        connect(data_dir)
        .execute("select form, count(*) n from facts_raw group by 1 order by 2 desc")
        .fetchall()
    )


def taxonomy_distribution(store: FactStore) -> dict[str, int]:
    t = store.read(columns=["taxonomy"])
    vc = pc.value_counts(t["taxonomy"]).to_pylist()
    return {d["values"]: d["counts"] for d in sorted(vc, key=lambda d: -d["counts"])}
