from datetime import UTC, date, datetime
from decimal import Decimal

import pyarrow as pa
import pytest

from fundamentals.ingest.companyfacts import (
    ACCEPTANCE,
    END_OF_DAY,
    fact_id,
    iter_facts,
    load_json,
    parse_acceptance,
    to_table,
)
from fundamentals.ingest.spotcheck import displayed_values
from fundamentals.store.facts import FactIdCollision, FactStore
from fundamentals.store.tables import connect

CIK = "0000000042"
NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)

COMPANYFACTS = b"""{
  "cik": 42, "entityName": "Test Co",
  "facts": {
    "us-gaap": {
      "Revenues": {"label": "Revenues", "units": {"USD": [
        {"start": "2025-01-01", "end": "2025-12-31", "val": 1000000, "accn": "0000000042-26-000001",
         "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-10", "frame": "CY2025"},
        {"start": "2025-01-01", "end": "2025-12-31", "val": 1000000, "accn": "0000000042-27-000001",
         "fy": 2026, "fp": "FY", "form": "10-K", "filed": "2027-02-09"}
      ]}},
      "EarningsPerShareDiluted": {"units": {"USD/shares": [
        {"start": "2025-01-01", "end": "2025-12-31", "val": 6.123456, "accn": "0000000042-26-000001",
         "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-10"}
      ]}},
      "Assets": {"units": {"USD": [
        {"end": "2025-12-31", "val": 5000000, "accn": "0000000042-26-000001",
         "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-10", "frame": "CY2025Q4I"}
      ]}}
    },
    "dei": {
      "EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-01-31", "val": 123456789, "accn": "0000000042-26-000001",
         "form": "10-K", "filed": "2026-02-10"}
      ]}}
    }
  }
}"""

ACCEPT = {"0000000042-26-000001": parse_acceptance("2026-02-10T21:15:03.000Z")}


def rows():
    return list(iter_facts(CIK, load_json(COMPANYFACTS), ACCEPT))


# ---- parsing ---------------------------------------------------------------


def test_all_taxonomies_and_periods_parsed():
    r = rows()
    assert len(r) == 5
    assert {x["taxonomy"] for x in r} == {"us-gaap", "dei"}
    assets = next(x for x in r if x["tag"] == "Assets")
    assert assets["period_type"] == "instant" and assets["period_start"] is None
    assert assets["frame"] == "CY2025Q4I"
    rev = [x for x in r if x["tag"] == "Revenues"]
    assert all(x["period_type"] == "duration" for x in rev)
    shares = next(x for x in r if x["taxonomy"] == "dei")
    assert shares["unit"] == "shares" and shares["fy"] is None and shares["fp"] is None


def test_values_are_exact_decimals():
    eps = next(x for x in rows() if x["tag"] == "EarningsPerShareDiluted")
    assert eps["value"] == Decimal("6.123456") and isinstance(eps["value"], Decimal)
    t = to_table(rows(), NOW)
    assert Decimal("6.123456") in t["value"].to_pylist()


def test_value_too_precise_for_schema_fails_loudly():
    bad = [dict(rows()[0], value=Decimal("1.1234567"))]
    with pytest.raises(pa.ArrowInvalid):
        to_table(bad, NOW)


def test_filed_at_from_acceptance_and_conservative_fallback():
    r = rows()
    known = next(x for x in r if x["accession"] == "0000000042-26-000001")
    assert known["filed_at"] == datetime(2026, 2, 10, 21, 15, 3, tzinfo=UTC)
    assert known["filed_at_source"] == ACCEPTANCE
    unknown = next(x for x in r if x["accession"] == "0000000042-27-000001")
    # End of 2027-02-09 in US Eastern (EST) = 04:59:59Z next day; never earlier than reality.
    assert unknown["filed_at"] == datetime(2027, 2, 10, 4, 59, 59, tzinfo=UTC)
    assert unknown["filed_at_source"] == END_OF_DAY


def test_same_fact_in_two_filings_gets_two_ids():
    rev = [x for x in rows() if x["tag"] == "Revenues"]
    assert len({x["fact_id"] for x in rev}) == 2


