"""Offline tests for filing-level XBRL ingestion (README D8 / D13)."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from fundamentals.edgar.cache import Kind, RawCache
from fundamentals.ingest.companyfacts import ACCEPTANCE, fact_id, to_table
from fundamentals.ingest.filing_xbrl import (
    SOURCE,
    FilingRef,
    InstanceError,
    classify,
    filing_rows,
    instance_name,
    parse_instance,
    taxonomy_of,
)
from fundamentals.ingest.spotcheck import displayed_values
from fundamentals.store.facts import FactStore

CIK = "0000000042"
ACCN = "0000000042-26-000001"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ACCEPT = {ACCN: datetime(2026, 2, 10, 21, 15, 3, tzinfo=UTC)}
REF = FilingRef(ACCN, "10-K", date(2026, 2, 10))

INSTANCE = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance"
      xmlns:gaap="http://fasb.org/us-gaap/2025"
      xmlns:dei="http://xbrl.sec.gov/dei/2025"
      xmlns:tst="http://www.test.com/20251231"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
      xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <context id="FY">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000042</identifier></entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period>
  </context>
  <context id="FY_seg">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000042</identifier>
      <segment><xbrldi:explicitMember dimension="gaap:StatementBusinessSegmentsAxis">tst:WidgetsMember</xbrldi:explicitMember></segment>
    </entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period>
  </context>
  <context id="FY_typed">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000042</identifier>
      <segment><xbrldi:typedMember dimension="tst:TrancheAxis"><tst:TrancheDomain>A-1</tst:TrancheDomain></xbrldi:typedMember></segment>
    </entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period>
  </context>
  <context id="DAY">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000042</identifier></entity>
    <period><startDate>2025-06-30</startDate><endDate>2025-06-30</endDate></period>
  </context>
  <context id="END">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000042</identifier></entity>
    <period><instant>2025-12-31</instant></period>
  </context>
  <context id="SUB">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000000099</identifier></entity>
    <period><instant>2025-12-31</instant></period>
  </context>
  <unit id="usd"><measure>iso4217:USD</measure></unit>
  <unit id="usdPerShare"><divide>
    <unitNumerator><measure>iso4217:USD</measure></unitNumerator>
    <unitDenominator><measure>shares</measure></unitDenominator>
  </divide></unit>
  <dei:DocumentFiscalYearFocus contextRef="FY">2025</dei:DocumentFiscalYearFocus>
  <dei:DocumentFiscalPeriodFocus contextRef="FY">FY</dei:DocumentFiscalPeriodFocus>
  <gaap:Revenues contextRef="FY" unitRef="usd" decimals="-6">1000000000</gaap:Revenues>
  <gaap:Revenues contextRef="FY" unitRef="usd" decimals="-3">1000000000</gaap:Revenues>
  <gaap:Revenues contextRef="FY_seg" unitRef="usd" decimals="-6">400000000</gaap:Revenues>
  <gaap:EarningsPerShareDiluted contextRef="FY" unitRef="usdPerShare" decimals="2">6.12</gaap:EarningsPerShareDiluted>
  <tst:WidgetBacklog contextRef="END" unitRef="usd" decimals="-6">75000000</tst:WidgetBacklog>
  <tst:TrancheBalance contextRef="FY_typed" unitRef="usd" decimals="0">5</tst:TrancheBalance>
  <gaap:GainOnSale contextRef="DAY" unitRef="usd" decimals="0">17</gaap:GainOnSale>
  <gaap:Assets contextRef="END" unitRef="usd" decimals="-6">5000000000</gaap:Assets>
  <gaap:Assets contextRef="SUB" unitRef="usd" decimals="-6">1</gaap:Assets>
  <gaap:Liabilities contextRef="END" unitRef="usd" xsi:nil="true"/>
  <gaap:Cash contextRef="END" unitRef="usd" decimals="-6">10000000</gaap:Cash>
  <gaap:Cash contextRef="END" unitRef="usd" decimals="-6">20000000</gaap:Cash>
  <gaap:Ratio contextRef="END" unitRef="usd" decimals="INF">0.1234567</gaap:Ratio>
  <gaap:PolicyTextBlock contextRef="FY">&lt;p&gt;text&lt;/p&gt;</gaap:PolicyTextBlock>
</xbrl>
"""


