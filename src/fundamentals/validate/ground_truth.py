"""Stage 8: ground-truth evaluation harness.

Ground truth is transcribed by a human from the filings (never by code, never
from licensed data) into `ground_truth/<TICKER>.csv` with columns:

    cik, canonical_line, period_end, period_type, value, units_as_presented,
    source_page_or_url

- period_type: FY, Q1, Q2, Q3 or Q4 for income/cash-flow lines (a standalone
  quarter, not year-to-date), or `instant` for balance-sheet lines.
- value: the number exactly as printed, in `units_as_presented`; parentheses or
  a leading minus for negatives; thousands separators allowed.
- units_as_presented: units | thousands | millions | billions (per-share and
  share lines are usually `units` or `millions`).

`python -m fundamentals.validate.ground_truth template TICKER [--years 3]`
writes a pre-filled sheet (lines and periods, values blank, source links).
`python -m fundamentals.validate.ground_truth eval` compares every sheet with the
current view of facts_periods (latest versions). Tolerance is half a presented
unit. The presented unit is `units_as_presented` times the decimals printed:
"416,161" in millions -> 1 million (+/- 0.5M); "391.0" in billions -> 0.1 billion
(+/- 50M); EPS "6.08" in units -> 0.01 (+/- 0.005).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.edgar import endpoints
from fundamentals.edgar.cache import Kind
from fundamentals.edgar.client import EdgarClient
from fundamentals.mapping.standard import load_template
from fundamentals.store.tables import connect
from fundamentals.universe.build import load_members

COLUMNS = ["cik", "canonical_line", "period_end", "period_type", "value",
           "units_as_presented", "source_page_or_url"]  # fmt: skip
SCALES = {"units": 1, "thousands": 10**3, "millions": 10**6, "billions": 10**9}
PERIOD_TYPES = {"FY", "Q1", "Q2", "Q3", "Q4", "instant"}


class GroundTruthError(ValueError):
    pass


@dataclass(frozen=True)
class Cell:
    cik: str
    line: str
    period_end: date
    period_type: str
    value: Decimal  # in units (scaled)
    unit: Decimal  # presented unit, in units (scale x printed decimals)
    source: str
    file: str
    row: int


def parse_value(text: str) -> Decimal:
    t = text.strip().replace(",", "").replace("$", "").replace(" ", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise GroundTruthError(f"not a number: {text!r}") from None
    return -v if neg else v


def presented_decimals(text: str) -> int:
    """Digits printed after the decimal point ("6.08" -> 2, "416,161" -> 0)."""
    t = text.strip().strip("()").replace(",", "")
    return len(t.split(".", 1)[1].rstrip(")")) if "." in t else 0


def read_sheet(path: Path, lines: set[str]) -> list[Cell]:
    """Filled rows of one sheet (rows with a blank value are not yet transcribed)."""
    out = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        r = csv.DictReader(f)
        if r.fieldnames is None or [c.strip() for c in r.fieldnames] != COLUMNS:
            raise GroundTruthError(f"{path}: columns must be {COLUMNS}")
        for i, row in enumerate(r, start=2):
            if not (row["value"] or "").strip():
                continue
            where = f"{path.name}:{i}"
            if row["canonical_line"] not in lines:
                raise GroundTruthError(f"{where}: unknown line {row['canonical_line']!r}")
            if row["period_type"] not in PERIOD_TYPES:
                raise GroundTruthError(f"{where}: period_type must be one of {PERIOD_TYPES}")
            units = row["units_as_presented"].strip().lower()
            if units not in SCALES:
                raise GroundTruthError(f"{where}: units_as_presented must be one of {list(SCALES)}")
            scale = Decimal(SCALES[units])
            out.append(
                Cell(
                    cik=row["cik"].strip().zfill(10),
                    line=row["canonical_line"],
                    period_end=date.fromisoformat(row["period_end"].strip()),
                    period_type=row["period_type"],
                    value=parse_value(row["value"]) * scale,
                    unit=scale * Decimal(10) ** -presented_decimals(row["value"]),
                    source=row["source_page_or_url"],
                    file=path.name,
                    row=i,
                )
            )
    return out


@dataclass
class Result:
    cell: Cell
    produced: Decimal | None
    accession: str | None

    @property
    def matched(self) -> bool:
        return self.produced is not None and abs(self.produced - self.cell.value) <= (
            self.cell.unit / 2
        )


def evaluate(data_dir: str | Path, cells: list[Cell]) -> list[Result]:
    con = connect(data_dir)
    out = []
    for c in cells:
        if c.period_type == "instant":
            row = con.execute(
                "select value, accession from facts_periods where is_latest and cik = ? "
                "and canonical_line = ? and period_end = ? and period_start is null limit 1",
                [c.cik, c.line, c.period_end],
            ).fetchone()
        else:
            row = con.execute(
                "select value, accession from facts_periods where is_latest and cik = ? "
                "and canonical_line = ? and period_end = ? and fiscal_period = ? "
                "and period_start is not null",
                [c.cik, c.line, c.period_end, c.period_type],
            ).fetchone()
        out.append(Result(c, row[0] if row else None, row[1] if row else None))
    return out


def metrics(results: list[Result]) -> dict:
    n = len(results)
    produced = [r for r in results if r.produced is not None]
    matched = [r for r in results if r.matched]
    return {
        "cells": n,
        "produced": len(produced),
        "matched": len(matched),
        "accuracy_pct": round(100 * len(matched) / n, 2) if n else None,
        "coverage_pct": round(100 * len(produced) / n, 2) if n else None,
        "precision_pct": round(100 * len(matched) / len(produced), 2) if produced else None,
    }


async def _primary_docs(client: EdgarClient, cik: str) -> dict[str, str]:
    sub = await client.get_submissions(cik)
    pages = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):
        pages.append(
            json.loads(await client.get(endpoints.submissions_page_url(f["name"]), Kind.JSON))
        )
    return {
        a: d for p in pages for a, d in zip(p["accessionNumber"], p["primaryDocument"],
                                              strict=True)
    }  # fmt: skip


async def template(ticker: str, years: int, out_dir: Path) -> Path:
    settings = load_settings()
    members = {m.ticker: m for m in load_members(Path("config") / "universe_tier1.csv")}
    if ticker not in members:
        raise SystemExit(f"{ticker} is not a Tier 1 member")
    cik = members[ticker].cik
    lines = load_template()
    con = connect(settings.data_dir)
    fys = con.execute(
        "select distinct f.period_end, f.accession from facts_raw f where f.cik = ? "
        "and f.form = '10-K' and f.taxonomy = 'us-gaap' and f.dimensions is null "
        "and f.period_type = 'duration' and f.period_end <= f.filed_date "
        "and f.period_end - f.period_start between 350 and 380 "
        "qualify row_number() over (partition by f.accession order by f.period_end desc) = 1 "
        "order by f.period_end desc",
        [cik],
    ).fetchall()
    seen, picks = set(), []
    for end, accn in fys:
        if end not in seen:
            seen.add(end)
            picks.append((end, accn))
    picks = picks[:years]
    async with EdgarClient.from_settings(settings) as client:
        docs = await _primary_docs(client, cik)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{ticker}.csv"
    if path.exists():
        raise SystemExit(f"{path} exists; not overwriting a transcription sheet")
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        for end, accn in picks:
            url = endpoints.filing_file_url(cik, accn, docs.get(accn, ""))
            for name, line in lines.items():
                if not line.required:
                    continue
                ptype = "instant" if line.period == "instant" else "FY"
                w.writerow([cik, name, end.isoformat(), ptype, "", "", url])
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fundamentals.validate.ground_truth")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("template", help="write a blank transcription sheet for a company")
    t.add_argument("ticker")
    t.add_argument("--years", type=int, default=3)
    t.add_argument("--out", type=Path, default=Path("ground_truth"))
    e = sub.add_parser("eval", help="compare ground_truth/*.csv with facts_periods")
    e.add_argument("--dir", type=Path, default=Path("ground_truth"))
    e.add_argument("--report", type=Path, default=Path("reports") / "stage_08_eval.csv")
    args = ap.parse_args(argv)
    if args.cmd == "template":
        print(asyncio.run(template(args.ticker.upper(), args.years, args.out)))
        return 0
    lines = set(load_template())
    sheets = sorted(p for p in args.dir.glob("*.csv") if not re.match(r"^_", p.name))
    cells = [c for p in sheets for c in read_sheet(p, lines)]
    if not cells:
        print(f"no transcribed values in {args.dir}/*.csv yet ({len(sheets)} sheets)")
        return 0
    results = evaluate(load_settings().data_dir, cells)
    m = metrics(results)
    print(f"ground truth: {len(sheets)} sheets, {m}")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["file", "row", "cik", "line", "period_end", "period_type", "truth",
                    "produced", "diff", "status", "accession", "source"])  # fmt: skip
        for r in results:
            c = r.cell
            status = "match" if r.matched else ("missing" if r.produced is None else "mismatch")
            diff = None if r.produced is None else r.produced - c.value
            w.writerow([c.file, c.row, c.cik, c.line, c.period_end, c.period_type, c.value,
                        r.produced, diff, status, r.accession, c.source])  # fmt: skip
    print(f"wrote {args.report} (every mismatch and missing cell listed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
