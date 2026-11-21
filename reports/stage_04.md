# Stage 04 Report — Point-in-time store

## Status
PASS (2026-11-20). All exit criteria are met on the real store (`data/`), and the XOM predecessor/successor link (README D7) works.

The result comes from two runs of `python -m fundamentals.store` on the same store:
- **Run 1** passed every check except the D7 evidence check. That check looked for the words "successor issuer", but the 8-K12B says "successor registrant", so it failed (see Issues).
- **Run 2**, with the check fixed, passed the evidence check and steps 1–3: the ledger, the guard and the look-ahead test. Claude Code then stopped it for low system memory, before the restatement steps.

The store did not change between the runs: run 2 inserted 0 rows and recorded 0 new part files. The fix touched only the evidence check, so run 1's restatement and link results stand. Rerun `python -m fundamentals.store` when memory allows, to get all checks from one run; every step is idempotent.

## What was built
- **`store/facts.py`, append-only enforcement:**
  - `update()` and `delete()` always raise `AppendOnlyViolation`.
  - Appending a row whose `fact_id` is already stored with a different value raises `FactIdCollision`. That covers any attempt to modify a fact.
  - New part files are created exclusively (`os.link`, so an existing file is never replaced), under a writer lock (`root/.write.lock`).
  - **Part-file ledger** (`_ledger.jsonl`): the sha256 and row count of every part file. `verify()` reports any part that is modified, missing, or not in the ledger. `seal_unrecorded()` recorded the 51 companyfacts parts written before the ledger existed.
- **`store/pit.py`:**
  - `as_of(cik, when)`: the latest version of each fact key filed at or before the cutoff, plus a look-ahead guard that raises `LookAheadError` if a returned fact was filed after the cutoff.
    - A date D means the end of D in New York time: the cutoff is 00:00 America/New_York on D+1, exclusive. This matches SEC filing dates.
    - A timezone-aware datetime is an inclusive cutoff.
  - `latest(cik)` and `history(cik, tag, period_end, period_start, …)`: every version of a fact, with filing times, version number, prior value and `restated` flag.
  - `restatements()` and `restatement_counts()`.
  - `is_rounding_change()` separates presentation rounding (for example 1,234,000 vs 1,234,567) from real value changes. A change counts as rounding only if the coarser value's trailing zeros explain the difference and the change is within 0.5%.
- **Restatement flag:** same (cik, taxonomy, tag, unit, period_start, period_end, dimensions) and a different value in a later filing. Both rows are kept. The flag is computed at query time on the later version (versions ordered by filed_at, then accession), never written back into the store.
- **`universe/links.py` + `config/cik_links.csv` (README D7):** predecessor/successor CIK links with SEC evidence. `entity_ciks()` follows chains of links. `PointInTime.as_of_entity(ciks, when)` resolves a fact key reported under several CIKs to the latest filing.
- **`store/__main__.py`:** the validation runner (steps below).
- **Tests:** `tests/test_pit.py` (20) and `tests/test_links.py` (5). Full offline suite: **176 passed**.

## Validation results

| Check | Target | Result | Run |
|---|---|---|---|
| Ledger: pre-ledger parts recorded, then verified | 0 problems | 51 recorded; **0 problems** (279 parts); run 2: 0 new, 0 problems | 1, 2 |
| Append-only guard on the real store (AAPL): re-append 25 stored facts with value+1; also `update`/`delete` | raises, store unchanged | **PASS**: `FactIdCollision` raised, part files byte-identical, ledger unchanged | 1, 2 |
| Look-ahead property: random (cik, date) pairs, 60% dates / 40% aware datetimes, 2008–2026, seed 20261120 | ≥ 1,000 samples, 0 violations | **1,200 samples, 0 violations, 0 mismatches** against an independent count of known fact keys | 1, 2 |
| Restatement picks (D5): `history()` shows ≥ 2 versions with a real value change, original intact | KHC, PLUG, GVA | **all PASS** (below); no swap needed | 1 |
| Restatement counts per company | reported | `reports/stage_04_restatements.csv` (51 companies) | 1 |
| D7 evidence: the link's filing names a Rule 12g-3 successor | True | run 1: False (check too narrow); **run 2: True** | 2 |
| D7 successor ingest (both sources), idempotent | 2nd pass 0 | pass 1: 1,619 rows from 2/2 filings; pass 2: **0** (run 2: 0 and 0) | 1, 2 |
| D7 entity continuity via `as_of_entity` | predecessor only before 2026-07-01; both CIKs after | **PASS** | 1 |

Store after Stage 4: **3,511,085 rows**, 52 CIKs (51 Tier 1 plus the XOM successor).

### Restatement totals (51 companies)
- 900,914 fact keys have more than one version. Most are the same value repeated in a later filing's comparatives, which is not a restatement.
- 69,631 keys have at least one value change: 69,720 restated versions, plus 6,217 changes classified as rounding.
- Largest: GE 14,089 value changes (divestitures and recasts), PFE 3,992, CAT 3,314, GVA 3,268.
- Smallest: BOOT 90, YETI 134, TWTR 158.

## Sample output

