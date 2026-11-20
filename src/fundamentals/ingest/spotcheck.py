"""Spot check: a stored fact equals what the filing's own HTML (inline XBRL) shows.

For a filing's primary document we read every `ix:nonFraction` with the fact's
concept name whose context has the fact's period and exactly the fact's
dimensions (none, for a non-dimensional fact), convert the
displayed text with its `scale` and `sign`, and compare to the stored value.
The displayed text, scale and a link are reported so a human can confirm by eye.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from fundamentals.edgar import endpoints
from fundamentals.edgar.client import EdgarClient

_CONTEXT = re.compile(r"<xbrli:context\b[^>]*\bid=\"([^\"]+)\"[^>]*>(.*?)</xbrli:context>", re.S)
_INSTANT = re.compile(r"<xbrli:instant>\s*([\d-]+)\s*</xbrli:instant>")
_START = re.compile(r"<xbrli:startDate>\s*([\d-]+)\s*</xbrli:startDate>")
_END = re.compile(r"<xbrli:endDate>\s*([\d-]+)\s*</xbrli:endDate>")
_NONFRACTION = re.compile(r"<ix:nonFraction\b([^>]*)>(.*?)</ix:nonFraction>", re.S | re.I)
_ATTR = re.compile(r'([\w:-]+)="([^"]*)"')
_TAG = re.compile(r"<[^>]+>")
_EXPLICIT = re.compile(
    r"<xbrldi:explicitMember[^>]*dimension=\"([^\"]+)\"[^>]*>\s*([^<\s]+)\s*</", re.S
)


@dataclass(frozen=True)
class Displayed:
    text: str
    scale: int
    negative: bool
    value: Decimal


@dataclass(frozen=True)
class SpotCheck:
    ticker: str
    concept: str
    period: str
    stored: Decimal
    accession: str
    url: str
    displayed: list[Displayed]

    @property
    def matched(self) -> bool:
        return any(d.value == self.stored for d in self.displayed)


def contexts(doc: str) -> dict[str, tuple[date | None, date, dict | None]]:
    """context id -> (start or None, end/instant, explicit dimensions or None).

    A one-day duration (start = end) has start None, as stored in facts_raw.
    A context with a typed member gets {"<typed>": ...} so it never matches.
    """
    out = {}
    for cid, body in _CONTEXT.findall(doc):
        dims = dict(_EXPLICIT.findall(body)) or None
        if "typedMember" in body:
            dims = {**(dims or {}), "<typed>": "<typed>"}
        elif dims is None and ("<xbrli:segment" in body or "<xbrli:scenario" in body):
            dims = {"<unparsed>": "<unparsed>"}
        if m := _INSTANT.search(body):
            out[cid] = (None, date.fromisoformat(m.group(1)), dims)
        elif (s := _START.search(body)) and (e := _END.search(body)):
            start, end = date.fromisoformat(s.group(1)), date.fromisoformat(e.group(1))
            out[cid] = (None if start == end else start, end, dims)
    return out


def displayed_values(
    doc: str, concept: str, start: date | None, end: date, dims: dict | None = None
) -> list[Displayed]:
    ctx = contexts(doc)
    out = []
    for attrs_s, inner in _NONFRACTION.findall(doc):
        attrs = dict(_ATTR.findall(attrs_s))
        if attrs.get("name") != concept:
            continue
        c = ctx.get(attrs.get("contextRef", ""))
        if c is None or c[2] != (dims or None) or c[0] != start or c[1] != end:
            continue
        text = html.unescape(_TAG.sub("", inner)).strip()
        try:
            base = Decimal(text.replace(",", "")) if text not in ("", "-", "—") else Decimal(0)
        except InvalidOperation:
            continue
        scale = int(attrs.get("scale", "0"))
        negative = attrs.get("sign") == "-"
        value = base.scaleb(scale) * (-1 if negative else 1)
        out.append(Displayed(text, scale, negative, value))
    return out


async def check_fact(
    client: EdgarClient,
    ticker: str,
    cik: str,
    accession: str,
    primary_document: str,
    filed: date,
    concept: str,
    start: date | None,
    end: date,
    stored: Decimal,
    dims: dict | None = None,
) -> SpotCheck:
    url = endpoints.filing_file_url(cik, accession, primary_document)
    doc = (await client.get_document(url, filed)).decode("utf-8", "replace")
    period = f"{start} to {end}" if start else f"at {end}"
    if dims:
        period += " " + ", ".join(f"{a}={m}" for a, m in sorted(dims.items()))
    shown = displayed_values(doc, concept, start, end, dims)
    return SpotCheck(ticker, concept, period, stored, accession, url, shown)
