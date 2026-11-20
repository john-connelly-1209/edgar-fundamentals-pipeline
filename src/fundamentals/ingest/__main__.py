"""python -m fundamentals.ingest — Stage 3: ingest Tier 1 facts, then validate.

Sources, in order: companyfacts (standard non-dimensional facts), then every
periodic filing's own XBRL instance (extension and dimensional facts; README
D8/D13). Runs both twice (the second pass must insert zero rows), checks
provenance columns, cross-checks the two sources, writes per-company counts to
reports/stage_03_counts.csv and spot-checks facts for 5 companies against the
filings' own HTML: revenue, total assets, one extension fact and one
dimensional fact each.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import sys
from collections import Counter
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.run import (
    STANDARD_SQL,
    counts_by_company,
    form_distribution,
    ingest,
    ingest_filings,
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
SHARE_CLASS_TICKERS = ["GOOGL", "SHAK", "MBUU"]  # README D9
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
                "and dimensions is null and period_type = 'duration' "
                "and period_end - period_start > 350 "
                "order by period_end desc limit 1",
                [cik, accn, tag],
            ).fetchone()
            if rev:
                break
        assets = con.execute(
            "select tag, period_start, period_end, value from facts_raw "
            "where cik = ? and accession = ? and taxonomy = 'us-gaap' and tag = 'Assets' "
            "and dimensions is null order by period_end desc limit 1",
            [cik, accn],
        ).fetchone()
        # Extension fact: the largest non-dimensional company-specific value.
        ext = con.execute(
            "select taxonomy || ':' || tag, period_start, period_end, value from facts_raw "
            "where cik = ? and accession = ? and source = 'filing_xbrl' and dimensions is null "
            f"and taxonomy not in {STANDARD_SQL} order by abs(value) desc, tag limit 1",
            [cik, accn],
        ).fetchone()
        # Dimensional fact: revenue split by an axis if there is one, else the largest.
        dim = con.execute(
            "select taxonomy || ':' || tag, period_start, period_end, value, dimensions "
            "from facts_raw where cik = ? and accession = ? and dimensions is not null "
            "and taxonomy = 'us-gaap' "
            "order by list_contains(?, tag) desc, abs(value) desc, dimensions limit 1",
            [cik, accn, REVENUE_TAGS],
        ).fetchone()
        candidates = [
            ("revenue", rev and (f"us-gaap:{rev[0]}", *rev[1:], None)),
            ("assets", assets and (f"us-gaap:{assets[0]}", *assets[1:], None)),
            ("extension", ext and (*ext, None)),
            ("dimensional", dim and (*dim[:4], json.loads(dim[4]))),
        ]
        for kind, fact in candidates:
            if not fact:
                results.append((t, kind, None))
                continue
            concept, start, end, value, dims = fact
            check = await check_fact(
                client, t, cik, accn, doc, filed, concept, start, end, value, dims
            )
            results.append((t, kind, check))
    return results


async def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    settings = load_settings()
    members = load_members(Path("config") / "universe_tier1.csv")
    store = FactStore(settings.data_dir)
    ok = True
    async with EdgarClient.from_settings(settings) as client:
        first = await ingest(client, store, members)
        first_x = await ingest_filings(client, store, members)
        second = await ingest(client, store, members)
        second_x = await ingest_filings(client, store, members)
        spots = await spot_checks(client, settings.data_dir, members)

    print(
        f"companyfacts pass 1: {sum(r.inserted for r in first):,} rows inserted "
        f"from {sum(r.source_rows for r in first):,} source facts"
    )
    print(
        f"filing XBRL pass 1: {sum(r.inserted for r in first_x):,} rows inserted from "
        f"{sum(r.source_rows for r in first_x):,} parsed facts in "
        f"{sum(r.parsed for r in first_x):,}/{sum(r.filings for r in first_x):,} filings"
    )
    again = sum(r.inserted for r in second) + sum(r.inserted for r in second_x)
    print(f"pass 2 (both sources): {again:,} rows inserted (idempotency target: 0)")
    ok &= again == 0
    stored = store.read(columns=["fact_id"]).num_rows
    print(f"stored rows: {stored:,}")

    buckets, skipped = Counter(), Counter()
    for r in first_x:
        buckets.update(r.buckets)
        skipped.update(r.skipped)
    print(f"filing XBRL facts by outcome: {dict(buckets)}")
    print(f"filing XBRL facts skipped (not storable as numeric rows): {dict(skipped)}")
    failed = [(r.ticker, a, e) for r in first_x for a, e in r.failed]
    print(f"filings whose instance could not be read: {len(failed)}")
    for t, a, e in failed:
        print(f"    {t} {a}: {e}")
    ok &= not failed
    conflicts = [(r.ticker, *c) for r in first_x for c in r.conflicts]
    # The stored (companyfacts) row is kept either way: the store is append-only.
    money = [c for c in conflicts if c[-1] == "USD"]
    print(f"same fact_id, different value (companyfacts vs filing): {len(conflicts)} "
          f"({len(money)} in USD; by unit: {dict(Counter(c[-1] for c in conflicts))})")  # fmt: skip
    for c in conflicts:
        print(f"    {c}")
    ok &= not money
    missing = [(r.ticker, *m) for r in first_x for m in r.missing_from_companyfacts]
    print(f"standard non-dimensional facts missing from companyfacts (inserted): {len(missing)}")
    for m in missing[:20]:
        print(f"    {m}")

    counts = counts_by_company(settings.data_dir)
    ingested = {c[0] for c in counts}
    missing_co = [m.ticker for m in members if m.cik not in ingested]
    print(f"companies ingested: {len(ingested)}/{len(members)} {missing_co or ''}")
    ok &= not missing_co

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

    by_ticker = {m.ticker: m.cik for m in members}
    for t in SHARE_CLASS_TICKERS:
        n, classes = con.execute(
            "select count(*), count(distinct dimensions) from facts_raw where cik = ? "
            "and tag = 'EntityCommonStockSharesOutstanding'",
            [by_ticker[t]],
        ).fetchone()
        print(f"{t}: EntityCommonStockSharesOutstanding rows {n} ({classes} share classes)")
        ok &= n > 0
    with_ext = con.execute(
        "select count(distinct cik) from facts_raw where source = 'filing_xbrl' "
        f"and taxonomy not in {STANDARD_SQL}"
    ).fetchone()[0]
    with_dim = con.execute(
        "select count(distinct cik) from facts_raw where dimensions is not null"
    ).fetchone()[0]
    print(f"companies with extension facts: {with_ext}/{len(members)}")
    print(f"companies with dimensional facts: {with_dim}/{len(members)}")
    ok &= with_ext == len(members) and with_dim == len(members)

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
                "companyfacts",
                "filing_xbrl",
                "dimensional",
                "extension",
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
    for t, kind, s in spots:
        if s is None:
            print(f"  {t} {kind}: no fact found to check")
            ok = False
            continue
        ok &= s.matched
        shown = ", ".join(
            f"'{d.text}' x10^{d.scale}{' neg' if d.negative else ''}" for d in s.displayed
        )
        print(
            f"  [{'MATCH' if s.matched else 'MISMATCH'}] {t} {kind} {s.concept} {s.period}: "
            f"stored {s.stored:,} | shown {shown or 'not found'}\n      {s.url}"
        )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
