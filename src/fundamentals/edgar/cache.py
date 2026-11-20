"""Local raw cache of SEC responses, keyed by URL.

Layout under `<data_dir>/raw/`:
    <kind>/<hh>/<sha256(url)>.body       response body (decompressed)
    <kind>/<hh>/<sha256(url)>.meta.json  url, fetched_at, status, bytes, filed_date

Policy (configurable via CachePolicy):
- JSON (submissions, companyfacts) and index files: always cached.
- Bulk ZIPs: always cached (streamed to disk).
- Filing metadata pages (e.g. the rendered XBRL cover page R1.htm): small and
  immutable once filed, so always cached.
- XBRL instance documents: immutable once filed, always cached, and stored
  gzip-compressed on disk (they are large and compress ~10x). Reads return
  the original bytes.
- Full filing documents: cached only if the filing date is inside a rolling
  window (default 4 years); `prune()` evicts documents that fall out of it.

The cache holds raw downloads only; it is not the fact store and may be pruned.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path


class Kind(StrEnum):
    JSON = "json"
    INDEX = "index"
    BULK = "bulk"
    DOCUMENT = "documents"
    FILING_META = "filing_meta"
    XBRL_INSTANCE = "xbrl_instance"


COMPRESSED_KINDS = frozenset({Kind.XBRL_INSTANCE})


@dataclass(frozen=True)
class CachePolicy:
    document_window_years: int | None = 4  # None = cache all documents
    cache_json: bool = True
    cache_index: bool = True
    cache_bulk: bool = True
    cache_filing_meta: bool = True
    cache_xbrl_instance: bool = True

    def should_cache(
        self, kind: Kind, filed_date: date | None = None, today: date | None = None
    ) -> bool:
        if kind is Kind.JSON:
            return self.cache_json
        if kind is Kind.INDEX:
            return self.cache_index
        if kind is Kind.BULK:
            return self.cache_bulk
        if kind is Kind.FILING_META:
            return self.cache_filing_meta
        if kind is Kind.XBRL_INSTANCE:
            return self.cache_xbrl_instance
        if self.document_window_years is None:
            return True
        if filed_date is None:
            return False  # can't place it in the window; don't keep it
        return filed_date >= self.window_start(today)

    def window_start(self, today: date | None = None) -> date:
        today = today or date.today()
        years = self.document_window_years or 0
        try:
            return today.replace(year=today.year - years)
        except ValueError:  # Feb 29
            return today.replace(year=today.year - years, day=28)


@dataclass(frozen=True)
class CacheEntry:
    url: str
    body_path: Path
    meta: dict

    def read_bytes(self) -> bytes:
        raw = self.body_path.read_bytes()
        return gzip.decompress(raw) if self.meta.get("compression") == "gzip" else raw


class RawCache:
    def __init__(self, root: str | Path, policy: CachePolicy | None = None) -> None:
        self.root = Path(root)
        self.policy = policy or CachePolicy()

    @staticmethod
    def key(url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def paths(self, kind: Kind, url: str) -> tuple[Path, Path]:
        k = self.key(url)
        d = self.root / kind.value / k[:2]
        return d / f"{k}.body", d / f"{k}.meta.json"

    def get(self, kind: Kind, url: str) -> CacheEntry | None:
        body, meta = self.paths(kind, url)
        if not (body.is_file() and meta.is_file()):
            return None
        return CacheEntry(url, body, json.loads(meta.read_text(encoding="utf-8")))

    def put(
        self, kind: Kind, url: str, content: bytes, *, status: int, filed_date: date | None = None
    ) -> CacheEntry:
        body, _ = self.paths(kind, url)
        body.parent.mkdir(parents=True, exist_ok=True)
        tmp = body.with_suffix(".body.tmp")
        compressed = kind in COMPRESSED_KINDS
        tmp.write_bytes(gzip.compress(content, 6) if compressed else content)
        os.replace(tmp, body)
        return self.commit(
            kind, url, status=status, filed_date=filed_date, original_bytes=len(content)
        )

    def commit(
        self,
        kind: Kind,
        url: str,
        *,
        status: int,
        filed_date: date | None = None,
        original_bytes: int | None = None,
    ) -> CacheEntry:
        """Write metadata for a body already in place (used by streamed downloads)."""
        body, meta_path = self.paths(kind, url)
        meta = {
            "url": url,
            "kind": kind.value,
            "fetched_at": datetime.now(UTC).isoformat(),
            "status": status,
            "bytes": original_bytes if original_bytes is not None else body.stat().st_size,
            "filed_date": filed_date.isoformat() if filed_date else None,
        }
        if kind in COMPRESSED_KINDS and original_bytes is not None:
            meta["compression"] = "gzip"
            meta["stored_bytes"] = body.stat().st_size
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta), encoding="utf-8")
        os.replace(tmp, meta_path)
        return CacheEntry(url, body, meta)

    def prune(self, today: date | None = None) -> int:
        """Evict cached documents outside the rolling window. Returns the number removed."""
        removed = 0
        for meta_path in (self.root / Kind.DOCUMENT.value).glob("*/*.meta.json"):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            filed = date.fromisoformat(meta["filed_date"]) if meta.get("filed_date") else None
            if not self.policy.should_cache(Kind.DOCUMENT, filed, today):
                meta_path.unlink()
                meta_path.with_name(meta_path.name.replace(".meta.json", ".body")).unlink(
                    missing_ok=True
                )
                removed += 1
        return removed