def parsed():
    return parse_instance(INSTANCE, CIK)


def by_tag(p, tag):
    return [r for r in p.rows if r["tag"] == tag]


# ---- parsing -------------------------------------------------------------------


def test_prefixes_normalized_to_sec_taxonomy_names():
    p = parsed()
    rev = by_tag(p, "Revenues")
    assert {r["taxonomy"] for r in rev} == {"us-gaap"}  # filer used prefix "gaap"
    assert by_tag(p, "WidgetBacklog")[0]["taxonomy"] == "tst"
    assert by_tag(p, "WidgetBacklog")[0]["standard"] is False
    assert rev[0]["standard"] is True


def test_dimensions_canonical_json_with_normalized_qnames():
    seg = [r for r in by_tag(parsed(), "Revenues") if r["dimensions"]]
    assert len(seg) == 1
    assert json.loads(seg[0]["dimensions"]) == {
        "us-gaap:StatementBusinessSegmentsAxis": "tst:WidgetsMember"
    }
    typed = by_tag(parsed(), "TrancheBalance")[0]
    assert json.loads(typed["dimensions"]) == {"tst:TrancheAxis": "A-1"}


def test_units_periods_and_fiscal_focus():
    p = parsed()
    assert by_tag(p, "EarningsPerShareDiluted")[0]["unit"] == "USD/shares"
    assert by_tag(p, "EarningsPerShareDiluted")[0]["value"] == Decimal("6.12")
    day = by_tag(p, "GainOnSale")[0]
    assert day["period_start"] is None and day["period_end"] == "2025-06-30"  # one-day duration
    assert by_tag(p, "Assets")[0]["period_start"] is None
    assert (p.fy, p.fp) == (2025, "FY")


def test_skips_are_counted_never_stored():
    p = parsed()
    assert len(by_tag(p, "Assets")) == 1  # the other entity's fact is dropped
    assert by_tag(p, "Liabilities") == []
    assert by_tag(p, "Ratio") == []  # 7 fractional digits: can't be stored exactly
    assert by_tag(p, "Cash") == []  # inconsistent duplicate
    assert p.skipped == {
        "other_entity": 1,
        "nil": 1,
        "over_6_decimals": 1,
        "inconsistent_duplicate": 2,
        "non_numeric": 3,
    }


def test_consistent_duplicates_collapse_to_one_row():
    rev = [r for r in by_tag(parsed(), "Revenues") if not r["dimensions"]]
    assert len(rev) == 1 and rev[0]["value"] == Decimal(1000000000)


def test_unknown_context_is_an_error():
    bad = INSTANCE.replace(
        b'contextRef="END" unitRef="usd" decimals="-6">5000',
        b'contextRef="NOPE" unitRef="usd" decimals="-6">5000',
    )
    with pytest.raises(InstanceError):
        parse_instance(bad, CIK)


@pytest.mark.parametrize(
    "uri,want",
    [
        ("http://fasb.org/us-gaap/2026", "us-gaap"),
        ("http://xbrl.us/us-gaap/2009-01-31", "us-gaap"),
        ("http://xbrl.us/dei/2009-01-31", "dei"),
        ("http://xbrl.sec.gov/dei/2014-01-31", "dei"),
        ("http://fasb.org/srt/2018-01-31", "srt"),
        ("http://xbrl.sec.gov/ecd/2023", "ecd"),
        ("http://www.apple.com/20260926", "aapl"),
    ],
)
def test_taxonomy_of(uri, want):
    assert taxonomy_of(uri, "aapl") == want


def test_instance_name_selection():
    modern = ["aapl-20260926.htm", "aapl-20260926_htm.xml", "aapl-20260926_cal.xml",
              "FilingSummary.xml", "MetaLinks.json"]  # fmt: skip
    assert instance_name(modern) == "aapl-20260926_htm.xml"
    old = ["aapl-20090627.xml", "aapl-20090627_cal.xml", "aapl-20090627_lab.xml",
           "aapl-20090627_pre.xml", "defnref.xml", "FilingSummary.xml", "R1.xml"]  # fmt: skip
    assert instance_name(old) == "aapl-20090627.xml"
    with pytest.raises(InstanceError):
        instance_name(["a.xml", "b.xml"])
    with pytest.raises(InstanceError):
        instance_name(["FilingSummary.xml"])


