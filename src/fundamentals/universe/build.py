"""Build `companies`, `ticker_history` and `index_membership` for the universe.

Sources (SEC only):
- company_tickers_exchange.json: today's ticker <-> CIK snapshot (all ~10k listed)
- submissions API: name, SIC, fiscal year end, full filing list (status, first/last seen)
- XBRL cover pages (R1) of every XBRL 10-K, and of 10-Qs filed since 2019:
  historical trading symbols with filing-date bounds
"""

from __future__ import annotations

import asyncio
import csv
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient, EdgarHTTPError, RetriesExhausted
from fundamentals.store import schemas
from fundamentals.store.tables import write_table
from fundamentals.universe.cover import fetch_cover, parse_cover
from fundamentals.universe.filings import Filing, fetch_company
from fundamentals.universe.history import (
    CoverObservation,
    cover_ranges,
    merge_snapshot,
    resolve,
)
from fundamentals.universe.status import classify

COVER_10Q_SINCE = date(2019, 1, 1)  # cover-page ticker tagging became mandatory in 2019
FINANCIAL_SIC = range(6000, 6800)  # banks, insurers, REITs, other finance: out of Tier 1


@dataclass(frozen=True)
class UniverseMember:
    ticker: str
    cik: str
    as_of: date | None  # date the ticker is known valid; None = currently listed
    category: str
    notes: str = ""


@dataclass
class CompanyData:
    cik: str
    submissions: dict
    filings: list[Filing]
    covers: list[CoverObservation] = field(default_factory=list)
    # Cover pages SEC kept failing on (accession, error). Recorded, not fatal (README D6).
    failed_covers: list[tuple[str, str]] = field(default_factory=list)
    public_float: tuple[float, str] | None = None  # (USD, period end)


@dataclass
class UniverseBuild:
    members: list[UniverseMember]
    companies: list[dict]
    ticker_history: list[dict]
    snapshot_date: date
    data: dict[str, CompanyData]


def load_members(path: str | Path) -> list[UniverseMember]:
    with open(path, newline="", encoding="utf-8") as f:
        return [
            UniverseMember(
                ticker=r["ticker"].strip().upper(),
                cik=endpoints.normalize_cik(r["cik"]),
                as_of=date.fromisoformat(r["as_of"]) if r["as_of"].strip() else None,
                category=r["category"].strip(),
                notes=r.get("notes", "").strip(),
            )
            for r in csv.DictReader(f)
        ]


def load_reference_ciks(path: str | Path) -> list[str]:
    if not Path(path).is_file():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [endpoints.normalize_cik(r["cik"]) for r in csv.DictReader(f)]


async def fetch_snapshot(client: EdgarClient) -> tuple[list[dict], date]:
    url = endpoints.COMPANY_TICKERS_EXCHANGE
    raw = json.loads(await client.get(url, Kind.JSON))
    fetched = client.cache.get(Kind.JSON, url)
    snap_date = datetime.fromisoformat(fetched.meta["fetched_at"]).date() if fetched else None
    cols = raw["fields"]
    rows = [dict(zip(cols, r, strict=True)) for r in raw["data"]]
    snapshot = [
        {"ticker": r["ticker"], "cik": endpoints.normalize_cik(r["cik"]), "exchange": r["exchange"]}
        for r in rows
        if r["ticker"]
    ]
    return snapshot, snap_date or date.today()


def cover_filings(filings: list[Filing]) -> list[Filing]:
    return [
        f
        for f in filings
        if f.is_xbrl
        and (f.form == "10-K" or (f.form == "10-Q" and f.filing_date >= COVER_10Q_SINCE))
    ]


async def fetch_company_data(client: EdgarClient, cik: str, with_float: bool) -> CompanyData:
    sub, filings = await fetch_company(client, cik)
    data = CompanyData(cik, sub, filings)

    async def one(f: Filing) -> CoverObservation | None:
        try:
            page = await fetch_cover(client, cik, f.accession)
        except (RetriesExhausted, EdgarHTTPError) as e:
            # One bad page must not abort the whole build: record it as missing.
            # (CircuitOpen and other systemic errors still propagate.)
            data.failed_covers.append((f.accession, str(e)))
            return None
        if page is None:
            return None
        mine = tuple(s for s in parse_cover(page, cik) if s.cik == cik)
        return CoverObservation(f.filing_date, f.accession, mine)

    results = await asyncio.gather(*(one(f) for f in cover_filings(filings)))
    data.covers = [o for o in results if o is not None]
    if with_float:
        data.public_float = latest_public_float(await client.get_companyfacts(cik))
    return data


def latest_public_float(facts: dict) -> tuple[float, str] | None:
    usd = facts.get("facts", {}).get("dei", {}).get("EntityPublicFloat", {}).get("units", {})
    vals = usd.get("USD", [])
    if not vals:
        return None
    v = max(vals, key=lambda x: (x["end"], x.get("filed", "")))
    return float(v["val"]), v["end"]


def company_row(d: CompanyData, history: list[dict], today: date) -> dict:
    sub = d.submissions
    status, evidence = classify(d.filings, today)
    current = sorted(r["ticker"] for r in history if r["cik"] == d.cik and r["valid_to"] is None)
    if sub.get("tickers"):
        ticker = sub["tickers"][0]
    elif current:
        ticker = current[0]
    else:
        past = sorted(
            (r for r in history if r["cik"] == d.cik), key=lambda r: r["valid_to"], reverse=True
        )
        ticker = past[0]["ticker"] if past else None
    return {
        "cik": d.cik,
        "ticker": ticker,
        "name": sub["name"],
        "sic": sub.get("sic") or None,
        "fiscal_year_end": sub.get("fiscalYearEnd") or None,
        "status": status,
        "status_evidence": evidence,
        "first_seen": d.filings[0].filing_date if d.filings else None,
        "last_seen": d.filings[-1].filing_date if d.filings else None,
    }


