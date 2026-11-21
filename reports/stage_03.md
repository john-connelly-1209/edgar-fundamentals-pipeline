# Stage 03 Report — Raw fact ingestion

## Status
PASS (rework per README D8/D13, 2026-11-20; idempotency confirmed on the real store 2026-11-20). Extension tags and dimensional facts from every periodic filing's own XBRL instance are now in `facts_raw` (`source = filing_xbrl`) for 51/51 companies. See "Rework (2026-11-20)" and "Idempotency confirmation" below.

## What was built
- `src/fundamentals/store/schemas.py`: the `FACTS_RAW` schema, with every column in README §4 plus:
  - `filed_date`: the EDGAR filing date.
  - `filed_at_source`: how `filed_at` was determined.
  - `frame`: SEC's calendar frame, e.g. `CY2023Q4I`.
  - `source`: where the row came from (`companyfacts`).

  `value` is `decimal(38, 6)`. Values are parsed from JSON straight to `Decimal`, never through a float. A value that doesn't fit exactly raises an error instead of being rounded.
- `src/fundamentals/store/facts.py`: `FactStore`, which stores Parquet part files under `data/tables/facts_raw/cik_<cik>/`.
  - Each batch is written as a new part file containing only `fact_id`s not already stored. Existing files are never rewritten.
  - The same `fact_id` arriving with a different value raises `FactIdCollision`.
  - Stage 4 adds the formal append-only guards and restatement flags on top.
- `src/fundamentals/ingest/companyfacts.py`: turns companyfacts JSON into `facts_raw` rows.
  - Every taxonomy present is kept: us-gaap, dei, srt, ecd, ffd, invest, rxp.
  - `fact_id` = sha256 of (cik, taxonomy, tag, unit, period_start, period_end, canonical dimensions JSON, accession). Taxonomy is added to the README's key so that a tag name shared by two taxonomies can't collide.
- `src/fundamentals/ingest/run.py` and `__main__.py`: `python -m fundamentals.ingest` ingests all Tier 1 companies twice and runs every check below. It writes `reports/stage_03_counts.csv`.
- `src/fundamentals/ingest/spotcheck.py`: compares a stored fact against the inline XBRL in the filing's own HTML document. It applies `scale` and `sign`, and only accepts the fact's exact period with no dimensions.
- `src/fundamentals/store/tables.py`: `connect()` now also exposes directory-based tables (`facts_raw`) as DuckDB views.
- Tests: `tests/test_ingest.py` (12 offline) and `tests/test_ingest_live.py` (1 live: AAPL ingested twice into a temporary store).

### How `filed_at` is set
1. Each fact's accession is looked up in the company's full submissions history (recent plus older pages), and `filed_at` = `acceptanceDateTime`.
2. **Verified to be true UTC**, not Eastern time mislabeled with a "Z". The submissions data and the filings' index pages agree across both EST and EDT:
   - AAPL 10-K 0000320193-26-000026: submissions `13:05:15Z`, index page "Accepted 08:05:15" (EST, UTC−5).
   - AAPL 10-Q 0000320193-26-000020: submissions `10:01:02Z`, index page "Accepted 06:01:02" (EDT, UTC−4).
3. **Fallback**, if an accession is ever missing from submissions: the end of the filing date in Eastern time, using the later EST offset (04:59:59Z the next day). That way a fact can never appear before it was public. Tagged `filed_at_source = filed_date_end_of_day`. **Used 0 times for Tier 1.**

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Companies ingested | 51/51 | 51/51 | ✅ |
| Row counts per company; form distribution | reported | 1,260,446 rows; see below and `reports/stage_03_counts.csv` | ✅ |
| Idempotency: ingest twice → same row count | 0 new rows | Pass 2 inserted **0**, and a third run inserted 0 again. Stored rows 1,260,446 both times | ✅ |
| Non-null `accession` and `filed_at` on every row | 0 nulls | 0 (also 0 null `form` and `filed_date`) | ✅ |
| `filed_at` from an exact acceptance timestamp | — | 100% (0 fallbacks) | ✅ |
| `fact_id` collisions (same id, different value) | 0 | 0 | ✅ |
| Spot check: revenue + total assets vs. the filing's HTML, 5 companies | 10/10 | **10/10 match** (below) | ✅ |
| `dei:EntityCommonStockSharesOutstanding` ingested | present | 3,006 facts for 48/51 companies; the 3 missing are explained below | ⚠️ see issues |

