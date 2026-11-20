# Stage 02 Report — Universe and identifiers

## Status
PASS (51-company list approved by human, 2026-11-20; see README decision log D3)

## What was built
- `src/fundamentals/universe/`
  - `filings.py`: a company's complete filing list from the submissions API, including the older-filings pages.
  - `cover.py`: reads trading symbols from each filing's XBRL cover page (SEC's rendered `R1.htm`, or `R1.xml` for 2009–2011 filings).
    - **Joint filings:** each symbol is credited to the CIK of the section it appears in. In the Dow Inc. / Dow Chemical joint 10-K, `DOW` goes to Dow Inc., never to Dow Chemical.
    - **Junk filtering:** filer junk seen on real cover pages is dropped (`0`, `CUSIP—718507BK1`), and combined cells like `GOOG, GOOGL` are split.
  - `history.py`:
    - Builds runs of consecutive filings showing each (ticker, CIK) pair.
    - Merges them with SEC's current ticker-file snapshot.
    - `resolve(ticker, date)` returns the CIK(s) holding a ticker on a given date.
  - `status.py`: a fixed rule for active / bankrupt / acquired / delisted.
    - **active:** a periodic report within 15 months, and no Form 15 after it.
    - **bankrupt:** otherwise, an 8-K Item 1.03 within the last 3 years of filings.
    - **acquired:** otherwise, an 8-K Item 5.01 within the last year.
    - **delisted:** everything else.
    - The evidence (accession and item) is stored on each row.
  - `build.py` and `__main__.py`: `python -m fundamentals.universe` builds everything, writes the tables and `reports/stage_02_universe.csv`, and prints the validation checks.
- `src/fundamentals/store/schemas.py` and `tables.py`: Arrow schemas for `companies`, `ticker_history` and `index_membership`; Parquet read/write under `data/tables/`; DuckDB views.
- `config/universe_tier1.csv`: the proposed 50 companies, with category and notes. Delisted members carry an `as_of` date on which their ticker was valid.
- `config/reference_ciks.csv`: four non-Tier-1 CIKs used only to validate ticker reuse (the LB and XOM pairs).
- **Tables built:**
  - `companies`: 54 rows (50 Tier 1 + 4 reference).
  - `ticker_history`: 10,545 rows. 202 come from cover pages, 51 of those also confirmed by today's SEC snapshot; 10,343 come from the snapshot only.
  - `index_membership`: schema only, 0 rows.
- **Tests:** `tests/test_universe.py` (23 offline tests) and `tests/test_universe_live.py` (4 live tests).
- **New dependencies:** `pyarrow`, `duckdb`.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Every Tier 1 company resolves to exactly one CIK (the listed one) | 50/50 | 50/50 | ✅ |
| A reused ticker maps to different CIKs in different date ranges | ≥ 1 case | **LB:** L Brands 0000701985 (2014-03 to 2021-06), then LandBridge 0001995807 (2024-08 onward). **XOM:** Exxon Mobil Corp 0000034088 (to 2026-05), then ExxonMobil Holdings Corp 0002115436 (2026-08 onward) | ✅ |
| Delisted companies present with status ≠ active | 5/5 | 5/5 (4 acquired, 1 bankrupt), each with 8-K evidence | ✅ |
| Delisted companies have ≥ 5 years of XBRL history | ≥ 5 each | 8–14 years of XBRL 10-Ks each | ✅ |
| No banks, insurers or REITs (SIC 6000–6799) | 0 | 0 | ✅ |
| Every SEC request carries the User-Agent | 100% | 100% of 2,352 network requests | ✅ |

Test suite: 76 passed, 0 failed, 0 skipped.

## Proposed Tier 1 list (for your approval)
Float is `dei:EntityPublicFloat` from the latest filing that reports it. It is the non-affiliate value, not market cap, but it's the only size measure available from SEC.

