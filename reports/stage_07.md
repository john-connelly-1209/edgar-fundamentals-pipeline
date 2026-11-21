# Stage 07 Report — Identity validator

## Status
PASS (2026-11-20). The validator ran on every Tier 1 company-period of `facts_periods`: 51/51 companies and 3,836 company-periods. 3,829 of the periods had at least one check with all operands present.

**Exception-rate baseline: 28.2%** of company-periods have at least one failure (1,080 of 3,829; fiscal years only: 27.7%). That is after the approved mezzanine-equity change (README D24, see "Rework after human decisions"). Before D24 it was 30.2%. The stage sets no threshold; per README D25 this is the official baseline for Stages 9–10.

During this stage I found and fixed a **Stage 6 bug**: COST had no Q2–Q4 or TTM values. The fix and the Stage 6 rerun are described under "Changes to earlier stages".

## What was built
- **`src/fundamentals/validate/identities.py`** (`Validator`, `run()`): runs the identity checks on the latest Q1–Q4 and FY values in `facts_periods`.
  - **1. `bs_balance`:** total assets = total liabilities + total equity (incl. NCI). If total equity is missing it uses liabilities + parent equity + NCI. Without a total-liabilities line it compares assets with total L&E.
  - **2. `net_income_is_cf`:** net income at the top of the cash flow statement equals IS net income. It accepts the incl.-NCI figure, parent + NCI, or parent only, whichever the filer presents.
  - **3. `cash_rollforward`:** beginning cash + net change (+ FX) = ending cash.
  - **3. `cash_cf_bs`:** CF ending cash = BS cash. A higher CF figure passes with a note, because the CF total includes restricted cash (ASU 2016-18).
  - **4. `quarterly_sum`:** Q1+Q2+Q3+Q4 = FY for every additive IS/CF line. This rechecks Stage 6.
  - **5. `subtotal:<parent>`:** parent = sum of children, for the template's `complete` parents: `BS.equity_total`, `BS.total_liabilities_and_equity`, `CF.net_change_cash`. Gross profit is check 6.
  - **6. `gross_profit`:** gross profit = revenue − COGS where all three are present.
- **Tolerance:** the filing's presented rounding. `facts_raw` doesn't keep the filer's `decimals`, so the unit is inferred: the largest power of ten (at most 10^6) that divides every operand, times `tolerance_units` (configurable, default 1). A check with a missing operand is not evaluated.
- **Tables:**
  - `data/tables/validation_results.parquet` has 41,883 rows, one per (company-period, check). Columns: `run_id`, expected, actual, diff, tolerance, pass, note, provenance (`accession` of the operand filed last, `operand_filings`, `as_of`), and `mixed_basis_operand` (README D21).
  - `data/tables/exceptions.parquet` has 1,661 rows, one per failure, status `open`. The `exception_id` is deterministic (cik, fiscal year, period, check, accession). A rerun keeps existing exceptions, and any status a reviewer set, instead of duplicating them.
- **`src/fundamentals/validate/__main__.py`:** `python -m fundamentals.validate` writes `reports/stage_07_pass_rates.csv` (per check) and `reports/stage_07_companies.csv` (per company), and prints the exception rate.
- **README D21 (mixed-basis warning):** each validation result records whether any operand is a `mixed_basis` derived value. That count is reported per check, and the exception evidence carries a warning.
- **`tests/test_validate.py`:** 17 offline tests. They use synthetic statements that pass every check, fail each check when one value is broken, and cover:
  - the NCI variants;
  - restricted cash;
  - a balance sheet without total liabilities;
  - missing operands;
  - the rounding tolerance;
  - Q4 not being checked twice;
  - provenance and stable exception ids;
  - mixed-basis recording.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Unit tests: synthetic statements that pass and that fail each check | pass | 17/17 | ✅ |
| Runs on all Tier 1 companies | 51/51 | 51/51 | ✅ |
| Runs on 100% of Tier 1 periods | 100% | 3,836 / 3,836 company-periods processed; 3,829 (99.8%) had at least one evaluable check (the 7 without are below) | ✅ |
| Exception rate reported | reported | **28.2%** (1,080 of 3,829); fiscal years 27.7% (before D24: 30.2%) | ✅ |
| Rerun is idempotent (exceptions) | 0 new | the rerun with unchanged inputs: **0 new exceptions** (before D24 and again after it) | ✅ |
| D24 introduces no regressions | 0 checks pass→fail | **0**; 102 `bs_balance` and 103 L&E-subtotal checks fail→pass | ✅ |
| `facts_raw` untouched | verifies | `verify()` = [] | ✅ |

