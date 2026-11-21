# Stage 08 Report — Ground-truth evaluation harness

## Status
PARTIAL (2026-11-20). **The harness works** and has been tested on synthetic ground truth. 18 blank transcription sheets are ready in `ground_truth/`.

The second exit criterion, "baseline numbers recorded", **waits on human transcription**. The README expects this stage to pause while ground truth is transcribed. Claude Code has not filled, and must not fill, any value.

## What was built
- **`src/fundamentals/validate/ground_truth.py`:**
  - **Ground-truth CSV format** (the columns the README asks for): `cik, canonical_line, period_end, period_type, value, units_as_presented, source_page_or_url`.
    - `period_type` is `FY`, `Q1`–`Q4` (a standalone quarter, not YTD) or `instant` (balance sheet).
    - `value` is the number exactly as printed. Thousands separators and `$` are allowed; negatives are shown as `(1,234)` or `-1234`.
    - `units_as_presented` is `units`, `thousands`, `millions` or `billions`.
    - The reader checks columns, line names, period types and units, and gives a clear error with file and row. Rows with a blank `value` count as not yet transcribed and are skipped.
  - **Transcription helper:** `python -m fundamentals.validate.ground_truth template TICKER [--years 3]`. It writes `ground_truth/<TICKER>.csv`, with one row per required line (30) for each of the company's last N fiscal years, from original 10-Ks.
    - Values are blank. Each row links to that year's 10-K primary document on sec.gov.
    - **It refuses to overwrite an existing sheet**, so a transcription can't be lost.
  - **`eval` command:** `python -m fundamentals.validate.ground_truth eval` compares every sheet with the current view, meaning the latest versions in `facts_periods` (`facts_canonical` values for FY and balance-sheet lines, plus derived standalone quarters).
    - Output: accuracy (% of ground-truth cells matched), coverage (% of cells we produced at all) and precision (% of produced cells that match).
    - It writes `reports/stage_08_eval.csv`, listing **every** mismatch and missing cell with our value, the difference, our accession and the human's source.
  - **Tolerance: half the presented unit,** where the presented unit = `units_as_presented` × the decimals printed. Examples:
    - "416,161" in millions → ±0.5M
    - "391.0" in billions → ±50M
    - EPS "6.08" in units → ±0.005
- **`tests/test_ground_truth.py`:** 4 tests on a synthetic `facts_periods` with known matches and mismatches. They cover:
  - an FY match, a derived-Q4 match, a balance sheet 1M off, an EPS match, a cell we don't produce, and an untranscribed row being ignored;
  - the metrics (60% accuracy, 80% coverage, 75% precision);
  - the half-unit tolerance;
  - the printed-decimals tolerance;
  - value parsing and validation errors.
- **`ground_truth/*.csv`:** 18 blank sheets, 1,620 cells to transcribe (18 companies × 3 fiscal years × 30 required lines).

### Fix made during this stage
- **The tolerance ignored printed decimals.** As written, the presented unit came from `units_as_presented` alone. An EPS shown in `units` therefore had a ±0.50 tolerance, so a wrong EPS of 6.18 would have "matched" 6.08.
  - The presented unit now includes the printed decimals, so "6.08" means ±0.005, "6.1" means ±0.05, and "6" means ±0.5.
  - New test: `test_tolerance_uses_the_printed_decimals`.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Harness tested with a small synthetic ground truth (known matches and mismatches) | works | 4/4 tests: matches, mismatches, missing, ignored blanks, metrics, tolerance | ✅ |
| Transcription helper on real companies | sheets generated | 18 sheets, 1,620 blank cells, each linked to its 10-K | ✅ |
| `eval` with no human values yet | handled cleanly | "no transcribed values in ground_truth/*.csv yet (18 sheets)" | ✅ |
| Overwrite guard | refuses | "ground_truth\AAPL.csv exists; not overwriting a transcription sheet" | ✅ |
| Baseline accuracy and coverage | recorded | **waiting for human transcription** | ⏸ |

Test suite: **183 passed, 0 failed, 0 skipped** (full suite including live). `ruff check` is clean.

