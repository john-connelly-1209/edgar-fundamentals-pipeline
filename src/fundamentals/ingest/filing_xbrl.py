"""Filing-level XBRL -> facts_raw rows (README decisions D8 / D13).

companyfacts drops two kinds of facts by SEC design: company-specific extension
concepts, and every fact with dimensions (segments, share classes, ...). Both
are read here from each periodic filing's own XBRL instance document:

- inline XBRL filings (2019+): SEC's extracted instance `<doc>_htm.xml`, which
  carries the filer's values with `sign` and `scale` already applied;
- older filings: the filer's instance `<prefix>-<date>.xml`.

The instance is located from the filing folder listing (`index.json`).

Normalization, so a fact that companyfacts also carries gets the *same* fact_id:
- taxonomy: standard namespaces map to SEC's names (`us-gaap`, `dei`, `srt`, ...),
  whatever prefix the filer used; 2009-era `http://xbrl.us/us-gaap/...` is
  `us-gaap` too. Any other namespace is a company extension, named by the
  filer's own prefix (e.g. `aapl`).
- unit: measure local names, `num/den` for divides (`USD`, `shares`, `USD/shares`).
- dimensions: canonical JSON {axis: member} with QNames normalized the same
  way; a typed member is stored as its element's text value.
- a one-day duration (startDate = endDate) is stored without a start date, as
  companyfacts stores it.

Insert policy (see `classify`): a filing fact is inserted unless companyfacts
already holds it, either under the identical fact_id or as the same concept,
period and value under a different unit label (companyfacts sometimes relabels
units, e.g. `USD/shares_unit`). The same fact_id with a different value is a
conflict: the companyfacts row is kept, the filing value is skipped and
reported. In practice this inserts all dimensional and extension facts plus
the rare standard facts companyfacts lacks.

Only numeric facts are rows (facts_raw.value is a decimal). Skipped, and
counted per filing: non-numeric facts (text blocks, dates, names), nil facts,
facts of another entity in a joint filing, tuples, and values with more than
6 fractional digits (the column can't hold them exactly and is never rounded).
A filing that reports the same fact twice with different values keeps the most
precise one (highest `decimals`) when the others are consistent with it after
rounding; otherwise every version is skipped and counted as a conflict.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

import pyarrow.compute as pc

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import CircuitOpen, EdgarClient, EdgarError
from fundamentals.ingest.companyfacts import (
    ACCEPTANCE,
    acceptance_times,
    canonical_dimensions,
    fact_id,
    to_table,
)
from fundamentals.universe.filings import fetch_company

SOURCE = "filing_xbrl"
CIRCUIT_WAITS = 10  # breaker cooldowns to sit out per filing before recording a failure
PERIODIC_FORMS = frozenset(
    {"10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-KT/A", "10-QT", "10-QT/A"}
)

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_NOT_FACTS = (XBRLI, "http://www.xbrl.org/2003/linkbase", XBRLDI)

_STANDARD_NS = [
    re.compile(r"^https?://fasb\.org/(?P<t>[a-z-]+)/\d"),
    re.compile(r"^https?://xbrl\.sec\.gov/(?P<t>[a-z-]+)/\d"),
    re.compile(r"^https?://xbrl\.us/(?P<t>[a-z-]+)/\d"),
]
_IFRS_NS = re.compile(r"^https?://xbrl\.ifrs\.org/taxonomy/[\d-]+/ifrs-full$")
_LINKBASE = re.compile(r"_(cal|def|lab|pre|ref)\.xml$", re.I)
_RENDERED = re.compile(r"^R\d+\.xml$", re.I)
_MAX_FRAC = Decimal("0.000001")
# XBRL <forever/> period. companyfacts reports such facts as 1900-01-01 -> 2199-12-31
# (seen for ORCL); using the same bounds keeps fact_ids equal across both sources.
FOREVER = ("1900-01-01", "2199-12-31")


class InstanceError(ValueError):
    """The filing's instance document can't be located or parsed unambiguously."""


def standard_taxonomy(uri: str) -> str | None:
    for pat in _STANDARD_NS:
        if m := pat.match(uri):
            return m.group("t")
    return "ifrs-full" if _IFRS_NS.match(uri) else None


def taxonomy_of(uri: str, prefix: str) -> str:
    return standard_taxonomy(uri) or prefix


def instance_name(names: list[str]) -> str:
    """Pick the instance document out of a filing folder listing."""
    extracted = [n for n in names if n.lower().endswith("_htm.xml")]
    if len(extracted) == 1:
        return extracted[0]
    if extracted:
        raise InstanceError(f"several extracted instances: {extracted}")
    cands = [
        n
        for n in names
        if n.lower().endswith(".xml")
        and not _LINKBASE.search(n)
        and not _RENDERED.match(n)
        and n.lower() not in ("filingsummary.xml", "defnref.xml")
    ]
    if len(cands) != 1:
        raise InstanceError(f"expected one instance document, found {cands}")
    return cands[0]


@dataclass
class ParsedInstance:
    rows: list[dict]
    fy: int | None
    fp: str | None
    skipped: Counter = field(default_factory=Counter)


def _date(el: ET.Element | None) -> str:
    """ISO date of a period element; an xs:dateTime keeps its date part."""
    if el is None or not (el.text or "").strip():
        raise InstanceError("context period has no date")
    text = el.text.strip()[:10]
    date.fromisoformat(text)  # validate
    return text


def _local(tag: str) -> tuple[str, str]:
    uri, _, local = tag[1:].partition("}")
    return uri, local


def parse_instance(content: bytes, cik: str) -> ParsedInstance:
    """Numeric facts of one instance document (no filing metadata yet)."""
    ns: dict[str, str] = {}
    ambiguous: set[str] = set()
    root = None
    try:
        for event, item in ET.iterparse(io.BytesIO(content), events=("start-ns", "start")):
            if event == "start-ns":
                prefix, uri = item
                if ns.get(prefix, uri) != uri:
                    # Some filing agents redeclare a local default namespace on every
                    # xbrldi:explicitMember. Element names are already resolved by the
                    # parser; only a QName *value* using this prefix would be ambiguous.
                    ambiguous.add(prefix)
                    continue
                ns[prefix] = uri
            elif root is None:
                root = item
    except ET.ParseError as e:
        raise InstanceError(f"XML parse error: {e}") from e
    uri_prefix = {}
    for p, u in ns.items():
        uri_prefix.setdefault(u, p)

    def qname(text: str) -> str:
        text = text.strip()
        pfx, _, local = text.rpartition(":")
        if pfx in ambiguous:
            raise InstanceError(f"QName {text!r} uses prefix {pfx!r}, bound to two namespaces")
        if pfx not in ns:
            raise InstanceError(f"undeclared prefix in QName {text!r}")
        return f"{taxonomy_of(ns[pfx], pfx)}:{local}"

    def measure(el: ET.Element) -> str:
        return el.text.strip().rpartition(":")[2]

    contexts: dict[str, tuple] = {}
    units: dict[str, str] = {}
    for el in root:
        if el.tag == f"{{{XBRLI}}}context":
            ident = el.find(f"{{{XBRLI}}}entity/{{{XBRLI}}}identifier")
            dims = {}
            for holder in (
                el.find(f"{{{XBRLI}}}entity/{{{XBRLI}}}segment"),
                el.find(f"{{{XBRLI}}}scenario"),
            ):
                if holder is None:
                    continue
                for m in holder:
                    if m.tag == f"{{{XBRLDI}}}explicitMember":
                        dims[qname(m.get("dimension"))] = qname(m.text)
                    elif m.tag == f"{{{XBRLDI}}}typedMember":
                        dims[qname(m.get("dimension"))] = "".join(m.itertext()).strip()
            period = el.find(f"{{{XBRLI}}}period")
            inst = period.find(f"{{{XBRLI}}}instant")
            if inst is not None:
                start, end = None, _date(inst)
            elif period.find(f"{{{XBRLI}}}forever") is not None:
                start, end = FOREVER  # companyfacts' representation of <forever/>
            else:
                start = _date(period.find(f"{{{XBRLI}}}startDate"))
                end = _date(period.find(f"{{{XBRLI}}}endDate"))
                if start == end:
                    start = None  # one-day duration: the companyfacts convention
            contexts[el.get("id")] = (ident.text.strip(), start, end, dims or None)
        elif el.tag == f"{{{XBRLI}}}unit":
            div = el.find(f"{{{XBRLI}}}divide")
            if div is not None:
                num = div.findall(f"{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure")
                den = div.findall(f"{{{XBRLI}}}unitDenominator/{{{XBRLI}}}measure")
                units[el.get("id")] = (
                    "*".join(map(measure, num)) + "/" + "*".join(map(measure, den))
                )
            else:
                units[el.get("id")] = "*".join(map(measure, el.findall(f"{{{XBRLI}}}measure")))

    want_cik = int(cik)
    skipped: Counter = Counter()
    fy = fp = None
    # fact key -> list of (value, decimals)
    found: dict[tuple, list[tuple[Decimal, float]]] = {}
    for el in root:
        if not isinstance(el.tag, str):
            continue  # comments / processing instructions
        uri, local = _local(el.tag)
        if uri in _NOT_FACTS:
            continue
        ctx_ref = el.get("contextRef")
        if ctx_ref is None:
            skipped["tuple"] += 1
            continue
        ctx = contexts.get(ctx_ref)
        if ctx is None:
            raise InstanceError(f"fact {local} refers to unknown context {ctx_ref!r}")
        ident, start, end, dims = ctx
        standard = standard_taxonomy(uri)
        taxonomy = standard or uri_prefix.get(uri, "")
        unit_ref = el.get("unitRef")
        if unit_ref is None:
            if taxonomy == "dei" and dims is None and el.text:
                if local == "DocumentFiscalYearFocus" and el.text.strip()[:4].isdigit():
                    fy = int(el.text.strip()[:4])
                elif local == "DocumentFiscalPeriodFocus":
                    fp = el.text.strip()
            skipped["non_numeric"] += 1
            continue
        if el.get(XSI_NIL) == "true":
            skipped["nil"] += 1
            continue
        if not ident.isdigit() or int(ident) != want_cik:
            skipped["other_entity"] += 1
            continue
        try:
            value = Decimal((el.text or "").strip())
        except InvalidOperation:
            raise InstanceError(f"non-numeric value {el.text!r} for {local}") from None
        if value != value.quantize(_MAX_FRAC, rounding=ROUND_HALF_EVEN):
            skipped["over_6_decimals"] += 1
            continue
        if unit_ref not in units:
            raise InstanceError(f"fact {local} refers to unknown unit {unit_ref!r}")
        dec = el.get("decimals", "INF")
        decimals = float("inf") if dec == "INF" else float(int(dec))
        key = (taxonomy, local, units[unit_ref], start, end, canonical_dimensions(dims), standard)
        found.setdefault(key, []).append((value, decimals))

    rows = []
    for (taxonomy, tag, unit, start, end, dims, standard), versions in found.items():
        value = _resolve_duplicates(versions)
        decimals = max(d for _, d in versions)
        if value is None:
            skipped["inconsistent_duplicate"] += len(versions)
            continue
        rows.append(
            {
                "taxonomy": taxonomy,
                "tag": tag,
                "unit": unit,
                "period_start": start,
                "period_end": end,
                "dimensions": dims,
                "value": value,
                "standard": standard is not None,
                "decimals": decimals,
            }
        )
    return ParsedInstance(rows, fy, fp, skipped)


def _resolve_duplicates(versions: list[tuple[Decimal, float]]) -> Decimal | None:
    """One value for a fact reported several times in one filing, or None if inconsistent."""
    values = {v for v, _ in versions}
    if len(values) == 1:
        return versions[0][0]
    best, best_dec = max(versions, key=lambda x: x[1])
    for v, d in versions:
        if d == float("inf"):
            if v != best:
                return None
            continue
        q = Decimal(1).scaleb(-int(d))
        if best.quantize(q, rounding=ROUND_HALF_EVEN) != v.quantize(q, rounding=ROUND_HALF_EVEN):
            return None
    return best


@dataclass(frozen=True)
class FilingRef:
    accession: str
    form: str
    filing_date: date


async def fetch_instance(client: EdgarClient, cik: str, f: FilingRef) -> tuple[str, bytes]:
    """(instance URL, bytes) for one filing."""
    listing = endpoints.filing_file_url(cik, f.accession, "index.json")
    items = json.loads(await client.get(listing, Kind.FILING_META))["directory"]["item"]
    name = instance_name([i["name"] for i in items])
    url = endpoints.filing_file_url(cik, f.accession, name)
    return url, await client.get(url, Kind.XBRL_INSTANCE)


def filing_rows(
    cik: str,
    f: FilingRef,
    parsed: ParsedInstance,
    acceptance: dict[str, datetime],
    fy_fp: dict[str, tuple[int | None, str | None]],
) -> list[dict]:
    """facts_raw row dicts for one parsed filing (ingested_at is added later)."""
    if f.accession not in acceptance:
        # Every periodic filing is in submissions (it is where the list came from).
        raise InstanceError(f"{f.accession} has no acceptance time in submissions")
    filed_at = acceptance[f.accession]
    # fy/fp: companyfacts' values for this accession when it has any (one value
    # per filing, keeps rows of the same filing consistent), else the instance's dei.
    fy, fp = fy_fp.get(f.accession, (parsed.fy, parsed.fp))
    out = []
    for r in parsed.rows:
        start, end = r["period_start"], r["period_end"]
        out.append(
            {
                "fact_id": fact_id(
                    cik,
                    r["taxonomy"],
                    r["tag"],
                    r["unit"],
                    start,
                    end,
                    r["dimensions"],
                    f.accession,
                ),
                "cik": cik,
                "taxonomy": r["taxonomy"],
                "tag": r["tag"],
                "unit": r["unit"],
                "period_start": date.fromisoformat(start) if start else None,
                "period_end": date.fromisoformat(end),
                "period_type": "duration" if start else "instant",
                "dimensions": r["dimensions"],
                "value": r["value"],
                "accession": f.accession,
                "form": f.form,
                "fy": fy,
                "fp": fp,
                "filed_date": f.filing_date,
                "filed_at": filed_at,
                "filed_at_source": ACCEPTANCE,
                "frame": None,  # frames are SEC's companyfacts construct
                "source": SOURCE,
                "standard": r["standard"],  # dropped before storing
                "decimals": r.get("decimals", float("inf")),  # dropped before storing
            }
        )
    return out


# ---- ingestion ----------------------------------------------------------------


@dataclass
class FilingIngest:
    """Per-company outcome of one filing-XBRL ingest pass."""

    ticker: str
    cik: str
    filings: int = 0
    parsed: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)  # (accession, error)
    source_rows: int = 0
    inserted: int = 0
    buckets: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)
    conflicts: list[tuple] = field(default_factory=list)
    missing_from_companyfacts: list[tuple] = field(default_factory=list)


def _rounded(value: Decimal, decimals: float) -> Decimal | None:
    if decimals == float("inf"):
        return None
    return value.quantize(Decimal(1).scaleb(-int(decimals)), rounding=ROUND_HALF_EVEN)


def periodic_filings(filings) -> list[FilingRef]:
    return [
        FilingRef(f.accession, f.form, f.filing_date)
        for f in filings
        if f.is_xbrl and f.form in PERIODIC_FORMS
    ]


def classify(rows: list[dict], cf: dict[str, Decimal], cf_loose: set[tuple]) -> tuple:
    """Split one filing's rows into (to_insert, buckets, conflicts, missing_from_cf).

    `cf`: fact_id -> value of the company's companyfacts rows.
    `cf_loose`: (accession, taxonomy, tag, period_start, period_end, value) of the same rows.
    """
    keep, buckets, conflicts, missing = [], Counter(), [], []
    for r in rows:
        prior = cf.get(r["fact_id"])
        if prior is not None:
            if prior == r["value"]:
                buckets["confirmed_exact"] += 1
            elif _rounded(r["value"], r.get("decimals", float("inf"))) == prior:
                # companyfacts reports the value rounded to the filer's `decimals`
                # (e.g. a 3.803% rate tagged decimals=3 appears as 0.038).
                buckets["confirmed_cf_rounded"] += 1
            else:
                buckets["conflict"] += 1
                conflicts.append(
                    (r["accession"], r["taxonomy"], r["tag"], prior, r["value"], r["unit"])
                )
            continue
        if r["dimensions"] is None and r["standard"]:
            loose = (
                r["accession"],
                r["taxonomy"],
                r["tag"],
                r["period_start"],
                r["period_end"],
                r["value"],
            )
            if loose in cf_loose:
                buckets["confirmed_unit_label"] += 1
                continue
            buckets["inserted_standard_missing_from_cf"] += 1
            missing.append((r["accession"], r["taxonomy"], r["tag"], r["unit"], r["value"]))
        elif r["dimensions"] is not None:
            buckets["inserted_dimensional"] += 1
        else:
            buckets["inserted_extension"] += 1
        keep.append(r)
    return keep, buckets, conflicts, missing


async def ingest_company_filings(
    client: EdgarClient,
    store,
    ticker: str,
    cik: str,
    ingested_at: datetime,
    *,
    limit: int | None = None,
    concurrency: int = 8,
    batch: int = 16,
) -> FilingIngest:
    """Ingest every periodic XBRL filing of one company (the newest `limit` if given).

    Memory: filings are handled `batch` at a time. Within a batch the downloads run
    concurrently but parsing is one filing at a time, and the batch's new rows are
    appended before the next batch starts.
    """
    _, filings = await fetch_company(client, cik)
    refs = periodic_filings(filings)
    if limit is not None:
        refs = refs[-limit:]
    acceptance = await acceptance_times(client, cik)

    cols = ["fact_id", "value", "source", "accession", "taxonomy", "tag", "period_start",
            "period_end", "fy", "fp"]  # fmt: skip
    t = store.read(cik, cols)
    t = t.filter(pc.not_equal(t["source"], SOURCE))
    cf = dict(zip(t["fact_id"].to_pylist(), t["value"].to_pylist(), strict=True))
    cf_loose = set(
        zip(*(t[c].to_pylist() for c in
              ("accession", "taxonomy", "tag", "period_start", "period_end", "value")),
            strict=True)
    )  # fmt: skip
    fy_fp: dict[str, tuple] = {}
    for a, fy, fp in zip(*(t[c].to_pylist() for c in ("accession", "fy", "fp")), strict=True):
        fy_fp.setdefault(a, (fy, fp))
    del t

    out = FilingIngest(ticker, cik, filings=len(refs))
    sem = asyncio.Semaphore(concurrency)

    async def download(f: FilingRef):
        async with sem:
            for _ in range(CIRCUIT_WAITS + 1):
                try:
                    _, content = await fetch_instance(client, cik, f)
                    return f, content, None
                except CircuitOpen as e:
                    # SEC is failing repeatedly: wait for the breaker's cooldown, then
                    # retry, rather than recording a transient outage as a failed filing.
                    err = f"{type(e).__name__}: {e}"
                    await asyncio.sleep(max(0.0, e.until - time.time()) + 1)
                except (InstanceError, EdgarError) as e:
                    return f, None, f"{type(e).__name__}: {e}"
                except Exception as e:  # an unexpected document shape fails this filing only
                    return f, None, f"unexpected {type(e).__name__}: {e}"
            return f, None, err

    retry: list[FilingRef] = []

    def handle(f: FilingRef, content: bytes | None, err: str | None, keep: list, final: bool):
        if err is None:
            try:
                parsed = parse_instance(content, cik)
                rows = filing_rows(cik, f, parsed, acceptance, fy_fp)
            except InstanceError as e:
                err = f"{type(e).__name__}: {e}"
            except Exception as e:
                err = f"unexpected {type(e).__name__}: {e}"
        if err:
            # SEC 5xx bursts: a filing that exhausted its retries gets one later chance.
            if not final and err.startswith("RetriesExhausted"):
                retry.append(f)
            else:
                out.failed.append((f.accession, err))
            return
        out.parsed += 1
        out.skipped.update(parsed.skipped)
        k, b, c, m = classify(rows, cf, cf_loose)
        out.source_rows += len(rows)
        out.buckets.update(b)
        out.conflicts += c
        out.missing_from_companyfacts += m
        keep += k

    def flush(keep: list) -> None:
        for r in keep:
            del r["standard"], r["decimals"]
        if keep:
            out.inserted += store.append(cik, to_table(keep, ingested_at))

    async def run(group: list[FilingRef], final: bool) -> None:
        for i in range(0, len(group), batch):
            keep: list[dict] = []
            for f, content, err in await asyncio.gather(*map(download, group[i : i + batch])):
                await asyncio.to_thread(handle, f, content, err, keep, final)
            flush(keep)

    await run(refs, final=False)
    if retry:
        await run(list(retry), final=True)
    return out