Test suite: **182 passed, 0 failed, 0 skipped** (full suite, including live). `ruff check` and `ruff format --check` are clean.

### Pass rate per check (`reports/stage_07_pass_rates.csv`)
Final figures, after D24 (before D24: `bs_balance` 207 failed, 93.16%; subtotal 866 failed, 87.87%; L&E subtotal 213 failed, 89.7%).

| Check | Evaluated | Failed | Pass % | Failed, operands from >1 filing | Failed, mixed-basis operand (D21) |
|---|---|---|---|---|---|
| bs_balance | 3,028 | 105 | 96.53 | 73 | 0 |
| cash_cf_bs | 2,830 | 3 | 99.89 | 3 | 0 |
| cash_rollforward | 3,414 | 279 | 91.83 | 272 | 46 |
| gross_profit | 1,962 | 207 | 89.45 | 180 | 80 |
| net_income_is_cf | 3,759 | 92 | 97.55 | 81 | 84 |
| quarterly_sum | 19,752 | 7 | 99.96 | 7 | 3 |
| subtotal (all 3 parents) | 7,138 | 763 | 89.31 | 271 | 87 |
| — subtotal: BS.equity_total | 1,468 | 65 | 95.6 | | |
| — subtotal: BS.total_liabilities_and_equity | 2,074 | 110 | 94.7 | | |
| — subtotal: CF.net_change_cash | 3,596 | 588 | 83.6 | | |

### Top failing companies (`reports/stage_07_companies.csv`)
| Company | Pass rate | Checks | Failed |
|---|---|---|---|
| GE | 82.1% | 860 | 154 |
| PLUG | 84.8% | 816 | 124 |
| CAT | 86.5% | 895 | 121 |
| ABT | 90.1% | 934 | 92 |
| UCTT | 92.1% | 802 | 63 |
| DE | 92.3% | 1,007 | 78 |
| HON | 93.3% | 978 | 66 |
| LNN | 93.5% | 888 | 58 |
| ORCL | 94.4% | 931 | 52 |
| ATVI | 94.9% | 727 | 37 |

(Before D24, ALRM at 90.5% and KHC at 90.5% were in the top 10; mezzanine equity explained their balance-sheet failures.)

GE (divestitures and recasts), PLUG (restatements) and KHC (restatement) are expected among the worst. CAT and DE have large financial-services subsidiaries whose balance-sheet and cash-flow structure the template doesn't model.

## Sample output
```
validator: {'run_id': '20261121T030015Z', 'results': 41883, 'failures': 1661, 'new_exceptions': 1661}
company-periods: 3,836 in facts_periods, 3,829 with >= 1 check evaluated (99.8%); companies 51/51
EXCEPTION RATE: 30.2% of company-periods (1,156 of 3,829) have >= 1 failure; fiscal years only: 29.9%
(second run) validator: {'run_id': '20261121T030020Z', 'results': 41883, 'failures': 1661, 'new_exceptions': 0}
```
Examples of `bs_balance` failures (validation_results):
```
cik         period_end   expected (assets)  actual (L + E)    diff
0001459200  2015-06-30   119,222,000        -83,234,000       -202,456,000   ALRM: TemporaryEquityCarryingAmountAttributableToParent = 202,456,000 (mezzanine) at that date
0001275014  2018-06-29   965,477,000        643,745,000       -321,732,000   UCTT
0001093691  2018-12-31   390,326,000        352,382,000       -37,944,000    PLUG
```

## Issues and edge cases found
- **`bs_balance` before D24: mezzanine equity was the main cause.** For **105 of the 207** failures, the difference exactly matches a temporary-equity or redeemable-NCI tag the filer reported at that date (`TemporaryEquityCarryingAmount…`, `RedeemableNoncontrollingInterestEquityCarryingAmount`, `MinorityInterest`). The template has no mezzanine-equity line. This is a mapping/template gap, not a data error.
- **`subtotal:CF.net_change_cash` (588 failures, 468 of them in quarters):** this one is not fully diagnosed.
  - Discontinued-operations cash flows explain only 8 exactly.
  - Visible causes: an unmapped FX line (MSFT FY2022: the 141M diff is the FX effect, the known MSFT gap), filers whose CFO/CFI/CFF lines map to a lower-ranked "continuing operations" tag in some periods, and quarter values derived from YTD lines that were tagged inconsistently.
  - This is a Stage 9/10 target.
