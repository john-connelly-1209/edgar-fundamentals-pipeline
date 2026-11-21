"""Stage 4: append-only guards, restatement flags, as_of / latest / history."""

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

from fundamentals.ingest.companyfacts import fact_id, to_table
from fundamentals.store.facts import AppendOnlyViolation, FactIdCollision, FactStore
from fundamentals.store.pit import (
    EASTERN,
    PointInTime,
    cutoff,
    is_rounding_change,
)

CIK = "0000000042"
T0 = datetime(2020, 1, 1, tzinfo=UTC)


def row(tag, end, value, accession, filed_at, *, start=None, unit="USD", dims=None):
    return {
        "fact_id": fact_id(
            CIK, "us-gaap", tag, unit, start and start.isoformat(), end.isoformat(), dims,
            accession,
        ),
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
        "form": "10-K",
        "fy": 2020,
        "fp": "FY",
        "filed_date": filed_at.astimezone(EASTERN).date(),
        "filed_at": filed_at,
        "filed_at_source": "submissions.acceptanceDateTime",
        "frame": None,
        "source": "companyfacts",
    }  # fmt: skip


@pytest.fixture
def store(tmp_path):
    return FactStore(tmp_path)


def put(store, rows):
    return store.append(CIK, to_table(rows, datetime(2026, 1, 1, tzinfo=UTC)))


# ---- append-only guards ----------------------------------------------------------


def test_update_and_delete_are_refused(store):
    with pytest.raises(AppendOnlyViolation):
        store.update(CIK)
    with pytest.raises(AppendOnlyViolation):
        store.delete(CIK)


def test_changed_value_for_stored_fact_id_raises_and_keeps_original(store):
    end = date(2020, 12, 31)
    put(store, [row("Assets", end, "100", "A-1", T0)])
    with pytest.raises(FactIdCollision):
        put(store, [row("Assets", end, "101", "A-1", T0)])
    assert isinstance(FactIdCollision("x"), AppendOnlyViolation)
    assert store.read()["value"].to_pylist() == [Decimal("100")]


def test_every_part_is_in_the_ledger_and_tampering_is_detected(store, tmp_path):
    end = date(2020, 12, 31)
    put(store, [row("Assets", end, "100", "A-1", T0)])
    put(store, [row("Assets", end, "120", "A-2", T0 + timedelta(days=30))])
    assert store.verify() == []
    assert len(store.ledger_entries()) == 2
    first, second = store.parts(CIK)
    # Rewrite one part (a row changed outside the store) and delete the other.
    t = pq.read_table(first)
    pq.write_table(t.slice(0, 0), first)
    second.unlink()
    stray = first.with_name("part-stray.parquet")
    pq.write_table(t, stray)
    problems = {(p.path.split("/")[-1], p.problem) for p in store.verify()}
    assert problems == {
        (first.name, "modified"),
        (second.name, "missing"),
        ("part-stray.parquet", "unrecorded"),
    }


def test_seal_unrecorded_records_preexisting_parts_once(store):
    put(store, [row("Assets", date(2020, 12, 31), "100", "A-1", T0)])
    store.ledger.unlink()  # parts written before the ledger existed
    assert [p.problem for p in store.verify()] == ["unrecorded"]
    assert len(store.seal_unrecorded()) == 1
    assert store.seal_unrecorded() == []
    assert store.verify() == []


def test_existing_part_is_never_replaced(store, monkeypatch):
    put(store, [row("Assets", date(2020, 12, 31), "100", "A-1", T0)])
    (existing,) = store.parts(CIK)
    import fundamentals.store.facts as facts

    class FixedUUID:
        hex = existing.stem.split("-")[-1] + "0" * 24

    stamp = existing.stem.split("-")[1]
    monkeypatch.setattr(facts.uuid, "uuid4", lambda: FixedUUID)

    class FixedNow:
        @staticmethod
        def now(tz):
            return datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)

    monkeypatch.setattr(facts, "datetime", FixedNow)
    before = existing.read_bytes()
    with pytest.raises(AppendOnlyViolation):
        put(store, [row("Assets", date(2020, 12, 31), "200", "A-2", T0)])
    assert existing.read_bytes() == before


