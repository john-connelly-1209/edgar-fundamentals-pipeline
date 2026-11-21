"""Tags that appear on a filing's face financial statements (Stage 5 report).

SEC renders every XBRL filing into R pages (R2.htm, R4.htm, ...) listed in the
filing's FilingSummary.xml. Reports in the "Statements" menu category are the
face statements (income statement, balance sheet, cash flow, equity,
comprehensive income, and their parentheticals). Each row of an R page names
its concept in an element id like `defref_us-gaap_Revenues`.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient

_DEFREF = re.compile(r"defref_([A-Za-z][A-Za-z0-9-]*)_([A-Za-z][A-Za-z0-9]*)")


@dataclass
class FaceTags:
    accession: str
    statements: list[str] = field(default_factory=list)  # report short names
    tags: set[tuple[str, str]] = field(default_factory=set)  # (prefix, tag)


def statement_reports(summary: bytes) -> list[tuple[str, str]]:
    """(short name, R file) for each face-statement report in a FilingSummary.xml."""
    root = ET.fromstring(summary)
    out = []
    for r in root.iter("Report"):
        cat = (r.findtext("MenuCategory") or "").strip()
        name = (r.findtext("ShortName") or "").strip()
        f = (r.findtext("HtmlFileName") or r.findtext("XmlFileName") or "").strip()
        if not f:
            continue
        # Older summaries have no MenuCategory; fall back to the report's name.
        if cat == "Statements" or (
            not cat
            and re.search(r"statement|balance sheet", name, re.I)
            and not re.search(r"polic|note|detail|table", name, re.I)
        ):
            out.append((name, f))
    return out


def tags_in_report(page: bytes) -> set[tuple[str, str]]:
    return {(m.group(1), m.group(2)) for m in _DEFREF.finditer(page.decode("utf-8", "replace"))}


async def face_tags(
    client: EdgarClient, cik: str, accession: str, filed: date | None = None
) -> FaceTags:
    out = FaceTags(accession)
    summary = await client.get(
        endpoints.filing_file_url(cik, accession, "FilingSummary.xml"), Kind.FILING_META
    )
    for name, f in statement_reports(summary):
        page = await client.get(
            endpoints.filing_file_url(cik, accession, f), Kind.DOCUMENT, filed_date=filed
        )
        out.statements.append(name)
        out.tags |= tags_in_report(page)
    return out
