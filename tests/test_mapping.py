"""Stage 5: template/mapping loading, precedence, conflict flags, versions, coverage."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

from fundamentals.ingest.companyfacts import fact_id, to_table
from fundamentals.mapping.coverage import coverage
from fundamentals.mapping.face import statement_reports, tags_in_report
from fundamentals.mapping.standard import (
    TemplateError,
    build,
    load_mappings,
    load_template,
)
from fundamentals.store.facts import FactStore
from fundamentals.store.tables import table_path

CIK = "0000000042"
T0 = datetime(2021, 2, 1, 21, tzinfo=UTC)
S, E = date(2020, 1, 1), date(2020, 12, 31)


def row(tag, value, accession, filed_at, *, start=S, end=E, unit="USD", dims=None, form="10-K"):
    return {
        "fact_id": fact_id(
            CIK, "us-gaap", tag, unit, start and start.isoformat(), end.isoformat(), dims, accession
        ),  # fmt: skip
        "cik": CIK,
        "taxonomy": "us-gaap",
        "tag": tag,
        "unit": unit,
        "period_start": start,
        "period_end": end,
        "period_type": "duration" if start else "instant",
        "dimensions": dims,
        "value": Decimal(value),
        "accession": accession,
        "form": form,
        "fy": 2020,
        "fp": "FY",
        "filed_date": filed_at.date(),
        "filed_at": filed_at,
        "filed_at_source": "submissions.acceptanceDateTime",
        "frame": None,
        "source": "companyfacts",
    }


@pytest.fixture
def lines():
    return load_template()


@pytest.fixture
def cands(lines):
    return load_mappings(lines)


def canon(tmp_path, rows, lines, cands):
    FactStore(tmp_path).append(CIK, to_table(rows, T0))
    counts = build(tmp_path, lines, cands)
    t = pq.read_table(table_path(tmp_path, "facts_canonical")).to_pylist()
    c = pq.read_table(table_path(tmp_path, "mapping_conflicts")).to_pylist()
    return counts, t, c


def test_template_and_mappings_load_and_validate(lines, cands, tmp_path):
    assert 60 <= len(lines) <= 100
    assert {x.statement for x in lines.values()} == {"IS", "BS", "CF"}
    assert all(any(c.line == n for c in cands) for n in lines)
    bad = tmp_path / "m.yaml"
    bad.write_text("mappings:\n  IS.nope:\n    - Revenues\n")
    with pytest.raises(TemplateError):
        load_mappings(lines, bad)
    bad.write_text("mappings:\n  IS.revenue:\n    - Revenues\n    - Revenues\n")
    with pytest.raises(TemplateError):
        load_mappings(lines, bad)


def test_precedence_picks_first_candidate_and_flags_disagreement(tmp_path, lines, cands):
    rows = [
        row("Revenues", "1000", "K1", T0),
        row("RevenueFromContractWithCustomerExcludingAssessedTax", "990", "K1", T0),
        row("SalesRevenueNet", "1000", "K1", T0),  # agrees: not a conflict
    ]
    _, t, c = canon(tmp_path, rows, lines, cands)
    rev = [x for x in t if x["canonical_line"] == "IS.revenue"]
    assert len(rev) == 1 and rev[0]["tag"] == "Revenues" and rev[0]["value"] == 1000
    assert rev[0]["conflict"] is True and rev[0]["mapping_source"] == "standard"
    assert [(x["other_tag"], x["other_value"]) for x in c] == [
        ("RevenueFromContractWithCustomerExcludingAssessedTax", Decimal(990))
    ]


def test_equal_values_from_two_tags_are_not_conflicts(tmp_path, lines, cands):
    rows = [
        row("Revenues", "1000", "K1", T0),
        row("SalesRevenueNet", "1000", "K1", T0),
    ]
    _, t, c = canon(tmp_path, rows, lines, cands)
    assert c == [] and t[0]["conflict"] is False


def test_dimensional_and_wrong_unit_facts_are_not_mapped(tmp_path, lines, cands):
    rows = [
        row("Revenues", "400", "K1", T0, dims='{"SegmentAxis":"A"}'),
        row("Revenues", "7", "K1", T0, unit="EUR"),
    ]
    _, t, _ = canon(tmp_path, rows, lines, cands)
    assert t == []


def test_versions_change_only_when_the_value_changes(tmp_path, lines, cands):
    rows = [
        row("Assets", "500", "K1", T0, start=None),
        row("Assets", "500", "Q1", T0 + timedelta(days=90), start=None, form="10-Q"),
        row("Assets", "480", "KA", T0 + timedelta(days=200), start=None, form="10-K/A"),
        row("Assets", "480", "K2", T0 + timedelta(days=365), start=None),
    ]
    _, t, _ = canon(tmp_path, rows, lines, cands)
    a = [x for x in t if x["canonical_line"] == "BS.total_assets"]
    assert [(x["version"], x["value"], x["accession"], x["is_latest"]) for x in a] == [
        (1, Decimal(500), "K1", False),
        (2, Decimal(480), "KA", True),
    ]
    assert all(x["derived"] is False and x["fact_id"] for x in a)


def test_tag_switch_across_filings_with_same_value_is_one_version(tmp_path, lines, cands):
    rows = [
        row("SalesRevenueNet", "1000", "K1", T0),
        row(
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "1000",
            "K2",
            T0 + timedelta(days=365),
        ),  # fmt: skip
    ]
    _, t, _ = canon(tmp_path, rows, lines, cands)
    assert [(x["version"], x["tag"]) for x in t] == [(1, "SalesRevenueNet")]


def test_coverage_counts_required_lines_for_10k_fiscal_years(tmp_path, lines, cands):
    rows = [
        row("Revenues", "1000", "K1", T0),
        row("Assets", "500", "K1", T0, start=None),
    ]
    canon(tmp_path, rows, lines, cands)
    per_company, per_line = coverage(tmp_path, lines)
    (c,) = per_company.to_pylist()
    required = sum(x.required for x in lines.values())
    assert c["fiscal_years"] == 1
    assert c["required_coverage_pct"] == round(100 * 2 / required, 1)
    filled = {r["line"] for r in per_line.to_pylist() if r["coverage_pct"] > 0}
    assert filled == {"IS.revenue", "BS.total_assets"}


SUMMARY = b"""<?xml version="1.0"?><FilingSummary><MyReports>
<Report><ShortName>Cover</ShortName><MenuCategory>Cover</MenuCategory><HtmlFileName>R1.htm</HtmlFileName></Report>
<Report><ShortName>CONSOLIDATED BALANCE SHEETS</ShortName><MenuCategory>Statements</MenuCategory><HtmlFileName>R2.htm</HtmlFileName></Report>
<Report><ShortName>Revenue (Details)</ShortName><MenuCategory>Details</MenuCategory><HtmlFileName>R40.htm</HtmlFileName></Report>
</MyReports></FilingSummary>"""


def test_face_statement_reports_and_tags():
    assert statement_reports(SUMMARY) == [("CONSOLIDATED BALANCE SHEETS", "R2.htm")]
    page = b"""<a onclick="top.Show.showAR( this, 'defref_us-gaap_Assets', window );">
               <a onclick="top.Show.showAR( this, 'defref_aapl_WidgetReserve', window );">"""
    assert tags_in_report(page) == {("us-gaap", "Assets"), ("aapl", "WidgetReserve")}