# ---- restatements and history ------------------------------------------------------


def test_restatement_flags_later_version_and_keeps_original(store, tmp_path):
    s, e = date(2020, 1, 1), date(2020, 12, 31)
    put(
        store,
        [
            row("Revenues", e, "1000", "K-2020", T0 + timedelta(days=60), start=s),
            row("Revenues", e, "1000", "Q-2021", T0 + timedelta(days=150), start=s),  # repeat
            row("Revenues", e, "950", "K-2021", T0 + timedelta(days=420), start=s),  # restated
        ],
    )
    pit = PointInTime(tmp_path)
    h = pit.history(CIK, "Revenues", e, s)
    assert h["accession"].to_pylist() == ["K-2020", "Q-2021", "K-2021"]
    assert h["value"].to_pylist() == [Decimal(1000), Decimal(1000), Decimal(950)]
    assert h["restated"].to_pylist() == [False, False, True]
    assert h["version"].to_pylist() == [1, 2, 3]
    assert pit.restatements(CIK)["accession"].to_pylist() == ["K-2021"]
    ((cik, multi, keys, versions, filings),) = pit.restatement_counts()
    assert (cik, multi, keys, versions, filings) == (CIK, 1, 1, 1, 1)
    # as_of before the restatement sees the original; after, the restated value.
    assert pit.as_of(CIK, date(2020, 12, 1))["value"].to_pylist() == [Decimal(1000)]
    assert pit.as_of(CIK, date(2021, 3, 1))["value"].to_pylist() == [Decimal(950)]
    assert pit.latest(CIK)["value"].to_pylist() == [Decimal(950)]


def test_history_separates_dimensions_and_instants(store, tmp_path):
    e = date(2020, 12, 31)
    put(
        store,
        [
            row("Assets", e, "10", "A-1", T0),
            row("Assets", e, "4", "A-1", T0, dims='{"SegmentAxis":"EuropeMember"}'),
        ],
    )
    pit = PointInTime(tmp_path)
    assert pit.history(CIK, "Assets", e).num_rows == 2
    assert pit.history(CIK, "Assets", e, dimensions=None)["value"].to_pylist() == [10]


def test_empty_store_queries(tmp_path):
    pit = PointInTime(tmp_path)
    assert pit.as_of(CIK, date(2020, 1, 1)).num_rows == 0
    assert pit.latest(CIK).num_rows == 0


# ---- the date-D rule (D11) -------------------------------------------------------------


def test_date_means_end_of_day_eastern_with_dst():
    # EST (UTC-5): end of 2024-01-15 ET = 2024-01-16 05:00Z
    assert cutoff(date(2024, 1, 15)) == (datetime(2024, 1, 16, 5, tzinfo=UTC), False)
    # EDT (UTC-4): end of 2024-07-15 ET = 2024-07-16 04:00Z
    assert cutoff(date(2024, 7, 15)) == (datetime(2024, 7, 16, 4, tzinfo=UTC), False)
    with pytest.raises(ValueError):
        cutoff(datetime(2024, 1, 1))


def test_filing_at_9pm_eastern_is_visible_that_day(store, tmp_path):
    late = datetime(2024, 1, 16, 2, 0, tzinfo=UTC)  # 21:00 EST on 2024-01-15
    put(store, [row("Assets", date(2023, 12, 31), "5", "A-1", late)])
    pit = PointInTime(tmp_path)
    assert pit.as_of(CIK, date(2024, 1, 15)).num_rows == 1
    assert pit.as_of(CIK, date(2024, 1, 14)).num_rows == 0
    assert pit.as_of(CIK, late).num_rows == 1  # aware datetime: inclusive
    assert pit.as_of(CIK, late - timedelta(microseconds=1)).num_rows == 0


# ---- the look-ahead property --------------------------------------------------------------


