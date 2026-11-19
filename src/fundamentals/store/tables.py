"""Parquet table read/write under `<data_dir>/tables/`, queried with DuckDB.

Stage 2 tables (companies, ticker_history) are reference tables rebuilt
deterministically from SEC sources on every run. The append-only guard for
the fact store arrives with Stage 4.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq


def table_path(data_dir: str | Path, name: str) -> Path:
    return Path(data_dir) / "tables" / f"{name}.parquet"


def write_table(data_dir: str | Path, name: str, rows: list[dict], schema: pa.Schema) -> Path:
    path = table_path(data_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=schema)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    tmp.replace(path)
    return path


def read_table(data_dir: str | Path, name: str) -> pa.Table:
    return pq.read_table(table_path(data_dir, name))


def connect(data_dir: str | Path) -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with one view per parquet table (file or directory of part files)."""
    con = duckdb.connect()
    tables = Path(data_dir) / "tables"
    for path in sorted(tables.glob("*.parquet")):
        con.execute(f"CREATE VIEW {path.stem} AS SELECT * FROM read_parquet('{path.as_posix()}')")
    for d in sorted(p for p in tables.glob("*") if p.is_dir()):
        if any(d.rglob("*.parquet")):
            glob = f"{d.as_posix()}/**/*.parquet"
            con.execute(f"CREATE VIEW {d.name} AS SELECT * FROM read_parquet('{glob}')")
    return con