# ---- rows, policy, store ----------------------------------------------------------


def rows():
    return filing_rows(CIK, REF, parsed(), ACCEPT, {})


def test_filing_rows_provenance_and_fact_id_matches_companyfacts_key():
    r = next(x for x in rows() if x["tag"] == "Assets")
    assert r["source"] == SOURCE and r["filed_at_source"] == ACCEPTANCE
    assert r["filed_at"] == ACCEPT[ACCN] and r["accession"] == ACCN and r["form"] == "10-K"
    assert (r["fy"], r["fp"]) == (2025, "FY")
    # Same key as companyfacts would produce for the same fact.
    assert r["fact_id"] == fact_id(CIK, "us-gaap", "Assets", "USD", None, "2025-12-31", None, ACCN)


def test_fy_fp_prefer_companyfacts_value_for_the_accession():
    r = filing_rows(CIK, REF, parsed(), ACCEPT, {ACCN: (2026, "FY")})
    assert {(x["fy"], x["fp"]) for x in r} == {(2026, "FY")}


def test_missing_acceptance_is_an_error():
    with pytest.raises(InstanceError):
        filing_rows(CIK, REF, parsed(), {}, {})


def test_classify_insert_policy():
    rs = rows()
    assets = next(x for x in rs if x["tag"] == "Assets")
    eps = next(x for x in rs if x["tag"] == "EarningsPerShareDiluted")
    rev = next(x for x in rs if x["tag"] == "Revenues" and not x["dimensions"])
    cf = {assets["fact_id"]: assets["value"], rev["fact_id"]: Decimal(999)}
    # EPS present in companyfacts under a different unit label.
    loose = {(ACCN, "us-gaap", "EarningsPerShareDiluted", None, None, eps["value"])}
    loose = {(ACCN, "us-gaap", "EarningsPerShareDiluted", eps["period_start"],
              eps["period_end"], eps["value"])}  # fmt: skip
    keep, buckets, conflicts, missing = classify(rs, cf, loose)
    kept = {(x["tag"], x["dimensions"] is not None) for x in keep}
    assert ("Assets", False) not in kept  # exact match: companyfacts row stays
    assert ("EarningsPerShareDiluted", False) not in kept  # unit-label match
    assert ("Revenues", False) not in kept  # conflict: skipped, reported
    assert ("Revenues", True) in kept and ("WidgetBacklog", False) in kept
    assert ("GainOnSale", False) in kept  # standard, missing from companyfacts
    assert buckets["confirmed_exact"] == 1 and buckets["confirmed_unit_label"] == 1
    assert buckets["conflict"] == 1 and conflicts[0][2] == "Revenues"
    assert [m[2] for m in missing] == ["GainOnSale"]


def test_store_append_is_idempotent(tmp_path):
    store = FactStore(tmp_path)
    keep, *_ = classify(rows(), {}, set())
    for r in keep:
        del r["standard"]
    assert store.append(CIK, to_table([dict(r) for r in keep], NOW)) == len(keep)
    assert store.append(CIK, to_table([dict(r) for r in keep], NOW)) == 0
    t = store.read(CIK)
    assert set(t["source"].to_pylist()) == {SOURCE}
    assert t["dimensions"].null_count < t.num_rows


# ---- cache + spot check --------------------------------------------------------------


def test_instance_cache_is_compressed_and_transparent(tmp_path):
    cache = RawCache(tmp_path)
    assert cache.policy.should_cache(Kind.XBRL_INSTANCE)
    url = "https://www.sec.gov/Archives/edgar/data/42/x/tst-20251231_htm.xml"
    entry = cache.put(Kind.XBRL_INSTANCE, url, INSTANCE * 20, status=200)
    assert entry.meta["compression"] == "gzip"
    assert entry.meta["bytes"] == len(INSTANCE) * 20 > entry.meta["stored_bytes"]
    assert cache.get(Kind.XBRL_INSTANCE, url).read_bytes() == INSTANCE * 20