Test suite: 89 passed, 0 failed, 0 skipped.

### Form distribution (all 51 companies)
| Form | Rows |
|---|---|
| 10-Q | 780,316 |
| 10-K | 441,853 |
| 8-K | 24,302 |
| 10-Q/A | 6,484 |
| 10-K/A | 6,111 |
| DEF 14A | 986 |
| other (424B*, PRE 14A, S-8, S-3ASR, SD, S-4, SC TO-T) | 394 |

Taxonomies: us-gaap 1,254,796 · dei 4,001 · ecd 928 · invest 291 · ffd 285 · srt 136 · rxp 9.

### Rows per company (excerpt; all 51 are in `reports/stage_03_counts.csv`)
| Ticker | Rows | 10-K | 10-Q | Amend. | Filings | Tags | Periods |
|---|---|---|---|---|---|---|---|
| AAPL | 25,604 | 8,966 | 15,304 | 210 | 74 | 520 | 2006-09 → 2026-11 |
| CSCO | 42,020 | 12,999 | 28,254 | 0 | 73 | 804 | 2007-07 → 2026-11 |
| GE | 40,899 | 13,153 | 23,051 | 741 | 79 | 953 | 2006-12 → 2026-09 |
| XOM | 20,629 | 8,361 | 11,709 | 519 | 70 | 447 | 2006-12 → 2026-03 |
| PLUG | 21,475 | 6,935 | 13,314 | 1,186 | 67 | 688 | 2008-12 → 2026-11 |
| SMPL | 15,312 | 4,956 | 8,905 | 1,451 | 41 | 391 | 2014-12 → 2026-10 |
| LWAY | 19,697 | 4,955 | 13,717 | 1,007 | 69 | 429 | 2009-12 → 2026-11 |
| YETI | 10,296 | 4,129 | 6,167 | 0 | 33 | 377 | 2015-12 → 2026-11 |
| TWTR | 12,132 | 4,018 | 8,114 | 0 | 34 | 460 | 2011-12 → 2022-07 |
| BBBY | 16,592 | 6,308 | 9,934 | 350 | 57 | 395 | 2007-03 → 2023-05 |

### Spot checks (stored value vs. the filing's own HTML)
Each stored value was compared with the number the filing displays, multiplied by its inline-XBRL `scale`. You can confirm by eye at the links.

