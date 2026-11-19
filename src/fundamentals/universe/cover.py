"""Trading symbols from the XBRL cover page (SEC's rendered R1 page) of a filing.

`dei:TradingSymbol` has been required on 10-K/10-Q cover pages since 2019;
before that it was optional and most filers omitted it.

Joint filings (e.g. Dow Inc. + The Dow Chemical Company) list one section per
registrant, each starting with its own "Entity Central Index Key" row. Symbols
are attributed to the CIK of the section they appear in, so a parent's ticker is
never credited to a subsidiary that shares the filing.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient, EdgarHTTPError

NOT_A_SYMBOL = {"NONE", "N/A", "NA"}
# Exchange symbols, incl. debt/preferred forms like "GE 29", "DOW/44", "ORCL PRD".
# Rejects filer junk seen on real cover pages: "0", "CUSIP-718507BK1" (with an em dash).
_SYMBOL = re.compile(r"[A-Z][A-Z0-9 ./-]{0,19}")

_TR = re.compile(r"<tr\b(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<t[dh]\b.*?</t[dh]>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_XML_ROW = re.compile(r"<Row>(.*?)</Row>", re.S)
_XML_LABEL = re.compile(r"<Label>(.*?)</Label>", re.S)
_XML_VALUE = re.compile(r"<NonNumbericText>(.*?)</NonNumbericText>", re.S)


@dataclass(frozen=True)
class CoverSymbol:
    cik: str
    symbol: str
    security_title: str | None


def _text(fragment: str) -> str:
    return html.unescape(_TAG.sub("", fragment)).replace("\xa0", " ").strip()


def _rows(page: str) -> list[tuple[str, list[str], bool]]:
    """(label, values, is_section_header) for each row, in page order."""
    if "<Row>" in page:  # 2009-2011 era R1.xml rendering
        out = []
        for row in _XML_ROW.findall(page):
            label = _XML_LABEL.search(row)
            values = [_text(v) for v in _XML_VALUE.findall(row)]
            out.append((_text(label.group(1)) if label else "", values, False))
        return out
    out = []
    for m in _TR.finditer(page):
        cells = [_text(c) for c in _CELL.findall(m.group(0))]
        if not cells:
            continue
        is_header = bool(re.search(r'class="rh"', m.group(1)))
        out.append((cells[0], [c for c in cells[1:] if c], is_header))
    return out


def clean_symbols(values: list[str]) -> list[str]:
    """Normalize a Trading Symbol row's cells; one cell may hold "GOOG, GOOGL"."""
    out = []
    for v in values:
        for part in v.split(","):
            sym = " ".join(part.split()).upper()
            if sym not in NOT_A_SYMBOL and _SYMBOL.fullmatch(sym):
                out.append(sym)
    return out


def parse_cover(page: str, filer_cik: str) -> list[CoverSymbol]:
    filer_cik = endpoints.normalize_cik(filer_cik)
    current: str | None = None
    title: str | None = None
    pending: list[tuple[str, str | None]] = []  # symbols seen before any CIK row
    out: list[CoverSymbol] = []
    seen: set[tuple[str, str]] = set()

    def add(cik: str, symbol: str, t: str | None) -> None:
        if (cik, symbol) not in seen:
            seen.add((cik, symbol))
            out.append(CoverSymbol(cik, symbol, t))

    for label, values, is_header in _rows(page):
        if is_header:
            title = None
        if label == "Entity Central Index Key" and values and values[0].isdigit():
            current = endpoints.normalize_cik(values[0])
            for sym, t in pending:
                add(current, sym, t)
            pending.clear()
        elif label.startswith("Title of 12(b) Security") or label == "Security 12(b) Title":
            title = values[0] if values else None
        elif label == "Trading Symbol":
            for sym in clean_symbols(values):
                if current is None:
                    pending.append((sym, title))
                else:
                    add(current, sym, title)
    for sym, t in pending:
        add(filer_cik, sym, t)
    return out


async def fetch_cover(client: EdgarClient, cik: str, accession: str) -> str | None:
    """The filing's rendered cover page, or None if the filing has no R1 rendering."""
    for name in ("R1.htm", "R1.xml"):
        url = endpoints.filing_file_url(cik, accession, name)
        try:
            return (await client.get(url, Kind.FILING_META)).decode("utf-8", "replace")
        except EdgarHTTPError as e:
            if e.status != 404:
                raise
    return None