def test_fact_id_is_deterministic_and_covers_every_key_part():
    base = ("c", "us-gaap", "T", "USD", "2025-01-01", "2025-12-31", None, "a")
    assert fact_id(*base) == fact_id(*base)
    variants = [
        ("x", *base[1:]),
        (base[0], "dei", *base[2:]),
        (*base[:2], "T2", *base[3:]),
        (*base[:3], "EUR", *base[4:]),
        (*base[:4], None, *base[5:]),
        (*base[:5], "2025-12-30", *base[6:]),
        (*base[:6], '{"Axis":"Member"}', base[7]),
        (*base[:7], "b"),
    ]
    ids = {fact_id(*v) for v in variants}
    assert len(ids) == len(variants) and fact_id(*base) not in ids


# ---- store -----------------------------------------------------------------


def test_append_is_idempotent_and_never_rewrites_parts(tmp_path):
    store = FactStore(tmp_path)
    assert store.append(CIK, to_table(rows(), NOW)) == 5
    first_parts = {p: p.read_bytes() for p in store.parts(CIK)}
    assert store.append(CIK, to_table(rows(), NOW)) == 0
    assert {p: p.read_bytes() for p in store.parts(CIK)} == first_parts
    assert store.read(CIK).num_rows == 5


def test_append_writes_only_new_rows(tmp_path):
    store = FactStore(tmp_path)
    store.append(CIK, to_table(rows()[:3], NOW))
    assert store.append(CIK, to_table(rows(), NOW)) == 2
    assert len(store.parts(CIK)) == 2 and store.read().num_rows == 5


def test_same_id_different_value_raises(tmp_path):
    store = FactStore(tmp_path)
    store.append(CIK, to_table(rows(), NOW))
    changed = [dict(rows()[0], value=Decimal(999))]
    with pytest.raises(FactIdCollision):
        store.append(CIK, to_table(changed, NOW))
    dup_in_batch = [rows()[0], dict(rows()[0], value=Decimal(1))]
    with pytest.raises(FactIdCollision):
        FactStore(tmp_path / "other").append(CIK, to_table(dup_in_batch, NOW))


def test_duckdb_view_over_part_files(tmp_path):
    FactStore(tmp_path).append(CIK, to_table(rows(), NOW))
    con = connect(tmp_path)
    assert con.execute("select count(*), count(distinct accession) from facts_raw").fetchone() == (
        5,
        2,
    )


# ---- spot check parser ---------------------------------------------------------

IXBRL = """
<ix:resources>
<xbrli:context id="d2025"><xbrli:entity/><xbrli:period>
  <xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="i2025"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>
</xbrli:context>
<xbrli:context id="i2025seg"><xbrli:entity><xbrli:segment>x</xbrli:segment></xbrli:entity>
<xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>
</ix:resources>
<td><ix:nonFraction name="us-gaap:Revenues" contextRef="d2025" scale="3" decimals="-3">1,000</ix:nonFraction></td>
<td><ix:nonFraction name="us-gaap:Assets" contextRef="i2025" scale="6">5</ix:nonFraction></td>
<td><ix:nonFraction name="us-gaap:Assets" contextRef="i2025seg" scale="6">2</ix:nonFraction></td>
<td><ix:nonFraction name="us-gaap:NetIncomeLoss" contextRef="d2025" scale="3" sign="-">250</ix:nonFraction>)</td>
"""


def test_displayed_values_apply_scale_and_skip_dimensional_contexts():
    rev = displayed_values(IXBRL, "us-gaap:Revenues", date(2025, 1, 1), date(2025, 12, 31))
    assert [d.value for d in rev] == [Decimal(1000000)]
    assets = displayed_values(IXBRL, "us-gaap:Assets", None, date(2025, 12, 31))
    assert [d.value for d in assets] == [Decimal(5000000)]  # segment context excluded
    assert displayed_values(IXBRL, "us-gaap:Assets", None, date(2024, 12, 31)) == []


def test_displayed_value_sign_attribute():
    ni = displayed_values(IXBRL, "us-gaap:NetIncomeLoss", date(2025, 1, 1), date(2025, 12, 31))
    # Filings show "(250)" with the parentheses outside the tag; sign="-" carries the sign.
    assert [(d.text, d.negative, d.value) for d in ni] == [("250", True, Decimal(-250000))]
