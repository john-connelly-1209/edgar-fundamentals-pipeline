"""Deterministic us-gaap -> canonical mapping (Stage 5). No LLM.

Reads `config/canonical_template.yaml` and `config/standard_mappings.yaml`,
maps non-dimensional facts_raw rows to canonical lines and writes:

- `facts_canonical.parquet`: one row per *version* of (cik, line, period). For
  each filing, the highest-ranked candidate tag the filing reports for that
  period gives the filing's value. Across filings (ordered by filed_at), a new
  version starts whenever the value changes; repeats of the same value by later
  filings are not new versions. `filed_at` is the first filing that reported
  that version's value, so a point-in-time query on canonical rows never sees
  a value before it was public.
- `mapping_conflicts.parquet`: every (filing, line, period) where a lower-ranked
  candidate tag carried a different value from the chosen one. The canonical
  row is also marked `conflict = true`. Nothing is silently chosen.
- `tag_mappings.parquet`: one row per (tag, line) decision, source `standard`.

facts_canonical is derived data, rebuilt deterministically from facts_raw on
every run (facts_raw remains the append-only record).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from fundamentals.store.tables import connect, table_path

UNITS = {"money": "USD", "per_share": "USD/shares", "shares": "shares"}
STATEMENTS = {"IS", "BS", "CF"}
SIGNS = {"positive", "expense_positive", "outflow_positive", "signed"}


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class Line:
    name: str
    statement: str
    period: str  # duration / instant
    unit: str  # money / per_share / shares
    sign: str
    parent: str | None
    rollup: str  # plus / minus
    required: bool
    complete: bool = False  # children are all of this parent's components (Stage 7)


@dataclass(frozen=True)
class Candidate:
    line: str
    taxonomy: str
    tag: str
    rank: int

    @property
    def mapping_id(self) -> str:
        key = f"standard\x1f{self.line}\x1f{self.taxonomy}\x1f{self.tag}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]


def load_template(path: str | Path = "config/canonical_template.yaml") -> dict[str, Line]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["lines"]
    lines = {}
    for name, d in raw.items():
        line = Line(
            name=name,
            statement=d["statement"],
            period=d["period"],
            unit=d["unit"],
            sign=d["sign"],
            parent=d.get("parent"),
            rollup=d.get("rollup", "plus"),
            required=bool(d["required"]),
            complete=bool(d.get("complete", False)),
        )
        if not name.startswith(f"{line.statement}."):
            raise TemplateError(f"{name}: prefix does not match statement {line.statement}")
        if line.statement not in STATEMENTS or line.period not in ("duration", "instant"):
            raise TemplateError(f"{name}: bad statement/period")
        if line.unit not in UNITS or line.sign not in SIGNS or line.rollup not in ("plus", "minus"):
            raise TemplateError(f"{name}: bad unit/sign/rollup")
        lines[name] = line
    for line in lines.values():
        if line.parent and line.parent not in lines:
            raise TemplateError(f"{line.name}: unknown parent {line.parent}")
        if line.parent and lines[line.parent].period != line.period:
            raise TemplateError(f"{line.name}: parent {line.parent} has a different period type")
    return lines


def load_mappings(
    lines: dict[str, Line], path: str | Path = "config/standard_mappings.yaml"
) -> list[Candidate]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["mappings"]
    out = []
    for line, tags in raw.items():
        if line not in lines:
            raise TemplateError(f"mapping for unknown line {line}")
        if len(set(tags)) != len(tags):
            raise TemplateError(f"{line}: a candidate tag is listed twice")
        for rank, t in enumerate(tags, 1):
            taxonomy, tag = t.split(":", 1) if ":" in t else ("us-gaap", t)
            out.append(Candidate(line, taxonomy, tag, rank))
    return out


CANDIDATES = pa.schema(
    [
        ("line", pa.string()),
        ("taxonomy", pa.string()),
        ("tag", pa.string()),
        ("rank", pa.int32()),
        ("unit", pa.string()),
        ("period_type", pa.string()),
        ("statement", pa.string()),
        ("mapping_id", pa.string()),
    ]
)


def candidates_table(lines: dict[str, Line], cands: list[Candidate]) -> pa.Table:
    return pa.Table.from_pylist(
        [
            {
                "line": c.line,
                "taxonomy": c.taxonomy,
                "tag": c.tag,
                "rank": c.rank,
                "unit": UNITS[lines[c.line].unit],
                "period_type": lines[c.line].period,
                "statement": lines[c.line].statement,
                "mapping_id": c.mapping_id,
            }
            for c in cands
        ],
        schema=CANDIDATES,
    )


# Per (cik, line, filing, period): the candidates the filing reported, ranked.
_PER_FILING = """
    select f.cik, c.line, c.statement, f.period_start, f.period_end, f.period_type,
           f.value, f.unit, f.taxonomy, f.tag, c.rank, c.mapping_id, f.fact_id,
           f.accession, f.form, f.filed_at, f.filed_date,
           row_number() over (partition by f.cik, c.line, f.accession, f.period_start,
                              f.period_end order by c.rank) as pick
    from facts_raw f
    join cand c on f.taxonomy = c.taxonomy and f.tag = c.tag and f.unit = c.unit
               and f.period_type = c.period_type
    where f.dimensions is null
