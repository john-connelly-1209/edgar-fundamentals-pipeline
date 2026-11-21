"""python -m fundamentals.store — Stage 4: point-in-time store validation.

1. Records part files written before the ledger existed, then verifies every
   part against the ledger (nothing modified, missing or unrecorded).
2. Append-only guard on the real store: re-sending stored facts with a changed
   value must raise and leave the store byte-for-byte unchanged.
3. Look-ahead property: >= 1,000 random (cik, date) pairs; `as_of` must return
   no fact filed after the cutoff, and must equal an independent computation.
4. Restatement counts per company (value changes vs. presentation rounding),
   written to reports/stage_04_restatements.csv.
5. The restatement picks (KHC, PLUG, GVA; README D5) must each show >= 2
   versions of at least one fact with a real value change, originals intact.
6. Predecessor/successor CIK links (README D7, config/cik_links.csv): each
   link's evidence filing must name the successor issuer; the successor CIK is
   ingested (both sources, idempotent), and `as_of_entity` must return the
   predecessor's facts before the effective date and both CIKs' facts after it.
"""

from __future__ import annotations

import asyncio
import csv
import random
import re
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from html import unescape
from pathlib import Path

import pyarrow as pa

from fundamentals.config import load_settings
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.ingest.run import ingest, ingest_filings
from fundamentals.store.facts import AppendOnlyViolation, FactStore
from fundamentals.store.pit import PointInTime, cutoff, is_rounding_change
from fundamentals.universe.build import UniverseMember, load_members
from fundamentals.universe.links import entity_ciks, load_links

RESTATEMENT_PICKS = ["KHC", "PLUG", "GVA"]  # README D5: provisional
HEADLINE_TAGS = {
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
    "NetIncomeLoss", "OperatingIncomeLoss", "Assets", "Liabilities", "StockholdersEquity",
    "CostOfRevenue", "GrossProfit", "NetCashProvidedByUsedInOperatingActivities",
}  # fmt: skip
SAMPLES = 1200
SEED = 20261120


def guard_check(store: FactStore, cik: str) -> tuple[bool, str]:
    before = store.verify()
    parts = {p: p.read_bytes() for p in store.parts(cik)}
    t = store.read(cik).slice(0, 25)
    bumped = pa.array([v + 1 for v in t["value"].to_pylist()], t.schema.field("value").type)
    changed = t.set_column(t.schema.get_field_index("value"), "value", bumped)
    try:
        store.append(cik, changed)
        return False, "append with changed values did NOT raise"
    except AppendOnlyViolation as e:
        msg = f"raised {type(e).__name__}"
    for fn in (store.update, store.delete):
        try:
            fn(cik)
            return False, f"{fn.__name__} did not raise"
        except AppendOnlyViolation:
            pass
    same = {p: p.read_bytes() for p in store.parts(cik)} == parts
    return same and store.verify() == before, f"{msg}; parts unchanged: {same}"


def independent_as_of(pit: PointInTime, cik: str, at: datetime, inclusive: bool) -> int:
    """Count of fact keys known at the cutoff, by a different method (group by)."""
    op = "<=" if inclusive else "<"
    src = pit._source(cik)
    return pit.con.sql(
        f"select count(*) from (select distinct taxonomy, tag, unit, period_start, "
        f"period_end, dimensions from {src} where filed_at {op} ?)",
        params=[at],
    ).fetchall()[0][0]


def property_check(pit: PointInTime, members, rnd: random.Random) -> tuple[int, int, int]:
    """(samples, look-ahead violations, mismatches vs. the independent count)."""
    violations = mismatches = 0
    for _ in range(SAMPLES):
        m = rnd.choice(members)
        if rnd.random() < 0.6:
            when = date(2008, 1, 1) + timedelta(days=rnd.randrange(0, 365 * 19))
        else:
            when = datetime(2008, 1, 1, tzinfo=UTC) + timedelta(
                seconds=rnd.randrange(0, 86400 * 365 * 19)
            )
        at, inclusive = cutoff(when)
        try:
            got = pit.as_of(m.cik, when)
        except AssertionError:
            violations += 1
            continue
        filed = got["filed_at"].to_pylist()
        if any(f > at or (f == at and not inclusive) for f in filed):
            violations += 1
        if got.num_rows != independent_as_of(pit, m.cik, at, inclusive):
            mismatches += 1
    return SAMPLES, violations, mismatches