def brute_force_as_of(rows, at, inclusive):
    best = {}
    for r in rows:
        if r["filed_at"] < at or (inclusive and r["filed_at"] == at):
            k = (r["tag"], r["unit"], r["period_start"], r["period_end"], r["dimensions"])
            if k not in best or (r["filed_at"], r["accession"]) > (
                best[k]["filed_at"],
                best[k]["accession"],
            ):
                best[k] = r
    return {r["fact_id"] for r in best.values()}


def test_as_of_property_random_store(store, tmp_path):
    rnd = random.Random(20261120)
    rows, seen = [], set()
    for i in range(60):  # 60 filings
        filed = T0 + timedelta(hours=rnd.randrange(0, 24 * 365 * 4))
        accn = f"0000000042-{i:02d}-000001"
        for _ in range(rnd.randrange(5, 30)):
            end = date(2019 + rnd.randrange(0, 5), 12, 31)
            tag = rnd.choice(["Assets", "Revenues", "Liabilities", "Cash"])
            dims = rnd.choice([None, None, '{"SegmentAxis":"AMember"}'])
            r = row(tag, end, str(rnd.randrange(1, 50) * 1000), accn, filed, dims=dims)
            if r["fact_id"] not in seen:
                seen.add(r["fact_id"])
                rows.append(r)
    put(store, rows)
    pit = PointInTime(tmp_path)
    # 300 here for speed; `python -m fundamentals.store` runs >= 1,000 on the real store.
    for _ in range(300):
        if rnd.random() < 0.5:
            when = date(2019, 12, 1) + timedelta(days=rnd.randrange(0, 365 * 5))
        else:
            when = T0 + timedelta(seconds=rnd.randrange(-86400 * 30, 86400 * 365 * 5))
        at, inclusive = cutoff(when)
        got = pit.as_of(CIK, when)
        filed = got["filed_at"].to_pylist()
        assert all(f < at or (inclusive and f == at) for f in filed)
        assert set(got["fact_id"].to_pylist()) == brute_force_as_of(rows, at, inclusive)


# ---- rounding vs. real restatements ---------------------------------------------------------


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("1234567000", "1235000000", True),  # thousands -> millions
        ("1235000000", "1234567000", True),
        ("1234567000", "1236000000", False),  # off by more than rounding
        ("1000", "950", False),
        ("-1234567000", "-1235000000", True),
        ("5", "5", False),
        ("0.25", "0.3", False),
    ],
)
def test_is_rounding_change(old, new, expected):
    assert is_rounding_change(Decimal(old), Decimal(new)) is expected


# ---- predecessor/successor CIKs (README D7) ---------------------------------------------


def test_entity_ciks_follow_link_chains(tmp_path):
    from fundamentals.universe.links import COLUMNS, entity_ciks, load_links

    p = tmp_path / "links.csv"
    p.write_text(
        ",".join(COLUMNS) + "\n"
        "34088,2115436,2026-04-01,holding company reorganization,A-1,https://x\n"
        "2115436,3000000,2030-01-01,second reorganization,A-2,https://y\n"
    )
    links = load_links(p)
    chain = ["0000034088", "0002115436", "0003000000"]
    assert entity_ciks("2115436", links) == chain
    assert entity_ciks("34088", links) == chain
    assert entity_ciks("42", links) == ["0000000042"]


def test_as_of_entity_takes_latest_filing_across_ciks(store, tmp_path):
    succ = "0000000043"
    end = date(2025, 12, 31)
    put(store, [row("Assets", end, "100", "A-1", T0)])
    r = row("Assets", end, "110", "S-1", T0 + timedelta(days=400))
    r["cik"] = succ
    r["fact_id"] = fact_id(succ, "us-gaap", "Assets", "USD", None, end.isoformat(), None, "S-1")
    store.append(succ, to_table([r], datetime(2026, 1, 1, tzinfo=UTC)))
    pit = PointInTime(tmp_path)
    got = pit.as_of_entity([CIK, succ], date(2027, 6, 1))
    assert got["value"].to_pylist() == [Decimal(110)] and got["cik"].to_pylist() == [succ]
    early = pit.as_of_entity([CIK, succ], date(2020, 6, 1))
    assert early["cik"].to_pylist() == [CIK]
