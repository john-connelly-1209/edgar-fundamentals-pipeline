# Stage 05 Report — Canonical template + deterministic mapping

## Status
PASS (2026-11-20). Run on the real store (3,511,085 `facts_raw` rows, 51 Tier 1 CIKs plus the XOM successor). Zero silent conflicts; full provenance on every canonical row; coverage baseline recorded. No LLM is used.

## What was built
- **`config/canonical_template.yaml`**: 87 canonical lines (IS / BS / CF), each with statement, period type, unit, sign convention, parent, rollup sign and `required`.
  - 30 lines are required.
  - Four parents are marked `complete: true` (their children are all of their components), for the Stage 7 subtotal checks.
  - The loader validates prefixes, enums, parent existence and parent period types.
- **`config/standard_mappings.yaml`**: 154 ordered candidate us-gaap / dei tags. Rank = precedence, so a filing's highest-ranked reported tag gives the line's value for that filing and period.
- **`src/fundamentals/mapping/standard.py`**: the deterministic mapper. Non-dimensional facts are joined to candidates on taxonomy, tag, unit and period type. It writes:
  - `data/tables/facts_canonical.parquet`: 248,578 rows. There is one row per *version* of (cik, line, period); a new version starts when a later filing's value differs. `filed_at` is the first filing that reported that version's value. Columns are `version`, `is_latest`, `derived = false`, `derivation_inputs = []`, `mapping_source = standard` and `mapping_id`, plus the full provenance (fact_id, accession, form, tag, filed_at).
  - `data/tables/mapping_conflicts.parquet`: 17,776 rows. Each row is a (filing, line, period) where a lower-ranked candidate carried a different value from the chosen one. The canonical row is flagged `conflict = true`.
  - `data/tables/tag_mappings.parquet`: 154 decisions, `source = standard`, `confidence = 1.0`.
  - `facts_canonical` is derived data, rebuilt deterministically from `facts_raw`. `facts_raw` is only read.
- **`src/fundamentals/mapping/coverage.py`**: fiscal years come from each company's original 10-K / 10-KT. A required cell (line, fiscal year) counts as filled when the latest canonical value exists for exactly that period.
- **`src/fundamentals/mapping/face.py`**: face-statement tags, taken from each company's latest 10-K R pages (the FilingSummary.xml "Statements" category). These are SEC calls through the Stage 1 client and are cached.
- **`src/fundamentals/mapping/__main__.py`**: `python -m fundamentals.mapping` builds everything, runs every check, and writes:
  - `reports/stage_05_coverage.csv`
  - `stage_05_line_coverage.csv`
  - `stage_05_unmapped_face_tags.csv`
  - `stage_05_conflicts_sample.csv`
- **`tests/test_mapping.py`**: 8 offline tests.
- **`pyproject.toml`**: `pyyaml>=6.0` added to the dependencies.

### Fixes made during this stage (before commit)
- **Coverage, linked CIKs:** the report now covers Tier 1 members only. `facts_raw` also holds XOM's successor CIK, which is not in the ticker map.
- **Coverage, "last 3 fiscal years":** it now means the 3 latest fiscal years by rank. Before, a `max − 3 years` date cutoff could count 4 years.
- **`BS.short_term_debt` precedence:** the first real run showed `LongTermDebtCurrent`, a component, ranked above `DebtCurrent`, the total.
  - `DebtCurrent` is now rank 1.
  - This changed the chosen value for filings that report the total. 107 fewer canonical rows result, because more filings now agree across periods.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Coverage table for all Tier 1 companies | 51/51 | 51/51 (`reports/stage_05_coverage.csv`) | ✅ |
| Median required-line coverage (baseline, no threshold) | reported | **92.7%** all fiscal years; **93.3%** last 3 fiscal years; min 82.0% (ORCL), max 100% (COST) | ✅ |
| Silent conflicts: (filing, line, period) groups where candidate tags disagree, counted independently of the builder, minus flagged groups | 0 | 17,505 disagreeing, 17,505 flagged, **0 silent** | ✅ |
| (cik, line, period) with more than one `is_latest` row | 0 | 0 | ✅ |
| Canonical rows missing accession / filed_at / fact_id / tag | 0 | 0 | ✅ |
| Face statements found (latest 10-K R pages) | 51/51 | 51/51 | ✅ |
| `facts_raw` untouched | ledger verifies | `verify()` = [], 3,511,085 rows, no `.tmp` files | ✅ |

Test suite: **176 passed, 0 failed, 0 skipped** (full suite, including the live SEC tests). `ruff check` and `ruff format --check` are clean.

### Required-line coverage by line (all fiscal years)
| Line | Coverage | Companies with any value |
|---|---|---|
| IS.sga | 66.3% | 33 |
| BS.total_liabilities | 69.3% | 38 |
| BS.long_term_debt | 77.0% | 45 |
| IS.operating_income | 80.9% | 45 |
| CF.dna | 81.5% | 44 |
| IS.interest_expense | 82.7% | 45 |
| IS.cogs | 82.9% | 46 |
| BS.accounts_payable | 85.7% | 44 |
| 22 other lines | 93.0–100% | 49–51 |

The full list is in `reports/stage_05_line_coverage.csv`.

### Lowest-coverage companies
| Company | All fiscal years | Last 3 years |
|---|---|---|
| ORCL | 82.0% | 80.0% |
| DE | 82.5% | 75.6% |
| GE | 82.9% | 83.3% |
| XOM | 83.5% | 83.3% |
| BBBY | 86.9% | 93.3% |
| NKE | 87.5% | 90.0% |
| SMPL | 87.7% | 93.3% |
| GOOGL | 88.5% | 93.3% |