def classify_restatements(pit: PointInTime, cik: str) -> tuple[Counter, list[dict]]:
    r = pit.restatements(cik).to_pylist()
    kinds = Counter()
    real = []
    for x in r:
        if is_rounding_change(x["prior_value"], x["value"]):
            kinds["rounding"] += 1
        else:
            kinds["value"] += 1
            real.append(x)
    return kinds, real


async def ingest_successors(settings, store: FactStore, members, links) -> tuple[bool, list]:
    """Check each link's evidence and ingest successor CIKs; returns (ok, lines)."""
    ok, lines = True, []
    tickers = {m.cik: m.ticker for m in members}
    async with EdgarClient.from_settings(settings) as client:
        for x in links:
            html = (await client.get(x.evidence_url, Kind.DOCUMENT)).decode("utf-8", "replace")
            text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html))).lower()
            # Rule 12g-3 succession: the filing says "successor issuer" or "successor registrant".
            named = bool(re.search(r"successor (issuer|registrant)", text)) and "12g-3" in text
            ok &= named
            lines.append(f"{x.predecessor_cik} -> {x.successor_cik} from {x.effective_date}: "
                         f"{x.evidence_accession} names a 12g-3 successor: {named}")  # fmt: skip
            m = UniverseMember(tickers.get(x.predecessor_cik, "?"), x.successor_cik, None,
                               "successor", f"successor of {x.predecessor_cik}")  # fmt: skip
            for attempt in (1, 2):  # second pass must insert nothing
                a = await ingest(client, store, [m])
                b = await ingest_filings(client, store, [m])
                ins = sum(r.inserted for r in a) + sum(r.inserted for r in b)
                failed = [f for r in b for f in r.failed]
                lines.append(f"  ingest {x.successor_cik} pass {attempt}: {ins:,} rows inserted "
                             f"({sum(r.parsed for r in b)}/{sum(r.filings for r in b)} filings "
                             f"parsed, {len(failed)} failed)")  # fmt: skip
                ok &= not failed and (attempt == 1 or ins == 0)
    return ok, lines


def link_check(pit: PointInTime, links) -> tuple[bool, list]:
    ok, lines = True, []
    for x in links:
        ciks = entity_ciks(x.predecessor_cik, links)
        before = pit.as_of_entity(ciks, x.effective_date - timedelta(days=1))
        after = pit.as_of_entity(ciks, date.today())
        b_ciks = set(before["cik"].to_pylist())
        a_ciks = Counter(after["cik"].to_pylist())

        def last_end(t, cik):
            ends = [e for c, e, tx in zip(t["cik"].to_pylist(), t["period_end"].to_pylist(),
                                          t["taxonomy"].to_pylist(), strict=True)
                    if c == cik and tx == "us-gaap"]  # fmt: skip
            return max(ends) if ends else None

        good = (b_ciks <= {x.predecessor_cik} and x.successor_cik in a_ciks
                and x.predecessor_cik in a_ciks)  # fmt: skip
        ok &= good
        lines.append(f"{'PASS' if good else 'FAIL'} entity {ciks}: as of "
                     f"{x.effective_date - timedelta(days=1)} -> {before.num_rows:,} keys from "
                     f"{sorted(b_ciks)}; as of today -> {after.num_rows:,} keys "
                     f"({dict(a_ciks)}); latest us-gaap period_end: predecessor "
                     f"{last_end(after, x.predecessor_cik)}, successor "
                     f"{last_end(after, x.successor_cik)}")  # fmt: skip
        # A successor 10-Q repeats prior-year comparatives first filed by the
        # predecessor; the entity view must take the successor's later filing.
        both = pit.con.sql(
            "select count(*) from (select taxonomy, tag, unit, period_start, period_end, "
            "dimensions from entity_rows group by all having count(distinct cik) > 1)"
        ).fetchall()[0][0]
        lines.append(
            f"  fact keys reported under both CIKs (resolved to the latest filing): {both:,}"
        )
    return ok, lines


