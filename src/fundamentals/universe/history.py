"""Build ticker_history rows and resolve (ticker, date) -> CIK."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from fundamentals.universe.cover import CoverSymbol


@dataclass(frozen=True)
class CoverObservation:
    filing_date: date
    accession: str
    symbols: tuple[CoverSymbol, ...]  # already attributed to this company's CIK


def cover_ranges(cik: str, observations: Iterable[CoverObservation]) -> list[dict]:
    """Contiguous runs of each symbol across a company's cover pages.

    A run closes when a later filing's cover lists symbols for this company but
    not this one; if the symbol reappears it starts a new run.
    """
    obs = sorted((o for o in observations if o.symbols), key=lambda o: (o.filing_date, o.accession))
    open_runs: dict[str, dict] = {}
    done: list[dict] = []
    for o in obs:
        present = {s.symbol: s for s in o.symbols}
        for sym in list(open_runs):
            if sym not in present:
                done.append(open_runs.pop(sym))
        for sym, s in present.items():
            run = open_runs.get(sym)
            if run is None:
                open_runs[sym] = run = {
                    "ticker": sym,
                    "cik": cik,
                    "valid_from": o.filing_date,
                    "first_accession": o.accession,
                    "security_title": s.security_title,
                    "observations": 0,
                    "source": "xbrl_cover",
                    "exchange": None,
                }
            run["valid_to"] = o.filing_date
            run["last_accession"] = o.accession
            run["observations"] += 1
    return done + list(open_runs.values())


def merge_snapshot(cover_rows: list[dict], snapshot: list[dict], snapshot_date: date) -> list[dict]:
    """Combine cover-page runs with the SEC ticker-file snapshot.

    snapshot rows: {"ticker", "cik", "exchange"}. A pairing in the snapshot is
    current, so its latest cover run (if any) is left open (valid_to = null);
    pairings only in the snapshot get a row starting at the snapshot date.
    """
    rows = [dict(r) for r in cover_rows]
    latest: dict[tuple[str, str], dict] = {}
    for r in rows:
        key = (r["ticker"], r["cik"])
        if key not in latest or r["valid_to"] > latest[key]["valid_to"]:
            latest[key] = r
    for s in snapshot:
        key = (s["ticker"].upper(), s["cik"])
        r = latest.get(key)
        if r is not None:
            r["valid_to"] = None
            r["source"] = "xbrl_cover+sec_ticker_file"
            r["exchange"] = s.get("exchange")
        else:
            rows.append(
                {
                    "ticker": key[0],
                    "cik": key[1],
                    "valid_from": snapshot_date,
                    "valid_to": None,
                    "source": "sec_ticker_file",
                    "security_title": None,
                    "exchange": s.get("exchange"),
                    "first_accession": None,
                    "last_accession": None,
                    "observations": 1,
                }
            )
    return sorted(rows, key=lambda r: (r["ticker"], r["valid_from"], r["cik"]))


def resolve(rows: Iterable[dict], ticker: str, on: date | None = None) -> set[str]:
    """CIKs that held `ticker` on date `on` (None = currently)."""
    ticker = ticker.strip().upper()
    out = set()
    for r in rows:
        if r["ticker"] != ticker:
            continue
        if on is None:
            if r["valid_to"] is None:
                out.add(r["cik"])
        elif r["valid_from"] <= on and (r["valid_to"] is None or on <= r["valid_to"]):
            out.add(r["cik"])
    return out
