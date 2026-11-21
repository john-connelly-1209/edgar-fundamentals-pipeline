"""python -m fundamentals.validate — Stage 7: identity validator on all Tier 1 periods.

Writes validation_results / exceptions tables and the summary CSVs
reports/stage_07_pass_rates.csv (per check) and stage_07_companies.csv
(per company), then prints the exception rate (% of company-periods with at
least one failure): the baseline for Stages 9-10.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

from fundamentals.config import load_settings
from fundamentals.mapping.standard import load_template
from fundamentals.store.tables import connect
from fundamentals.universe.build import load_members
from fundamentals.validate.identities import run


def main() -> int:
    settings = load_settings()
    members = load_members(Path("config") / "universe_tier1.csv")
    tickers = {m.cik: m.ticker for m in members}
    out = run(settings.data_dir, load_template())
    print(f"validator: {out}")
    con = connect(settings.data_dir)
    ok = True

    periods = con.sql(
        "select count(*) from (select distinct cik, fiscal_year_end, fiscal_period "
        "from facts_periods where is_latest and fiscal_period != 'TTM')"
    ).fetchall()[0][0]
    validated = con.sql(
        "select count(*) from (select distinct cik, fiscal_year_end, fiscal_period "
        "from validation_results)"
    ).fetchall()[0][0]
    cos = con.sql("select count(distinct cik) from validation_results").fetchall()[0][0]
    pct = 100 * validated / periods
    print(f"company-periods: {periods:,} in facts_periods, {validated:,} with >= 1 check "
          f"evaluated ({pct:.1f}%); companies {cos}/{len(members)}")  # fmt: skip
    ok &= cos == len(members)

    by_check = con.sql(
        """
        select split_part(check_name, ':', 1) check_name, count(*) evaluated,
               count(*) filter (where not pass) failed,
               round(100.0 * avg(pass::int), 2) pass_rate,
               count(*) filter (where not pass and operand_filings > 1) failed_mixed_filings,
               count(*) filter (where not pass and mixed_basis_operand) failed_mixed_basis
        from validation_results group by 1 order by 1
        """
    ).fetchall()
    print("check                evaluated   failed  pass %  failed: operands >1 filing / "
          "mixed-basis operand (D21)")  # fmt: skip
    for r in by_check:
        print(f"  {r[0]:<18} {r[1]:>9,} {r[2]:>8,} {r[3]:>7.2f} {r[4]:>8,} {r[5]:>8,}")
    with (Path("reports") / "stage_07_pass_rates.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["check", "evaluated", "failed", "pass_rate", "failed_mixed_filings",
                    "failed_mixed_basis"])  # fmt: skip
        w.writerows(by_check)

    rate = con.sql(
        """
        select count(*), count(*) filter (where f), round(100.0 * avg(f::int), 1)
        from (select cik, fiscal_year_end, fiscal_period, bool_or(not pass) f
              from validation_results group by all)
        """
    ).fetchall()[0]
    rate_fy = con.sql(
        """
        select round(100.0 * avg(f::int), 1)
        from (select cik, fiscal_year_end, bool_or(not pass) f from validation_results
              where fiscal_period = 'FY' group by all)
        """
    ).fetchall()[0][0]
    print(f"\nEXCEPTION RATE: {rate[2]}% of company-periods ({rate[1]:,} of {rate[0]:,}) have "
          f">= 1 failure; fiscal years only: {rate_fy}%")  # fmt: skip

    per_co = con.sql(
        """
        select cik, count(distinct (fiscal_year_end, fiscal_period)) periods,
               count(*) checks, count(*) filter (where not pass) failed,
               round(100.0 * avg(pass::int), 1) pass_rate
        from validation_results group by cik order by pass_rate, cik
        """
    ).fetchall()
    with (Path("reports") / "stage_07_companies.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "cik", "periods", "checks", "failed", "pass_rate"])
        for r in per_co:
            w.writerow([tickers.get(r[0], r[0]), *r])
    print("top failing companies (lowest pass rate):")
    for r in per_co[:10]:
        print(f"  {tickers.get(r[0], r[0]):<6} {r[4]:>5.1f}% of {r[2]:,} checks ({r[3]} failed)")
    exc = con.sql("select status, count(*) from exceptions group by 1").fetchall()
    print(f"exceptions table: {exc}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