| Category | Ticker | CIK | Name | SIC | FYE | Status | Float | XBRL 10-K yrs | Why it's here |
|---|---|---|---|---|---|---|---|---|---|
| large | AAPL | 0000320193 | Apple Inc. | 3571 | 0925 | active | $3,647B | 18 | 52/53-week FYE Sep |
| large | MSFT | 0000789019 | Microsoft | 7372 | 0630 | active | $3,600B | 17 | FYE Jun |
| large | NVDA | 0001045810 | NVIDIA | 3674 | 0131 | active | $4,000B | 17 | 52/53-week FYE Jan |
| large | GOOGL | 0001652044 | Alphabet | 7370 | 1231 | active | $1,900B | 11 | dual class |
| large | ORCL | 0001341439 | Oracle | 7372 | 0531 | active | $347B | 17 | FYE May |
| large | CSCO | 0000858877 | Cisco | 3576 | 0731 | active | $295B | 17 | 52/53-week FYE Jul |
| large | AMZN | 0001018724 | Amazon | 5961 | 1231 | active | $2,118B | 17 | |
| large | CAT | 0000018230 | Caterpillar | 3531 | 1231 | active | $181B | 17 | |
| large | HON | 0000773840 | Honeywell | 3724 | 1231 | active | $145B | 17 | |
| large | UNP | 0000100885 | Union Pacific | 4011 | 1231 | active | $136B | 17 | |
| large | DE | 0000315189 | Deere | 3523 | 1101 | active | $124B | 17 | 52/53-week FYE Oct/Nov |
| large | LMT | 0000936468 | Lockheed Martin | 3760 | 1231 | active | $107B | 17 | |
| large | WMT | 0000104169 | Walmart | 5331 | 0131 | active | $392B | 17 | FYE Jan |
| large | PG | 0000080424 | Procter & Gamble | 2840 | 0630 | active | $333B | 17 | FYE Jun |
| large | KO | 0000021344 | Coca-Cola | 2080 | 1231 | active | $301B | 17 | |
| large | NKE | 0000320187 | Nike | 3021 | 0531 | active | $81B | 17 | FYE May |
| large | MCD | 0000063908 | McDonald's | 5812 | 1231 | active | $209B | 17 | |
| large | COST | 0000909832 | Costco | 5331 | 0830 | active | $452B | 17 | 52/53-week |
| large | JNJ | 0000200406 | Johnson & Johnson | 2834 | 0103 | active | $367B | 17 | Kenvue separation 2023 |
| large | PFE | 0000078003 | Pfizer | 2834 | 1231 | active | $138B | 17 | |
| large | MRK | 0000310158 | Merck | 2834 | 1231 | active | $198B | 17 | |
| large | ABT | 0000001800 | Abbott | 2834 | 1231 | active | $232B | 17 | |
| large | COP | 0001163165 | ConocoPhillips | 2911 | 1231 | active | $112B | 17 | energy (in place of XOM; see decision 2) |
| large | CVX | 0000093410 | Chevron | 2911 | 1231 | active | $247B | 17 | energy |
| large | SLB | 0000087347 | SLB | 1389 | 1231 | active | $46B | 17 | energy services; Curaçao-domiciled |
| small/mid | SHAK | 0001620533 | Shake Shack | 5810 | 1230 | active | $5.2B | 11 | |
| small/mid | DORM | 0000868780 | Dorman Products | 3714 | 1228 | active | $2.3B | 15 | |
| small/mid | BOOT | 0001610250 | Boot Barn | 5661 | 0327 | active | $3.9B | 12 | |
| small/mid | YETI | 0001670592 | YETI | 3949 | 0102 | active | $2.0B | 8 | IPO 2018 |
| small/mid | CVCO | 0000278166 | Cavco Industries | 2451 | 0403 | active | $3.0B | 15 | |
| small/mid | MBUU | 0001590976 | Malibu Boats | 3730 | 0630 | active | $0.5B | 13 | |
| small/mid | HELE | 0000916789 | Helen of Troy | 3634 | 0228 | active | $0.6B | 15 | Bermuda, files 10-K |
| small/mid | SMPL | 0001702744 | Simply Good Foods | 2000 | 0826 | active | $1.4B* | 10 | *latest float tagged is 2024-02 |
| small/mid | UCTT | 0001275014 | Ultra Clean | 3674 | 1230 | active | $1.0B | 14 | |
| small/mid | ALRM | 0001459200 | Alarm.com | 7372 | 1231 | active | $1.9B | 11 | |
| small/mid | CRUS | 0000772406 | Cirrus Logic | 3674 | 0327 | active | $5.0B | 15 | FYE Mar |
| small/mid | LNN | 0000836157 | Lindsay | 3523 | 0831 | active | $1.4B | 15 | |
| small/mid | PRLB | 0001443669 | Proto Labs | 3440 | 1231 | active | $0.9B | 14 | |
| small/mid | LWAY | 0000814586 | Lifeway Foods | 2020 | 1231 | active | $0.1B | 15 | micro cap (in place of CVGW; see issues) |
| small/mid | MTRX | 0000866273 | Matrix Service | 1700 | 0630 | active | $0.3B | 15 | |
| restate/divest | GE | 0000040545 | General Electric | 3600 | 1231 | active | $270B | 17 | GE HealthCare and GE Vernova spin-offs |
| restate/divest | KHC | 0001637459 | Kraft Heinz | 2030 | 1226 | active | $22B | 11 | restated 2016–2018 |
| restate/divest | PLUG | 0001093691 | Plug Power | 3620 | 1231 | active | $1.5B | 15 | restated 2018–2020 (10-K/A 2021) |
| restate/divest | GVA | 0000861459 | Granite Construction | 1600 | 1231 | active | $4.1B | 15 | restated 2017–2019 |
| restate/divest | MMM | 0000066740 | 3M | 3841 | 1231 | active | $81B | 17 | Solventum spin-off |
| delisted | TWTR | 0001418091 | Twitter | 7370 | 1231 | acquired | $53.5B (2021) | 8 | 8-K Item 5.01, 2022-10-31 |
| delisted | ATVI | 0000718877 | Activision Blizzard | 7372 | 1231 | acquired | $60.4B (2022) | 14 | 8-K Item 5.01, 2023-10-13 |
| delisted | TIF | 0000098246 | Tiffany & Co | 5944 | 0131 | acquired | $11.3B (2019) | 10 | 8-K Item 5.01, 2021-01-07 |
| delisted | XLNX | 0000743988 | Xilinx | 3674 | 0402 | acquired | $20.4B (2020) | 11 | 8-K Item 5.01, 2022-02-14 |
| delisted | BBBY | 0000886158 | Bed Bath & Beyond (now "20230930-DK-Butterfly-1") | 5700 | 0228 | bankrupt | $0.8B (2022) | 14 | 8-K Item 1.03, 2023-09-29 |

