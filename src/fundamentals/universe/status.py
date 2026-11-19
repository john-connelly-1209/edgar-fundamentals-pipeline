"""Deterministic company status from the filing record.

active    a periodic report filed within ACTIVE_WINDOW of `today`, and no
          deregistration (Form 15) filed after it
bankrupt  otherwise, if any 8-K reported Item 1.03 (bankruptcy or receivership)
          within the last 3 years of filings
acquired  otherwise, if any 8-K reported Item 5.01 (change in control)
          within the last year of filings
delisted  otherwise
"""

from __future__ import annotations

from datetime import date, timedelta

from fundamentals.universe.filings import Filing

PERIODIC = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "20-F", "40-F"}
DEREGISTRATION_PREFIX = "15"  # 15-12B, 15-12G, 15-15D, 15F-12B, ...
ACTIVE_WINDOW = timedelta(days=455)  # ~15 months: a 10-K can be up to ~13 months apart


def classify(filings: list[Filing], today: date) -> tuple[str, str]:
    """Return (status, evidence)."""
    if not filings:
        return "delisted", "no filings"
    periodic = [f for f in filings if f.form in PERIODIC]
    last_periodic = periodic[-1] if periodic else None
    dereg = [f for f in filings if f.form.startswith(DEREGISTRATION_PREFIX)]
    dereg_after = [f for f in dereg if last_periodic and f.filing_date >= last_periodic.filing_date]

    if last_periodic and today - last_periodic.filing_date <= ACTIVE_WINDOW and not dereg_after:
        return "active", f"{last_periodic.form} filed {last_periodic.filing_date}"

    last = filings[-1].filing_date
    eights = [f for f in filings if f.form.startswith("8-K")]
    for status, item, window in (("bankrupt", "1.03", 3 * 365), ("acquired", "5.01", 365)):
        hits = [f for f in eights if item in f.items and (last - f.filing_date).days <= window]
        if hits:
            h = hits[-1]
            return status, f"8-K {h.accession} filed {h.filing_date} item {item}"
    lp = f"last periodic {last_periodic.form} {last_periodic.filing_date}" if last_periodic else ""
    return "delisted", lp or f"last filing {last}"