## Sample output
AAPL, FY2025 (2024-09-29 to 2025-09-27), from `facts_canonical`:
```
line             value              tag                                                  accession             form  filed_at          v  latest  conflict
BS.total_assets  359,241,000,000    Assets                                               0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
CF.cfo           111,482,000,000    NetCashProvidedByUsedInOperatingActivities           0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
IS.cogs          220,960,000,000    CostOfGoodsAndServicesSold                           0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
IS.eps_diluted   7.46               EarningsPerShareDiluted                              0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
IS.net_income    112,010,000,000    NetIncomeLoss                                        0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
IS.revenue       416,161,000,000    RevenueFromContractWithCustomerExcludingAssessedTax  0000320193-25-000079  10-K  2025-10-31 06:01Z 1  True    False
```
A flagged conflict (AAPL 10-K 0000320193-26-000026, period ending 2026-09-26):
```
BS.intangibles: chosen IntangibleAssetsNetExcludingGoodwill = 25,700,000,000; other FiniteLivedIntangibleAssetsNet = 24,161,000,000
```

## Issues and edge cases found
- **Most conflicts are expected disagreements between a total and a narrower tag.** In these cases the top-ranked tag is the right one for the line:

  | Line | Chosen tag | Other tag | Conflicts | Companies |
  |---|---|---|---|---|
  | CF.net_income | `ProfitLoss` (incl. NCI) | `NetIncomeLoss` | 4,763 | 29 |
  | IS.other_nonoperating | `OtherNonoperatingIncomeExpense` | `NonoperatingIncomeExpense` | 1,666 | 13 |
  | CF.cash_end | cash incl. restricted cash | `CashAndCashEquivalentsAtCarryingValue` | 1,434 | 26 |
  | BS.intangibles | total intangibles | finite-lived only | 1,225 | 27 |
  | IS.revenue | `Revenues` | contract revenue or `SalesRevenueNet` | 1,341 | — |

  All of these are flagged, not silently chosen. Stage 7's identities test the chosen value. Note that `IS.other_nonoperating` ranks the narrower tag first, so it is the exception in this table: its chosen value may leave out part of non-operating income.
- **Filings that report only components of a line.** About 950 `BS.short_term_debt` conflicts come from filings that tag `LongTermDebtCurrent` plus `ShortTermBorrowings` or `CommercialPaper`, but no `DebtCurrent` total. The mapper picks the highest-ranked component, so short-term debt is understated for those filings. Summing components is a judgment rule, not a rank, and is not done here (see Decision 1).
- **Low `IS.sga` coverage (66%).** 18 companies never tag `SellingGeneralAndAdministrativeExpense`. They report S&M and G&A separately, or use a company-specific opex structure. The same pattern explains `BS.total_liabilities` (69%): many filers don't tag `Liabilities` on the face. These are coverage gaps, not estimated values (see Decision 2).
- **Unmapped face-statement tags:** 3,819 in total (451 company extensions).
  - 922 are `…Abstract` / `RollForward` headers, which carry no values.
  - That leaves 2,897 (412 extensions) with values. Most are lines the template deliberately leaves out: OCI, share counts authorized/issued, par values, working-capital changes (`IncreaseDecreaseIn…`) and other investing/financing items.
  - Most extension-heavy: PLUG 45, GE 22, GVA 16, ORCL 15. These are candidates for the Stage 9 LLM mapper.
- **Coverage matched the offline trial** (92.7% / 93.3%). The filing-XBRL rows added in the Stage 3 rework mostly duplicate companyfacts values for non-dimensional us-gaap tags, so they add few new cells. Extension tags aren't in the standard mapping. 270 more conflicts were flagged than in the trial (17,505 vs 17,235 groups).
- **DuckDB / pytz:** fetching TIMESTAMPTZ into Python still needs `strftime` or Arrow (README handoff note). Pipeline code is unaffected.

## Changes to earlier stages
- None to Stage 0–4 code or data. `facts_raw` is unchanged; the ledger verifies.
- `pyproject.toml`: `pyyaml>=6.0` added (a Stage 5 dependency).

## Decisions needing human input
1. **Component-only filings** (for example `LongTermDebtCurrent` + `CommercialPaper` with no `DebtCurrent`). Recommendation: leave the Stage 5 mapper rank-only, as the stage asks. Add a "sum of components when the total is absent" rule in Stage 9 or 10. It would be logged as `mapping_source = rule`, with each component's fact_id in `derivation_inputs`.
2. **SG&A and total liabilities gaps.** Recommendation: don't compute them here. Leave them for the Stage 9 LLM mapper, which can map company opex lines, and for a later `rule` mapping. One example is total liabilities = total L+E − total equity − mezzanine, a clear identity with all inputs from the same filing.
3. **`IS.other_nonoperating` precedence:** it ranks `OtherNonoperatingIncomeExpense` above the broader `NonoperatingIncomeExpense`. Recommendation: keep it, since "other" is the narrower line the template intends. Confirm.

## Proposed next step
Stage 6: run `python -m fundamentals.derive` (Q4 derivation, de-cumulating YTD amounts, TTM, and point-in-time `filed_at` on derived values) on the real store. Then STOP and wait for approval.

## Human decisions (2026-11-20)
1. Component-only filings: **approved**. Stage 5 stays rank-only. Add a "sum of components when the total is absent" rule in Stage 9 or 10, with `mapping_source = rule` and each component's fact_id in `derivation_inputs` (README D18).
2. SG&A and total liabilities gaps: **approved**. Not computed in Stage 5. Leave them to the Stage 9 LLM mapper plus a later `rule` mapping, for example total liabilities = total L+E − total equity − mezzanine, with all inputs from the same filing (README D19).
3. `IS.other_nonoperating` precedence: **approved**. Keep `OtherNonoperatingIncomeExpense` above `NonoperatingIncomeExpense` (README D20).
