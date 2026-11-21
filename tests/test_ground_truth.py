"""Stage 8: the harness on a small synthetic ground truth (known matches and mismatches)."""

import csv
from datetime import UTC, date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fundamentals.derive.periods import PERIODS
from fundamentals.mapping.standard import load_template
from fundamentals.store.tables import table_path
from fundamentals.validate.ground_truth import (
    COLUMNS,
    GroundTruthError,
    evaluate,
    metrics,
    parse_value,
    read_sheet,
)

CIK = "0000000042"
T = datetime(2025, 2, 1, tzinfo=UTC)


def periods_row(line, fp, start, end, value):
    return {
        "cik": CIK, "canonical_line": line, "statement": line[:2],
        "fiscal_year_end": date(2024, 12, 31), "fiscal_period": fp,
        "period_start": start, "period_end": end, "value": Decimal(value), "unit": "USD",
        "derived": fp == "Q4", "method": "FY-9M" if fp == "Q4" else "direct",
        "derivation_inputs": ["x"], "filed_at": T, "accession": "K", "version": 1,
        "is_latest": True,
    }  # fmt: skip


@pytest.fixture
def data_dir(tmp_path):
    rows = [
        periods_row("IS.revenue", "FY", date(2024, 1, 1), date(2024, 12, 31), "391035000000"),
        periods_row("IS.revenue", "Q4", date(2024, 10, 1), date(2024, 12, 31), "94930000000"),
        periods_row("BS.total_assets", "Q4", None, date(2024, 12, 31), "364980000000"),
        periods_row("IS.eps_diluted", "FY", date(2024, 1, 1), date(2024, 12, 31), "6.08"),
    ]
    path = table_path(tmp_path, "facts_periods")
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=PERIODS), path)
    return tmp_path


def sheet(tmp_path, rows):
    p = tmp_path / "TEST.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(rows)
    return p


def test_known_matches_and_mismatches(data_dir, tmp_path):
    p = sheet(tmp_path, [
        [CIK, "IS.revenue", "2024-12-31", "FY", "391,035", "millions", "10-K p.28"],  # match
        [CIK, "IS.revenue", "2024-12-31", "Q4", "94930", "millions", "8-K"],  # match
        [CIK, "BS.total_assets", "2024-12-31", "instant", "364,981", "millions", "p"],  # 1M off
        [CIK, "IS.eps_diluted", "2024-12-31", "FY", "6.08", "units", "p.28"],  # match
        [CIK, "IS.net_income", "2024-12-31", "FY", "93,736", "millions", "p.28"],  # not produced
        [CIK, "IS.cogs", "2024-12-31", "FY", "", "", "p.28"],  # not yet transcribed: ignored
    ])  # fmt: skip
    cells = read_sheet(p, set(load_template()))
    assert len(cells) == 5
    res = evaluate(data_dir, cells)
    status = [(r.cell.line, r.cell.period_type, r.matched, r.produced is not None) for r in res]
    assert status == [
        ("IS.revenue", "FY", True, True),
        ("IS.revenue", "Q4", True, True),
        ("BS.total_assets", "instant", False, True),
        ("IS.eps_diluted", "FY", True, True),
        ("IS.net_income", "FY", False, False),
    ]
    m = metrics(res)
    assert m == {"cells": 5, "produced": 4, "matched": 3, "accuracy_pct": 60.0,
                 "coverage_pct": 80.0, "precision_pct": 75.0}  # fmt: skip


def test_tolerance_is_half_a_presented_unit(data_dir, tmp_path):
    p = sheet(tmp_path, [
        [CIK, "IS.revenue", "2024-12-31", "FY", "391.0", "billions", "x"],  # 35M off < 0.5B
        [CIK, "IS.revenue", "2024-12-31", "FY", "391,035,001", "thousands", "x"],  # 1k off > 0.5k
    ])  # fmt: skip
    res = evaluate(data_dir, read_sheet(p, set(load_template())))
    assert [r.matched for r in res] == [True, False]


def test_parse_value_and_validation(tmp_path):
    assert parse_value("(1,234)") == Decimal(-1234)
    assert parse_value("$ 5.5") == Decimal("5.5")
    with pytest.raises(GroundTruthError):
        parse_value("n/a")
    p = sheet(tmp_path, [[CIK, "IS.nope", "2024-12-31", "FY", "1", "units", "x"]])
    with pytest.raises(GroundTruthError):
        read_sheet(p, set(load_template()))
    p = sheet(tmp_path, [[CIK, "IS.revenue", "2024-12-31", "FY", "1", "lakhs", "x"]])
    with pytest.raises(GroundTruthError):
        read_sheet(p, set(load_template()))


def test_tolerance_uses_the_printed_decimals(data_dir, tmp_path):
    # EPS 6.08 is presented to the cent: tolerance +/- 0.005, not +/- 0.5
    p = sheet(tmp_path, [
        [CIK, "IS.eps_diluted", "2024-12-31", "FY", "6.18", "units", "x"],  # 0.10 off
        [CIK, "IS.eps_diluted", "2024-12-31", "FY", "6.1", "units", "x"],  # 6.08 rounds to 6.1
        [CIK, "IS.eps_diluted", "2024-12-31", "FY", "6", "units", "x"],  # 6.08 rounds to 6
        [CIK, "IS.eps_diluted", "2024-12-31", "FY", "(6.08)", "units", "x"],  # sign differs
    ])  # fmt: skip
    res = evaluate(data_dir, read_sheet(p, set(load_template())))
    assert [r.matched for r in res] == [False, True, True, False]
    assert [r.cell.unit for r in res] == [Decimal("0.01"), Decimal("0.1"), 1, Decimal("0.01")]