The full detail, including status evidence and first-seen dates, is in `reports/stage_02_universe.csv`.

**About the restatement picks:** the restatement facts for KHC, PLUG and GVA are from my own knowledge of these companies. Stage 4 is where `history()` must show at least two versions of a fact for this group. That will confirm the picks or knock them out. Please treat this group as provisional.

## Sample output
```
$ python -m fundamentals.universe
ticker_history rows: 10545 (snapshot 2026-11-19)
[PASS] Tier 1 tickers resolve to exactly one CIK (the listed one): 50/50
[PASS] Reused ticker maps to different CIKs in different date ranges: LB@2020-06-30 -> ['0000701985'];
       LB@2025-06-30 -> ['0001995807']; XOM@2024-06-30 -> ['0000034088']; XOM@current -> ['0002115436']
[PASS] Delisted/acquired members have status != active: 5/5
[PASS] Delisted/acquired members have >= 5 years of XBRL 10-Ks: all >= 5
[PASS] No banks/insurers/REITs (SIC 6000-6799) in Tier 1: 0
```
`ticker_history` excerpt:
```
ticker | cik        | valid_from | valid_to   | source                     | observations
LB     | 0000701985 | 2014-03-21 | 2021-06-03 | xbrl_cover                 | 15
LB     | 0001995807 | 2024-08-08 | (current)  | xbrl_cover+sec_ticker_file | 10
XOM    | 0000034088 | 2011-02-25 | 2026-05-04 | xbrl_cover                 | 38
XOM    | 0002115436 | 2026-08-03 | (current)  | xbrl_cover+sec_ticker_file | 2
TWTR   | 0001418091 | 2015-03-02 | 2022-07-26 | xbrl_cover                 | 19
GOOGL  | 0001652044 | 2019-07-26 | (current)  | xbrl_cover+sec_ticker_file | 30
```