HTML = """
<xbrli:context id="c1"><xbrli:entity><xbrli:identifier>42</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="c2"><xbrli:entity><xbrli:identifier>42</xbrli:identifier>
<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">tst:WidgetsMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
<xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<ix:nonFraction name="us-gaap:Revenues" contextRef="c1" scale="6" unitRef="usd">1,000</ix:nonFraction>
<ix:nonFraction name="us-gaap:Revenues" contextRef="c2" scale="6" unitRef="usd">400</ix:nonFraction>
"""


def test_spotcheck_matches_exact_dimensions_only():
    s, e = date(2025, 1, 1), date(2025, 12, 31)
    plain = displayed_values(HTML, "us-gaap:Revenues", s, e)
    assert [d.value for d in plain] == [Decimal(1000000000)]
    dims = {"us-gaap:StatementBusinessSegmentsAxis": "tst:WidgetsMember"}
    seg = displayed_values(HTML, "us-gaap:Revenues", s, e, dims)
    assert [d.value for d in seg] == [Decimal(400000000)]
    assert displayed_values(HTML, "us-gaap:Revenues", s, e, {"x:Axis": "x:M"}) == []


def test_forever_period_uses_companyfacts_bounds():
    # ORCL 2010: <forever/> context; companyfacts reports it as 1900-01-01 -> 2199-12-31.
    end_ctx = b'<period><instant>2025-12-31</instant></period>\n  </context>\n  <context id="SUB">'
    x = INSTANCE.replace(end_ctx, end_ctx.replace(b"<instant>2025-12-31</instant>", b"<forever/>"))
    r = by_tag(parse_instance(x, CIK), "WidgetBacklog")[0]
    assert (r["period_start"], r["period_end"]) == ("1900-01-01", "2199-12-31")


def test_local_default_namespace_on_explicit_member_is_accepted():
    # Some filing agents redeclare xmlns="...xbrldi" on every explicitMember.
    doc = INSTANCE.replace(
        b'<xbrldi:explicitMember dimension="gaap:StatementBusinessSegmentsAxis">tst:WidgetsMember</xbrldi:explicitMember>',
        b'<explicitMember xmlns="http://xbrl.org/2006/xbrldi" dimension="gaap:StatementBusinessSegmentsAxis">tst:WidgetsMember</explicitMember>',
    )
    assert doc != INSTANCE
    p = parse_instance(doc, CIK)
    seg = [r for r in p.rows if r["tag"] == "Revenues" and r["dimensions"]]
    assert seg[0]["dimensions"] == '{"us-gaap:StatementBusinessSegmentsAxis":"tst:WidgetsMember"}'


def test_unprefixed_qname_with_ambiguous_default_prefix_is_an_error():
    doc = INSTANCE.replace(
        b'<xbrldi:explicitMember dimension="gaap:StatementBusinessSegmentsAxis">tst:WidgetsMember</xbrldi:explicitMember>',
        b'<explicitMember xmlns="http://xbrl.org/2006/xbrldi" dimension="gaap:StatementBusinessSegmentsAxis">WidgetsMember</explicitMember>',
    )
    with pytest.raises(InstanceError, match="bound to two namespaces"):
        parse_instance(doc, CIK)


def test_companyfacts_value_rounded_to_decimals_is_confirmation_not_conflict():
    rs = rows()
    eps = next(x for x in rs if x["tag"] == "EarningsPerShareDiluted")  # 6.12, decimals=2
    cf = {eps["fact_id"]: Decimal("6.1")}  # not 6.12 rounded to 2 places: a conflict
    _, b, _, _ = classify([dict(eps)], cf, set())
    assert b["conflict"] == 1
    eps2 = dict(eps, value=Decimal("6.123"), decimals=2.0)
    _, b, c, _ = classify([eps2], {eps["fact_id"]: Decimal("6.12")}, set())
    assert b["confirmed_cf_rounded"] == 1 and not c
