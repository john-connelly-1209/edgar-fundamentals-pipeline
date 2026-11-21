"""Stage 7: the deterministic identity validator.

Runs accounting identities on every company-period of facts_periods (latest
values; fiscal periods Q1-Q4 and FY) and writes:

- `validation_results.parquet`: one row per (company-period, check) evaluated.
- `exceptions.parquet`: one row per failure, status `open`. Exception ids are
  deterministic, so re-running keeps an existing exception (and any status a
  reviewer set) instead of duplicating it.

Checks (README Stage 7):
  1. bs_balance          total assets = total liabilities + total equity (incl. NCI);
                         without a total-liabilities line: assets = total L&E
  2. net_income_is_cf    net income at the top of the CF = IS net income, either
                         incl. NCI (ProfitLoss) or attributable to the parent
                         (+ NCI), whichever the filer presents
  3. cash_rollforward    beginning cash + net change (+ FX) = ending cash (CF)
     cash_cf_bs          CF ending cash = BS cash; a higher CF figure passes with a
                         note (restricted cash is included on the CF since ASU 2016-18)
  4. quarterly_sum       Q1 + Q2 + Q3 + Q4 = FY for every additive IS/CF line
  5. subtotal:<line>     parent = sum of children, for parents whose children are
                         complete in the template (equity, L&E, net change in cash)
  6. gross_profit        gross profit = revenue - COGS where all three are present

Tolerance: the rounding the filing presents. facts_raw keeps exact values but not
the filer's `decimals`, so the unit is inferred from trailing zeros: the finest
unit (largest power of ten dividing every operand, at most 10^6) times
`tolerance_units` (default 1). A check with a missing operand is not evaluated.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from fundamentals.mapping.standard import Line
from fundamentals.store.tables import connect, table_path

RESULTS = pa.schema(
    [
        ("run_id", pa.string()),
        ("cik", pa.string()),
        ("fiscal_year_end", pa.date32()),
        ("fiscal_period", pa.string()),
        ("period_start", pa.date32()),
        ("period_end", pa.date32()),
        ("check_name", pa.string()),
        ("expected", pa.decimal128(38, 6)),
        ("actual", pa.decimal128(38, 6)),
        ("diff", pa.decimal128(38, 6)),
        ("tolerance", pa.decimal128(38, 6)),
        ("pass", pa.bool_()),
        ("note", pa.string()),
        ("accession", pa.string()),  # filing that completed the latest operand
        ("operand_filings", pa.int32()),  # distinct filings the operands come from
        ("as_of", pa.timestamp("us", tz="UTC")),  # when every operand was public
        # README D21 warning: an operand is a derived value combining a restated input
        # with one filed before the restatement (facts_periods.mixed_basis)
        ("mixed_basis_operand", pa.bool_()),
    ]
)

EXCEPTIONS = pa.schema(
    [
        ("exception_id", pa.string()),
        ("cik", pa.string()),
        ("accession", pa.string()),
        ("check_name", pa.string()),
        ("fiscal_year_end", pa.date32()),
        ("fiscal_period", pa.string()),
        ("period_end", pa.date32()),
        ("status", pa.string()),  # open / auto_resolved / needs_review / resolved
        ("proposed_fix", pa.string()),
        ("evidence", pa.string()),
        ("resolver", pa.string()),
        ("created_at", pa.timestamp("us", tz="UTC")),
        ("resolved_at", pa.timestamp("us", tz="UTC")),
    ]
)


@dataclass(frozen=True)
class V:
    value: Decimal
    filed_at: datetime
    accession: str
    mixed_basis: bool = False


TEMP_INSIDE = "temporary (mezzanine) equity already within the tagged totals"


def unit_of(values: list[Decimal]) -> Decimal:
    """Finest presentation unit shared by the operands (1, 10, ..., 10^6)."""
    k = 6
    for v in values:
        if v == 0:
            continue
        if v != v.to_integral_value():
            return Decimal(1)
        j = 0
        x = abs(v)
        while j < k and x % 10 == 0:
            x /= 10
            j += 1
        k = min(k, j)
    return Decimal(10) ** k


class Validator:
    def __init__(self, lines: dict[str, Line], tolerance_units: Decimal = Decimal(1)):
        self.lines = lines
        self.tol_units = tolerance_units
        self.additive = [
            n
            for n, x in lines.items()
            if x.statement in ("IS", "CF") and x.period == "duration" and x.unit == "money"
        ]
        self.rollups = {
            n: [(c, -1 if y.rollup == "minus" else 1) for c, y in lines.items() if y.parent == n]
            for n, x in lines.items()
            if x.complete
        }

    def compare(self, out, ctx, name, expected, actual_parts, note=None, alt=None,
                alt_notes=None):  # fmt: skip
        """Append one result. `actual_parts` are (sign, V); `alt` = other acceptable
        actual_parts lists (the first that matches wins); `alt_notes[i]` replaces
        `note` when alternative i is the one that matched."""
        options = [actual_parts] + (alt or [])
        notes = [note] + list(alt_notes or [None] * len(alt or []))
        best = None
        for i, parts in enumerate(options):
            if expected is None or any(p is None for _, p in parts):
                continue
            actual = sum((s * p.value for s, p in parts), Decimal(0))
            used = [expected, *(p for _, p in parts)]
            tol = unit_of([u.value for u in used]) * self.tol_units
            diff = actual - expected.value
            cand = (abs(diff) <= tol, actual, diff, tol, used, notes[i] if i else note)
            if best is None or (cand[0] and not best[0]):
                best = cand
            if cand[0]:
                break
        if best is None:
            return  # an operand is missing: not evaluated
        passed, actual, diff, tol, used, note = best
        last = max(used, key=lambda u: (u.filed_at, u.accession))
        out.append(
            {
                **ctx,
                "check_name": name,
                "expected": expected.value,
                "actual": actual,
                "diff": diff,
                "tolerance": tol,
                "pass": passed,
                "note": note,
                "accession": last.accession,
                "operand_filings": len({u.accession for u in used}),
                "as_of": last.filed_at,
                "mixed_basis_operand": any(u.mixed_basis for u in used),
            }
        )

    def check_period(self, ctx, d, inst, inst_prev, quarters):
        """d: duration values {line: V}; inst: instants at period end; inst_prev: at the
        day before period start; quarters: {line: [V, V, V, V]} for FY periods."""
        out: list[dict] = []
        g = d.get
        bs = ctx["fiscal_period"] != "Q4"  # Q4's balance sheet is the FY one
        if bs and inst:
            eq = inst.get("BS.equity_total")
            # mezzanine equity sits between liabilities and equity; absent = none (D24)
            temp = [(1, inst["BS.temporary_equity"])] if inst.get("BS.temporary_equity") else []
            eq_alt = [(1, inst.get("BS.total_liabilities")), (1, inst.get("BS.equity_parent"))]
            if inst.get("BS.nci"):
                eq_alt.append((1, inst["BS.nci"]))
            if inst.get("BS.total_liabilities"):
                # Some filers' tagged totals already contain the mezzanine amount
                # (GE, CVX): accept the balance with it counted exactly once.
                alt = [eq_alt + temp]
                alt_notes = ["incl. temporary (mezzanine) equity" if temp else None]
                if temp:
                    alt += [[(1, inst.get("BS.total_liabilities")), (1, eq)], eq_alt]
                    alt_notes += [TEMP_INSIDE] * 2
                self.compare(
                    out, ctx, "bs_balance", inst.get("BS.total_assets"),
                    [(1, inst.get("BS.total_liabilities")), (1, eq), *temp],
                    note="incl. temporary (mezzanine) equity" if temp else None,
                    alt=alt, alt_notes=alt_notes,
                )  # fmt: skip
            else:
                self.compare(
                    out, ctx, "bs_balance", inst.get("BS.total_assets"),
                    [(1, inst.get("BS.total_liabilities_and_equity"))],
                    note="no total liabilities line: assets vs total L&E",
                )  # fmt: skip
            for parent, children in self.rollups.items():
                if self.lines[parent].statement != "BS":
                    continue
                parts = [(s, inst.get(c)) for c, s in children]
                present = [(s, p) for s, p in parts if p is not None]
                # an absent NCI line means zero NCI; require the other children
                if parent == "BS.equity_total":
                    parts = present if inst.get("BS.equity_parent") else parts
                if parent == "BS.total_liabilities_and_equity":
                    # an absent temporary-equity line means none (D24)
                    parts = [(s, p) for (c, s), (_, p) in zip(children, parts, strict=True)
                             if c != "BS.temporary_equity" or p is not None]  # fmt: skip
                    if eq is None:
                        parts = [
                            (1, inst.get("BS.total_liabilities")),
                            (1, inst.get("BS.equity_parent")),
                            *temp,
                        ]
                        if inst.get("BS.nci"):
                            parts.append((1, inst["BS.nci"]))
                alt, alt_notes = [], []
                if parent == "BS.total_liabilities_and_equity" and temp:
                    alt = [[x for x in parts if x not in temp]]
                    alt_notes = [TEMP_INSIDE]
                self.compare(out, ctx, f"subtotal:{parent}", inst.get(parent), parts,
                             alt=alt, alt_notes=alt_notes)  # fmt: skip
            if inst.get("CF.cash_end") and inst.get("BS.cash"):
                cf, b = inst["CF.cash_end"], inst["BS.cash"]
                self.compare(out, ctx, "cash_cf_bs", b, [(1, cf)])
                r = out[-1]
                if not r["pass"] and cf.value > b.value:
                    # Since ASU 2016-18 the CF total includes restricted cash.
                    r["pass"] = True
                    r["note"] = "CF ending cash exceeds BS cash: restricted cash on the CF"
        # 2. net income IS vs CF
        if g("CF.net_income"):
            opts = [[(1, g("IS.net_income_incl_nci"))], [(1, g("IS.net_income"))]]
            if g("IS.net_income_nci"):
                opts.append([(1, g("IS.net_income")), (1, g("IS.net_income_nci"))])
            self.compare(out, ctx, "net_income_is_cf", g("CF.net_income"), opts[0], alt=opts[1:])
        # 3. cash roll-forward
        if g("CF.net_change_cash") and inst.get("CF.cash_end") and inst_prev.get("CF.cash_end"):
            parts = [(1, inst_prev["CF.cash_end"]), (1, g("CF.net_change_cash"))]
            alt = [parts + [(1, g("CF.fx_effect"))]] if g("CF.fx_effect") else []
            self.compare(out, ctx, "cash_rollforward", inst["CF.cash_end"], parts, alt=alt)
        # 5. duration subtotals (net change in cash; gross profit is check 6)
        if g("CF.net_change_cash"):
            parts = [(1, g("CF.cfo")), (1, g("CF.cfi")), (1, g("CF.cff"))]
            alt = [parts + [(1, g("CF.fx_effect"))]] if g("CF.fx_effect") else []
            self.compare(out, ctx, "subtotal:CF.net_change_cash", g("CF.net_change_cash"),
                         parts, alt=alt)  # fmt: skip
        # 6. gross profit
        if g("IS.gross_profit"):
            self.compare(out, ctx, "gross_profit", g("IS.gross_profit"),
                         [(1, g("IS.revenue")), (-1, g("IS.cogs"))])  # fmt: skip
        # 4. quarterly sum
        for line, qs in quarters.items():
            if len(qs) == 4 and g(line):
                self.compare(out, ctx, f"quarterly_sum:{line}", g(line), [(1, q) for q in qs])
        return out


def exception_id(r: dict) -> str:
    key = "\x1f".join(
        str(r[k]) for k in ("cik", "fiscal_year_end", "fiscal_period", "check_name", "accession")
    )
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def run(data_dir: str | Path, lines: dict[str, Line], tolerance_units=Decimal(1)) -> dict:
    con = connect(data_dir)
    t = con.sql(
        "select cik, canonical_line, fiscal_year_end, fiscal_period, period_start, period_end, "
        "value, accession, filed_at, mixed_basis from facts_periods "
        "where is_latest and fiscal_period != 'TTM'"
    ).to_arrow_table()
    cols = [t[c].to_pylist() for c in t.column_names]
    periods: dict[tuple, dict] = defaultdict(lambda: {"d": {}, "start": None, "end": None})
    instants: dict[tuple, dict] = defaultdict(dict)  # (cik, date) -> {line: V}
    for cik, line, fye, fp, s, e, v, accn, filed, mixed in zip(*cols, strict=True):
        val = V(v, filed, accn, bool(mixed))
        if s is None:
            instants[(cik, e)][line] = val
            if fp == "Q4":
                periods[(cik, fye, "FY")]  # ensure FY periods exist for BS
                periods[(cik, fye, "FY")]["end"] = e
            periods[(cik, fye, fp)]["end"] = periods[(cik, fye, fp)]["end"] or e
            continue
        p = periods[(cik, fye, fp)]
        p["d"][line] = val
        p["start"], p["end"] = s, e
    # Cash at the day before each period starts (any instant on that date).
    v = Validator(lines, tolerance_units)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results: list[dict] = []
    for (cik, fye, fp), p in sorted(periods.items()):
        end = p["end"]
        start = p["start"]
        if end is None:
            continue
        inst = instants.get((cik, end), {})
        inst_prev = instants.get((cik, start - timedelta(days=1)), {}) if start else {}
        quarters = {}
        if fp == "FY":
            for line in v.additive:
                qs = [
                    periods.get((cik, fye, f"Q{k}"), {"d": {}})["d"].get(line) for k in range(1, 5)
                ]
                if all(qs):
                    quarters[line] = qs
        ctx = {"run_id": run_id, "cik": cik, "fiscal_year_end": fye, "fiscal_period": fp,
               "period_start": start, "period_end": end}  # fmt: skip
        results += v.check_period(ctx, p["d"], inst, inst_prev, quarters)
    table = pa.Table.from_pylist(results, schema=RESULTS)
    _write(data_dir, "validation_results", table)
    n_exc = _update_exceptions(data_dir, [r for r in results if not r["pass"]])
    return {
        "run_id": run_id,
        "results": len(results),
        "failures": n_exc[0],
        "new_exceptions": n_exc[1],
    }


def _write(data_dir, name, table: pa.Table) -> None:
    path = table_path(data_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    tmp.replace(path)


def _update_exceptions(data_dir, failures: list[dict]) -> tuple[int, int]:
    path = table_path(data_dir, "exceptions")
    existing = pq.read_table(path).to_pylist() if path.exists() else []
    known = {e["exception_id"] for e in existing}
    now = datetime.now(UTC)
    new = []
    for r in failures:
        eid = exception_id(r)
        if eid in known:
            continue
        known.add(eid)
        new.append(
            {
                "exception_id": eid,
                "cik": r["cik"],
                "accession": r["accession"],
                "check_name": r["check_name"],
                "fiscal_year_end": r["fiscal_year_end"],
                "fiscal_period": r["fiscal_period"],
                "period_end": r["period_end"],
                "status": "open",
                "proposed_fix": None,
                "evidence": f"expected {r['expected']} actual {r['actual']} diff {r['diff']} "
                f"tolerance {r['tolerance']}; operands from {r['operand_filings']} filing(s)"
                + (
                    "; WARNING: a derived operand is mixed-basis (README D21)"
                    if r["mixed_basis_operand"]
                    else ""
                ),  # fmt: skip
                "resolver": None,
                "created_at": now,
                "resolved_at": None,
            }
        )
    _write(data_dir, "exceptions", pa.Table.from_pylist(existing + new, schema=EXCEPTIONS))
    return len(failures), len(new)