- **`gross_profit` (207) and `subtotal:BS.total_liabilities_and_equity` (213):** these are mostly definitional. COGS excludes D&A or other cost lines that the filer's gross profit includes; L&E also has the mezzanine gap above.
- **7 company-periods have no evaluable check.** They are BBBY Q4 FY2011–FY2014, UCTT Q4 FY2021, and SMPL Q1, Q2 and Q4 of its first fiscal year (FY2017, the year of its SPAC merger). Each has only balance-sheet or per-share values and no complete set of operands. They are counted as processed, not as passes.
- **GVA FY2020 revenue (README D16), reviewed.** The latest FY2020 revenue is 3,562,459k, the original value, re-confirmed by the 2023 10-K.
  - The 2022 10-K's 3,128,879k stays in the point-in-time history, as filed.
  - None of GVA FY2020's failing checks involves FY revenue. The failures are cash roll-forwards (FY, Q1, Q4) and gross profit (Q1, Q2).
  - The Q2 gross-profit failure carries the D21 mixed-basis warning.
  - No further action is needed for D16 beyond the point-in-time record.
- **`mixed_basis` volume:** 27,283 of 158,807 derived versions are flagged.
  - 17,894 of them are TTM values: a TTM inherits the flag from any of its 7 inputs.
  - As documented, the flag also fires when a later filing repeats an unchanged comparative of the un-recast input (that doesn't create a new canonical version), so it is a warning, not proof.
  - Only 300 failed checks have a mixed-basis operand.

## Changes to earlier stages
- **Stage 6 bug fix: 12-12-12-16-week fiscal years (COST).**
  - COST's H1 is 168 days and its 9M is 252 days, outside Stage 6's YTD windows (H1 170–195, 9M 260–285).
  - Result: COST had only Q1 and FY values. There were no Q2–Q4 and no TTM for any year, and its Q4 earnings-release check had been silently skipped.
  - I found it here because COST's Q4 periods had nothing to validate.
  - **Fix:** H1 window 160–195 days, 9M window 245–285 days in `derive/periods.py`. A scan of every Tier 1 YTD duration showed COST is the only company with lengths in the widened ranges. Stub/transition periods (137, 153, 206, 220, 224 days) stay out.
  - New test: `test_12_12_12_16_week_year_gets_all_quarters`.
  - **Stage 6 rerun on the real store:**
    - 304,000 rows (158,807 derived);
    - sum check 19,689 company-line-years with 0 failures;
    - arithmetic 0 of 70,184 differ, TTM 0 of 74,684 differ;
    - no missing or early inputs;
    - **Q4 vs. earnings release 10/11. COST now matches:** its derived 16-week Q4 revenue is 95,723,000,000, and the release shows "Total revenue 95,723".
  - `reports/stage_06_sum_check.csv` and `stage_06_q4_checks.csv` were regenerated, and `reports/stage_06.md` has an addendum.
- **Stage 6, README D21:** `facts_periods` has a new `mixed_basis` column. It is true when a derived version combines a restated input (canonical version > 1) with an input filed before that restatement. Example: GVA FY2020 Q4 v2 = recast FY − original 9M. New test: `test_mixed_basis_flags_restated_input_combined_with_older_input`. Stage 6's other outputs are unchanged by this column.
- **Stage 5 output used here:** the validator's subtotal checks use the template's `complete: true` flag on parents (`config/canonical_template.yaml`, Stage 5). Only `BS.equity_total`, `BS.total_liabilities_and_equity`, `CF.net_change_cash` and `IS.gross_profit` are marked complete. Other parents (opex, current assets, …) are not checked, because filers add their own children.
- **`exceptions` table reset once during this stage.** The first Stage 7 run, made before the COST fix, wrote 1,656 exceptions from the faulty Stage 6 data. All were `open`, with no resolver, so no human input was lost. I deleted that table and rebuilt it from the fixed data. From now on the table is only added to.

## Rework after human decisions (2026-11-20)
- **D24, mezzanine equity.** A new template line, `BS.temporary_equity` (parent `BS.total_liabilities_and_equity`, not required). Candidate tags, in rank order:
  1. `TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests` (the total)
  2. `TemporaryEquityCarryingAmountAttributableToParent`
  3. `RedeemableNoncontrollingInterestEquityCarryingAmount`

  It has 328 latest values across 12 companies, and 10 component conflicts were flagged (D18 applies). In the validator:
  - `bs_balance` and the L&E subtotal now include the line; an absent line means none.
  - **First attempt:** requiring the line to be added always made 32 + 32 checks that used to pass fail, at GE and CVX. Their tagged total liabilities or equity already contain the mezzanine amount, so it was being counted twice.
  - **Final rule:** a balance passes when the mezzanine amount is counted exactly once, either as a separate line or inside the tagged totals. The result note says which (123 passing checks "incl. temporary (mezzanine) equity", 64 "already within the tagged totals"). This doesn't loosen the check: a balance that is off by any other amount still fails.
  - **Comparison with the pre-D24 results, check by check:** 0 checks went from pass to fail; 102 `bs_balance` and 103 L&E-subtotal checks went from fail to pass.
  - New tests: `test_temporary_equity_is_part_of_the_balance` and `test_temporary_equity_already_inside_the_totals_is_counted_once` (19 validator tests in total).
  - **Stages 5–7 rerun on the real store:**
    - Stage 5: 248,923 canonical rows; 17,515 disagreeing groups, all flagged, **0 silent**; median coverage unchanged at 92.7% / 93.3%.
    - Stage 6: 304,323 rows; 0 sum failures; 0 arithmetic mismatches; Q4 vs. release 10/11.
    - Stage 7: exception rate **28.2%**.
- **D25, baseline:** the official baseline is the Stage 7 all-period exception rate, now 28.2% after D24, with the per-check pass rates as secondary baselines. The recommendation said 30.2%; that was the rate before D24, and the D24 change you approved lowered it. Override this if you want 30.2% kept.
- **D26, CAT/DE:** they stay in Tier 1. Their structural failures are the expected `needs_review` load in Stage 10.
- **Open exceptions that now pass:** 269 of the 1,729 open exceptions are for checks that pass in the latest run.
  - 205 were fixed by D24.
  - 64 were created by the intermediate double-counting run above.

  The `exceptions` table is only added to, so they stay `open`. See the new decision below.

## Decisions needing human input
1. **Open exceptions whose check now passes (269).** Recommendation: in Stage 10, before the resolver runs, mark them `auto_resolved` with evidence "check passes in validation run <run_id>" and `resolver = rule`. Don't delete them. Until then the Stage 7 exception rate is computed from `validation_results`, not from open exceptions, so the baseline is not affected.

## Earlier decisions (answered 2026-11-20, see README D24–D26)
1. **Mezzanine equity:** 105 of the 207 balance-sheet failures are explained exactly. Recommendation: add a `BS.temporary_equity` line to the template (tags `TemporaryEquityCarryingAmount…`, `RedeemableNoncontrollingInterestEquityCarryingAmount`). Include it in `bs_balance` and the L&E subtotal. This is a Stage 5 config change, re-run through Stages 5–7. Alternatively, defer it to Stage 9 as a mapping gap.
2. **The exception baseline to measure Stages 9–10 against.** Recommendation: use **30.2% of company-periods** (all periods) as the official baseline, with the per-check pass rates above as secondary baselines.
3. **CAT/DE financial-services subsidiaries.** Recommendation: keep them in Tier 1 (D3), and treat their structural failures as the expected "needs_review" load in Stage 10, rather than adding industry templates now (Gate C).

## Human decisions (2026-11-20)
1. Mezzanine equity line: **approved, done** (README D24).
2. Baseline: **approved** (README D25: 28.2% after D24).
3. CAT/DE stay in Tier 1: **approved** (README D26).

## Proposed next step
Stage 8: the ground-truth evaluation harness (code is written). Run its synthetic-data validation and generate blank transcription templates for the 15–20 companies you choose. **You must transcribe the values; Claude Code must not fill them.** Then STOP and wait for approval.

## Human decision (2026-11-20, follow-up)
- Open exceptions whose check now passes: **approved**. Stage 10 marks them `auto_resolved` with evidence, and never deletes them (README D27).
