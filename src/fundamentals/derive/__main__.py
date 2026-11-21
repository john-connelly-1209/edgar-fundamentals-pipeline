"""python -m fundamentals.derive — Stage 6: period derivation + validation.

Builds facts_periods (standalone Q1-Q4, FY, TTM) from facts_canonical, then:
1. Sum check: every company-year whose four quarters come from the YTD chain
   satisfies Q1 + Q2 + Q3 + Q4 = FY exactly. Years that had to use a reported
   standalone quarter (a YTD missing) are listed separately.
2. Arithmetic: every derived value is recomputed from its recorded inputs.
3. Every derived value has inputs; none is visible before all its inputs.
4. 10 hand-picked Q4 revenue values vs. the company's own earnings release.
Writes reports/stage_06_sum_check.csv and stage_06_q4_checks.csv.
"""

from __future__ import annotations

import asyncio
import csv
import sys
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.derive.periods import derive
from fundamentals.derive.q4check import check_q4
from fundamentals.edgar.client import EdgarClient
from fundamentals.mapping.standard import load_template
from fundamentals.store.tables import connect
from fundamentals.universe.build import load_members

# Large and small companies with calendar and non-calendar years, 52/53-week years.
Q4_CASES = ["AAPL", "MSFT", "NVDA", "KO", "PG", "CAT", "JNJ", "MCD", "NKE", "COST", "YETI",
            "SHAK"]  # fmt: skip
Q4_WANT = 10

SUM_SQL = """
    with l as (
        select * from facts_periods
        where is_latest and unit = 'USD' and period_start is not null
          and fiscal_period in ('Q1', 'Q2', 'Q3', 'Q4', 'FY')
    ), p as (
        select cik, canonical_line, fiscal_year_end,
               sum(value) filter (where fiscal_period != 'FY') qsum,
               count(*) filter (where fiscal_period != 'FY') nq,
               any_value(value) filter (where fiscal_period = 'FY') fy,
               bool_and(method != 'direct') filter (where fiscal_period in ('Q2','Q3','Q4'))
                   chain
        from l group by all
    )
    select *, qsum - fy diff from p where nq = 4 and fy is not null
"""


