"""companyfacts JSON -> facts_raw rows.

filed_at method: each fact's accession is looked up in the company's full
submissions history (recent + older pages), whose `acceptanceDateTime` is the
EDGAR acceptance time in UTC. (Verified against filing index pages: e.g. AAPL
0000320193-26-000026 shows 13:05:15Z in submissions and "Accepted 08:05:15"
Eastern on its index page.) If an accession is missing from submissions, the
fact falls back to the end of its filing date in US Eastern time (23:59:59
EST = 04:59:59Z next day, the later of EST/EDT), so it can never appear before
it was public; such rows carry filed_at_source = "filed_date_end_of_day".

Gaps of the companyfacts endpoint, by SEC design:
- no dimensional (segment) facts: `dimensions` is null for every row;
- no company-specific extension tags (only standard taxonomies).
Both need filing-level XBRL parsing. The hook: `fact_id` already includes
canonical dimensions, and `source` distinguishes "companyfacts" from a future
"filing_xbrl" source writing to the same table.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pyarrow as pa

from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.store.schemas import FACTS_RAW

SOURCE = "companyfacts"
ACCEPTANCE = "submissions.acceptanceDateTime"
END_OF_DAY = "filed_date_end_of_day"
_EOD_UTC = timedelta(hours=23 + 5, minutes=59, seconds=59)  # 23:59:59 EST = 04:59:59Z next day


def fact_id(
    cik: str,
    taxonomy: str,
    tag: str,
    unit: str,
    period_start: str | None,
    period_end: str,
    dimensions: str | None,
    accession: str,
) -> str:
    key = "\x1f".join(
        [cik, taxonomy, tag, unit, period_start or "", period_end, dimensions or "", accession]
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def canonical_dimensions(dims: dict[str, str] | None) -> str | None:
    return json.dumps(dims, sort_keys=True, separators=(",", ":")) if dims else None


def parse_acceptance(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def iter_facts(cik: str, companyfacts: dict, acceptance: dict[str, datetime]) -> Iterator[dict]:
    """Yield one row dict per (fact, accession) in a companyfacts document."""
    for taxonomy, tags in companyfacts.get("facts", {}).items():
        for tag, tag_data in tags.items():
            for unit, values in tag_data.get("units", {}).items():
                for v in values:
                    start, end, accn = v.get("start"), v["end"], v["accn"]
                    filed_date = date.fromisoformat(v["filed"])
                    if accn in acceptance:
                        filed_at, how = acceptance[accn], ACCEPTANCE
                    else:
                        midnight = datetime(*filed_date.timetuple()[:3], tzinfo=UTC)
                        filed_at, how = midnight + _EOD_UTC, END_OF_DAY
                    dims = None  # companyfacts carries no dimensions
                    yield {
                        "fact_id": fact_id(cik, taxonomy, tag, unit, start, end, dims, accn),
                        "cik": cik,
                        "taxonomy": taxonomy,
                        "tag": tag,
                        "unit": unit,
                        "period_start": date.fromisoformat(start) if start else None,
                        "period_end": date.fromisoformat(end),
                        "period_type": "duration" if start else "instant",
                        "dimensions": dims,
                        "value": v["val"],
                        "accession": accn,
                        "form": v["form"],
                        "fy": int(v["fy"]) if v.get("fy") is not None else None,
                        "fp": v.get("fp"),
                        "filed_date": filed_date,
                        "filed_at": filed_at,
                        "filed_at_source": how,
                        "frame": v.get("frame"),
                        "source": SOURCE,
                    }


def to_table(rows: Iterable[dict], ingested_at: datetime) -> pa.Table:
    cols: dict[str, list] = {name: [] for name in FACTS_RAW.names}
    for r in rows:
        r["ingested_at"] = ingested_at
        for name in FACTS_RAW.names:
            cols[name].append(r[name])
    return pa.table(cols, schema=FACTS_RAW)


def load_json(raw: bytes) -> dict:
    """Exact decimals: never let a filed value pass through a float."""
    return json.loads(raw, parse_float=Decimal, parse_int=Decimal)


async def acceptance_times(client: EdgarClient, cik: str) -> dict[str, datetime]:
    sub = await client.get_submissions(cik)
    pages = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):
        pages.append(
            json.loads(await client.get(endpoints.submissions_page_url(f["name"]), Kind.JSON))
        )
    out = {}
    for p in pages:
        for accn, t in zip(p["accessionNumber"], p["acceptanceDateTime"], strict=True):
            if t:
                out[accn] = parse_acceptance(t)
    return out


async def build_company_table(client: EdgarClient, cik: str, ingested_at: datetime) -> pa.Table:
    raw = await client.get(endpoints.companyfacts_url(cik), Kind.JSON)
    facts = load_json(raw)
    if endpoints.normalize_cik(int(facts["cik"])) != cik:
        raise ValueError(f"companyfacts for {cik} reports cik {facts['cik']}")
    acceptance = await acceptance_times(client, cik)
    return to_table(iter_facts(cik, facts, acceptance), ingested_at)
