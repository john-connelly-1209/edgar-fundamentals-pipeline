"""Predecessor/successor CIK links (README D7).

A company can continue under a new CIK, e.g. after a holding-company
reorganization: the new parent files as a successor issuer (Form 8-K12B) and the
old registrant stops filing periodic reports. `config/cik_links.csv` records each
such link with its evidence (an SEC filing), and point-in-time queries can then
follow an entity across the change of CIK.

Columns: predecessor_cik, successor_cik, effective_date, reason, evidence_accession,
evidence_url
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path

LINKS = Path("config") / "cik_links.csv"
COLUMNS = ["predecessor_cik", "successor_cik", "effective_date", "reason",
           "evidence_accession", "evidence_url"]  # fmt: skip


@dataclass(frozen=True)
class CikLink:
    predecessor_cik: str
    successor_cik: str
    effective_date: date
    reason: str
    evidence_accession: str
    evidence_url: str


def load_links(path: str | Path = LINKS) -> list[CikLink]:
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        if r.fieldnames != COLUMNS:
            raise ValueError(f"{path}: columns must be {COLUMNS}")
        return [
            CikLink(
                row["predecessor_cik"].zfill(10),
                row["successor_cik"].zfill(10),
                date.fromisoformat(row["effective_date"]),
                row["reason"],
                row["evidence_accession"],
                row["evidence_url"],
            )
            for row in r
        ]


def entity_ciks(cik: str, links: list[CikLink]) -> list[str]:
    """Every CIK of the entity containing `cik`, oldest first (follows chains)."""
    cik = cik.zfill(10)
    pred = {x.successor_cik: x.predecessor_cik for x in links}
    succ = {x.predecessor_cik: x.successor_cik for x in links}
    first = cik
    while first in pred:
        first = pred[first]
    out = [first]
    while out[-1] in succ:
        out.append(succ[out[-1]])
    return out