```
restatement picks (README D5):
  KHC: PASS 780 restated us-gaap facts; e.g. NetCashProvidedByUsedInOperatingActivities 2016-01-04..2016-07-03 (USD):
      v1 0001637459-16-000179 10-Q    filed 2016-08-05 11:52Z value 2,104,000,000
      v2 0001637459-17-000101 10-Q    filed 2017-08-04 12:23Z value 2,104,000,000
      v3 0001637459-17-000117 10-Q/A  filed 2017-11-06 19:41Z value 899,000,000  <- restated
  PLUG: PASS 858 restated us-gaap facts; e.g. Revenues 2019-01-01..2019-09-30 (USD):
      v1 0001558370-19-010607 10-Q    filed 2019-11-08 16:16Z value 132,037,000
      v2 0001558370-20-013381 10-Q    filed 2020-11-09 16:28Z value 138,575,000  <- restated
      v3 0001558370-22-003577 10-K/A  filed 2022-03-14 17:30Z value 138,368,000  <- restated
  GVA: PASS 1,583 restated us-gaap facts; e.g. RevenueFromContractWithCustomerExcludingAssessedTax 2020-01-01..2020-12-31 (USD):
      v1 0001437749-21-007679 10-K    filed 2021-03-30 17:16Z value 3,562,459,000
      v2 0001437749-22-004482 10-K    filed 2022-02-25 17:40Z value 3,128,879,000  <- restated
      v3 0001437749-23-004014 10-K    filed 2023-02-21 17:25Z value 3,562,459,000  <- restated

predecessor/successor links (README D7):
0000034088 -> 0002115436 from 2026-07-01: 0001193125-26-291990 names a 12g-3 successor: True
PASS entity ['0000034088', '0002115436']: as of 2026-06-30 -> 40,660 keys from ['0000034088'];
     as of today -> 41,998 keys ({'0000034088': 40460, '0002115436': 1538});
     latest us-gaap period_end: predecessor 2026-07-01, successor 2026-09-30
  fact keys reported under both CIKs (resolved to the latest filing): 887
```

In each pick, v1 (the original) is still returned by `history()` and by `as_of` for any date before the later filing.

## Issues and edge cases found
- **D7 evidence wording.** The 8-K12B (0001193125-26-291990) establishes ExxonMobil Holdings Corporation as "successor registrant ... pursuant to Rule 12g-3(a)", not "successor issuer". The check now accepts either phrase and also requires "12g-3".
- **The event is a redomiciliation merger, not a holding-company reorganization.** The filing describes a redomiciliation merger (New Jersey to Texas). That corrects the wording in README D7 and in `reports/stage_02.md`. `config/cik_links.csv` records the filing's own description.
- **XOM's data under the old CIK ends at Q2 2026, not 2026-03-31.** README D7 and `reports/stage_03.md` give 2026-03-31, which is true of companyfacts only. The Q2 2026 10-Q (0000034088-26-000093, filed 2026-08-03) was filed under accession prefix 0000034088 and is in `facts_raw` from its own XBRL (source `filing_xbrl`). The successor has one 10-Q of its own (Q3 2026, 0002115436-26-000020). The predecessor's "latest us-gaap period_end 2026-07-01" is a par-value fact dated at the merger, not a reporting period.
- **887 fact keys appear under both CIKs** (the successor's Q3 10-Q repeats prior-period comparatives). `as_of_entity` takes the latest filing; both rows stay stored.
- **GVA's FY2020 revenue changes and then changes back** (3,562,459k → 3,128,879k in the 2022 10-K → 3,562,459k in the 2023 10-K, all non-dimensional, from companyfacts). The middle value is consistent with a discontinued-operations recast, but I have not verified it against the filings, and the return to the original value in 2023 is unexplained. The store records exactly what was filed. Flagged for Stage 7 review; it does not affect the D5 check, which only needs a verifiable value change.
- **"Multi-version" counts are dominated by comparatives** (the same value repeated in later filings), which is why there are 900k multi-version keys against 70k restated ones. The CSV reports both.
- **Memory.** Claude Code stopped two long runs (Stage 3's second pass and Stage 4 run 2) for low system memory while the session was idle. Neither left a partial write: no `.tmp` files, and the ledger verifies.

## Changes to earlier stages
- **Stage 3 store (data):** 1,619 rows appended for the XOM successor CIK 0002115436 (companyfacts and its 2 periodic filings). This is append-only, through the Stage 3 ingesters, done for D7. 51 pre-ledger part files were recorded in `_ledger.jsonl`; the files themselves are unchanged.
- **`reports/stage_03.md`:** status updated to PASS with the real-store idempotency confirmation (one more pass inserted 0 of 1,260,446 companyfacts and 0 of 3,482,079 filing facts; 3,191/3,191 filings; 3,509,466 rows before and after).
- **`pyproject.toml`:** `tzdata` added as a dependency (needed for America/New_York on Windows).

## Decisions needing human input
1. **Is the D7 approach acceptable?** That means a `config/cik_links.csv` link with SEC evidence, the successor ingested as a non-Tier-1 CIK, and entity queries through `as_of_entity`. The universe file is unchanged; XOM stays one Tier 1 member.
2. **GVA FY2020 revenue (above):** OK to leave it for Stage 7 review?
3. Still open from Stage 3: the 85 rate/par-value conflicts (recommendation: keep companyfacts' value).

## Proposed next step
Stage 5: `python -m fundamentals.mapping` (the canonical template and deterministic tag mapping; config files are written, and offline trials gave a median 92.7% coverage of required lines). Optionally first rerun `python -m fundamentals.store` to get all Stage 4 checks from one run.

## Human decisions (2026-11-20)
1. D7 approach: **approved** (README D15).
2. GVA FY2020 revenue: **OK to leave for Stage 7** (README D16).
3. The 85 rate/par-value conflicts: **keep the companyfacts value** (README D17).
