from datetime import date
from pathlib import Path

import pytest

from fundamentals.store import schemas
from fundamentals.store.tables import connect, read_table, write_table
from fundamentals.universe.build import (
    UniverseBuild,
    UniverseMember,
    cover_filings,
    load_members,
    validate,
    xbrl_10k_years,
)
from fundamentals.universe.cover import CoverSymbol, clean_symbols, parse_cover
from fundamentals.universe.filings import Filing, parse_filings
from fundamentals.universe.history import (
    CoverObservation,
    cover_ranges,
    merge_snapshot,
    resolve,
)
from fundamentals.universe.status import classify


def tr(label, *values, cls="re"):
    cells = "".join(f'<td class="text">{v}<span></span></td>' for v in values)
    return f'<tr class="{cls}"><td class="pl"><a>{label}</a></td>{cells}</tr>'


def header(text):
    return f'<tr class="rh"><td colspan="4">{text}</td></tr>'


# ---- cover page parsing ------------------------------------------------------


def test_single_registrant_cover():
    page = (
        "<table>"
        + tr("Entity Central Index Key", "0000320193")
        + tr("Trading Symbol", "AAPL", "&#160;")
        + "</table>"
    )
    assert parse_cover(page, "320193") == [CoverSymbol("0000320193", "AAPL", None)]


def test_joint_filing_attributes_symbols_to_their_own_section():
    page = (
        tr("Entity Registrant Name", "Dow Inc.")
        + tr("Entity Central Index Key", "0001751788")
        + tr("Security 12(b) Title", "Common Stock")
        + tr("Trading Symbol", "DOW")
        + header("The Dow Chemical Company")
        + tr("Entity Central Index Key", "0000029915")
        + header("4.625% Notes due 2044 [Member]")
        + tr("Security 12(b) Title", "4.625% Notes due 2044")
        + tr("Trading Symbol", "DOW/44")
    )
    got = parse_cover(page, "29915")
    assert CoverSymbol("0001751788", "DOW", "Common Stock") in got
    assert CoverSymbol("0000029915", "DOW/44", "4.625% Notes due 2044") in got
    assert not any(s.cik == "0000029915" and s.symbol == "DOW" for s in got)


def test_symbol_before_any_cik_row_goes_to_first_cik_then_filer():
    page = tr("Trading Symbol", "abc") + tr("Entity Central Index Key", "0000000042")
    assert parse_cover(page, "7") == [CoverSymbol("0000000042", "ABC", None)]
    assert parse_cover(tr("Trading Symbol", "xyz"), "7") == [CoverSymbol("0000000007", "XYZ", None)]


def test_no_trading_symbol_row():
    assert parse_cover(tr("Entity Central Index Key", "0000000001"), "1") == []


@pytest.mark.parametrize(
    "cells, want",
    [
        (["GOOG, GOOGL"], ["GOOG", "GOOGL"]),
        (["0"], []),
        (["CUSIP—718507BK1"], []),
        (["None", "N/A"], []),
        (["GE  29"], ["GE 29"]),
        (["dow/44", "ORCL PRD"], ["DOW/44", "ORCL PRD"]),
    ],
)
def test_clean_symbols(cells, want):
    assert clean_symbols(cells) == want


def test_legacy_xml_rendering():
    page = (
        "<Rows><Row><Label>Entity Central Index Key</Label><Cells><Cell>"
        "<NonNumbericText>0000000099</NonNumbericText></Cell></Cells></Row>"
        "<Row><Label>Trading Symbol</Label><Cells><Cell>"
        "<NonNumbericText>tkr</NonNumbericText></Cell></Cells></Row></Rows>"
    )
    assert parse_cover(page, "99") == [CoverSymbol("0000000099", "TKR", None)]


# ---- ranges, snapshot, resolution ------------------------------------------


def obs(d, acc, *syms, cik="0000000001"):
    return CoverObservation(
        date.fromisoformat(d), acc, tuple(CoverSymbol(cik, s, None) for s in syms)
    )


