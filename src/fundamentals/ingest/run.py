"""Ingest companyfacts for a universe into facts_raw, and Stage 3 validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.compute as pc

from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.companyfacts import build_company_table
from fundamentals.store.facts import FactStore
from fundamentals.store.tables import connect
from fundamentals.universe.build import UniverseMember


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


def null_provenance(store: FactStore) -> dict[str, int]:
    t = store.read(columns=["accession", "filed_at", "form", "filed_date"])
    return {c: t[c].null_count for c in t.column_names}


def counts_by_company(data_dir: str | Path) -> list[tuple]:
    sql = """
        select cik, count(*) rows,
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
