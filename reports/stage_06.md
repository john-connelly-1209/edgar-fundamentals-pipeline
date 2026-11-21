# Stage 06 Report — Period derivation

## Status
PASS (2026-11-20). Run on the real store from Stage 5's `facts_canonical`. Every exit criterion is met:
- 100% of derived values have their inputs recorded.
- The sum check passes everywhere it applies.
- No derived value is visible before its inputs.
- 10 derived Q4 values match the company's own earnings release.

Two consecutive runs produce identical output (same row count and content hash).

## What was built
- **`src/fundamentals/derive/periods.py`** (`derive()`): builds `data/tables/facts_periods.parquet`, with 300,089 rows, 155,946 of them derived.
  - **Fiscal years** come from 10-K / 10-KT filings (the same definition as the Stage 5 coverage).
  - **Classification:** reported durations inside a fiscal year [S, E] are classified by length. Quarters may be 80–100 days, H1 170–195 and 9M 260–285, which covers 52/53-week years. Non-December fiscal years follow from the 10-K's own period. Periods that don't look like fiscal periods (D12) are never matched.
  - **Quarters from the YTD chain:** Q2 = H1 − Q1, Q3 = 9M − H1, Q4 = FY − 9M. With these, Q1 + Q2 + Q3 + Q4 = FY by construction.
    - A reported standalone quarter is used only when a YTD input is missing.
    - FY − Q1 − Q2 − Q3 is the last fallback for Q4.
    - A missing input leaves the quarter missing. Nothing is estimated (IPO years, gaps).
  - **Non-additive lines** (per-share values, share counts) only get reported values, never derived ones.
  - **Balance-sheet lines** take the value at each quarter-end date; Q4 is the FY-end value.
  - **TTM** = the sum of 4 consecutive standalone quarters (each starts the day after the previous one ends, 350–380 days in total). Money lines only.
  - **Every derived row** has `derived = true`, a `method` (H1-Q1 / 9M-H1 / FY-9M / FY-Q1-Q2-Q3 / sum4), and `derivation_inputs` (canonical fact_ids).
  - **Point in time:** a derived value is recomputed each time an input gets a new version. A new derived version is written when the result changes. Its `filed_at` is the latest `filed_at` of the inputs used.
- **`src/fundamentals/derive/q4check.py`**: an independent check of derived Q4 against the company's earnings release (exhibit 99 to the first item-2.02 8-K after the fiscal year end). The derived value, at the release's scale, must appear in the release text.
- **`src/fundamentals/derive/__main__.py`**: `python -m fundamentals.derive` runs the build and every check below. It writes `reports/stage_06_sum_check.csv` and `stage_06_q4_checks.csv`.
- **`tests/test_derive.py`**: 9 offline tests. They cover:
  - quarters summing exactly to FY;
  - per-share values never derived;
  - balance-sheet quarter ends;
  - a missing input leaving a quarter missing;
  - a restated FY creating a new Q4 version at the restatement time;
  - TTM;
  - Q4-check number formats;
  - finding EX-99 documents by type;
  - derived `filed_at` never before its inputs.

### Fixes made during this stage
- **Q4 check: finding the press release.**
  - The first run matched 7 of 11 because exhibits were found by file-name pattern, which misses names like NVDA `q4fy26pr.htm`, KO `…ex-9.htm` and CAT `exx991…`. For CAT it also took only the first exhibit, the retail statistics (EX-99.2).
  - Exhibits are now found by their **SEC document type** (`EX-99*`) in the filing's index-headers page, with the file-name pattern as a fallback. Every EX-99 document of every item-2.02 8-K in the window is searched.
  - The check also records a value within 1 presented unit as a "near miss". A near miss is **not** counted as a match.
- **Q4 check:** the CSV is now written as UTF-8. The first run crashed on a "▪" in SHAK's release text, a Windows cp1252 issue.
- **Nondeterministic fiscal years (Stage 5 code, see below).** Row counts differed between the first two runs. The cause was CAT FY2010: the filer tagged both 2009-12-31..2010-12-31 and 2010-01-01..2010-12-31 with equal fact counts, and the fiscal-year query broke the tie arbitrarily. Ties are now broken by the later start. Four repeated runs of the query now return identical results, and two full Stage 6 runs give an identical `facts_periods` hash.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Q1+Q2+Q3+Q4 = FY, exact, where all four quarters come from the YTD chain | 0 failures | **19,279 company-line-years, 0 failures** | ✅ |
| Arithmetic: every derived quarter recomputed from its recorded inputs | 0 differ | **0 of 68,906** | ✅ |
| TTM = sum of its four quarters | 0 differ | **0 of 73,125** | ✅ |
| Derived values with no inputs recorded | 0 | 0 | ✅ |
| Recorded inputs not found in `facts_canonical` | 0 | 0 | ✅ |
| Derived `filed_at` earlier than any input | 0 | 0 | ✅ |
| Derived Q4 matches the 8-K earnings release | 10 cases | **10/11 matched** (PG: near miss, rounding) | ✅ |
| Deterministic rebuild | identical | 2 runs: 300,089 rows, hash 5661774455729400880 both times | ✅ |
| `facts_raw` untouched | verifies | `verify()` = [] | ✅ |