"""


def build(data_dir: str | Path, lines: dict[str, Line], cands: list[Candidate]) -> dict:
    """Build facts_canonical / mapping_conflicts / tag_mappings. Returns counts."""
    con = connect(data_dir)
    con.register("cand", candidates_table(lines, cands))
    con.execute(f"create temp table ranked as {_PER_FILING}")
    con.execute(
        """
        create temp table conflicts as
        select w.cik, w.line, w.accession, w.form, w.filed_at, w.period_start, w.period_end,
               w.tag chosen_tag, w.value chosen_value, l.tag other_tag, l.value other_value,
               l.rank other_rank
        from ranked w join ranked l
          on w.cik = l.cik and w.line = l.line and w.accession = l.accession
         and w.period_start is not distinct from l.period_start
         and w.period_end = l.period_end
        where w.pick = 1 and l.pick > 1 and l.value != w.value
        """
    )
    con.execute(
        """
        create temp table chosen as
        select r.*, exists (select 1 from conflicts x where x.cik = r.cik and x.line = r.line
                            and x.accession = r.accession
                            and x.period_start is not distinct from r.period_start
                            and x.period_end = r.period_end) as conflict
        from ranked r where pick = 1
        """
    )
    # Versions: a new version whenever the value differs from the previous filing's.
    con.execute(
        """
        create temp table canon as
        with o as (
            select *, lag(value) over w as prev from chosen
            window w as (partition by cik, line, period_start, period_end
                         order by filed_at, accession)
        ), changes as (
            select *, sum(case when prev is null or prev != value then 1 else 0 end)
                       over (partition by cik, line, period_start, period_end
                             order by filed_at, accession rows unbounded preceding) version
            from o
        ), firsts as (
            -- the first filing of each version carries its provenance; any later filing
            -- repeating the value with a conflict keeps the flag on the version
            select *, bool_or(conflict) over (partition by cik, line, period_start,
                                              period_end, version) any_conflict,
                   row_number() over (partition by cik, line, period_start, period_end,
                                      version order by filed_at, accession) k
            from changes
        )
        select cik, line canonical_line, statement, period_start, period_end, period_type,
               value, unit, taxonomy, tag, fact_id, accession, form, filed_at, filed_date,
               'standard' mapping_source, mapping_id, version::int version,
               version = max(version) over (partition by cik, line, period_start, period_end)
                   is_latest,
               false derived, []::varchar[] derivation_inputs, any_conflict conflict
        from firsts where k = 1
        order by cik, canonical_line, period_end, period_start, version
        """
    )
    for name, sql in [
        ("facts_canonical", "select * from canon"),
        ("mapping_conflicts", "select * from conflicts order by all"),
    ]:
        path = table_path(data_dir, name)
        tmp = path.with_suffix(".parquet.tmp")
        con.execute(f"copy ({sql}) to '{tmp.as_posix()}' (format parquet)")
        tmp.replace(path)
    decided = datetime.now(UTC)
    tm = pa.Table.from_pylist(
        [
            {
                "mapping_id": c.mapping_id,
                "taxonomy": c.taxonomy,
                "tag": c.tag,
                "cik": None,
                "canonical_line": c.line,
                "source": "standard",
                "confidence": 1.0,
                "rationale": f"config/standard_mappings.yaml rank {c.rank}",
                "decided_at": decided,
                "reviewed_by": None,
            }
            for c in cands
        ],
        schema=pa.schema(
            [
                ("mapping_id", pa.string()),
                ("taxonomy", pa.string()),
                ("tag", pa.string()),
                ("cik", pa.string()),
                ("canonical_line", pa.string()),
                ("source", pa.string()),
                ("confidence", pa.float64()),
                ("rationale", pa.string()),
                ("decided_at", pa.timestamp("us", tz="UTC")),
                ("reviewed_by", pa.string()),
            ]
        ),
    )
    path = table_path(data_dir, "tag_mappings")
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(tm, tmp)
    tmp.replace(path)
    (n_canon,) = con.execute("select count(*) from canon").fetchone()
    (n_conf,) = con.execute("select count(*) from conflicts").fetchone()
    (n_chosen,) = con.execute("select count(*) from chosen").fetchone()
    return {"canonical_rows": n_canon, "conflicts": n_conf, "filing_picks": n_chosen}
