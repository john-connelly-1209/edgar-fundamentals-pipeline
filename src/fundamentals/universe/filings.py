"""A company's complete filing list from the submissions API (recent + older pages)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    filing_date: date
    items: tuple[str, ...]  # 8-K item numbers, e.g. ("2.01", "5.01")
    is_xbrl: bool


def parse_filings(page: dict) -> list[Filing]:
    """Rows of a submissions `filings.recent` block or an older-filings page (columnar)."""
    out = []
    for i, acc in enumerate(page["accessionNumber"]):
        items = page.get("items", [""] * len(page["accessionNumber"]))[i] or ""
        out.append(
            Filing(
                accession=acc,
                form=page["form"][i],
                filing_date=date.fromisoformat(page["filingDate"][i]),
                items=tuple(x.strip() for x in items.split(",") if x.strip()),
                is_xbrl=bool(page.get("isXBRL", [0] * len(page["accessionNumber"]))[i]),
            )
        )
    return out


async def fetch_company(client: EdgarClient, cik: int | str) -> tuple[dict, list[Filing]]:
    """Return (submissions JSON, every filing oldest-first)."""
    sub = await client.get_submissions(cik)
    filings = parse_filings(sub["filings"]["recent"])
    for f in sub["filings"].get("files", []):
        url = endpoints.submissions_page_url(f["name"])
        filings += parse_filings(json.loads(await client.get(url, Kind.JSON)))
    unique = {f.accession: f for f in filings}
    return sub, sorted(unique.values(), key=lambda f: (f.filing_date, f.accession))