Test suite: **177 passed, 0 failed, 0 skipped** (full suite including live). `ruff check` and `ruff format --check` are clean.

### Q4 vs. earnings release (`reports/stage_06_q4_checks.csv`)
| Company | Fiscal year end | Derived Q4 revenue | Release shows | Result |
|---|---|---|---|---|
| AAPL | 2026-09-26 | 114,477,000,000 | 114,477 | ✅ |
| MSFT | 2026-06-30 | 90,007,000,000 | $90,007 | ✅ |
| NVDA | 2026-01-25 | 68,127,000,000 | $68,127 | ✅ |
| KO | 2025-12-31 | 11,822,000,000 | $ 11,822 | ✅ |
| PG | 2026-06-30 | 21,204,000,000 | $ 21,203 | ❌ near miss: FY and 9M are each rounded to $M by PG |
| CAT | 2025-12-31 | 19,133,000,000 | $ 19,133 | ✅ |
| JNJ | 2025-12-28 | 24,564,000,000 | $24,564 | ✅ |
| MCD | 2025-12-31 | 7,009,000,000 | $ 7,009 | ✅ |
| NKE | 2026-05-31 | 10,972,000,000 | $ 10,972 | ✅ |
| YETI | 2026-01-03 (53-week) | 583,708,000 | $583.7 million | ✅ |
| SHAK | 2025-12-31 | 400,531,000 | $400.5 million | ✅ |

Each match's URL and surrounding text are in the CSV, so a human can open the release and confirm the number is the Q4 revenue figure. I read all 10 contexts: each is the three-month revenue line.

### Latest values by method
| Period | Method | Rows |
|---|---|---|
| FY | direct | 26,542 |
| Q1 | direct / instant | 23,609 / 18,555 |
| Q2 | H1-Q1 / direct / instant | 19,477 / 3,699 / 18,727 |
| Q3 | 9M-H1 / direct / instant | 19,903 / 3,636 / 18,861 |
| Q4 | FY-9M / FY-Q1-Q2-Q3 / direct / instant | 19,955 / 7 / 1,007 / 20,451 |
| TTM | sum4 | 73,125 |

Direct Q2/Q3 values are per-share values and share counts, which are never derived, plus quarters whose YTD input is missing.

## Sample output
AAPL revenue, FY2025 (52/53-week year ending 2025-09-27), latest versions from `facts_periods`:
```
fp   period                    value            method  inputs filed_at           accession
Q1   2024-09-29..2024-12-28    124,300,000,000  direct  1      2025-01-31 06:01Z  0000320193-25-000008
Q2   2024-12-29..2025-03-29     95,359,000,000  H1-Q1   2      2025-05-02 06:00Z  0000320193-25-000057
Q3   2025-03-30..2025-06-28     94,036,000,000  9M-H1   2      2025-08-01 06:00Z  0000320193-25-000073
Q4   2025-06-29..2025-09-27    102,466,000,000  FY-9M   2      2025-10-31 06:01Z  0000320193-25-000079
FY   2024-09-29..2025-09-27    416,161,000,000  direct  1      2025-10-31 06:01Z  0000320193-25-000079
TTM  2024-09-29..2025-09-27    416,161,000,000  sum4    7      2025-10-31 06:01Z  0000320193-25-000079
```
The derived Q4 FY2025 (102,466) also appears as the prior-year comparative in AAPL's FY2026 release ("Total net sales 114,477 102,466 …").

## Issues and edge cases found
- **8 years where a reported standalone quarter was used and the quarters don't sum to FY** (`reports/stage_06_sum_check.csv`). These are filer inconsistencies, listed and not changed:
  - ALRM net income FY2021–2024: quarter sums exceed FY by $0.7–1.6M each year. This looks like a standalone-quarter vs. YTD attribution difference; to check in Stage 7.
  - PFE FY2010 other non-operating income (−$35M) and interest expense (−$1M).
  - AAPL FY2013 dividends (+$24M).
  - ABT FY2011 net income in the cash flow statement (+$0.5M).
