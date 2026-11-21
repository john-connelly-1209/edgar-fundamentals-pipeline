"""python -m fundamentals.mapping — Stage 5: deterministic mapping + coverage report.

Builds facts_canonical from facts_raw with config/standard_mappings.yaml, then:
- checks that every multi-tag disagreement is flagged (zero silent conflicts),
  independently of the builder's own conflict query;
- checks one latest version per (cik, line, period) and full provenance;
- reports required-line coverage per company and per line;
- lists tags on each company's latest 10-K face statements that no mapping
  covers (from the filing's own R pages).
Outputs: reports/stage_05_coverage.csv, stage_05_line_coverage.csv,
stage_05_unmapped_face_tags.csv, stage_05_conflicts_sample.csv.
"""

from __future__ import annotations

import asyncio
import csv
import statistics
import sys
from collections import Counter
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.edgar.client import EdgarClient
from fundamentals.mapping.coverage import coverage
from fundamentals.mapping.face import face_tags
from fundamentals.mapping.standard import build, candidates_table, load_mappings, load_template
from fundamentals.store.tables import connect
from fundamentals.universe.build import load_members


def write_csv(path: Path, header: list[str], rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"wrote {path}")


async def unmapped_face(client, data_dir, members, mapped: set[tuple[str, str]]):
    con = connect(data_dir)
    out, stats = [], {}
    for m in members:
        row = con.execute(
            "select accession, filed_date from facts_raw where cik = ? and form = '10-K' "
            "order by filed_at desc limit 1",
            [m.cik],
        ).fetchone()
        ft = await face_tags(client, m.cik, row[0], row[1])
        un = sorted(t for t in ft.tags if t not in mapped)
        stats[m.ticker] = (len(ft.statements), len(ft.tags), len(un))
        for prefix, tag in un:
            out.append((m.ticker, m.cik, row[0], prefix, tag))
    return out, stats


async def main() -> int:
    settings = load_settings()
    data_dir = settings.data_dir
    members = load_members(Path("config") / "universe_tier1.csv")
    lines = load_template()
    cands = load_mappings(lines)
    ok = True

    counts = build(data_dir, lines, cands)
    print(f"build: {counts}")

    con = connect(data_dir)
    con.register("cand", candidates_table(lines, cands))
    # Independent check: (filing, line, period) groups whose candidate tags disagree.
    disagreeing = con.sql(
        """
        select count(*) from (
            select f.cik, c.line, f.accession, f.period_start, f.period_end
            from facts_raw f join cand c on f.taxonomy = c.taxonomy and f.tag = c.tag
                 and f.unit = c.unit and f.period_type = c.period_type
            where f.dimensions is null
            group by all having count(distinct f.value) > 1)
        """
    ).fetchall()[0][0]
    flagged = con.sql(
        "select count(*) from (select distinct cik, line, accession, period_start, period_end "
        "from mapping_conflicts)"
    ).fetchall()[0][0]
    silent = disagreeing - flagged
    print(f"filing/line/period groups where candidate tags disagree: {disagreeing:,}; "
          f"flagged: {flagged:,}; silent: {silent}")  # fmt: skip
    ok &= silent == 0
    dup_latest = con.sql(
        "select count(*) from (select cik, canonical_line, period_start, period_end "
        "from facts_canonical where is_latest group by all having count(*) > 1)"
    ).fetchall()[0][0]
    nulls = con.sql(
        "select count(*) from facts_canonical where accession is null or filed_at is null "
        "or fact_id is null or tag is null"
    ).fetchall()[0][0]
    print(f"(cik, line, period) with >1 latest version: {dup_latest}; rows missing provenance: "
          f"{nulls}")  # fmt: skip
    ok &= dup_latest == 0 and nulls == 0
    flagged_rows = con.sql(
        "select count(*) filter (where conflict), count(*) from facts_canonical"
    ).fetchall()[0]
    print(f"canonical rows flagged conflict: {flagged_rows[0]:,} of {flagged_rows[1]:,}")

    per_company, per_line = coverage(data_dir, lines)
    tickers = {m.cik: m.ticker for m in members}
    # Tier 1 members only (facts_raw also holds linked CIKs such as XOM's successor)
    rows = [r for r in per_company.to_pylist() if r["cik"] in tickers]
    covered = {r["cik"] for r in rows}
    missing = [m.ticker for m in members if m.cik not in covered]
    print(f"companies with coverage computed: {len(rows)}/{len(members)} {missing or ''}")
    ok &= not missing
    pct = [r["required_coverage_pct"] for r in rows]
    pct3 = [r["last_3y_coverage_pct"] for r in rows]
    print(f"required-line coverage: median {statistics.median(pct):.1f}% (all fiscal years), "
          f"median {statistics.median(pct3):.1f}% (last 3 fiscal years); "
          f"min {min(pct):.1f}%, max {max(pct):.1f}%")  # fmt: skip
    reports = Path("reports")
    write_csv(
        reports / "stage_05_coverage.csv",
        [
            "ticker",
            "cik",
            "fiscal_years",
            "first_fy_end",
            "last_fy_end",
            "required_coverage_pct",
            "last_3y_coverage_pct",
        ],  # fmt: skip
        [[tickers[r["cik"]], *r.values()] for r in rows],
    )
    write_csv(
        reports / "stage_05_line_coverage.csv",
        ["line", "coverage_pct", "companies_with_any"],
        [list(r.values()) for r in per_line.to_pylist()],
    )
    for r in per_line.to_pylist():
        print(f"    {r['line']:<34} {r['coverage_pct']:>5.1f}%  ({r['companies_with_any']} cos)")

    by_line = Counter(
        dict(con.sql("select line, count(*) from mapping_conflicts group by 1").fetchall())
    )
    print(f"conflicts by line (top 10): {by_line.most_common(10)}")
    sample = con.sql(
        "select cik, line, accession, period_start, period_end, chosen_tag, chosen_value, "
        "other_tag, other_value from mapping_conflicts order by line, cik, period_end desc"
    ).fetchall()
    write_csv(
        reports / "stage_05_conflicts_sample.csv",
        [
            "ticker",
            "line",
            "accession",
            "period_start",
            "period_end",
            "chosen_tag",
            "chosen_value",
            "other_tag",
            "other_value",
        ],  # fmt: skip
        [[tickers.get(r[0], r[0]), *r[1:]] for r in sample[:: max(1, len(sample) // 500)]],
    )

    mapped = {("us-gaap" if c.taxonomy == "us-gaap" else c.taxonomy, c.tag) for c in cands}
    async with EdgarClient.from_settings(settings) as client:
        unmapped, stats = await unmapped_face(client, data_dir, members, mapped)
    write_csv(
        reports / "stage_05_unmapped_face_tags.csv",
        ["ticker", "cik", "accession", "prefix", "tag"],
        unmapped,
    )
    no_face = [t for t, (n, *_) in stats.items() if n == 0]
    print(f"face statements found for {len(stats) - len(no_face)}/{len(stats)} companies "
          f"{no_face or ''}")  # fmt: skip
    ok &= not no_face
    ext = sum(1 for u in unmapped if u[3] != "us-gaap")
    print(f"unmapped face-statement tags: {len(unmapped):,} ({ext:,} company extensions, "
          f"{len(unmapped) - ext:,} us-gaap)")  # fmt: skip
    top = Counter(u[4] for u in unmapped if u[3] == "us-gaap").most_common(15)
    print(f"most common unmapped us-gaap face tags: {top}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
