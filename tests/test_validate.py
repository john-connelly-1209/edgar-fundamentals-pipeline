"""Stage 7: each identity check passes on a consistent statement and fails on a broken one."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from fundamentals.mapping.standard import load_template
from fundamentals.validate.identities import V, Validator, exception_id, unit_of

T = datetime(2025, 2, 1, tzinfo=UTC)
CTX = {"run_id": "r", "cik": "0000000042", "fiscal_year_end": date(2024, 12, 31),
       "fiscal_period": "FY", "period_start": date(2024, 1, 1),
       "period_end": date(2024, 12, 31)}  # fmt: skip


def v(x, accn="K"):
    return V(Decimal(x), T, accn)


@pytest.fixture
def val():
    return Validator(load_template())


def good():
    d = {
        "IS.revenue": v(1000), "IS.cogs": v(600), "IS.gross_profit": v(400),
        "IS.net_income": v(90), "IS.net_income_nci": v(10), "IS.net_income_incl_nci": v(100),
        "CF.net_income": v(100), "CF.cfo": v(150), "CF.cfi": v(-80), "CF.cff": v(-40),
        "CF.fx_effect": v(-5), "CF.net_change_cash": v(25),
    }  # fmt: skip
    inst = {
        "BS.total_assets": v(2000), "BS.total_liabilities": v(1200),
        "BS.equity_parent": v(750), "BS.nci": v(50), "BS.equity_total": v(800),
        "BS.total_liabilities_and_equity": v(2000), "BS.cash": v(125), "CF.cash_end": v(125),
    }  # fmt: skip
    prev = {"CF.cash_end": v(100)}
    quarters = {"IS.revenue": [v(200), v(250), v(250), v(300)]}
    return d, inst, prev, quarters


def results(val, d, inst, prev, quarters):
    return {r["check_name"]: r for r in val.check_period(CTX, d, inst, prev, quarters)}


def test_consistent_statement_passes_every_check(val):
    r = results(val, *good())
    assert {
        "bs_balance", "net_income_is_cf", "cash_rollforward", "cash_cf_bs", "gross_profit",
        "quarterly_sum:IS.revenue", "subtotal:BS.equity_total",
        "subtotal:BS.total_liabilities_and_equity", "subtotal:CF.net_change_cash",
    } <= set(r)  # fmt: skip
    assert all(x["pass"] for x in r.values()), [k for k, x in r.items() if not x["pass"]]


@pytest.mark.parametrize(
    "where,line,value,check",
    [
        ("inst", "BS.total_liabilities", 1700, "bs_balance"),
        ("d", "CF.net_income", 120, "net_income_is_cf"),
        ("prev", "CF.cash_end", 90, "cash_rollforward"),
        ("inst", "BS.cash", 140, "cash_cf_bs"),
        ("d", "IS.gross_profit", 420, "gross_profit"),
        ("d", "IS.revenue", 1100, "quarterly_sum:IS.revenue"),
        ("inst", "BS.equity_total", 820, "subtotal:BS.equity_total"),
        ("d", "CF.cfo", 160, "subtotal:CF.net_change_cash"),
    ],
)
def test_each_check_fails_when_broken(val, where, line, value, check):
    d, inst, prev, quarters = good()
    {"d": d, "inst": inst, "prev": prev}[where][line] = v(value)
    r = results(val, d, inst, prev, quarters)
    assert r[check]["pass"] is False


def test_net_income_accepts_parent_plus_nci_or_parent_only(val):
    d, inst, prev, q = good()
    del d["IS.net_income_incl_nci"]
    assert results(val, d, inst, prev, q)["net_income_is_cf"]["pass"]
    d["CF.net_income"] = v(90)  # CF starts from income attributable to the parent
    assert results(val, d, inst, prev, q)["net_income_is_cf"]["pass"]


def test_restricted_cash_on_cf_passes_with_note(val):
    d, inst, prev, q = good()
    inst["BS.cash"] = v(120)  # CF total includes 5 of restricted cash
    r = results(val, d, inst, prev, q)["cash_cf_bs"]
    assert r["pass"] and "restricted" in r["note"]


def test_balance_without_total_liabilities_uses_total_le(val):
    d, inst, prev, q = good()
    del inst["BS.total_liabilities"]
    r = results(val, d, inst, prev, q)["bs_balance"]
    assert r["pass"] and "total L&E" in r["note"]


def test_missing_operand_is_not_evaluated(val):
    d, inst, prev, q = good()
    del d["IS.cogs"]
    assert "gross_profit" not in results(val, d, inst, prev, q)


def test_tolerance_is_the_presented_rounding_unit(val):
    assert unit_of([Decimal(1_234_000_000), Decimal(5_000_000)]) == Decimal(1_000_000)
    assert unit_of([Decimal(1_234_567_000), Decimal(5_000_000)]) == Decimal(1_000)
    assert unit_of([Decimal("0.25")]) == 1
    d, inst, prev, q = good()
    inst = {k: V(x.value * 1_000_000, T, "K") for k, x in inst.items()}
    inst["BS.total_assets"] = V(Decimal(2_000_000_000 + 1_000_000), T, "K")  # off by 1 unit
    r = results(val, d, inst, prev, q)["bs_balance"]
    assert r["pass"] and r["tolerance"] == 1_000_000


def test_q4_balance_sheet_is_not_checked_twice(val):
    d, inst, prev, q = good()
    r = val.check_period({**CTX, "fiscal_period": "Q4"}, d, inst, prev, {})
    assert not any(x["check_name"].startswith(("bs_", "subtotal:BS")) for x in r)


def test_results_record_provenance_and_exception_ids_are_stable(val):
    d, inst, prev, q = good()
    inst["BS.total_liabilities"] = V(Decimal(1300), datetime(2025, 3, 1, tzinfo=UTC), "KA")
    r = results(val, d, inst, prev, q)["bs_balance"]
    assert (r["accession"], r["operand_filings"]) == ("KA", 2)
    assert r["as_of"] == datetime(2025, 3, 1, tzinfo=UTC)
    assert exception_id(r) == exception_id(dict(r))


def test_mixed_basis_operand_is_recorded(val):
    # README D21: a check whose operand is a mixed-basis derived value carries a warning
    d, inst, prev, q = good()
    q["IS.revenue"][3] = V(Decimal(300), T, "K", mixed_basis=True)
    r = results(val, d, inst, prev, q)
    assert r["quarterly_sum:IS.revenue"]["mixed_basis_operand"] is True
    assert r["gross_profit"]["mixed_basis_operand"] is False


def test_temporary_equity_is_part_of_the_balance(val):
    # README D24: assets = liabilities + mezzanine + equity; an absent line means none
    d, inst, prev, q = good()
    inst["BS.total_assets"] = v(2030)
    inst["BS.total_liabilities_and_equity"] = v(2030)
    inst["BS.temporary_equity"] = v(30)
    r = results(val, d, inst, prev, q)
    assert r["bs_balance"]["pass"] and r["subtotal:BS.total_liabilities_and_equity"]["pass"]
    del inst["BS.temporary_equity"]
    r = results(val, d, inst, prev, q)
    assert not r["bs_balance"]["pass"]
    assert not r["subtotal:BS.total_liabilities_and_equity"]["pass"]


def test_temporary_equity_already_inside_the_totals_is_counted_once(val):
    # GE / CVX: total liabilities (or equity) as tagged already include the mezzanine amount
    d, inst, prev, q = good()
    inst["BS.temporary_equity"] = v(30)
    r = results(val, d, inst, prev, q)
    for check in ("bs_balance", "subtotal:BS.total_liabilities_and_equity"):
        assert r[check]["pass"] and "already within" in r[check]["note"]
