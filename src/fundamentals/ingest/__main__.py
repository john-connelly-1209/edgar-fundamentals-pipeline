"""python -m fundamentals.ingest — Stage 3: ingest Tier 1 companyfacts, then validate.

Runs the ingest twice (the second pass must insert zero rows), checks provenance
columns, writes per-company counts to reports/stage_03_counts.csv and spot-checks
revenue and total assets for 5 companies against the filings' own HTML.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import sys
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.run import (
    counts_by_company,
    form_distribution,
    ingest,
    null_provenance,
    taxonomy_distribution,
)
from fundamentals.ingest.spotcheck import check_fact
from fundamentals.store.facts import FactStore
from fundamentals.store.tables import connect
from fundamentals.universe.build import load_members

SPOT_TICKERS = [
    "AAPL",
    "GE",
    "PLUG",
    "LWAY",
    "BBBY",
]  # large, divestiture, restated, micro, bankrupt
REVENUE_TAGS = [
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
]


async def primary_document(client: EdgarClient, cik: str, accession: str) -> str:
    sub = await client.get_submissions(cik)
    pages = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):
        pages.append(
            json.loads(await client.get(endpoints.submissions_page_url(f["name"]), Kind.JSON))
        )
    for p in pages:
        for a, doc in zip(p["accessionNumber"], p["primaryDocument"], strict=True):
            if a == accession:
                return doc
    raise LookupError(f"{accession} not in submissions for {cik}")


async def spot_checks(client: EdgarClient, data_dir: Path, members) -> list:
    con = connect(data_dir)
    by_ticker = {m.ticker: m for m in members}
    results = []
    for t in SPOT_TICKERS:
        cik = by_ticker[t].cik
        accn, filed = con.execute(
            "select accession, filed_date from facts_raw where cik = ? and form = '10-K' "
            "order by filed_at desc limit 1",
            [cik],
        ).fetchone()
        doc = await primary_document(client, cik, accn)
        # Revenue: the filing's own fiscal-year value under the first revenue tag it uses.
        rev = None
        for tag in REVENUE_TAGS:
            rev = con.execute(
                "select tag, period_start, period_end, value from facts_raw "
                "where cik = ? and accession = ? and taxonomy = 'us-gaap' and tag = ? "
                "and period_type = 'duration' and period_end - period_start > 350 "
                "order by period_end desc limit 1",
                [cik, accn, tag],
            ).fetchone()
            if rev:
                break
        assets = con.execute(
            "select tag, period_start, period_end, value from facts_raw "
            "where cik = ? and accession = ? and taxonomy = 'us-gaap' and tag = 'Assets' "
            "order by period_end desc limit 1",
            [cik, accn],
        ).fetchone()
        for fact in (rev, assets):
            if fact is None:
                results.append((t, None))
                continue
            tag, start, end, value = fact
            results.append(
                (
                    t,
                    await check_fact(
                        client, t, cik, accn, doc, filed, f"us-gaap:{tag}", start, end, value
                    ),
                )
            )
    return results


async def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    settings = load_settings()
    members = load_members(Path("config") / "universe_tier1.csv")
    store = FactStore(settings.data_dir)
    ok = True
    async with EdgarClient.from_settings(settings) as client:
        first = await ingest(client, store, members)
        second = await ingest(client, store, members)
        spots = await spot_checks(client, settings.data_dir, members)

    total_rows = sum(r.source_rows for r in first)
    print(
        f"pass 1: {sum(r.inserted for r in first):,} rows inserted from {total_rows:,} source facts"
    )
    print(f"pass 2: {sum(r.inserted for r in second):,} rows inserted (idempotency target: 0)")
    ok &= all(r.inserted == 0 for r in second)
    stored = store.read(columns=["fact_id"]).num_rows
    print(f"stored rows: {stored:,}")

    counts = counts_by_company(settings.data_dir)
    ingested = {c[0] for c in counts}
    missing = [m.ticker for m in members if m.cik not in ingested]
    print(f"companies ingested: {len(ingested)}/{len(members)} {missing or ''}")
    ok &= not missing

    nulls = null_provenance(store)
    print(f"null provenance: {nulls}")
    ok &= not any(nulls.values())

    con = connect(settings.data_dir)
    fallback = con.execute(
        "select count(*) from facts_raw where filed_at_source != 'submissions.acceptanceDateTime'"
    ).fetchone()[0]
    print(f"rows with fallback filed_at: {fallback}")
    # SEC can grant a filing-date adjustment (Reg S-T Rule 13(b)): the official filing
    # date is earlier than the actual acceptance. filed_at keeps the later acceptance
    # time (when the data was public), so these are listed, not treated as errors.
    adjusted = con.execute(
        "select accession, cik, filed_date, strftime(filed_at, '%Y-%m-%d %H:%M:%SZ'), count(*) "
        "from facts_raw where cast(filed_at at time zone 'America/New_York' as date) > filed_date "
        "group by all order by 1"
    ).fetchall()
    print(f"filings accepted after their official filing date: {len(adjusted)}")
    for accn, cik, fd, fa, n in adjusted:
        print(f"    {accn} (cik {cik}): filing date {fd}, accepted {fa}, {n} facts")

    print("\ntaxonomies:", taxonomy_distribution(store))
    print("forms:", form_distribution(settings.data_dir)[:12])

    tickers = {m.cik: m.ticker for m in members}
    out = Path("reports") / "stage_03_counts.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "ticker",
                "cik",
                "rows",
                "10-K",
                "10-Q",
                "amendments",
                "other_forms",
                "filings",
                "tags",
                "first_period",
                "last_period",
            ]
        )
        for c in counts:
            w.writerow([tickers[c[0]], *c])
    print(f"wrote {out}")

    print("\nspot checks (stored value vs. inline XBRL in the filing's HTML):")
    for t, s in spots:
        if s is None:
            print(f"  {t}: no fact found to check")
            ok = False
            continue
        ok &= s.matched
        shown = ", ".join(
            f"'{d.text}' x10^{d.scale}{' neg' if d.negative else ''}" for d in s.displayed
        )
        print(
            f"  [{'MATCH' if s.matched else 'MISMATCH'}] {t} {s.concept} {s.period}: "
            f"stored {s.stored:,} | shown {shown or 'not found'}\n      {s.url}"
        )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