- **3,091 periods where a reported standalone quarter differs from the YTD-derived one** (rounding or recasts). The YTD-derived value is kept so the year sums exactly; the case is counted.
- **Mixed-basis intermediate versions after a recast.** A derived value gets a new version whenever any input changes. If only one input is recast, that version combines the two bases.
  - Example: GVA FY2020 revenue (D16). The 2022 10-K recast FY2020 to 3,128,879k, but the 9M input is the original 10-Q's. So Q4 v2 = 511,992k, between v1 and v3 = 945,572k.
  - This is correct in the point-in-time sense: it was the only computation possible on 2022-02-25.
  - It is misleading as a Q4 figure. 9,571 derived quarter versions are restatement versions (version > 1); how many of them mix bases isn't measured yet (see Decision 1).
- **38 company-years have an FY revenue but no Q4.** A YTD or quarter input is missing, for example the first year after an IPO or a missing 10-Q. Left null, as the stage requires.
- **XOM across the CIK change (handoff open item).** The successor CIK 0002115436 has no 10-K yet, so it has no fiscal years and gets **0 rows** in `facts_periods`. Its Q3 2026 10-Q isn't de-cumulated.
  - When the FY2026 10-K arrives under the successor (expected early 2027), it will work again.
  - In the meantime, Q3 2026 = 9M − H1 needs the predecessor's H1. **Entity-level derivation is needed for XOM** (see Decision 2).

## Changes to earlier stages
- **Stage 5, `src/fundamentals/mapping/coverage.py`:** `FISCAL_YEARS` gets a deterministic tie-break (`period_start desc`) for annual periods with the same end and the same fact count (CAT FY2010).
  - Stage 5 was rerun after the fix. Its results are unchanged: median coverage 92.7% / 93.3%, 0 silent conflicts, and the coverage CSVs are byte-identical.
  - `facts_canonical` doesn't depend on this query.

## Decisions needing human input
1. **Mixed-basis derived versions after a recast** (GVA example). Recommendation: keep the point-in-time computation as it is; it is what was knowable. Add a `mixed_basis` flag where the inputs come from different "vintages" (one input restated after the other was filed), and let Stage 7 / the exports warn on them. Alternative: suppress such versions. That would leave a gap in the point-in-time series until the comparatives are recast.
2. **XOM entity-level derivation.** Recommendation: build it before Stage 13 (incremental updates), or earlier if you want XOM's Q3 2026 standalone quarter now. Derive over `entity_ciks()` (README D15) instead of a single CIK, keeping per-CIK provenance on every input.
3. **PG-style rounding gaps.** Recommendation: leave the Q4 check strict, exact match at the presented scale. Treat the ±1 presented unit cases as expected rounding, not errors. Stage 8 already uses a half-unit tolerance against ground truth.

## Proposed next step
Stage 7: run `python -m fundamentals.validate` (the identity validator) on the real store. Then STOP and wait for approval.

## Human decisions (2026-11-20)
1. Mixed-basis derived versions after a recast: **approved**. Keep the point-in-time computation. Add a `mixed_basis` flag (one input restated after another was filed) and have Stage 7 and the exports warn on it (README D21).
2. XOM entity-level derivation: **approved**. Build it before Stage 13, deriving over `entity_ciks()` with per-CIK provenance on every input (README D22).
3. PG-style rounding gaps: **approved**. Keep the Q4 check strict (exact at the presented scale). Gaps of ±1 presented unit are expected rounding, not errors (README D23).

## Addendum (2026-11-20, during Stage 7): COST fix and D21 flag
- **Bug found in Stage 7: COST (12-12-12-16-week fiscal year) had no Q2–Q4 or TTM values.** Its 168-day H1 and 252-day 9M were outside the YTD windows. The windows are now H1 160–195 and 9M 245–285 days (COST is the only Tier 1 company affected). The COST Q4 earnings-release check had been silently skipped; it now runs and matches (95,723).
- **README D21:** `facts_periods` has a `mixed_basis` column (27,283 of 158,807 derived versions are flagged).
- **Stage 6 rerun after both changes:**
  - 304,000 rows, 158,807 derived;
  - sum check 19,689 company-line-years, 0 failures;
  - arithmetic 0 of 70,184 differ; TTM 0 of 74,684 differ;
  - 0 missing inputs and 0 early inputs;
  - Q4 vs. release 10/11 (COST matched, PG near miss).

  The tables above give the original figures. Details are in `reports/stage_07.md`, under "Changes to earlier stages".
