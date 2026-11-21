"""Stage 6: Q4 / de-cumulation / TTM, point-in-time versions, non-additive lines."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pyarrow.parquet as pq

from fundamentals.derive.periods import derive
from fundamentals.derive.q4check import ex99_documents, formats, text_of
from fundamentals.ingest.companyfacts import fact_id, to_table
from fundamentals.mapping.standard import build, load_mappings, load_template
from fundamentals.store.facts import FactStore
from fundamentals.store.tables import table_path

CIK = "0000000042"
FS, FE = date(2024, 1, 1), date(2024, 12, 31)
T = {  # acceptance times of the year's filings
    "Q1": datetime(2024, 5, 1, 12, tzinfo=UTC),
    "Q2": datetime(2024, 8, 1, 12, tzinfo=UTC),
    "Q3": datetime(2024, 11, 1, 12, tzinfo=UTC),
    "K": datetime(2025, 2, 15, 12, tzinfo=UTC),
    "KA": datetime(2025, 6, 1, 12, tzinfo=UTC),
    "K23": datetime(2024, 2, 15, 12, tzinfo=UTC),
}


def row(tag, value, accn, start, end, unit="USD", form="10-Q"):
    return {
        "fact_id": fact_id(CIK, "us-gaap", tag, unit, start and start.isoformat(),
                           end.isoformat(), None, accn),  # fmt: skip
        "cik": CIK, "taxonomy": "us-gaap", "tag": tag, "unit": unit,
        "period_start": start, "period_end": end,
        "period_type": "duration" if start else "instant", "dimensions": None,
        "value": Decimal(value), "accession": accn, "form": form, "fy": 2024, "fp": "Q",
        "filed_date": T[accn].date(), "filed_at": T[accn],
        "filed_at_source": "submissions.acceptanceDateTime", "frame": None,
        "source": "companyfacts",
    }  # fmt: skip


def year(rev=("100", "250", "390", "520"), eps=("1.0", "1.5", "1.2", "4.9")):
    q1e, h1e, m9e = date(2024, 3, 31), date(2024, 6, 30), date(2024, 9, 30)
    r = [
        row("Revenues", rev[0], "Q1", FS, q1e),
        row("Revenues", rev[1], "Q2", FS, h1e),
        row("Revenues", rev[2], "Q3", FS, m9e),
        row("Revenues", rev[3], "K", FS, FE, form="10-K"),
        row("EarningsPerShareBasic", eps[0], "Q1", FS, q1e, unit="USD/shares"),
        row("EarningsPerShareBasic", eps[1], "Q2", date(2024, 4, 1), h1e, unit="USD/shares"),
        row("EarningsPerShareBasic", eps[3], "K", FS, FE, unit="USD/shares", form="10-K"),
        row("Assets", "900", "Q1", None, q1e),
        row("Assets", "950", "K", None, FE, form="10-K"),
    ]
    return r


def run(tmp_path, rows):
    FactStore(tmp_path).append(CIK, to_table(rows, datetime(2026, 1, 1, tzinfo=UTC)))
    lines = load_template()
    build(tmp_path, lines, load_mappings(lines))
    stats = derive(tmp_path, lines)
    return stats, pq.read_table(table_path(tmp_path, "facts_periods")).to_pylist()


def latest(rows, line, fp):
    return [r for r in rows if r["canonical_line"] == line and r["fiscal_period"] == fp
            and r["is_latest"]]  # fmt: skip


def test_quarters_from_ytd_sum_to_fy_exactly(tmp_path):
    _, rows = run(tmp_path, year())
    q = {fp: latest(rows, "IS.revenue", fp)[0] for fp in ("Q1", "Q2", "Q3", "Q4", "FY")}
    assert [q[k]["value"] for k in ("Q1", "Q2", "Q3", "Q4")] == [100, 150, 140, 130]
    assert sum(q[k]["value"] for k in ("Q1", "Q2", "Q3", "Q4")) == q["FY"]["value"]
    assert (q["Q4"]["method"], q["Q4"]["derived"]) == ("FY-9M", True)
    assert (q["Q4"]["period_start"], q["Q4"]["period_end"]) == (date(2024, 10, 1), FE)
    assert len(q["Q4"]["derivation_inputs"]) == 2
    assert q["Q4"]["filed_at"] == T["K"]  # latest input
    assert q["Q1"]["derived"] is False and q["Q1"]["method"] == "direct"


def test_per_share_values_are_never_derived(tmp_path):
    _, rows = run(tmp_path, year())
    eps = [r for r in rows if r["canonical_line"] == "IS.eps_basic"]
    assert {(r["fiscal_period"], r["method"]) for r in eps} == {
        ("Q1", "direct"),
        ("Q2", "direct"),
        ("FY", "direct"),
    }
    assert not any(r["derived"] for r in eps)


def test_balance_sheet_takes_quarter_end_values(tmp_path):
    _, rows = run(tmp_path, year())
    a = {r["fiscal_period"]: r["value"] for r in rows if r["canonical_line"] == "BS.total_assets"}
    assert a == {"Q1": 900, "Q4": 950}


def test_missing_input_leaves_quarter_missing(tmp_path):
    rows_in = [r for r in year() if not (r["tag"] == "Revenues" and r["accession"] == "Q2")]
    _, rows = run(tmp_path, rows_in)
    fps = {r["fiscal_period"] for r in rows if r["canonical_line"] == "IS.revenue"}
    assert fps == {"Q1", "FY", "Q4"}  # no H1 -> no Q2, no Q3 (9M - H1)


def test_restated_fy_creates_new_q4_version_at_the_restatement_time(tmp_path):
    rows_in = year() + [row("Revenues", "530", "KA", FS, FE, form="10-K/A")]
    _, rows = run(tmp_path, rows_in)
    q4 = sorted(
        (r for r in rows if r["canonical_line"] == "IS.revenue" and r["fiscal_period"] == "Q4"),
        key=lambda r: r["version"],
    )
    assert [(r["value"], r["filed_at"], r["is_latest"]) for r in q4] == [
        (Decimal(130), T["K"], False),
        (Decimal(140), T["KA"], True),
    ]


def test_mixed_basis_flags_restated_input_combined_with_older_input(tmp_path):
    # README D21: Q4 v2 = restated FY (10-K/A) - original 9M (filed before the restatement)
    rows_in = year() + [row("Revenues", "530", "KA", FS, FE, form="10-K/A")]
    _, rows = run(tmp_path, rows_in)
    q4 = sorted(
        (r for r in rows if r["canonical_line"] == "IS.revenue" and r["fiscal_period"] == "Q4"),
        key=lambda r: r["version"],
    )
    assert [r["mixed_basis"] for r in q4] == [False, True]
    assert not any(r["mixed_basis"] for r in rows if not r["derived"])
    _, clean = run(tmp_path / "clean", year())
    assert not any(r["mixed_basis"] for r in clean)


def test_ttm_uses_four_consecutive_quarters(tmp_path):
    prior = [
        row("Revenues", "90", "Q1", date(2023, 1, 1), date(2023, 3, 31)),
        row("Revenues", "200", "Q2", date(2023, 1, 1), date(2023, 6, 30)),
        row("Revenues", "300", "Q3", date(2023, 1, 1), date(2023, 9, 30)),
        row("Revenues", "410", "K23", date(2023, 1, 1), date(2023, 12, 31), form="10-K"),
    ]
    _, rows = run(tmp_path, year() + prior)
    ttm = {r["period_end"]: r["value"] for r in rows if r["fiscal_period"] == "TTM"}
    # 2024Q1 TTM = 2023 Q2..Q4 (110 + 100 + 110) + 2024 Q1 (100)
    assert ttm[date(2024, 3, 31)] == 420
    assert ttm[FE] == 520 and ttm[date(2023, 12, 31)] == 410


def test_q4check_formats_and_text():
    assert formats(Decimal("124300000000")) == ["124,300", "124,300.0", "124,300,000",
                                                "124,300,000.0"]  # fmt: skip
    assert text_of(b"<td>$&nbsp;124,300</td><td>x</td>") == " $ 124,300 x "


def test_derived_filed_at_never_before_inputs(tmp_path):
    _, rows = run(tmp_path, year())
    by_fid = {}
    for r in rows:
        if not r["derived"]:
            for f in r["derivation_inputs"]:
                by_fid[f] = r["filed_at"]
    for r in rows:
        if r["derived"] and r["fiscal_period"] != "TTM":
            assert all(r["filed_at"] >= by_fid.get(f, r["filed_at"]) for f in
                       r["derivation_inputs"])  # fmt: skip


def test_q4check_finds_ex99_documents_by_type_not_file_name():
    headers = (
        b"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;8-K\n&lt;SEQUENCE&gt;1\n&lt;FILENAME&gt;nvda-20260225.htm\n"
        b"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;EX-99.1\n&lt;SEQUENCE&gt;2\n&lt;FILENAME&gt;q4fy26pr.htm\n"
        b"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;EX-99.2\n&lt;SEQUENCE&gt;3\n&lt;FILENAME&gt;cfo.htm\n"
        b"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;GRAPHIC\n&lt;SEQUENCE&gt;4\n&lt;FILENAME&gt;logo.jpg\n"
    )
    assert ex99_documents(headers) == ["q4fy26pr.htm", "cfo.htm"]


def test_12_12_12_16_week_year_gets_all_quarters(tmp_path):
    # COST-style fiscal year: 84-day Q1, 168-day H1, 252-day 9M, 364-day FY (16-week Q4)
    from datetime import timedelta

    fs = date(2023, 3, 6)
    q1e, h1e, m9e, fe = (fs + timedelta(days=n - 1) for n in (84, 168, 252, 364))
    rows_in = [
        row("Revenues", "100", "Q1", fs, q1e),
        row("Revenues", "200", "Q2", fs, h1e),
        row("Revenues", "300", "Q3", fs, m9e),
        row("Revenues", "430", "K", fs, fe, form="10-K"),
    ]
    _, rows = run(tmp_path, rows_in)
    got = {fp: latest(rows, "IS.revenue", fp) for fp in ("Q1", "Q2", "Q3", "Q4", "FY")}
    assert {fp: [r["value"] for r in v] for fp, v in got.items()} == {
        "Q1": [Decimal(100)], "Q2": [Decimal(100)], "Q3": [Decimal(100)],
        "Q4": [Decimal(130)], "FY": [Decimal(430)],
    }  # fmt: skip
    assert got["Q4"][0]["period_start"] == m9e + timedelta(days=1)
