"""Stage 5 coverage: how many required canonical lines each company fills.

Fiscal years come from each company's original annual reports (10-K, 10-KT):
the filing's main fiscal year is the latest ~1-year duration (350-380 days)
that ends on or before its filing date, and its balance-sheet date is that
period's end. A cell (line, fiscal year) is filled when facts_canonical has a
value for exactly that period: the duration (start, end) for IS/CF lines, the
instant `end` for BS lines.
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa

from fundamentals.mapping.standard import Line
from fundamentals.store.tables import connect

FISCAL_YEARS = """
    with d as (
        select cik, accession, period_start, period_end, count(*) n
        from facts_raw
        where form in ('10-K', '10-KT') and taxonomy = 'us-gaap' and dimensions is null
          and period_type = 'duration' and period_end <= filed_date
          and period_end - period_start between 350 and 380
        group by all
    ), latest as (
        -- period_start desc breaks ties deterministically (e.g. CAT FY2010 tags both
        -- 2009-12-31..2010-12-31 and 2010-01-01..2010-12-31 with equal counts)
        select *, row_number() over (partition by cik, accession
                                     order by period_end desc, n desc, period_start desc) k
        from d
    )
    select distinct cik, period_start, period_end from latest where k = 1
"""


def fiscal_years(data_dir: str | Path) -> pa.Table:
    return connect(data_dir).sql(FISCAL_YEARS + " order by cik, period_end").to_arrow_table()


def coverage(data_dir: str | Path, lines: dict[str, Line]) -> tuple[pa.Table, pa.Table]:
    """(per-company coverage, per-line coverage) of required lines over fiscal years."""
    con = connect(data_dir)
    req = pa.table(
        {
            "line": [n for n, x in lines.items() if x.required],
            "period": [x.period for x in lines.values() if x.required],
        }
    )
    con.register("req", req)
    # fy_rank 1 = the latest fiscal year (last-3-years coverage uses ranks 1-3)
    con.execute(
        "create temp table fy as select *, row_number() over "
        f"(partition by cik order by period_end desc) fy_rank from ({FISCAL_YEARS})"
    )
    con.execute(
        """
        create temp table cells as
        select fy.cik, fy.period_start, fy.period_end, fy.fy_rank, req.line, req.period,
               exists (
                   select 1 from facts_canonical c
                   where c.cik = fy.cik and c.canonical_line = req.line and c.is_latest
                     and c.period_end = fy.period_end
                     and (req.period = 'instant' or c.period_start = fy.period_start)
               ) filled
        from fy cross join req
        """
    )
    per_company = con.sql(
        """
        select cik, count(distinct period_end) fiscal_years,
               min(period_end) first_fy_end, max(period_end) last_fy_end,
               round(100.0 * avg(filled::int), 1) required_coverage_pct,
               round(100.0 * avg(filled::int) filter (where fy_rank <= 3), 1)
                   last_3y_coverage_pct
        from cells group by cik order by cik
        """
    ).to_arrow_table()
    per_line = con.sql(
        """
        select line, round(100.0 * avg(filled::int), 1) coverage_pct,
               count(distinct cik) filter (where filled) companies_with_any
        from cells group by line order by coverage_pct, line
        """
    ).to_arrow_table()
    return per_company, per_line