def main() -> int:
    settings = load_settings()
    members = load_members(Path("config") / "universe_tier1.csv")
    store = FactStore(settings.data_dir)
    pit = PointInTime(settings.data_dir)
    ok = True
    links = load_links()

    # Successor CIKs first (README D7), so every check below sees the final store.
    good, lines = asyncio.run(ingest_successors(settings, store, members, links))
    print(f"CIK links: {len(links)}")
    print("\n".join(lines))
    ok &= good

    sealed = store.seal_unrecorded()
    print(f"ledger: recorded {len(sealed)} pre-existing part files")
    problems = store.verify()
    print(f"ledger verification problems: {len(problems)} {problems[:5] or ''}")
    ok &= not problems

    by_ticker = {m.ticker: m for m in members}
    passed, msg = guard_check(store, by_ticker["AAPL"].cik)
    print(f"append-only guard on real store (AAPL): {'PASS' if passed else 'FAIL'} ({msg})")
    ok &= passed

    n, viol, mism = property_check(pit, members, random.Random(SEED))
    print(f"look-ahead property: {n} random (cik, date) samples, {viol} violations, "
          f"{mism} mismatches vs independent count")  # fmt: skip
    ok &= viol == 0 and mism == 0 and n >= 1000

    counts = {c[0]: c for c in pit.restatement_counts()}
    rows = []
    examples = {}
    for m in members:
        kinds, real = classify_restatements(pit, m.cik)
        c = counts.get(m.cik, (m.cik, 0, 0, 0, 0))
        filings = len({x["accession"] for x in real})
        rows.append([m.ticker, m.cik, c[1], c[2], c[3], kinds["value"], kinds["rounding"],
                     filings])  # fmt: skip
        if m.ticker in RESTATEMENT_PICKS:
            examples[m.ticker] = real
    out = Path("reports") / "stage_04_restatements.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "cik", "multi_version_keys", "restated_keys", "restated_versions",
                    "value_changes", "rounding_changes", "filings_with_value_changes"])  # fmt: skip
        w.writerows(rows)
    print(f"wrote {out}")
    print("ticker  multi-version keys  restated keys  value changes  rounding  filings")
    for r in rows:
        print(f"{r[0]:<7} {r[2]:>18,} {r[3]:>14,} {r[5]:>14,} {r[6]:>9,} {r[7]:>8,}")

    print("\nrestatement picks (README D5):")
    for t in RESTATEMENT_PICKS:
        real = examples.get(t, [])
        core = [x for x in real if x["dimensions"] is None and x["taxonomy"] == "us-gaap"]
        if not core:
            print(f"  {t}: FAIL - no non-rounding restatement of a us-gaap fact")
            ok = False
            continue
        # Show the most telling example: a headline USD line, restated by an amendment.
        core.sort(
            key=lambda x: (
                x["tag"] not in HEADLINE_TAGS,
                x["unit"] != "USD",
                not x["form"].endswith("/A"),
                -abs(x["value"]),
            )
        )
        x = core[0]
        h = pit.history(by_ticker[t].cik, x["tag"], x["period_end"], x["period_start"],
                        taxonomy=x["taxonomy"], unit=x["unit"], dimensions=None)  # fmt: skip
        values = {v for v in h["value"].to_pylist()}
        intact = x["prior_accession"] in h["accession"].to_pylist()
        good = h.num_rows >= 2 and len(values) >= 2 and intact
        ok &= good
        print(f"  {t}: {'PASS' if good else 'FAIL'} {len(core):,} restated us-gaap facts; "
              f"e.g. {x['tag']} {x['period_start']}..{x['period_end']} ({x['unit']}):")  # fmt: skip
        for v in h.to_pylist():
            print(f"      v{v['version']} {v['accession']} {v['form']:<7} "
                  f"filed {v['filed_at']:%Y-%m-%d %H:%M}Z value {v['value']:,}"
                  f"{'  <- restated' if v['restated'] else ''}")  # fmt: skip

    print("\npredecessor/successor links (README D7):")
    good, lines = link_check(pit, links)
    print("\n".join(lines))
    ok &= good and bool(links)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