def test_cover_ranges_close_on_change_and_reopen():
    rows = cover_ranges(
        "0000000001",
        [
            obs("2020-03-01", "a1", "OLD"),
            obs("2020-06-01", "a2", "OLD"),
            obs("2021-03-01", "a3", "NEW"),
            obs("2022-03-01", "a4", "OLD"),
            obs("2022-06-01", "a5"),  # cover with no symbols for us: ignored
        ],
    )
    by = sorted((r["ticker"], r["valid_from"], r["valid_to"], r["observations"]) for r in rows)
    assert by == [
        ("NEW", date(2021, 3, 1), date(2021, 3, 1), 1),
        ("OLD", date(2020, 3, 1), date(2020, 6, 1), 2),
        ("OLD", date(2022, 3, 1), date(2022, 3, 1), 1),
    ]


def test_ticker_reuse_resolves_by_date():
    old = cover_ranges("0000000001", [obs("2019-03-01", "x1", "LB"), obs("2021-06-01", "x2", "LB")])
    new = cover_ranges("0000000002", [obs("2024-08-01", "y1", "LB", cik="0000000002")])
    snap = [{"ticker": "LB", "cik": "0000000002", "exchange": "NYSE"}]
    rows = merge_snapshot(old + new, snap, date(2026, 11, 19))
    assert resolve(rows, "lb", date(2020, 1, 1)) == {"0000000001"}
    assert resolve(rows, "LB", date(2025, 1, 1)) == {"0000000002"}
    assert resolve(rows, "LB") == {"0000000002"}
    assert resolve(rows, "LB", date(2022, 12, 1)) == set()  # gap: nobody observed
    new_row = next(r for r in rows if r["cik"] == "0000000002")
    assert new_row["valid_to"] is None and new_row["source"] == "xbrl_cover+sec_ticker_file"


def test_snapshot_only_pairing_starts_at_snapshot_date():
    rows = merge_snapshot(
        [], [{"ticker": "ZZZ", "cik": "0000000003", "exchange": "Nasdaq"}], date(2026, 11, 19)
    )
    assert rows[0]["valid_from"] == date(2026, 11, 19) and rows[0]["source"] == "sec_ticker_file"
    assert resolve(rows, "ZZZ", date(2026, 1, 1)) == set()
    assert resolve(rows, "ZZZ") == {"0000000003"}


# ---- filings and status ------------------------------------------------------


def f(form, d, items=(), acc=None, xbrl=True):
    return Filing(acc or f"{form}-{d}", form, date.fromisoformat(d), tuple(items), xbrl)


TODAY = date(2026, 11, 19)


def test_status_active():
    assert classify([f("10-K", "2026-02-01"), f("10-Q", "2026-08-01")], TODAY)[0] == "active"


def test_status_acquired():
    fs = [
        f("10-Q", "2022-08-01"),
        f("8-K", "2022-10-28", ["2.01", "5.01"]),
        f("15-12B", "2022-11-07"),
    ]
    status, ev = classify(fs, TODAY)
    assert status == "acquired" and "5.01" in ev


def test_status_bankrupt_wins_over_acquired():
    fs = [
        f("10-K", "2023-06-14"),
        f("8-K", "2023-04-24", ["1.03"]),
        f("8-K", "2023-09-29", ["5.01"]),
    ]
    assert classify(sorted(fs, key=lambda x: x.filing_date), TODAY)[0] == "bankrupt"


def test_status_deregistered_is_not_active_even_if_recent():
    fs = [f("10-Q", "2026-05-01"), f("15-12G", "2026-06-11")]
    assert classify(fs, TODAY)[0] == "delisted"


def test_parse_filings_columnar_page():
    page = {
        "accessionNumber": ["a", "b"],
        "form": ["8-K", "10-K"],
        "filingDate": ["2022-10-31", "2022-02-01"],
        "items": ["2.01,5.01", ""],
        "isXBRL": [0, 1],
    }
    got = parse_filings(page)
    assert got[0].items == ("2.01", "5.01") and not got[0].is_xbrl
    assert got[1].form == "10-K" and got[1].is_xbrl


