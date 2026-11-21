"""Point-in-time queries over facts_raw: as_of, latest, history, restatements.

A *fact key* is (cik, taxonomy, tag, unit, period_start, period_end, dimensions):
the same economic fact, whichever filing reported it. Each row of facts_raw is
one *version* of a key, reported by one filing (`accession`) and public from
`filed_at` (EDGAR acceptance time, UTC).

Versions of a key are ordered by (filed_at, accession). A version is
**restated** when its value differs from the previous version's value. The
flag is computed by these queries, never written back: facts_raw is
append-only, so both the original and the restated row stay in the store.

Date semantics (README D11): a plain date D means "end of day D in US Eastern
time", i.e. facts with `filed_at` before midnight America/New_York starting
D + 1. A timezone-aware datetime is used as an inclusive cutoff as is.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from fundamentals.store.facts import FactStore
from fundamentals.store.schemas import FACTS_RAW

EASTERN = ZoneInfo("America/New_York")
KEY = ("cik", "taxonomy", "tag", "unit", "period_start", "period_end", "dimensions")
_KEY = ", ".join(KEY)
_ORDER = "filed_at, accession"


class LookAheadError(AssertionError):
    """A point-in-time query returned a fact filed after its cutoff."""


def cutoff(when: date | datetime) -> tuple[datetime, bool]:
    """(cutoff instant in UTC, inclusive?) for an as_of argument."""
    if isinstance(when, datetime):
        if when.tzinfo is None:
            raise ValueError("as_of datetime must be timezone-aware (filed_at is UTC)")
        return when.astimezone(UTC), True
    nxt = datetime.combine(when + timedelta(days=1), time(0), tzinfo=EASTERN)
    return nxt.astimezone(UTC), False


class PointInTime:
    """Read-only point-in-time views of a FactStore."""

    def __init__(self, data_dir: str | Path) -> None:
        self.store = FactStore(data_dir)
        self.con = duckdb.connect()
        self._loaded: dict[str, tuple] = {}  # view name -> part files it was built from

    def _source(self, cik: str | None) -> str:
        """A DuckDB view of one company's rows (or all rows), rebuilt when parts change."""
        name = f"f_{cik}" if cik else "f_all"
        parts = tuple(self.store.parts(cik))
        if self._loaded.get(name) != parts:
            if parts:
                self.con.register(name, pq.read_table(list(parts), schema=FACTS_RAW))
            else:
                self.con.register(name, FACTS_RAW.empty_table())
            self._loaded[name] = parts
        return name

    def _query(self, sql: str, params: list | None = None) -> pa.Table:
        return self.con.sql(sql, params=params or None).to_arrow_table()

    @staticmethod
    def _versions(src: str, where: str = "true") -> str:
        """Every row of `src` passing `where`, with version number and restatement flag.

        The window only looks backwards (lag over earlier filings), so filtering by
        a cutoff *before* the window keeps later filings from leaking in.
        """
        return f"""
            select *,
                   row_number() over w as version,
                   lag(value) over w as prior_value,
                   lag(accession) over w as prior_accession,
                   coalesce(lag(value) over w != value, false) as restated
            from {src}
            where {where}
            window w as (partition by {_KEY} order by {_ORDER})
        """

    def as_of(self, cik: str, when: date | datetime) -> pa.Table:
        """The latest version of every fact key filed at or before `when`."""
        at, inclusive = cutoff(when)
        op = "<=" if inclusive else "<"
        sql = f"""
            select * from ({self._versions(self._source(cik), f"filed_at {op} ?")})
            qualify row_number() over (partition by {_KEY} order by filed_at desc,
                                       accession desc) = 1
            order by taxonomy, tag, period_end, period_start, unit, dimensions
        """
        out = self._query(sql, [at])
        if out.num_rows:
            latest = max(out["filed_at"].to_pylist())
            if latest > at or (latest == at and not inclusive):
                raise LookAheadError(f"{cik} as_of {when}: returned a fact filed {latest}")
        return out

    def as_of_entity(self, ciks: list[str], when: date | datetime) -> pa.Table:
        """`as_of` across an entity's CIKs (README D7: predecessor/successor links).

        A fact key reported under several CIKs (a successor's comparatives repeat
        the predecessor's periods) takes the latest filing across all of them; the
        `cik` column says which registrant filed the row returned.
        """
        parts = [self.as_of(c, when) for c in ciks]
        if not parts:
            return self.as_of("__none__", when)
        self.con.register("entity_rows", pa.concat_tables(parts))
        key = ", ".join(k for k in KEY if k != "cik")
        return self._query(
            f"""
            select * from entity_rows
            qualify row_number() over (partition by {key} order by filed_at desc,
                                       accession desc) = 1
            order by taxonomy, tag, period_end, period_start, unit, dimensions
            """
        )

    def latest(self, cik: str) -> pa.Table:
        """Current best values: the latest version of every fact key."""
        sql = f"""
            select * from ({self._versions(self._source(cik))})
            qualify row_number() over (partition by {_KEY} order by filed_at desc,
                                       accession desc) = 1
            order by taxonomy, tag, period_end, period_start, unit, dimensions
        """
        return self._query(sql)

    def history(
        self,
        cik: str,
        tag: str,
        period_end: date,
        period_start: date | None = None,
        *,
        taxonomy: str | None = None,
        unit: str | None = None,
        dimensions: str | None | type[...] = ...,
    ) -> pa.Table:
        """All versions of one tag for one period, oldest filing first.

        `period_start=None` means an instant fact. `dimensions=...` (default) returns
        every dimensional variant; pass None for the non-dimensional fact only, or a
        canonical JSON string for one member combination.
        """
        where = ["tag = ?", "period_end = ?"]
        params: list = [tag, period_end]
        if period_start is None:
            where.append("period_start is null")
        else:
            where.append("period_start = ?")
            params.append(period_start)
        if taxonomy is not None:
            where.append("taxonomy = ?")
            params.append(taxonomy)
        if unit is not None:
            where.append("unit = ?")
            params.append(unit)
        if dimensions is None:
            where.append("dimensions is null")
        elif dimensions is not ...:
            where.append("dimensions = ?")
            params.append(dimensions)
        sql = f"""
            select * from ({self._versions(self._source(cik), " and ".join(where))})
            order by {_KEY}, version
        """
        return self._query(sql, params)

    def restatements(self, cik: str | None = None) -> pa.Table:
        """Every restated version (value differs from the previous filing's)."""
        sql = f"""
            select * from ({self._versions(self._source(cik))}) where restated
            order by {_KEY}, version
        """
        return self._query(sql)

    def restatement_counts(self) -> list[tuple]:
        """Per company: (cik, fact keys with >= 2 versions, keys with a restatement,
        restated versions, filings containing a restatement)."""
        sql = f"""
            with v as ({self._versions(self._source(None))}),
            k as (select {_KEY}, count(*) n, sum(restated::int) r from v group by all),
            a as (select cik, count(*) filter (where n >= 2) multi_version_keys,
                         count(*) filter (where r > 0) restated_keys,
                         coalesce(sum(r), 0)::bigint restated_versions
                  from k group by cik),
            f as (select cik, count(distinct accession) restating_filings
                  from v where restated group by cik)
            select a.*, coalesce(f.restating_filings, 0)
            from a left join f using (cik) order by cik
        """
        return self.con.sql(sql).fetchall()


def is_rounding_change(old, new) -> bool:
    """True when two versions differ only by presentation rounding.

    E.g. 1,234,567,000 (reported in thousands) vs 1,235,000,000 (in millions): the
    less precise value equals the more precise one rounded to its precision.
    Precision is inferred from trailing zeros, since facts_raw doesn't keep the
    filer's `decimals` attribute.
    """
    if old == new:
        return False

    def zeros(v) -> int:
        v, n = abs(v), 0
        if v == 0 or v != v.to_integral_value():
            return 0
        while v % 10 == 0:
            v, n = v / 10, n + 1
        return n

    coarse, fine = (old, new) if zeros(old) >= zeros(new) else (new, old)
    q = zeros(coarse)
    # Small numbers are ambiguous (1,000 vs 950 could be a real change), so a
    # rounding change must also be tiny relative to the value.
    if q == 0 or abs(coarse - fine) > abs(coarse) / 200:
        return False
    step = 10**q
    rounded = (abs(fine) / step).quantize(1, rounding="ROUND_HALF_UP") * step
    return rounded == abs(coarse) and (fine >= 0) == (coarse >= 0)
