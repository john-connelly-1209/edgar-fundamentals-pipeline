"""python -m fundamentals.universe  — build Stage 2 tables and print validation."""

from __future__ import annotations

import asyncio
import csv
import logging
import sys
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.edgar.client import EdgarClient
from fundamentals.universe.build import (
    build_universe,
    load_members,
    load_reference_ciks,
    validate,
    write_universe,
    xbrl_10k_years,
)

CONFIG = Path("config")


async def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    settings = load_settings()
    members = load_members(CONFIG / "universe_tier1.csv")
    refs = load_reference_ciks(CONFIG / "reference_ciks.csv")
    async with EdgarClient.from_settings(settings) as client:
        build = await build_universe(client, members, refs)
    paths = write_universe(settings.data_dir, build)
    for name, p in paths.items():
        print(f"wrote {name}: {p}")

    companies = {c["cik"]: c for c in build.companies}
    out = Path("reports") / "stage_02_universe.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "category",
                "ticker",
                "cik",
                "name",
                "sic",
                "fye",
                "status",
                "status_evidence",
                "public_float_usd",
                "float_as_of",
                "xbrl_10k_years",
                "first_seen",
                "notes",
            ]
        )
        for m in members:
            c, d = companies[m.cik], build.data[m.cik]
            pf = d.public_float or (None, None)
            w.writerow(
                [
                    m.category,
                    m.ticker,
                    m.cik,
                    c["name"],
                    c["sic"],
                    c["fiscal_year_end"],
                    c["status"],
                    c["status_evidence"],
                    pf[0],
                    pf[1],
                    xbrl_10k_years(d.filings),
                    c["first_seen"],
                    m.notes,
                ]
            )
    print(f"wrote {out}")

    print(f"\nticker_history rows: {len(build.ticker_history)} (snapshot {build.snapshot_date})")
    ok = True
    for r in validate(build):
        ok &= r["passed"]
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['check']}: {r['result']}")
        for d in r["details"]:
            print(f"        {d}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