def test_cover_filings_selection():
    fs = [
        f("10-K", "2012-02-01"),
        f("10-Q", "2018-05-01"),
        f("10-Q", "2019-05-01"),
        f("10-K", "2013-02-01", xbrl=False),
        f("8-K", "2020-01-01"),
    ]
    assert [x.accession for x in cover_filings(fs)] == ["10-K-2012-02-01", "10-Q-2019-05-01"]
    assert xbrl_10k_years(fs) == 1


# ---- config, tables, validation --------------------------------------------


def test_tier1_config_shape():
    members = load_members(Path(__file__).parent.parent / "config" / "universe_tier1.csv")
    assert len(members) == 51
    assert len({m.cik for m in members}) == 51 and len({m.ticker for m in members}) == 51
    cats = {c: sum(m.category == c for m in members) for c in {m.category for m in members}}
    assert cats == {
        "large_cap": 26,
        "small_mid_cap": 15,
        "restatement_divestiture": 5,
        "delisted_acquired": 5,
    }
    assert all(m.as_of for m in members if m.category == "delisted_acquired")


def test_table_roundtrip_and_duckdb(tmp_path):
    rows = [
        {
            "cik": "0000000001",
            "index_name": "X",
            "start_date": date(2020, 1, 1),
            "end_date": None,
            "source": "test",
        }
    ]
    write_table(tmp_path, "index_membership", rows, schemas.INDEX_MEMBERSHIP)
    assert read_table(tmp_path, "index_membership").to_pylist() == rows
    assert connect(tmp_path).execute("select count(*) from index_membership").fetchone() == (1,)


def test_validate_flags_unresolved_member():
    m = UniverseMember("AAA", "0000000001", None, "large_cap")
    build = UniverseBuild(
        [m], [{"cik": "0000000001", "status": "active", "sic": "3571"}], [], date(2026, 11, 19), {}
    )
    first = validate(build)[0]
    assert not first["passed"] and "AAA" in first["details"][0]


def test_failing_cover_page_is_recorded_not_fatal(tmp_path):
    """README D6: one cover page that keeps failing is recorded as missing."""
    import asyncio

    import httpx

    from fundamentals.edgar.client import EdgarClient
    from fundamentals.edgar.ratelimit import RateLimiter
    from fundamentals.universe.build import fetch_company_data

    cik = "0000000001"
    sub = {
        "cik": "1",
        "name": "Test Co",
        "filings": {
            "recent": {
                "accessionNumber": ["0000000001-25-000001", "0000000001-26-000001"],
                "form": ["10-K", "10-K"],
                "filingDate": ["2025-02-01", "2026-02-01"],
                "isXBRL": [1, 1],
            },
            "files": [],
        },
    }
    good = tr("Trading Symbol", "TST")

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.endswith(f"CIK{cik}.json"):
            return httpx.Response(200, json=sub)
        if "000000000125000001/R1.htm" in url:
            return httpx.Response(502)  # always fails
        if "000000000126000001/R1.htm" in url:
            return httpx.Response(200, text=f"<table>{good}</table>")
        return httpx.Response(404)

    async def no_sleep(_):
        return None

    async def go():
        async with EdgarClient(
            "Test Suite test@example.com",
            tmp_path / "data",
            transport=httpx.MockTransport(handler),
            limiter=RateLimiter(10, state_file=tmp_path / "rl.state"),
            sleep=no_sleep,
            max_retries=1,
        ) as c:
            return await fetch_company_data(c, cik, with_float=False)

    data = asyncio.run(go())
    assert [a for a, _ in data.failed_covers] == ["0000000001-25-000001"]
    assert "502" in data.failed_covers[0][1]
    assert [o.accession for o in data.covers] == ["0000000001-26-000001"]
