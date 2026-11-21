"""facts_raw: the append-only point-in-time fact store.

Layout: `<data_dir>/tables/facts_raw/cik_<cik>/part-<timestamp>-<id>.parquet`.
New batches are written as new part files; existing files are never rewritten.
Rows whose fact_id is already stored are skipped, so re-ingesting the same
source inserts zero rows.

Append-only guards (Stage 4):
- The API has no way to change or remove a row: `update`/`delete` raise
  `AppendOnlyViolation`, and an incoming row whose fact_id is stored with a
  different value raises `FactIdCollision` (a subclass) instead of replacing it.
- A part file is created exclusively: writing never replaces an existing file.
- Every part file is recorded in `_ledger.jsonl` (path, sha256, rows) when it is
  written. `verify()` re-hashes the store and reports any part that was changed,
  deleted or added outside the store. Restatement flags are computed by
  `fundamentals.store.pit`, never written back.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from filelock import FileLock

from fundamentals.store.schemas import FACTS_RAW


class AppendOnlyViolation(RuntimeError):
    """An operation would modify or delete stored facts."""


class FactIdCollision(AppendOnlyViolation):
    """The same fact_id arrived with a different value: identity key is broken."""


@dataclass(frozen=True)
class LedgerProblem:
    path: str
    problem: str  # modified / missing / unrecorded


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class FactStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "tables" / "facts_raw"

    @property
    def ledger(self) -> Path:
        return self.root / "_ledger.jsonl"

    def _dir(self, cik: str) -> Path:
        return self.root / f"cik_{cik}"

    def update(self, *args, **kwargs):
        raise AppendOnlyViolation("facts_raw is append-only: corrections are new rows")

    def delete(self, *args, **kwargs):
        raise AppendOnlyViolation("facts_raw is append-only: rows are never deleted")

    def _record(self, path: Path, rows: int) -> None:
        entry = {
            "path": path.relative_to(self.root).as_posix(),
            "sha256": _sha256(path),
            "rows": rows,
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        with self.ledger.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")

    def ledger_entries(self) -> dict[str, dict]:
        if not self.ledger.exists():
            return {}
        out = {}
        for line in self.ledger.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e["path"] in out:
                raise AppendOnlyViolation(f"ledger lists {e['path']} twice")
            out[e["path"]] = e
        return out

    def seal_unrecorded(self) -> list[str]:
        """Record part files written before the ledger existed (one-time, Stage 4)."""
        with FileLock(str(self.root / ".write.lock")):
            known = self.ledger_entries()
            added = []
            for p in self.parts():
                rel = p.relative_to(self.root).as_posix()
                if rel not in known:
                    self._record(p, pq.read_metadata(p).num_rows)
                    added.append(rel)
            return added

    def verify(self) -> list[LedgerProblem]:
        """Every part file matches its ledger entry; nothing missing or unrecorded."""
        known = self.ledger_entries()
        problems = []
        on_disk = {p.relative_to(self.root).as_posix(): p for p in self.parts()}
        for rel, e in known.items():
            p = on_disk.get(rel)
            if p is None:
                problems.append(LedgerProblem(rel, "missing"))
            elif _sha256(p) != e["sha256"]:
                problems.append(LedgerProblem(rel, "modified"))
        problems += [LedgerProblem(rel, "unrecorded") for rel in on_disk if rel not in known]
        return problems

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
        with FileLock(str(self.root / ".write.lock")):
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            path = d / f"part-{stamp}-{uuid.uuid4().hex[:8]}.parquet"
            tmp = path.with_suffix(".parquet.tmp")
            pq.write_table(new, tmp)
            # Exclusive: os.link fails if `path` exists, so a part is never replaced.
            try:
                os.link(tmp, path)
            except FileExistsError as e:
                tmp.unlink()
                raise AppendOnlyViolation(f"{path} already exists") from e
            tmp.unlink()
            self._record(path, new.num_rows)
        return new.num_rows


_MISSING = object()