def main_sync(data_dir) -> tuple[bool, list, dict]:
    lines = load_template()
    stats = derive(data_dir, lines)
    print(f"derive: {stats}")
    con = connect(data_dir)
    ok = True

    rows = con.sql(SUM_SQL).fetchall()
    chain = [r for r in rows if r[6]]
    mixed = [r for r in rows if not r[6]]
    bad_chain = [r for r in chain if r[7] != 0]
    bad_mixed = [r for r in mixed if r[7] != 0]
    print(f"sum check (YTD chain): {len(chain):,} company-line-years, {len(bad_chain)} failures")
    print(f"sum check (a reported standalone quarter used): {len(mixed):,}, "
          f"{len(bad_mixed)} differ from FY (filer inconsistency, listed)")  # fmt: skip
    ok &= not bad_chain
    with (Path("reports") / "stage_06_sum_check.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["cik", "line", "fiscal_year_end", "q_sum", "fy", "diff", "construction"])
        for r in bad_chain + bad_mixed:
            w.writerow([r[0], r[1], r[2], r[3], r[5], r[7], "ytd_chain" if r[6] else "mixed"])

    # Recompute each derived non-TTM value from its inputs' canonical values.
    recompute = con.sql(
        """
        with d as (select row_number() over () rid, * from facts_periods
                   where derived and fiscal_period != 'TTM'
                     and method in ('H1-Q1', '9M-H1', 'FY-9M')),
        i as (select d.rid, d.method, d.value, ord, k.value v
              from d, unnest(d.derivation_inputs) with ordinality u(fid, ord)
              join facts_canonical k on k.fact_id = u.fid and k.cik = d.cik
                   and k.canonical_line = d.canonical_line)
        select count(*) filter (where calc != value), count(*) from (
            select rid, any_value(value) value,
                   sum(case when ord = 1 then v else -v end) calc
            from i group by rid)
        """
    ).fetchall()[0]
    ttm = con.sql(
        """
        with t as (select * from facts_periods where fiscal_period = 'TTM' and is_latest),
        q as (select * from facts_periods where is_latest and unit = 'USD'
              and fiscal_period in ('Q1','Q2','Q3','Q4'))
        select count(*) filter (where s != t.value), count(*) from t, lateral (
            select sum(q.value) s, count(*) n from q
            where q.cik = t.cik and q.canonical_line = t.canonical_line
              and q.period_start >= t.period_start and q.period_end <= t.period_end) x
        """
    ).fetchall()[0]
    print(f"arithmetic recompute: {recompute[0]} of {recompute[1]:,} derived quarters differ; "
          f"TTM: {ttm[0]} of {ttm[1]:,} differ from the sum of their quarters")  # fmt: skip
    ok &= recompute[0] == 0 and ttm[0] == 0
    no_inputs = con.sql(
        "select count(*) from facts_periods where derived and len(derivation_inputs) = 0"
    ).fetchall()[0][0]
    early = con.sql(
        """
        select count(*) from facts_periods p, unnest(p.derivation_inputs) u(fid)
        join facts_canonical k on k.fact_id = u.fid and k.cik = p.cik
        where p.derived and k.filed_at > p.filed_at
        """
    ).fetchall()[0][0]
    missing_inputs = con.sql(
        """
        select count(*) from facts_periods p, unnest(p.derivation_inputs) u(fid)
        anti join facts_canonical k on k.fact_id = u.fid and k.cik = p.cik
        where p.derived
        """
    ).fetchall()[0][0]
    print(f"derived values without inputs: {no_inputs}; inputs not found in facts_canonical: "
          f"{missing_inputs}; derived filed_at earlier than an input: {early}")  # fmt: skip
    ok &= no_inputs == 0 and early == 0 and missing_inputs == 0
    methods = con.sql(
        "select fiscal_period, method, count(*) from facts_periods where is_latest "
        "group by all order by 1, 2"
    ).fetchall()
    return ok, methods, stats


async def q4_checks(client, data_dir, members) -> list:
    con = connect(data_dir)
    by_ticker = {m.ticker: m for m in members}
    out = []
    for t in Q4_CASES:
        if len([c for c in out if c.matched]) >= Q4_WANT:
            break
        cik = by_ticker[t].cik
        r = con.execute(
            "select fiscal_year_end, value from facts_periods where cik = ? and is_latest "
            "and canonical_line = 'IS.revenue' and fiscal_period = 'Q4' and derived "
            "and fiscal_year_end >= date '2023-01-01' order by fiscal_year_end desc limit 1",
            [cik],
        ).fetchone()
        if r is None:
            continue
        out.append(await check_q4(client, t, cik, "IS.revenue", r[0], r[1]))
    return out


async def main() -> int:
    settings = load_settings()
    members = load_members(Path("config") / "universe_tier1.csv")
    ok, methods, _ = main_sync(settings.data_dir)
    print("latest values by fiscal period and method:")
    for fp, m, n in methods:
        print(f"    {fp:<4} {m:<12} {n:>8,}")
    async with EdgarClient.from_settings(settings) as client:
        checks = await q4_checks(client, settings.data_dir, members)
    matched = [c for c in checks if c.matched]
    print(f"\nQ4 vs earnings release: {len(matched)}/{len(checks)} matched "
          f"(target {Q4_WANT})")  # fmt: skip
    ok &= len(matched) >= Q4_WANT
    with (Path("reports") / "stage_06_q4_checks.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "line", "fiscal_year_end", "derived_q4", "shown", "url", "context",
                    "near_miss_shown", "near_miss_context"])  # fmt: skip
        for c in checks:
            w.writerow([c.ticker, c.line, c.fiscal_year_end, c.derived, c.shown, c.url,
                        c.context, c.near, c.near_context])  # fmt: skip
            near = (
                f"\n      within 1 presented unit (NOT a match): '{c.near}' ...{c.near_context}..."
                if c.near
                else ""
            )
            print(f"  [{'MATCH' if c.matched else 'NO MATCH'}] {c.ticker} Q4 FY{c.fiscal_year_end}"
                  f" revenue {c.derived:,.0f} shown '{c.shown}'\n      {c.url}\n"
                  f"      ...{c.context}...{near}")  # fmt: skip
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
