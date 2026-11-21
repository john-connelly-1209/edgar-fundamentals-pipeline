"""Stage 6: standalone fiscal quarters, fiscal years and TTM from facts_canonical.

Fiscal years come from 10-K/10-KT filings (see `mapping.coverage.FISCAL_YEARS`).
Within a fiscal year [S, E], reported duration periods are classified by length
(52/53-week years give 84-98-day quarters; 12-12-12-16-week years give a
168-day H1 and a 252-day 9M):

    3M from S  -> Q1 (direct)          6M from S -> H1 (YTD)
    9M from S  -> 9M (YTD)             S..E      -> FY (direct)
    any ~3M period inside the year whose start follows the previous quarter's end
               -> that standalone quarter (direct)

Derivations for additive duration lines (money; IS and CF). Quarters are built
from the year-to-date values so that Q1 + Q2 + Q3 + Q4 = FY holds exactly by
construction (README Stage 6):

    Q2 = H1 - Q1          Q3 = 9M - H1          Q4 = FY - 9M
    TTM(q) = sum of the four consecutive standalone quarters ending at q

A reported standalone quarter is used only when a YTD input is missing (and a
missing Q4 falls back to FY - Q1 - Q2 - Q3). Where both exist and disagree
(rounding, recasts), the YTD-based value is kept and the case is counted.
Share counts and per-share values are not additive: they get reported values
only, never derived quarters or TTM.

Instant (BS) lines take the value at each quarter end directly; Q4 is the FY-end
value. Missing inputs leave the value missing; nothing is estimated.

Point in time: every input is a canonical row with versions (a new version each
time a filing changed the value). A derived value is recomputed at each moment
an input gets a new version, and a new derived version is emitted when the
result changes. Its `filed_at` is the latest `filed_at` of the input versions
used, so it is never visible before all its inputs were public.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from fundamentals.mapping.coverage import FISCAL_YEARS
from fundamentals.mapping.standard import Line
from fundamentals.store.tables import connect, table_path

# Day ranges (inclusive). 12-12-12-16-week years (COST) have a 168-day H1 and a
# 252-day 9M, so H1 and 9M start at 24 and 35 weeks. The ranges never overlap, and
# stub/transition periods seen in Tier 1 (137, 153, 206, 220, 224 days) stay out.
Q = (80, 100)
H1 = (160, 195)
M9 = (245, 285)

PERIODS = pa.schema(
    [
        ("cik", pa.string()),
        ("canonical_line", pa.string()),
        ("statement", pa.string()),
        ("fiscal_year_end", pa.date32()),
        ("fiscal_period", pa.string()),  # Q1..Q4, FY, TTM
        ("period_start", pa.date32()),  # null for instants
        ("period_end", pa.date32()),
        ("value", pa.decimal128(38, 6)),
        ("unit", pa.string()),
        ("derived", pa.bool_()),
        ("method", pa.string()),  # direct / H1-Q1 / 9M-H1 / FY-9M / sum4 / instant
        ("derivation_inputs", pa.list_(pa.string())),  # canonical fact_ids
        ("filed_at", pa.timestamp("us", tz="UTC")),
        ("accession", pa.string()),  # the filing whose version completed the value
        ("version", pa.int32()),
        ("is_latest", pa.bool_()),
    ]
)


@dataclass(frozen=True)
class Version:
    filed_at: object
    value: Decimal
    fact_id: str
    accession: str


def _days(a: date, b: date) -> int:
    return (b - a).days + 1  # inclusive length


def _in(n: int, rng: tuple[int, int]) -> bool:
    return rng[0] <= n <= rng[1]


def _combine(inputs: list[list[Version]], f) -> list[tuple[Version, list[Version]]]:
    """Versions of f(inputs) over time: [(result as Version, the input versions used)]."""
    if any(not v for v in inputs):
        return []
    events = sorted({v.filed_at for vs in inputs for v in vs})
    out, last = [], None
    for t in events:
        chosen = []
        for vs in inputs:
            known = [v for v in vs if v.filed_at <= t]
            if not known:
                break
            chosen.append(known[-1])
        else:
            value = f([v.value for v in chosen])
            if value != last:
                completing = max(chosen, key=lambda v: (v.filed_at, v.accession))
                out.append((Version(t, value, "", completing.accession), chosen))
                last = value
    return out


def derive(data_dir: str | Path, lines: dict[str, Line]) -> dict:
    con = connect(data_dir)
    fys = con.sql(FISCAL_YEARS + " order by cik, period_end").fetchall()
    # Arrow -> Python (DuckDB's own fetch of TIMESTAMPTZ would need pytz).
    canon = con.sql(
        "select cik, canonical_line, period_start, period_end, value, unit, fact_id, "
        "accession, filed_at, version from facts_canonical "
        "order by cik, canonical_line, period_end, period_start, version"
    ).to_arrow_table()
    canon = zip(*(canon[c].to_pylist() for c in canon.column_names), strict=True)
    # (cik, line) -> {(start, end): [Version...]}
    series: dict[tuple, dict[tuple, list[Version]]] = defaultdict(lambda: defaultdict(list))
    units: dict[tuple, str] = {}
    for cik, line, s, e, v, unit, fid, accn, filed, _ in canon:
        series[(cik, line)][(s, e)].append(Version(filed, v, fid, accn))
        units[(cik, line)] = unit
    fy_by_cik: dict[str, list[tuple[date, date]]] = defaultdict(list)
    for cik, s, e in fys:
        fy_by_cik[cik].append((s, e))

    rows: list[dict] = []
    stats: Counter = Counter()
    balance_dates = _balance_dates(series, fy_by_cik)

    def emit(cik, line, fy_end, fp, s, e, versions, derived, method):
        n = len(versions)
        for i, (res, used) in enumerate(versions, 1):
            rows.append(
                {
                    "cik": cik,
                    "canonical_line": line,
                    "statement": lines[line].statement,
                    "fiscal_year_end": fy_end,
                    "fiscal_period": fp,
                    "period_start": s,
                    "period_end": e,
                    "value": res.value,
                    "unit": units[(cik, line)],
                    "derived": derived,
                    "method": method,
                    "derivation_inputs": [u.fact_id for u in used],
                    "filed_at": res.filed_at,
                    "accession": res.accession,
                    "version": i,
                    "is_latest": i == n,
                }
            )

    def direct(vs: list[Version]):
        return [(v, [v]) for v in vs]

    for (cik, line), by_period in series.items():
        kind = lines[line].period
        for fs, fe in sorted(set(fy_by_cik.get(cik, []))):
            if kind == "instant":
                for fp, qe in sorted(balance_dates[(cik, fs)].items()):
                    vs = by_period.get((None, qe))
                    if vs:
                        emit(cik, line, fe, fp, None, qe, direct(vs), False, "instant")
                continue
            bounds = balance_dates[(cik, fs)]
            additive = lines[line].unit == "money"  # shares / EPS do not add up
            fy = by_period.get((fs, fe))
            if fy:
                emit(cik, line, fe, "FY", fs, fe, direct(fy), False, "direct")
            ytd = {1: by_period.get((fs, bounds["Q1"])) if "Q1" in bounds else None}
            for k in (2, 3):
                e = bounds.get(f"Q{k}")
                ytd[k] = by_period.get((fs, e)) if e else None
            ytd[4] = fy
            quarters: dict[int, tuple] = {}
            prev_end = None
            for k in (1, 2, 3, 4):
                qe = bounds.get(f"Q{k}")
                if qe is None:
                    prev_end = None
                    continue
                qs = fs if k == 1 else (prev_end + timedelta(days=1) if prev_end else None)
                prev_end = qe
                if qs is None:
                    continue
                reported = by_period.get((qs, qe)) if _in(_days(qs, qe), Q) else None
                if k == 1:
                    if reported:
                        quarters[1] = (qs, qe, direct(reported), False, "direct")
                    continue
                if additive and ytd[k] and ytd[k - 1]:
                    vs = _combine([ytd[k], ytd[k - 1]], lambda x: x[0] - x[1])
                    names = {1: "Q1", 2: "H1", 3: "9M", 4: "FY"}
                    quarters[k] = (qs, qe, vs, True, f"{names[k]}-{names[k - 1]}")
                    if reported and reported[-1].value != vs[-1][0].value:
                        stats["standalone_differs_from_ytd"] += 1
                elif reported:
                    quarters[k] = (qs, qe, direct(reported), False, "direct")
                elif additive and k == 4 and fy and all(j in quarters for j in (1, 2, 3)):
                    parts = [_as_versions(quarters[j][2]) for j in (1, 2, 3)]
                    vs = _combine([fy, *parts], lambda x: x[0] - x[1] - x[2] - x[3])
                    quarters[4] = (qs, qe, vs, True, "FY-Q1-Q2-Q3")
            for k, (qs, qe, vs, derived, method) in sorted(quarters.items()):
                if vs:
                    emit(cik, line, fe, f"Q{k}", qs, qe, _flatten(vs), derived, method)

    _add_ttm(rows)
    table = pa.Table.from_pylist(rows, schema=PERIODS)
    table = table.append_column("mixed_basis", _mixed_basis(con, table))
    stats["mixed_basis"] = sum(table["mixed_basis"].to_pylist())
    path = table_path(data_dir, "facts_periods")
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    tmp.replace(path)
    return {"rows": table.num_rows, "derived": sum(r["derived"] for r in rows), **stats}


def _mixed_basis(con, table: pa.Table) -> pa.Array:
    """README D21: a derived version is `mixed_basis` when one of its inputs is a
    restated canonical value (version > 1) and another input was filed before that
    restatement, so the result combines a recast figure with one that was not
    re-reported after the recast (e.g. GVA FY2020 Q4 v2 = recast FY - original 9M).
    A later filing that repeats an unchanged comparative does not create a new
    canonical version, so this is a warning, not proof of an inconsistency."""
    sel = table.select(["cik", "canonical_line", "derived", "derivation_inputs"])
    con.register("periods_in", sel.append_column("rid", pa.array(range(len(sel)), pa.int64())))
    flags = con.sql(
        """
        with p as (select * from periods_in),
        i as (
            select p.rid, max(k.filed_at) filter (where k.version > 1) restated_at,
                   min(k.filed_at) earliest
            from p, unnest(p.derivation_inputs) u(fid)
            join facts_canonical k on k.fact_id = u.fid and k.cik = p.cik
                 and k.canonical_line = p.canonical_line
            where p.derived group by p.rid
        )
        select p.rid, coalesce(i.restated_at > i.earliest, false) mixed
        from p left join i using (rid) order by p.rid
        """
    ).to_arrow_table()
    con.unregister("periods_in")
    return flags["mixed"]


def _as_versions(vs: list[tuple[Version, list[Version]]]) -> list[Version]:
    """A derived series as plain input versions (fact ids joined, flattened later)."""
    return [
        Version(r.filed_at, r.value, "+".join(u.fact_id for u in used), r.accession)
        for r, used in vs
    ]


def _flatten(vs):
    """Expand joined fact ids of nested inputs into one list of canonical fact ids."""
    return [
        (r, [Version(u.filed_at, u.value, x, u.accession) for u in used
             for x in u.fact_id.split("+")])
        for r, used in vs
    ]  # fmt: skip


def _balance_dates(series, cik_fys) -> dict[tuple, dict[str, date]]:
    """(cik, fiscal year start) -> balance-sheet date of Q1..Q4: the ends of the
    company's reported YTD durations (3M/6M/9M from the fiscal year start, any
    line) plus the FY end."""
    out: dict[tuple, dict[str, date]] = {}
    for cik, fys in cik_fys.items():
        for fs, fe in fys:
            out[(cik, fs)] = {"Q4": fe}
    for (cik, _line), periods in series.items():
        for s, e in periods:
            ends = out.get((cik, s))
            if s is None or ends is None or e >= ends["Q4"]:
                continue
            n = _days(s, e)
            for name, rng in (("Q1", Q), ("Q2", H1), ("Q3", M9)):
                if _in(n, rng):
                    ends.setdefault(name, e)
    return out


def _add_ttm(rows: list[dict]) -> None:
    """TTM for duration lines from four consecutive standalone quarters (any years)."""
    by_series: dict[tuple, dict[date, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if (
            r["fiscal_period"] in ("Q1", "Q2", "Q3", "Q4")
            and r["period_start"] is not None
            and r["unit"] == "USD"  # shares and per-share values are not additive
        ):
            by_series[(r["cik"], r["canonical_line"])][r["period_end"]].append(r)
    for by_end in by_series.values():
        ends = sorted(by_end)
        for i in range(3, len(ends)):
            window = [by_end[e] for e in ends[i - 3 : i + 1]]
            starts = [w[0]["period_start"] for w in window]
            # consecutive: each quarter starts the day after the previous one ends
            if any(starts[j] != ends[i - 3 + j - 1] + timedelta(days=1) for j in range(1, 4)):
                continue
            if not _in(_days(starts[0], ends[i]), (350, 380)):
                continue
            inputs = [
                [Version(v["filed_at"], v["value"], "+".join(v["derivation_inputs"]),
                         v["accession"]) for v in w]
                for w in window
            ]  # fmt: skip
            vs = _combine(inputs, sum)
            last = window[-1][0]
            for k, (res, used) in enumerate(vs, 1):
                rows.append(
                    {
                        **{x: last[x] for x in ("cik", "canonical_line", "statement", "unit")},
                        "fiscal_year_end": last["fiscal_year_end"],
                        "fiscal_period": "TTM",
                        "period_start": starts[0],
                        "period_end": ends[i],
                        "value": res.value,
                        "derived": True,
                        "method": "sum4",
                        "derivation_inputs": [x for u in used for x in u.fact_id.split("+")],
                        "filed_at": res.filed_at,
                        "accession": res.accession,
                        "version": k,
                        "is_latest": k == len(vs),
                    }
                )