async def build_universe(
    client: EdgarClient,
    members: list[UniverseMember],
    reference_ciks: list[str] = (),
    *,
    today: date | None = None,
    with_float: bool = True,
) -> UniverseBuild:
    today = today or date.today()
    snapshot, snap_date = await fetch_snapshot(client)
    ciks = list(dict.fromkeys([m.cik for m in members] + list(reference_ciks)))
    member_ciks = {m.cik for m in members}
    fetched = await asyncio.gather(
        *(fetch_company_data(client, c, with_float and c in member_ciks) for c in ciks)
    )
    data = {d.cik: d for d in fetched}

    cover_rows = [r for d in fetched for r in cover_ranges(d.cik, d.covers)]
    history = merge_snapshot(cover_rows, snapshot, snap_date)
    companies = [company_row(data[c], history, today) for c in ciks]
    return UniverseBuild(members, companies, history, snap_date, data)


def write_universe(data_dir: str | Path, build: UniverseBuild) -> dict[str, Path]:
    return {
        "companies": write_table(data_dir, "companies", build.companies, schemas.COMPANIES),
        "ticker_history": write_table(
            data_dir, "ticker_history", build.ticker_history, schemas.TICKER_HISTORY
        ),
        # No legitimate free source for historical index constituents yet; see report.
        "index_membership": write_table(data_dir, "index_membership", [], schemas.INDEX_MEMBERSHIP),
    }


# ---- validation -----------------------------------------------------------

REUSE_CASES = [  # (ticker, date, expected CIK) — verified from cover pages
    ("LB", date(2020, 6, 30), "0000701985"),  # L Brands, Inc. (now Bath & Body Works)
    ("LB", date(2025, 6, 30), "0001995807"),  # LandBridge Co LLC
    ("XOM", date(2024, 6, 30), "0000034088"),  # Exxon Mobil Corp
    ("XOM", None, "0002115436"),  # ExxonMobil Holdings Corp (2026 reorganization)
]


def validate(build: UniverseBuild) -> list[dict]:
    """Stage 2 checks. Each result: {check, target, result, passed, details}."""
    companies = {c["cik"]: c for c in build.companies}
    results = []

    bad = []
    for m in build.members:
        got = resolve(build.ticker_history, m.ticker, m.as_of)
        if got != {m.cik}:
            bad.append(
                f"{m.ticker}@{m.as_of or 'current'} -> {sorted(got) or 'none'} (want {m.cik})"
            )
    n = len(build.members)
    results.append(
        {
            "check": "Tier 1 tickers resolve to exactly one CIK (the listed one)",
            "target": f"{n}/{n}",
            "result": f"{n - len(bad)}/{n}",
            "passed": not bad and n == 51,
            "details": bad,
        }
    )

    reuse = []
    for ticker, on, want in REUSE_CASES:
        got = resolve(build.ticker_history, ticker, on)
        reuse.append((ticker, on, want, got))
    reuse_ok = (
        all(got == {want} for *_, want, got in reuse) and len({want for *_, want, _ in reuse}) > 1
    )
    results.append(
        {
            "check": "Reused ticker maps to different CIKs in different date ranges",
            "target": "LB and XOM: 2 CIKs each",
            "result": "; ".join(f"{t}@{d or 'current'} -> {sorted(g)}" for t, d, _, g in reuse),
            "passed": reuse_ok,
            "details": [],
        }
    )

    delisted = [m for m in build.members if m.category == "delisted_acquired"]
    not_inactive = [m.ticker for m in delisted if companies[m.cik]["status"] == "active"]
    results.append(
        {
            "check": "Delisted/acquired members have status != active",
            "target": f"{len(delisted)}/{len(delisted)}",
            "result": f"{len(delisted) - len(not_inactive)}/{len(delisted)}",
            "passed": not not_inactive,
            "details": not_inactive,
        }
    )

    short = []
    for m in delisted:
        years = xbrl_10k_years(build.data[m.cik].filings)
        if years < 5:
            short.append(f"{m.ticker}: {years}")
    results.append(
        {
            "check": "Delisted/acquired members have >= 5 years of XBRL 10-Ks",
            "target": ">= 5 each",
            "result": "all >= 5" if not short else ", ".join(short),
            "passed": not short,
            "details": short,
        }
    )

    fin = [
        f"{m.ticker} (SIC {companies[m.cik]['sic']})"
        for m in build.members
        if (companies[m.cik]["sic"] or "").isdigit()
        and int(companies[m.cik]["sic"]) in FINANCIAL_SIC
    ]
    results.append(
        {
            "check": "No banks/insurers/REITs (SIC 6000-6799) in Tier 1",
            "target": "0",
            "result": str(len(fin)),
            "passed": not fin,
            "details": fin,
        }
    )

    # Informational (README D6): pages recorded as missing instead of aborting the build.
    failed = [f"{d.cik} {a}: {err}" for d in build.data.values() for a, err in d.failed_covers]
    results.append(
        {
            "check": "Cover pages recorded as missing after repeated SEC errors",
            "target": "reported (not fatal)",
            "result": str(len(failed)),
            "passed": True,
            "details": failed,
        }
    )
    return results


def xbrl_10k_years(filings: list[Filing]) -> int:
    return len({f.filing_date.year for f in filings if f.form == "10-K" and f.is_xbrl})
