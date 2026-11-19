"""facts_raw: the append-only point-in-time fact store.

Layout: `<data_dir>/tables/facts_raw/cik_<cik>/part-<timestamp>-<id>.parquet`.
New batches are written as new part files; existing files are never rewritten.
Rows whose fact_id is already stored are skipped, so re-ingesting the same
source inserts zero rows. (Stage 4 adds the guards that make modification and
deletion impossible through the store API, plus restatement flags.)
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from fundamentals.store.schemas import FACTS_RAW


class FactIdCollision(RuntimeError):
    """The same fact_id arrived with a different value: identity key is broken."""


class FactStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "tables" / "facts_raw"

    def _dir(self, cik: str) -> Path:
        return self.root / f"cik_{cik}"

    def parts(self, cik: str | None = None) -> list[Path]:
        base = self._dir(cik) if cik else self.root
        return sorted(base.glob("part-*.parquet" if cik else "cik_*/part-*.parquet"))

    def read(self, cik: str | None = None, columns: list[str] | None = None) -> pa.Table:
        parts = self.parts(cik)
        if not parts:
            return FACTS_RAW.empty_table().select(columns) if columns else FACTS_RAW.empty_table()
        return pa.concat_tables(pq.read_table(p, columns=columns, schema=FACTS_RAW) for p in parts)

    def existing(self, cik: str) -> dict[str, object]:
        """fact_id -> value for everything already stored for this company."""
        t = self.read(cik, ["fact_id", "value"])
        return dict(zip(t["fact_id"].to_pylist(), t["value"].to_pylist(), strict=True))

    def append(self, cik: str, rows: pa.Table) -> int:
        """Append rows not already stored; return how many were written."""
        if rows.schema != FACTS_RAW:
            rows = rows.cast(FACTS_RAW)
        stored = self.existing(cik)
        ids = rows["fact_id"].to_pylist()
        vals = rows["value"].to_pylist()
        keep, batch = [], {}
        for i, (fid, v) in enumerate(zip(ids, vals, strict=True)):
            prior = stored.get(fid, batch.get(fid, _MISSING))
            if prior is _MISSING:
                batch[fid] = v
                keep.append(i)
            elif prior != v:
                raise FactIdCollision(f"{fid}: stored {prior!r}, incoming {v!r}")
        if not keep:
            return 0
        new = rows.take(pa.array(keep, pa.int64()))
        d = self._dir(cik)
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = d / f"part-{stamp}-{uuid.uuid4().hex[:8]}.parquet"
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(new, tmp)
        tmp.replace(path)
        return new.num_rows


_MISSING = object()
