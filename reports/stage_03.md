# Stage 03 Report — Raw fact ingestion

## Status
PARTIAL (downgraded by human, 2026-11-20). Custom/extension taxonomies are not yet ingested; see README decision log D8.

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