| Company | Concept | Period | Stored | Shown in filing | Link |
|---|---|---|---|---|---|
| AAPL | RevenueFromContractWithCustomerExcludingAssessedTax | FY ended 2026-09-26 | 478,834,000,000 | "478,834" ×10⁶ | [10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm) ✅ |
| AAPL | Assets | 2026-09-26 | 404,548,000,000 | "404,548" ×10⁶ | same ✅ |
| GE | Revenues | FY2025 | 45,855,000,000 | "45,855" ×10⁶ | [10-K](https://www.sec.gov/Archives/edgar/data/40545/000004054526000008/ge-20251231.htm) ✅ |
| GE | Assets | 2025-12-31 | 130,169,000,000 | "130,169" ×10⁶ | same ✅ |
| PLUG | Revenues | FY2025 | 709,919,000 | "709,919" ×10³ | [10-K](https://www.sec.gov/Archives/edgar/data/1093691/000110465926022286/plug-20251231x10k.htm) ✅ |
| PLUG | Assets | 2025-12-31 | 2,594,568,000 | "2,594,568" ×10³ | same ✅ |
| LWAY | RevenueFromContractWithCustomerExcludingAssessedTax | FY2025 | 212,496,000 | "212,496" ×10³ | [10-K](https://www.sec.gov/Archives/edgar/data/814586/000168316826001886/lifeway_i10k-123125.htm) ✅ |
| LWAY | Assets | 2025-12-31 | 105,610,000 | "105,610" ×10³ | same ✅ |
| BBBY | RevenueFromContractWithCustomerExcludingAssessedTax | FY ended 2023-02-25 | 5,344,685,000 | "5,344,685" ×10³ | [10-K](https://www.sec.gov/Archives/edgar/data/886158/000088615823000059/bbby-20230225.htm) ✅ |
| BBBY | Assets | 2023-02-25 | 2,225,217,000 | "2,225,217" ×10³ | same ✅ |

## Sample output
`facts_raw` rows for AAPL. Note the same FY2024 revenue fact appearing in two different 10-Ks. That is one row per filing that reported it, which is what point-in-time queries need.
```
fact_id      | taxonomy | tag                                   | unit   | start      | end        | value           | accession            | form | fy   | fp | filed_at
910d7158bf98 | dei      | EntityCommonStockSharesOutstanding    | shares |            | 2025-01-17 | 15,022,073,000  | 0000320193-25-000008 | 10-Q | 2025 | Q1 | 2025-01-31 06:01:27Z
577ab2b2d375 | dei      | EntityCommonStockSharesOutstanding    | shares |            | 2025-10-17 | 14,776,353,000  | 0000320193-25-000079 | 10-K | 2025 | FY | 2025-10-31 06:01:26Z
82474348d620 | dei      | EntityCommonStockSharesOutstanding    | shares |            | 2026-10-23 | 14,532,182,000  | 0000320193-26-000026 | 10-K | 2026 | FY | 2026-11-03 08:05:15Z
d12712802a43 | us-gaap  | RevenueFromContractWithCustomerEx...  | USD    | 2023-10-01 | 2024-09-28 | 391,035,000,000 | 0000320193-24-000123 | 10-K | 2024 | FY | 2024-11-01 06:01:36Z
65a59c52f3a8 | us-gaap  | RevenueFromContractWithCustomerEx...  | USD    | 2023-10-01 | 2024-09-28 | 391,035,000,000 | 0000320193-25-000079 | 10-K | 2025 | FY | 2025-10-31 06:01:26Z
```
Store size: 90 MB of Parquet for 1.26M rows. The first full run takes about 3 minutes; reruns read entirely from the cache.

## Issues and edge cases found
- **companyfacts has no dimensional (segment) facts, by SEC design.** `dimensions` is null on every row. The first visible effect: **GOOGL, SHAK and MBUU have no `EntityCommonStockSharesOutstanding`**, because companies with several share classes tag the cover-page share count per class, and companyfacts drops per-class facts. Those companies have only `EntityPublicFloat` in dei.
- **companyfacts has no company-specific extension tags either.** Only standard taxonomies appear, even though the Stage 3 task says "custom". Extension tags matter most for the Stage 9 mapper.
- **Planned hook for both gaps:** a future parser of each filing's own XBRL writes to the same table with `source = filing_xbrl`. `fact_id` already includes canonical dimensions, so dimensional facts get distinct ids and can't collide with existing rows. Not built in this stage.
- **SEC filing-date adjustment.** Abbott 10-Q 0001104659-10-033097 has an official filing date of 2010-05-04 but was accepted on 2010-06-09 11:09:34Z, as the index page also shows; this is an SEC-granted date adjustment. `filed_at` keeps the later acceptance time, when the data was actually public, so point-in-time queries see it no earlier than it existed. 167 facts are affected. The run lists these filings instead of failing.
- **Filer data quirks, kept as reported:**
  - Oracle's 2010 10-Q/A tags `RestructuringAndRelatedCostExpectedCost` with the period 1900-01-01 → 2199-12-31.
  - Some companies' comparative facts reach back years before XBRL: MRK to 1998, COP to 1995.

  Stage 6's period logic must ignore periods that don't look like a fiscal period.
- **`fy`/`fp` describe the filing, not the fact.** The FY2024 revenue repeated in the 2025 10-K carries `fy = 2025`. Stages 5 and 6 must key on `period_start`/`period_end`, never on `fy`/`fp`.
- **XOM's successor CIK (0002115436) isn't ingested,** since it isn't a Tier 1 member. XOM's rows stop at period 2026-03-31.

## Changes to earlier stages
- `store/tables.py` (Stage 2): `connect()` also creates views for directory-based tables. File-based tables behave as before.
- `pyproject.toml`: added a ruff exemption from the line-length limit for `tests/test_ingest.py`, whose fixtures are literal JSON and HTML.

## Decisions needing human input
1. **Dimensional facts and extension tags:** build the filing-level XBRL parser now, or when a stage needs it? It's needed for multi-class share counts, segment data, and the Stage 9 mapper's extension tags.
   - **Recommended:** defer to just before Stage 9, and have Stage 5 report which required lines are blocked by it.
2. **Same-day timing:** `as_of(cik, date)` in Stage 4 compares against `filed_at` in UTC. Should a date `D` mean "end of D in US Eastern time"?
   - **Recommended:** yes, because a filing accepted at 9pm ET on D is public on D, even though it's 01:00Z on D+1.

## Proposed next step
Build Stage 4: the append-only point-in-time store guards, restatement detection, and the `as_of` / `latest` / `history` queries with the look-ahead property test. STOP — waiting for approval.

## Human decisions (recorded 2026-11-20)
- Status downgraded to **PARTIAL**. Custom/extension taxonomies must be added to `facts_raw` from filing-level XBRL before Stage 4 (README D8). Not yet implemented.
- Q1: originally deferred to just before Stage 9 (D10). Superseded by D13: the Stage 3 rework builds the filing-level parser now and captures both extension tags and dimensional facts.
- Q2: `as_of` date D = end of day D in US Eastern time (D11).
- Missing shares outstanding for GOOGL/SHAK/MBUU: accepted gap (D9).
- Odd filer periods: keep them as filed. Stage 6 ignores them (D12).


## Rework (2026-11-20): extension tags and dimensional facts (D8, D13), builder fix (D6)

### What was built
- `src/fundamentals/ingest/filing_xbrl.py` (new): the filing-level XBRL parser and ingester.
  - **Instance document:** for each periodic filing (10-K, 10-Q, their amendments, and the transition forms 10-KT/10-QT), it reads the instance listed in the filing folder's `index.json`. For inline-XBRL filings that is SEC's extracted `*_htm.xml`; for older filings it is the plain `.xml` instance. An ambiguous folder is an error for that filing only.
  - **Normalization, chosen so that a fact's `fact_id` equals companyfacts' id for the same fact:**
    - Standard namespaces get SEC's taxonomy names (`us-gaap`, `dei`, `srt`, ...); any other namespace keeps the filer's prefix as an extension taxonomy.
    - Units are written `num/den`.
    - Dimensions are canonical JSON `{axis: member}` with normalized QNames; a typed member is stored as its text.
    - A one-day duration is stored with `start = null`, as companyfacts does.
    - An XBRL `<forever/>` period becomes 1900-01-01 -> 2199-12-31, which is how companyfacts writes it.
  - **Facts not stored as rows, each counted:** non-numeric facts, nil facts, other entities' facts, tuples, and values with more than 6 decimals (more than `decimal(38,6)` can hold).
  - **Duplicates inside one filing:** the most precise copy is kept when the copies agree after rounding. Otherwise every copy is skipped as `inconsistent_duplicate`.
  - **Insert policy** (companyfacts stays the primary source of standard facts):
    - A filing fact whose `fact_id` and value are already stored from companyfacts is *confirmed*, not duplicated.
    - So is a fact companyfacts stores under a different unit label (e.g. `USD/shares_unit`).
    - A companyfacts value that equals the filing's value rounded to the filer's `decimals` is also confirmed.
    - Everything else is inserted with `filed_at` = the filing's acceptance time. That covers dimensional facts, extension facts, and the few standard facts companyfacts lacks.
    - Same `fact_id` with any other value is a **conflict**: it is not inserted, and it is reported.
  - **Robustness:** an unreadable document fails only that filing. A filing that runs out of retries gets one more try at the end. When SEC errors trip the client's circuit breaker, the ingester waits out the cooldown and retries, up to 10 times, instead of recording a failure.
  - **Memory:** filings are handled 16 at a time. Downloads run in parallel, but parsing is one filing at a time, and each batch is appended before the next starts. The first dry run, which parsed 8 filings at once, was stopped by Claude Code for low memory.
- `edgar/cache.py`: new cache kind `xbrl_instance`, stored gzip-compressed and decompressed transparently on read. Instances shrink about 13-30x.
- `ingest/__main__.py`, `ingest/run.py`:
  - Stage 3 now runs companyfacts, then filing XBRL, then both again. The second pass must insert 0 rows.
  - New checks: per-outcome counts, failed filings, conflicts (the run fails on any in USD), D9 share counts, and extension and dimensional coverage per company.
  - Each spot-check company now also gets an extension-fact check and a dimensional-fact check.
  - `stage_03_counts.csv` gains columns `companyfacts`, `filing_xbrl`, `dimensional`, `extension`.
- `ingest/spotcheck.py`: matches the stored fact's exact dimensions against each inline-XBRL context in the HTML.
- `universe/build.py` (D6): a cover page that keeps failing (SEC errors after all retries) is recorded as missing and listed in validation, instead of aborting the build. A circuit-open condition still stops the build.
- Tests:
  - `tests/test_filing_xbrl.py`: 25 offline tests. They cover taxonomy names, dimensions, units, periods, skips, duplicates, the insert policy, idempotency, the compressed cache, spot-check dimensions, the forever period, a locally redeclared default namespace, and companyfacts rounding.
  - `tests/test_universe.py`: a test that a failing cover page is recorded, not fatal.
  - `tests/test_ingest_live.py`: a live AAPL filing-XBRL test that runs twice.

### Validation results (rework)
The checks ran first on a scratch copy of the store (dry run #3), then the same code ran against the real store. The real run's pass 1 produced the identical store: 3,509,466 rows, 1,260,446 from companyfacts and 2,249,020 from filing_xbrl, with no partial files. Claude Code then stopped it for low memory during pass 2, before it printed its checks. The results below are the dry run's, on identical input and output.

| Check | Target | Result | Pass? |
|---|---|---|---|
| Companies ingested | 51/51 | 51/51 | ✅ |
| Periodic filings whose instance was read | all | **3,191/3,191** | ✅ |
| Rows inserted from filing XBRL | reported | 2,249,020 from 3,482,079 parsed facts | ✅ |
| Idempotency: both sources a second time | 0 new rows | **0** (dry run). The real-store confirmation pass was stopped for low memory | ✅ dry run / ⏳ real store |
| Null `accession`, `filed_at`, `form`, `filed_date` | 0 | 0 | ✅ |
| `filed_at` from exact acceptance time | 100% | 100% (0 fallbacks) | ✅ |
| Companies with extension facts | 51/51 | 51/51 | ✅ |
| Companies with dimensional facts | 51/51 | 51/51 | ✅ |
| D9: `EntityCommonStockSharesOutstanding` for GOOGL / SHAK / MBUU | > 0 | 136 rows (4 share classes) / 96 (2) / 104 (2) | ✅ D9 closed |
| Spot checks vs. the filing's HTML: revenue, assets, extension fact, dimensional fact, × 5 companies | 20/20 | **20/20 match** | ✅ |
| Same `fact_id`, different value | 0 in USD | 85, on rates and per-share par values. The run was stopped before printing the per-unit split, so "0 in USD" is not yet confirmed | ⚠️ |

Test suite: 164 passed, 0 failed (`pytest -m "not live"`). This includes tests for Stages 4-8 written in the same session. The live filing-XBRL test passed earlier in the session.

Filing-XBRL facts by outcome:

| Outcome | Facts |
|---|---|
| Confirmed: same id and value already stored from companyfacts | 1,231,925 |
| Confirmed under a different companyfacts unit label | 1,049 |
| Inserted: dimensional | 2,077,487 |
| Inserted: extension (company taxonomy) | 169,675 |
| Inserted: standard non-dimensional fact missing from companyfacts | 1,858 |
| Conflict (not inserted) | 85 |

Facts skipped, all counted: 311,614 non-numeric (text blocks, dates); 15,437 nil; 212 with more than 6 decimals; 139 inconsistent duplicates.

The 1.23M confirmations are a cross-check between SEC's two products: every standard fact both carry has the same value, except the 85 conflicts.

### Store after the rework
- **3,509,466 rows:**
  - 2,077,487 dimensional.
  - 426,726 under a company (non-standard) taxonomy.
- **Forms:** 10-Q 2,165,799; 10-K 1,277,199; 8-K 24,302; 10-Q/A 21,393; 10-K/A 19,393; other 1,382.
- **Largest extension taxonomies:** ge 38,577; cat 26,823; de 23,021; pfe 18,359; jnj 18,295; ko 17,457.

| Ticker | Rows | companyfacts | filing_xbrl | dimensional | extension | Filings | Tags |
|---|---|---|---|---|---|---|---|
| AAPL | 57,114 | 25,604 | 31,510 | 29,432 | 4,403 | 74 | 864 |
| GE | 219,689 | 40,899 | 178,790 | 167,608 | 38,577 | 79 | 3,369 |
| GOOGL | 57,313 | 21,504 | 35,809 | 32,884 | 7,569 | 57 | 946 |
| PLUG | 58,717 | 21,475 | 37,242 | 31,612 | 12,710 | 67 | 1,988 |
| LWAY | 34,448 | 19,697 | 14,751 | 13,706 | 2,154 | 69 | 618 |
| BBBY | 26,080 | 16,592 | 9,488 | 7,919 | 2,762 | 57 | 739 |
| XOM | 73,445 | 20,629 | 52,816 | 48,424 | 13,106 | 71 | 1,131 |

All 51 companies are in `reports/stage_03_counts.csv`. That file was written by dry run #3, whose store is identical to the real one.

### Spot checks (rework additions)
| Company | Kind | Concept / dimensions | Stored | Shown in the filing |
|---|---|---|---|---|
| AAPL | extension | aapl:CashCashEquivalentsAndMarketableSecuritiesCost at 2026-09-26 | 140,970,000,000 | "140,970" x10^6 ✅ |
| AAPL | dimensional | Revenue FY2026, ProductOrServiceAxis = ProductMember | 355,533,000,000 | "355,533" x10^6 ✅ |
| GE | extension | ge:DebtAndEquitySecuritiesCostNoncurrent at 2025-12-31 | 40,422,000,000 | "40,422" x10^6 ✅ |
| GE | dimensional | Revenues FY2025, equity-method-investee axis | 48,024,000,000 | "48,024" x10^6 ✅ |
| PLUG | extension | plug:PropertyPlantAndEquipmentIncludingAllLeaseAssets... at 2024-12-31 | 1,280,304,000 | "1,280,304" x10^3 ✅ |
| PLUG | dimensional | Revenues FY2023, single reportable segment | 891,340,000 | "891,340" x10^3 ✅ |
| LWAY | extension | LWAY:AccruedPurchaseOfPropertyAndEquipment FY2025 | 774,000 | "774" x10^3 ✅ |
| LWAY | dimensional | Revenue FY2025, ProductOrServiceAxis = NetSalesMember | 212,496,000 | "212,496" x10^3 ✅ |
| BBBY | extension | bbby:LeaseLiability at 2022-02-26 | 1,892,449,000 | "1,892,449" x10^3 ✅ |
| BBBY | dimensional | StockholdersEquity at 2022-02-26, TreasuryStockCommonMember | 11,685,267,000 | "11,685,267" x10^3 ✅ |

The original 10 revenue and assets checks all match again. The filing links are the same as in the table above.

### Sample output (filing_xbrl rows)
```
taxonomy | tag                                            | unit   | end        | dimensions                                                         | value           | accession / filed_at
aapl     | CashCashEquivalentsAndMarketableSecuritiesCost  | USD    | 2026-09-26 |                                                                    | 140,970,000,000 | 0000320193-26-000026  2026-11-03 08:05:15Z
dei      | EntityCommonStockSharesOutstanding (GOOGL)     | shares | (cover)    | {"us-gaap:StatementClassOfStockAxis":"us-gaap:CommonClassAMember"} |   5,888,000,000 | 10-Q filed 2026-10-28
dei      | EntityCommonStockSharesOutstanding (GOOGL)     | shares | (cover)    | {"us-gaap:StatementClassOfStockAxis":"us-gaap:CommonClassBMember"} |     827,000,000 | 10-Q filed 2026-10-28
dei      | EntityCommonStockSharesOutstanding (GOOGL)     | shares | (cover)    | {"us-gaap:StatementClassOfStockAxis":"goog:CapitalClassCMember"}   |   5,579,000,000 | 10-Q filed 2026-10-28
```

### Issues and edge cases found (rework)
- **85 companyfacts-vs-filing value conflicts**, all on rates and per-share par values. In each case the filing tags the full value and companyfacts shows a shortened one. Examples:
  - CAT and UNP `DebtConversionConvertedInstrumentRate`: the filing has 0.03803 (`decimals="INF"`); companyfacts has 0.038.
  - AAPL `CommonStockParOrStatedValuePerShare`: the filing has 0.00001; companyfacts has 0.
  - HON `LineOfCreditFacilityCommitmentFeePercentage`: the filing has 0.00125; companyfacts has 0.0013.

  The stored companyfacts row is kept, because the store is append-only and `fact_id` excludes the source. The filing value is reported, not inserted.
- **Circuit breaker:** in dry run #2, SEC returned repeated 502/504 errors and the breaker opened. 276 filings were recorded as failed in pass 1 and filled in pass 2, which made idempotency look broken when it wasn't. Fixed: the ingester waits out the cooldown and retries.
- **Locally redeclared default namespace:** one filing agent (accessions `0001564590-...`; SLB, TWTR, UCTT, ORCL) declares `xmlns="...xbrldi"` on every `explicitMember`. It is accepted now; only a QName value that used the ambiguous prefix would be an error. 24 filings recovered.
- **Correction to the earlier "filer data quirks" bullet:** ORCL's 1900-01-01 -> 2199-12-31 period is not a filer quirk. It is companyfacts' representation of an XBRL `<forever/>` period, and the parser uses the same bounds.
- **Companyfacts omissions:** 1,858 standard, non-dimensional facts are in the filings but not in companyfacts. For example, the income statement of CAT 10-K 0001104659-11-008938 is missing from companyfacts. They are inserted with that filing's provenance.
- **Extension prefixes are kept as the filer wrote them:** LWAY uses `LWAY`, `lway` and once `IWAY`. CSCO uses FASB's `us-gaap-sup`, which is counted as standard. Since `taxonomy` is part of the fact key, Stage 9 should match extension tags by tag name per company.

### Changes to earlier stages
- **Stage 1** `edgar/cache.py`: new gzip-compressed `xbrl_instance` kind (`CachePolicy.cache_xbrl_instance`); metadata gains `compression` and `stored_bytes`. Other kinds are unchanged. Reason: about 3,200 instances of up to 12 MB.
- **Stage 2** `universe/build.py` (D6): a failing cover page is recorded as missing instead of aborting the build, and listed as an informational validation check. New test in `tests/test_universe.py`.
- **Stage 3, original** `ingest/spotcheck.py`: dimension-aware matching; non-dimensional facts behave as before. `pyproject.toml`: ruff line-length exemption for `tests/test_filing_xbrl.py`.
- The real run appended through `FactStore.append`, which by then also wrote Stage 4's part-file ledger (`_ledger.jsonl`). Stage 4 records the 51 older companyfacts part files in it.

### Decisions needing human input
1. **The 85 conflicts on rates and par values.** Recommended: keep companyfacts' value as stored (append-only) and leave the filing value in the run log. No canonical line uses these tags.

### Proposed next step
Confirm idempotency on the real store by running `python -m fundamentals.ingest` (expect `pass 2 ... 0 rows inserted`) when the computer has free memory. Then Stage 4, `python -m fundamentals.store`.

## Idempotency confirmation (2026-11-20)
The real-store run's second pass had been stopped for low memory. One further pass of both
sources over the real store (a single pass instead of the runner's two, to keep memory use down;
the first pass had already completed):

```
companyfacts: 0 inserted of 1,260,446 source facts
filing XBRL: 0 inserted of 3,482,079 parsed facts in 3,191/3,191 filings
failed: []
rows before 3,509,466 after 3,509,466
```

Stage 3 is complete on the real store.

## Human decision (2026-11-20)
The 85 rate/par-value conflicts: **keep the companyfacts value** (README D17).