## Issues and edge cases found
- **SEC publishes no ticker history.** History is rebuilt from the cover pages of each company's filings. `valid_from` and `valid_to` are the first and last filings *observed* showing the pairing, not the actual listing dates. A date between one holder's last filing and the next holder's first filing resolves to nobody. That's deliberate: the code never guesses.
- **Cover-page tickers are reliable only from 2019,** when SEC made the `dei:TradingSymbol` tag mandatory. Before that, most filers left it out: Dow Chemical, Allergan Inc., Dell Inc. and E.I. du Pont all did. So the classic older reuse cases (DOW, DD, AGN, DELL) **can't be proven from SEC data**, and earlier ticker history is incomplete. Some companies tagged it voluntarily (BBBY from 2016, L Brands from 2014). Snapshot-only rows begin at the snapshot date (2026-11-19).
- **The ticker history includes debt and preferred symbols.** Examples: `KO35`, `GE 29`, `DOW/44`, `ORCL PRD`. They're real exchange symbols and don't collide with equity tickers. Each row keeps its `security_title`.
- **The XOM holding-company reorganization (2026)** is a real case for later stages. The XOM ticker and the newest filings moved to a new CIK (0002115436), while 15+ years of XBRL history stay under 0000034088. If Exxon is in a tier, the pipeline will need a predecessor/successor link between the two CIKs.
- **CVGW (Calavo Growers)** was in my first draft. It filed Form 15-12G on 2026-06-11 and is no longer in SEC's ticker file, so I replaced it with LWAY.
- **BBBY's CIK now carries a post-bankruptcy shell name,** "20230930-DK-Butterfly-1, Inc.". The `companies.name` column shows the current EDGAR name. Former names aren't stored yet.
- **`index_membership` is schema only.** There's no legitimate free source of historical S&P/Russell constituents, and SEC filings don't record index membership. This is a TODO for the Gate B scale-up in Stage 14.
- **SEC returned 12 transient 502/504 errors** during the build. All succeeded on retry, and 75 requests got 404s for pre-2011 filings with no cover page, which was expected.
- **Scope:** `companies` holds only the 54 universe and reference CIKs. Covering all filers needs the bulk submissions ZIP, which belongs to the later scale-up gates.

## Changes to earlier stages
- **Stage 1, `edgar/cache.py`:** new cache category `Kind.FILING_META` (always cached) for small, never-changing per-filing pages such as `R1.htm`.
- **Stage 1, `edgar/endpoints.py`:** added `COMPANY_TICKERS_EXCHANGE`, `submissions_page_url()` and `filing_file_url()`. No existing behavior changed.
- **Stage 0, `config/.gitkeep`:** removed, because `config/` now has real files.

## Decisions needing human input
1. **Approve or edit the 50-company list.** You can edit `config/universe_tier1.csv` directly and rerun `python -m fundamentals.universe`. I recommend approving it as is, keeping in mind that the restatement group gets confirmed in Stage 4.
2. **XOM:**
   - (a) leave it out and keep COP. **Recommended for Tier 1.**
   - (b) swap it in for COP and handle the two-CIK lineage in Stage 3.
   - (c) add it as a 51st company for that purpose.
3. **Should debt and preferred symbols stay in `ticker_history`?** Recommended: keep them, and add an equity/debt flag based on `security_title` if a later stage needs one.

## Proposed next step
Build Stage 3: ingest every XBRL fact for the approved Tier 1 universe into `facts_raw`. STOP — waiting for approval.

## Addendum — XOM added (human decision 2c)
- XOM is the 51st Tier 1 member (`large_cap`), using **CIK 0000034088** (Exxon Mobil Corp) with `as_of` 2024-06-30. That CIK holds 17 years of XBRL 10-Ks.
- The successor, ExxonMobil Holdings Corp (CIK 0002115436, current holder of the XOM ticker since the 2026 reorganization), is recorded in the row's notes and in `config/reference_ciks.csv`. Linking the two CIKs is deferred to the stage that needs it.
- Resolved values from the rebuild:
  - name: EXXON MOBIL CORP
  - SIC: 2911
  - FYE: 1231
  - status: active (10-Q filed 2026-08-03)
  - public float: $460B (2025-06-30)
  - first seen: 1994-03-04
- Checks rerun: 51/51 resolve to exactly one CIK; all other Stage 2 checks pass; test suite 76 passed.
- The member count in `validate()` and `tests/test_universe.py` changed from 50 to 51.
- **Issue found on rebuild:** one SEC page (a 2010 Merck cover page) returned HTTP 502 five times in a row. The client raised `RetriesExhausted` as designed, which aborted the whole build. Rerunning succeeded, since everything else was cached. Option for later: let the builder record a failed cover page as missing instead of aborting.

## Human decisions (recorded 2026-11-20)
- Q1: the 51-company list is **approved** (README D3). The restatement group stays provisional. Any member that fails the Stage 4 check is replaced and the checks are rerun (D5).
- Q2: option (c), XOM added as the 51st member. Linking it to successor CIK 0002115436 will be attempted in Stage 4 (D7).
- Q3: keep debt/preferred symbols and add an equity/debt flag later (D4).
- Addendum issue (builder aborts on a failing page): **approved to change**. The builder will record the page as missing instead of aborting (D6). Not yet implemented.

## Update 2026-11-20: D6 implemented
The builder now records a cover page that keeps failing (SEC errors after all retries) as missing instead of aborting the build, and lists it under an informational validation check. Implemented during the Stage 3 rework; see `reports/stage_03.md`, "Changes to earlier stages". Test: `tests/test_universe.py::test_failing_cover_page_is_recorded_not_fatal`.
