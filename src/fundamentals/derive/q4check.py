"""Check derived Q4 values against the company's own earnings release (8-K, item 2.02).

Many companies show the fourth quarter ("Three Months Ended <FY end>") in the
press release furnished as exhibit 99 to an 8-K shortly after year end. Q4 is
not tagged anywhere in XBRL, so this is an independent check of FY - 9M: the
derived value, at the scale the release uses, must appear in the release text.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from html import unescape

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.universe.filings import fetch_company

_EX99 = re.compile(r"ex[-_]?99|dex99|exhibit99", re.I)  # fallback: file names
# The filing's index-headers page lists each document's SEC type and file name.
_DOC = re.compile(r"&lt;TYPE&gt;([^\s&<]+)\s*&lt;SEQUENCE&gt;\d+\s*&lt;FILENAME&gt;([^\s&<]+)")
_TAGS = re.compile(r"<[^>]+>")


@dataclass
class Q4Check:
    ticker: str
    line: str
    fiscal_year_end: date
    derived: Decimal
    accession: str | None  # the 8-K
    document: str | None
    shown: str | None  # the formatted number found
    context: str | None
    url: str | None
    # Not a match: the release shows a number within 1 presented unit (FY and 9M
    # are each rounded by the filer, so FY - 9M can differ from the release's Q4).
    near: str | None = None
    near_context: str | None = None

    @property
    def matched(self) -> bool:
        return self.shown is not None


def formats(value: Decimal) -> list[str]:
    """How a release might print the value: in millions or thousands, with commas,
    0 or 1 decimals; negatives may be shown in parentheses (we search the digits)."""
    out = []
    v = abs(value)
    for scale in (Decimal(10) ** 6, Decimal(10) ** 3):
        for places in (0, 1):
            q = Decimal(1).scaleb(-places)
            x = (v / scale).quantize(q, rounding=ROUND_HALF_UP)
            if x >= 10:
                out.append(f"{x:,.{places}f}")
    return list(dict.fromkeys(out))


def text_of(html: bytes) -> str:
    t = _TAGS.sub(" ", html.decode("utf-8", "replace"))
    return re.sub(r"\s+", " ", unescape(t).replace("\xa0", " "))


def ex99_documents(index_headers: bytes) -> list[str]:
    """File names of EX-99* documents (.htm) listed in a filing's index-headers page."""
    text = index_headers.decode("utf-8", "replace")
    return [
        f for t, f in _DOC.findall(text)
        if t.upper().startswith("EX-99") and f.lower().endswith((".htm", ".html"))
    ]  # fmt: skip


async def earnings_releases(
    client: EdgarClient, cik: str, fy_end: date, window_days: int = 75
) -> list[tuple[str, str, bytes]]:
    """(8-K accession, exhibit file name, bytes) for every EX-99 document of the
    item-2.02 8-Ks filed within `window_days` after fy_end, earliest 8-K first."""
    _, filings = await fetch_company(client, cik)
    cands = sorted(
        (
            f
            for f in filings
            if f.form == "8-K"
            and "2.02" in f.items
            and fy_end < f.filing_date <= fy_end + timedelta(days=window_days)
        ),
        key=lambda f: f.filing_date,
    )
    out = []
    for f in cands:
        headers = await client.get(
            endpoints.filing_file_url(cik, f.accession, f"{f.accession}-index-headers.html"),
            Kind.FILING_META,
        )
        names = ex99_documents(headers)
        if not names:  # older filings: fall back to the file-name convention
            listing = endpoints.filing_file_url(cik, f.accession, "index.json")
            items = json.loads(await client.get(listing, Kind.FILING_META))["directory"]["item"]
            names = [
                i["name"] for i in items
                if i["name"].lower().endswith((".htm", ".html")) and _EX99.search(i["name"])
            ]  # fmt: skip
        for n in names:
            body = await client.get(
                endpoints.filing_file_url(cik, f.accession, n), Kind.DOCUMENT,
                filed_date=f.filing_date,
            )  # fmt: skip
            out.append((f.accession, n, body))
    return out


def _find(text: str, s: str):
    return re.search(rf"(?<![\d.,]){re.escape(s)}(?![\d,]|\.\d)", text)


async def check_q4(
    client: EdgarClient, ticker: str, cik: str, line: str, fy_end: date, derived: Decimal
) -> Q4Check:
    docs = await earnings_releases(client, cik, fy_end)
    if not docs:
        return Q4Check(ticker, line, fy_end, derived, None, None, None, None, None)
    texts = [(accn, doc, text_of(body)) for accn, doc, body in docs]
    for accn, doc, text in texts:
        for s in formats(derived):
            m = _find(text, s)
            if m:
                ctx = text[max(0, m.start() - 120) : m.end() + 40]
                url = endpoints.filing_file_url(cik, accn, doc)
                return Q4Check(ticker, line, fy_end, derived, accn, doc, s, ctx, url)
    accn, doc, _ = texts[0]
    result = Q4Check(
        ticker, line, fy_end, derived, accn, doc, None, None,
        endpoints.filing_file_url(cik, accn, doc),
    )  # fmt: skip
    # Not a match; recorded so a human can see whether the gap is only rounding.
    unit = Decimal(10) ** 6
    for delta in (-1, 1):
        for s in formats(derived + delta * unit)[:1]:  # millions, 0 decimals
            for a, d, text in texts:
                m = _find(text, s)
                if m:
                    result.near = s
                    result.near_context = text[max(0, m.start() - 120) : m.end() + 40]
                    result.url = endpoints.filing_file_url(cik, a, d)
                    return result
    return result