## Sample output
`ground_truth/AAPL.csv` (first rows):
```
cik,canonical_line,period_end,period_type,value,units_as_presented,source_page_or_url
0000320193,IS.revenue,2026-09-26,FY,,,https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm
0000320193,IS.cogs,2026-09-26,FY,,,https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm
0000320193,IS.sga,2026-09-26,FY,,,https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm
```

### Proposed ground-truth companies (18): edit freely
| Group | Companies | Why |
|---|---|---|
| Large cap (7) | AAPL, MSFT, WMT, CAT, JNJ, COST, XOM | Non-December fiscal years (AAPL, MSFT, WMT, COST); 52/53-week years and 16-week quarters (COST); financial-services subsidiary (CAT); the CIK change (XOM) |
| Small / mid cap (5) | SHAK, YETI, HELE, LWAY, ALRM | Messier tagging; micro cap (LWAY); Bermuda-domiciled, FYE Feb (HELE); mezzanine equity (ALRM) |
| Restated (3) | KHC, PLUG, GVA | The D5 restatement picks |
| Delisted / acquired (3) | TWTR, TIF, BBBY | Survivorship coverage; their last three 10-Ks before delisting |

To drop a company, delete its sheet. To add one: `python -m fundamentals.validate.ground_truth template TICKER`.

## How to transcribe (for the human)
1. Open the link in `source_page_or_url` (the 10-K) and find the face statement. Only change the link if you use a different page; you can append a page number (e.g. "… p.28").
2. Type the number **exactly as printed** in `value`, using the filing's own sign convention for that line. Fill `units_as_presented` from the statement header ("in millions" → `millions`). Per-share values are usually `units`.
3. If a line truly isn't on the statement (e.g. no SG&A line), leave it blank. Blank rows are skipped, not counted as misses.
4. Balance-sheet rows (`instant`) use the fiscal-year-end column; income and cash-flow rows (`FY`) use the full-year column.
5. To include a quarter, add a row with `period_type` Q1–Q4 and that quarter's `period_end` (a standalone quarter, as the 10-Q or 8-K prints it).
6. Run `python -m fundamentals.validate.ground_truth eval` at any time. It reports metrics on whatever is filled so far.

The sheet's line names are the template's (`config/canonical_template.yaml`). Two lines to watch: `IS.net_income` is the amount attributable to the parent, and `BS.equity_parent` excludes NCI.

## Issues and edge cases found
- **Sign conventions:** the store keeps values exactly as tagged (the template's `sign` field). Expenses and cash outflows are positive, as most statements print them. If a filer prints capex as `(1,234)`, the transcription will be negative while our value is positive, and it will show as a mismatch. If this happens often, Stage 8's `eval` could compare absolute values for `expense_positive` / `outflow_positive` lines. **Not changed yet:** I'd rather see the real data first.
- **XOM's sheet** covers the predecessor CIK's last three 10-Ks (FY2023–FY2025). The successor CIK has no 10-K yet (README D22).
- **Coverage will be below 100% by design:** the Stage 5 required-line gaps (SG&A, total liabilities, long-term debt, D18/D19) show up as "missing", which is the point of this stage.

## Changes to earlier stages
- None. The README decision log gets D27 (from the Stage 7 report).

## Decisions needing human input
1. **Transcribe the sheets** in `ground_truth/` (or edit the company list first). This is human-only work: about 1,620 cells, roughly 30 per fiscal year per company. Recommendation: start with 5 companies (AAPL, SHAK, KHC, TWTR, CAT), run `eval`, and tell me. I can then check that the format and sign handling work before you do the rest.
2. **Stage 9 needs `ANTHROPIC_API_KEY` in `.env` and the `anthropic` package installed** (README handoff). Recommendation: add the key when you're ready. Stage 9's before/after comparison needs this Stage 8 baseline, so Stage 9 should start only after at least part of the ground truth is in.

## Proposed next step
Pause Stage 8 until ground-truth values are transcribed. Then run `eval` and record the baseline accuracy and coverage here. Then STOP and wait for approval.

## Human decisions (2026-11-20)
1. Transcription: **approved**. Start with 5 companies (AAPL, SHAK, KHC, TWTR, CAT), run `eval`, and have Claude Code check the format and sign handling before the rest (README D28).
2. Stage 9: **approved**. It needs `ANTHROPIC_API_KEY` and the `anthropic` package, and starts only after part of the ground truth is in (README D29).
