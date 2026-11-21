# EDGAR Fundamentals Pipeline (working name)

As-reported, source-traceable, **point-in-time** financial statement data for US public companies, built entirely from SEC EDGAR filings. Two products from one dataset:

1. **Current view** — clean 3-statement historicals delivered as model-ready `.xlsx` scaffolds for analysts.
2. **Point-in-time view** — every value with its filing timestamp and full restatement history, delivered as Parquet / API for quants, researchers, and AI/ML teams.

---

## Table of contents

1. [Instructions for Claude Code (read first)](#1-instructions-for-claude-code-read-first)
2. [Design principles](#2-design-principles)
3. [Architecture](#3-architecture)
4. [Data model](#4-data-model)
5. [Repository layout](#5-repository-layout)
6. [Tech stack](#6-tech-stack)
7. [Stages](#7-stages)
8. [Out of scope / future phases](#8-out-of-scope--future-phases)
9. [Glossary](#9-glossary)

---

## 1. Instructions for Claude Code (read first)

This project is built in **sequential stages**. You work on **one stage at a time**.

### The stage protocol

For every stage:

1. **Read** the stage's Goal, Tasks, and Exit criteria in full before writing code.
2. **Build** only what the stage asks for. Do not start work belonging to a later stage.
3. **Validate** by running every check listed under the stage's *Validation* section. Run the full test suite (`pytest`), not just new tests.
4. **Report** using the [stage report template](#stage-report-template) below. Save it to `reports/stage_XX.md` and print it in the conversation.
5. **STOP.** Do not begin the next stage. Wait for the human to reply with an explicit approval such as `approved, proceed to stage N`.

If an exit criterion is not met, **still stop and report**. Do not loop indefinitely trying to hit a threshold, and do not lower a threshold yourself. Explain what failed, why you think it failed, and propose options.

### Hard rules (apply in every stage)

- **Never fabricate a financial number.** Every value in the dataset must trace to an SEC filing (accession number + XBRL fact or document location). If a value cannot be sourced, it is missing, not estimated.
- **Never use licensed data** (Bloomberg, Capital IQ, FactSet, Daloopa, FMP, etc.) as an input, a "correction," or a test oracle. Ground truth comes only from filings, transcribed by a human.
- **Never overwrite or delete a row in the fact store.** It is append-only. Corrections are new rows.
- **Respect SEC fair access:** max 10 requests/second total across all processes, declared `User-Agent` with name + contact email on every request. Prefer bulk ZIPs over per-company calls for large pulls.
- **Do not modify a completed stage's code or outputs** without saying so explicitly in the report under "Changes to earlier stages," with the reason.
- **Deterministic code first.** Use an LLM only where a stage explicitly calls for one. Every LLM decision must be logged, cached, and attributable.
- **Secrets** (API keys, the SEC contact email) live in `.env`, never in code or commits.
- **Commit at the end of each stage** with message `stage XX: <summary>`. Tag it `stage-XX`.

### Stage report template

```markdown
# Stage XX Report — <stage name>

## Status
PASS | PARTIAL | FAIL

## What was built
- Bullet list of modules, scripts, tables, files created or changed.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| ... | ... | ... | ✅ / ❌ |

Test suite: X passed, Y failed, Z skipped.

## Sample output
A small, real excerpt (e.g., 10 rows of a table, one generated file path) proving the stage works.

## Issues and edge cases found
- What broke, which companies/filings, root cause if known.

## Changes to earlier stages
- None | description + reason.

## Decisions needing human input
- Numbered list of questions, each with your recommended option.

## Proposed next step
One sentence. Then STOP and wait for approval.
```

### Project status and decision log (read this after a crash or a new session)

**Current position (2026-11-20, end of session):** Stages 0-2 approved. Stage 3 (with the D8/D13 rework) is PASS, with idempotency confirmed on the real store (commit `f8c0858`, tag `stage-03-rework`). Stage 4 is PASS on the real store, including the XOM successor link (commit `3f3020c`, tag `stage-04`); its open questions were answered in D15-D17. Stage 5 is PASS on the real store (tag `stage-05`, report `reports/stage_05.md`); its decisions were answered in D18-D20. Stage 6 is PASS on the real store (tag `stage-06`, report `reports/stage_06.md`); its decisions were answered in D21-D23. Stage 7 is PASS on the real store (tag `stage-07`, report `reports/stage_07.md`); decisions D24-D26 are applied, and the exception-rate baseline is 28.2%. Its last question was answered in D27. Stage 8's harness is built and tested (report `reports/stage_08.md`, status PARTIAL). 18 blank sheets in `ground_truth/` are **waiting for the human to transcribe them**; Claude Code must not fill values. After that: run `eval`, record the baseline, then Stage 9 (needs `ANTHROPIC_API_KEY`). **The next stage is Stage 8.** The code for Stage 8 is written and passes offline tests but is **not yet run on the real store or committed** (see "Handoff" below).

These are the human's answers to questions raised in stage reports. They are binding. Do not ask them again.

| # | From | Question | Decision |
|---|---|---|---|
| D1 | Stage 0 | Task runner on Windows | Keep `python scripts/check.py` as the entry point. `make` is optional. |
| D2 | Stage 1 | Live SEC test in every check run | Keep it in (~7 polite requests). Use `pytest -m "not live"` when offline. |
| D3 | Stage 2 | Tier 1 list | **Approved**: 51 companies (the 50 proposed plus XOM, CIK 0000034088, as the 51st). |
| D4 | Stage 2 | Debt and preferred symbols (`KO35`, `ORCL PRD`, …) in `ticker_history` | Keep them. Add an equity/debt flag (from `security_title`) in a later stage. |
| D5 | Stage 2 | Restatement picks (KHC, PLUG, GVA) are provisional | If one fails the Stage 4 check (`history()` shows ≥ 2 versions of a fact), **replace it** with a company that has a verifiable restatement, ingest the new company, and rerun the checks. Report the swap. |
| D6 | Stage 2 | Builder aborts when one SEC page keeps failing (e.g. a 2010 MRK cover page, 5× HTTP 502) | **Change it**: record the page as missing (logged, counted in the report) instead of aborting the build. Report this under "Changes to earlier stages". |
| D7 | Stage 2 / 3 | XOM's successor CIK 0002115436 (2026 holding-company reorganization; XOM data in `0000034088` stops at 2026-03-31) | Attempt the predecessor/successor CIK link in **Stage 4**. |
| D8 | Stage 3 | companyfacts has no company-specific (extension) tags, but Stage 3 says to ingest "custom" | Stage 3 status is **PARTIAL**. Add custom/extension taxonomies to `facts_raw` (filing-level XBRL, `source = filing_xbrl`) before moving on. |
| D9 | Stage 3 | GOOGL, SHAK, MBUU have no `dei:EntityCommonStockSharesOutstanding` (per-class facts are dropped by companyfacts) | Accepted as a known gap. It is fixed when filing-level dimensional facts are ingested. |
| D10 | Stage 3 | When to build the filing-level XBRL parser (dimensions + extension tags) | Defer the full parser to just before Stage 9. Stage 5 reports which required lines are blocked by it. **Note:** D8 pulls the extension-tag part forward into Stage 3. See the open item below. |
| D11 | Stage 3 | Meaning of date `D` in `as_of(cik, D)` | `D` = **end of day D in US Eastern time** (America/New_York, DST-aware), compared against UTC `filed_at`. |
| D12 | Stage 3 | Odd filer periods (ORCL 1900→2199, MRK/COP comparatives back to 1995–1998) | Store them exactly as filed. Stage 6 ignores periods that don't look like a fiscal period. |
| D13 | Human, 2026-11-20 | D8 and D10 overlap: should the Stage 3 rework capture only extension tags, or dimensional facts as well? | **Both, in one pass.** The Stage 3 rework builds the filing-level XBRL parser now and ingests extension tags **and** dimensional (segment / per-class) facts into `facts_raw` with `source = filing_xbrl`. This replaces the deferral in D10 and should close D9. |
| D14 | Human, 2026-11-20 | Work session while the human is away from the computer | "Go for as long as you can, make sure you write the report after each phase is completed." This is approval to continue past the per-stage STOP. Each stage still gets its full validation, its own `reports/stage_XX.md`, and its own commit and tag. Work stops at the first stage that needs human input or resources not yet available: Stage 8 ground-truth transcription (human only) and Stage 9 (needs `ANTHROPIC_API_KEY`). |
| D15 | Stage 4 | Predecessor/successor approach for XOM | **Approved.** Successor CIK 0002115436 is linked in `config/cik_links.csv` (evidence: 8-K12B 0001193125-26-291990, a Rule 12g-3 successor registrant after a New Jersey-to-Texas redomiciliation merger effective 2026-07-01). It is ingested as a linked CIK, not a Tier 1 member; entity queries use `PointInTime.as_of_entity(entity_ciks(cik, load_links()), D)`. XOM remains one Tier 1 member. (Corrects D7: it was a redomiciliation, and XOM data under 0000034088 runs through Q2 2026.) |
| D16 | Stage 4 | GVA FY2020 revenue changes in the 2022 10-K and changes back in 2023 | **OK to leave for Stage 7** identity/exception review. Store it as filed. |
| D17 | Stage 3 | 85 companyfacts-vs-filing conflicts on rates and par values (e.g. 0.038 vs 0.03803; none in USD) | **Keep the companyfacts value** (already stored; append-only). The filing's value is not stored for these fact_ids. |
| D18 | Stage 5 | Filings that report only components of a line (e.g. `LongTermDebtCurrent` + `CommercialPaper`, no `DebtCurrent`) | Stage 5 stays rank-only. Add a "sum of components when the total is absent" rule in Stage 9 or 10: `mapping_source = rule`, component fact_ids in `derivation_inputs`. |
| D19 | Stage 5 | Low `IS.sga` (66%) and `BS.total_liabilities` (69%) coverage | Don't compute them in Stage 5. Stage 9 LLM mapper, plus a later `rule` mapping (e.g. total liabilities = total L+E − total equity − mezzanine, all inputs from the same filing). |
| D20 | Stage 5 | `IS.other_nonoperating` ranks `OtherNonoperatingIncomeExpense` above `NonoperatingIncomeExpense` | Keep it as is. |
| D21 | Stage 6 | Derived versions that mix a recast input with an unrecast one (e.g. GVA FY2020 Q4 v2) | Keep the point-in-time computation. Add a `mixed_basis` flag (one input restated after another was filed); Stage 7 and the exports warn on it. |
| D22 | Stage 6 | XOM derivation across the CIK change (successor has no 10-K yet, so 0 `facts_periods` rows) | Build entity-level derivation before Stage 13: derive over `entity_ciks()` (D15), keeping per-CIK provenance on every input. |
| D23 | Stage 6 | Q4 check near misses from filer rounding (PG: 21,204 derived vs 21,203 released) | Keep the Q4 check strict (exact at the presented scale). Gaps of ±1 presented unit are expected rounding, not errors. |
| D24 | Stage 7 | Mezzanine (temporary) equity is missing from the template (105 of 207 `bs_balance` failures) | Added `BS.temporary_equity` (Stage 5 config). It is included in `bs_balance` and the L&E subtotal, counted exactly once (as a separate line or already inside the filer's totals, e.g. GE/CVX). Stages 5-7 rerun. |
| D25 | Stage 7 | Official exception-rate baseline for Stages 9-10 | The Stage 7 all-period exception rate: **28.2%** after D24 (30.2% before D24). Per-check pass rates are secondary baselines. |
| D26 | Stage 7 | CAT/DE financial-services subsidiaries fail structurally | Keep them in Tier 1 (D3). Their failures are the expected `needs_review` load in Stage 10; no industry templates before Gate C. |
| D27 | Stage 7 | 269 open exceptions whose check passes in a later validation run | In Stage 10, before the resolver runs, mark them `auto_resolved` (evidence: "check passes in validation run <run_id>", `resolver = rule`). Never delete them. |
| D28 | Stage 8 | How to start the ground-truth transcription (18 blank sheets, about 1,620 cells, human only) | Transcribe 5 companies first (AAPL, SHAK, KHC, TWTR, CAT), run `python -m fundamentals.validate.ground_truth eval`, and have Claude Code check the format and sign handling (e.g. capex printed as `(1,234)` vs. stored positive) before the other 13 are done. Claude Code must not fill values. |
| D29 | Stage 8 | Stage 9 prerequisites | Stage 9 needs `ANTHROPIC_API_KEY` in `.env` and the `anthropic` package installed. It starts only after at least part of the ground truth is in, since its before/after comparison needs the Stage 8 baseline. |

#### Handoff (2026-11-20): how to pick up from here

**Working rules in force:** D14 still applies. Run each stage on the real store, write `reports/stage_XX.md` (sections as in Section 1), then commit `stage XX: <summary>` and tag `stage-XX`. Continue to the next stage without waiting, unless a stage needs human input. Never commit `myenv.env` or `.env`; `*.env` is gitignored, and the SEC contact email lives there.

**Environment:**
- Use the venv: `.venv/Scripts/python.exe` (Python 3.11) and `.venv/Scripts/ruff.exe`; uv is at `C:\Users\jconn\.local\bin\uv.exe`.
- Settings load automatically from `.env` or `myenv.env` (`SEC_USER_AGENT`, `DATA_DIR=data`).
- Offline tests: `.venv/Scripts/python.exe -m pytest -q -m "not live"` (the full suite, `pytest -q`, gave 176 passed on 2026-11-20, including the uncommitted Stage 5-8 tests).
- DuckDB 2.0 notes:
  - Use `con.sql(...).fetchall()` or `.to_arrow_table()`. `execute().fetchone()` can leave unfinished results.
  - Fetching TIMESTAMPTZ into Python needs pytz, which isn't installed, so go through Arrow.
- `tzdata` is required on Windows (now in `pyproject.toml`).

**Memory:** Claude Code has twice stopped long background runs because the computer was low on memory (about 2.6 GB free of 15.6 GB). To prevent that, start Claude Code with `CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1` set, or close other programs (VS Code windows, Chrome). If a run is stopped anyway:
- do not restart it automatically; tell the human;
- check the store for partial writes: no `*.tmp` under `data/tables/facts_raw`, and `FactStore("data").verify()` returns `[]`.

**Real store now:** `data/tables/facts_raw` has 3,511,085 rows: 51 Tier 1 CIKs plus XOM successor 0002115436, from companyfacts and filing XBRL. `_ledger.jsonl` covers all 279 part files. Stages 1-4 (`fundamentals.store`) are committed. Rerunning `python -m fundamentals.store` is safe and idempotent; it re-checks Stage 4 in one run. Run 2 was stopped after its first three steps, so that rerun is optional.

**Uncommitted code, ready to run (in order):**

| Stage | Run | Writes | What it checks | Offline trial (companyfacts-only scratch copy, before the Stage 3 rework) |
|---|---|---|---|---|
| 5 | `python -m fundamentals.mapping` | `data/tables/facts_canonical`, `mapping_conflicts`, `tag_mappings`; coverage CSVs in `reports/` | Coverage of the 30 required lines per company; conflicts flagged; an independent check for silent conflicts; face-statement tags that aren't mapped (from each company's latest 10-K R pages: **SEC calls**) | Median required-line coverage 92.7% (all fiscal years), 93.3% (last 3 years); 17,717 flagged conflicts |
| 6 | `python -m fundamentals.derive` | `data/tables/facts_periods` (derived quarters and TTM, point-in-time versioned); `reports/stage_06_sum_check.csv`, `stage_06_q4_checks.csv` | YTD chain (Q2 = H1−Q1, Q3 = 9M−H1, Q4 = FY−9M) sums exactly to FY; recompute matches; TTM; no derived `filed_at` earlier than its inputs; Q4 vs. 8-K item 2.02 press releases for 10 cases (**SEC calls**) | 0 chain failures out of 19,216; 0 arithmetic mismatches; 0 derived values earlier than their inputs |
| 7 | `python -m fundamentals.validate` | `validation_results` and `exceptions` tables (existing exception statuses preserved); `reports/stage_07_pass_rates.csv`, `stage_07_companies.csv` | Balance sheet balances, net income IS vs. CF, cash rollforward, cash CF vs. BS, quarterly sums, subtotals of `complete` parents, gross profit | Exception rate 30.4%; most look like real data issues (mezzanine equity, recasts) or mapping gaps (e.g. MSFT FX line) |
| 8 | `python -m fundamentals.validate.ground_truth template TICKER`, then `... eval` | blank transcription CSV / accuracy report | Accuracy, coverage, precision against human-transcribed values (tolerance: half a presented unit) | Harness tested on synthetic data only. **Values must be transcribed by the human; Claude Code must not fill them.** |

Files: `config/canonical_template.yaml` (87 lines, 30 required, `complete: true` on four parent lines), `config/standard_mappings.yaml` (154 ordered candidate tags), `src/fundamentals/mapping/*`, `src/fundamentals/derive/*`, `src/fundamentals/validate/*`, and tests `test_mapping.py`, `test_derive.py`, `test_validate.py`, `test_ground_truth.py`. Each stage commits only its own files.

**To-dos at commit time:**
- Stage 5: add `"pyyaml>=6.0"` to `pyproject.toml` dependencies; it is installed in the venv already. `pyproject.toml` already has the `tests/test_mapping.py` E501 ignore.
- Stage 5's first real run will now see filing-XBRL rows too. The mapping uses non-dimensional facts only, with unit matching, so expect coverage at or above the trial figures, and new conflicts where companyfacts and filing rows share a key.
- Stage 7: report the template's `complete` field, which the validator uses for subtotals, under "Changes to earlier stages" (Stage 5 output).
- Stage 9 is blocked: no `ANTHROPIC_API_KEY`, and the `anthropic` package is not installed.

**Open items carried forward:**
- D27: auto-resolve open exceptions whose check now passes (Stage 10).
- Stage 8: ground-truth transcription (human), starting with 5 companies (D28), then the baseline from `eval`.
- Stage 9: needs `ANTHROPIC_API_KEY` and the `anthropic` package, and a partial Stage 8 baseline first (D29).
- D21: `mixed_basis` flag on derived versions (Stage 7 / exports warn on it).
- D22: entity-level derivation for XOM, before Stage 13.
- D4: equity/debt flag for `ticker_history`.
- D16: GVA FY2020 revenue, for Stage 7 review.
- An MSFT FX tag is unmapped, a Stage 9 gap.
- The 887 XOM fact keys reported under both CIKs resolve to the latest filing in `as_of_entity`. Stage 6 and 7 work per CIK; entity-level derivation for XOM across the CIK change is not built yet. Decide in Stage 6 whether it is needed.

---

## 2. Design principles

These came out of the design discussion and should guide every judgment call.

1. **Data quality is the product.** The API is easy; clean, traceable numbers are hard. Optimize for correctness over coverage.
2. **Provenance on every number.** Each value carries accession number, XBRL tag, filing timestamp, and form type. If you can't say where a number came from, it doesn't ship.
3. **Append-only, point-in-time.** Restatements never replace originals. Every value has an `as_of` (filing acceptance time). A backtest asking "what was known on date D" must get exactly that.
4. **Accounting identities are the fact-checker.** Balance sheet balances, net income ties across statements, cash ties to the balance sheet, quarters sum to the year. Code checks these; LLMs do not.
5. **LLMs only for judgment.** Three agent roles, each narrow: tag mapping (cached once per tag), exception resolution (only when validation fails), KPI extraction from unstructured text (with source quotes). No LLM "manager" — the pipeline is a fixed sequence.
6. **Precompute; serve reads only.** All heavy work happens when a filing arrives (write side). Customer requests hit precomputed tables and files (read side) with zero EDGAR or LLM calls.
7. **Never drop companies.** Delisted, acquired, and bankrupt companies stay in the dataset forever to avoid survivorship bias. Index membership is tracked historically.
8. **Scale in gates.** 50 hand-verified → 500 → Russell 3000 → all filers. Advance only when the exception rate and accuracy at the current tier meet thresholds.
9. **No price redistribution.** The dataset is fundamentals only. Shares outstanding is included (from filings) so users can join their own prices.

---

## 3. Architecture

```
                         WRITE SIDE (batch, scheduled)
 ┌────────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
 │ EDGAR      │──▶│ Ingestion    │──▶│ Fact store   │──▶│ Mapping      │
 │ bulk ZIPs  │   │ (rate-limit, │   │ (append-only,│   │ (deterministic│
 │ + daily    │   │  raw cache)  │   │  point-in-   │   │  + LLM mapper,│
 │ index      │   └──────────────┘   │  time)       │   │  cached)     │
 └────────────┘                      └──────────────┘   └──────┬───────┘
                                                               ▼
 ┌──────────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
 │ Exports      │◀──│ Exception    │◀──│ Identity     │◀──│ Period       │
 │ (xlsx,       │   │ resolver +   │   │ validator    │   │ derivation   │
 │  Parquet)    │   │ review queue │   │              │   │ (Q4, de-YTD) │
 └──────┬───────┘   └──────────────┘   └──────────────┘   └──────────────┘
        │
        ▼                    READ SIDE (always on)
 ┌──────────────┐   ┌──────────────┐
 │ Object       │──▶│ Thin API     │──▶  customers (instant: file/table reads only)
 │ storage      │   │              │
 └──────────────┘   └──────────────┘
```

---

## 4. Data model

All tables stored as Parquet, queried with DuckDB.

### `companies`
| column | type | notes |
|---|---|---|
| cik | str (10, zero-padded) | primary key |
| ticker | str | current or last known |
| name | str | |
| sic | str | industry code |
| fiscal_year_end | str (MMDD) | |
| status | enum | active / delisted / acquired / bankrupt |
| first_seen / last_seen | date | |

### `ticker_history`
Ticker ↔ CIK mappings with valid-from / valid-to dates (tickers get reused).

### `index_membership`
| cik | index_name | start_date | end_date |
Historical constituents. Never delete rows.

### `facts_raw` — the append-only point-in-time store
| column | type | notes |
|---|---|---|
| fact_id | str | deterministic hash of (cik, tag, unit, period, dims, accession) |
| cik | str | |
| taxonomy | str | `us-gaap`, `dei`, `ifrs-full`, or company prefix |
| tag | str | XBRL concept name |
| unit | str | USD, shares, USD/shares, … |
| period_start | date / null | null for instant facts |
| period_end | date | |
| period_type | enum | duration / instant |
| dimensions | json / null | segment axes and members |
| value | decimal | exact as filed |
| accession | str | source filing |
| form | str | 10-K, 10-Q, 10-K/A, 8-K, … |
| fy / fp | int / str | fiscal year and period as tagged by filer |
| filed_at | timestamp | **EDGAR acceptance time — the point-in-time key** |
| ingested_at | timestamp | when we stored it |

### `facts_canonical`
Raw facts mapped to the canonical template. Same provenance columns plus:
| canonical_line | str | e.g., `IS.revenue`, `BS.total_assets` |
| mapping_source | enum | standard / rule / llm / human |
| mapping_id | str | FK to `tag_mappings` |
| version | int | increments when the same (cik, line, period) is restated |
| is_latest | bool | convenience flag for the current view |
| derived | bool | true for Q4 / de-cumulated values |
| derivation_inputs | list[str] | fact_ids used to derive it |

### `tag_mappings`
| mapping_id | tag | cik (null = global) | canonical_line | source | confidence | rationale | decided_at | reviewed_by |
One decision per tag (or per tag+company for custom tags). Reused forever until changed.

### `validation_results`
| run_id | cik | period_end | check_name | expected | actual | diff | pass | as_of |

### `exceptions`
| exception_id | cik | accession | check_name | status (open/auto_resolved/needs_review/resolved) | proposed_fix | evidence | resolver (agent/human) | resolved_at |

### `kpis` (later stage)
| cik | kpi_name | period_end | value | unit | accession | source_quote | filed_at | confidence |

---

## 5. Repository layout

```
.
├── README.md
├── CLAUDE.md                # short pointer to Section 1 of this README
├── .env.example             # SEC_USER_AGENT, ANTHROPIC_API_KEY, DATA_DIR
├── pyproject.toml
├── config/
│   ├── canonical_template.yaml   # canonical lines, statement, sign, parent
│   ├── standard_mappings.yaml    # us-gaap tag → canonical line (deterministic)
│   └── universe_tier1.csv        # the 50 hand-picked companies
├── src/fundamentals/
│   ├── edgar/          # client, rate limiter, cache, bulk downloads
│   ├── universe/       # tickers, CIKs, index membership
│   ├── ingest/         # companyfacts → facts_raw
│   ├── store/          # parquet/duckdb read-write, append-only guards
│   ├── mapping/        # deterministic mapper + LLM mapper
│   ├── derive/         # Q4, de-YTD, TTM
│   ├── validate/       # identity checks
│   ├── agents/         # exception resolver, KPI extractor
│   ├── export/         # xlsx scaffolds, parquet snapshots
│   ├── pipeline/       # incremental update orchestration
│   └── api/            # read-only serving layer
├── ground_truth/       # human-transcribed reference values (CSV per company)
├── review/             # human review queue exports
├── reports/            # stage_XX.md reports
├── tests/
└── data/               # gitignored: raw cache, parquet tables, exports
```

---

## 6. Tech stack

- Python 3.11+
- `httpx` (async HTTP with rate limiting) and/or `edgartools` (reference / cross-check)
- `pandas` or `polars`, `pyarrow`, `duckdb`
- `openpyxl` (xlsx with live formulas)
- `pydantic` (schemas), `pytest`
- `anthropic` SDK (agents, Stages 9, 10, 12)
- `fastapi` (Stage 15)

---

## 7. Stages

Each stage ends with **🛑 STOP — validate, report, wait for approval.**

---

### Stage 0 — Project scaffolding

**Goal:** A clean, runnable skeleton with conventions enforced from day one.

**Tasks**
- Create the repository layout in Section 5, `pyproject.toml`, `.env.example`, `.gitignore` (exclude `data/`, `.env`).
- Create `CLAUDE.md` containing only: "Follow Section 1 of README.md. Work one stage at a time. Stop and report after each stage."
- Set up `pytest`, a linter (`ruff`), and a `make check` (or `just check`) target running lint + tests.
- Config loader that reads `.env` and fails loudly if `SEC_USER_AGENT` is missing or lacks an email address.

**Validation**
- `make check` runs green on an empty test suite plus one config test.
- Config test: missing / malformed `SEC_USER_AGENT` raises a clear error.

**Exit criteria**
- Repo installs with one command; checks pass.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 1 — EDGAR access layer

**Goal:** A polite, cached, rate-limited client that every later stage uses. Nothing else talks to SEC directly.

**Tasks**
- Global token-bucket rate limiter: ≤ 10 req/s across all coroutines/processes (default 8 for headroom).
- Every request sends the declared `User-Agent` and `Accept-Encoding: gzip, deflate`.
- Retries with exponential backoff on 429/5xx; honor `Retry-After`. Circuit breaker after N consecutive failures.
- Local raw cache keyed by URL with fetch timestamp. Cache policy configurable; default **rolling 4-year window** for full filing documents; JSON fact files always cached.
- Endpoints:
  - `data.sec.gov/submissions/CIK##########.json`
  - `data.sec.gov/api/xbrl/companyfacts/CIK##########.json`
  - Bulk: `companyfacts.zip`, `submissions.zip` (nightly archives)
  - Daily / quarterly form index files
- Request logging: URL, status, bytes, latency, cache hit/miss.

**Validation**
- Unit test: limiter never exceeds 10 req/s under 50 concurrent tasks (measure with timestamps).
- Integration test (live, small): fetch submissions + companyfacts for AAPL, MSFT, PANW; second fetch is a cache hit.
- Test: request without User-Agent is impossible (client refuses to construct).

**Exit criteria**
- 100% of requests in the integration run carry the User-Agent.
- Measured peak rate ≤ 10 req/s.
- Zero unhandled exceptions on simulated 429 / 503 responses.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 2 — Universe and identifiers

**Goal:** Know exactly which companies are in scope, across time, including the dead ones.

**Tasks**
- Build `companies` and `ticker_history` from SEC's ticker/CIK files and submissions data.
- Create `config/universe_tier1.csv`: **50 companies**, deliberately mixed:
  - ~25 large-cap non-financials across sectors (tech, industrials, consumer, healthcare, energy)
  - ~15 small/mid caps (messier tagging)
  - ~5 companies with known restatements or major divestitures
  - ~5 delisted/acquired companies with ≥ 5 years of XBRL history
  - **Exclude** banks, insurers, REITs in Tier 1 (different statement structures; later phase)
- Propose the list in the report; the human approves or edits it.
- `index_membership` table schema created; populate only what can be sourced legitimately (leave a documented TODO if a public source is not available).

**Validation**
- Every Tier 1 company resolves to exactly one CIK.
- Ticker reuse test: at least one known reused ticker maps to different CIKs in different date ranges.
- Delisted companies are present with `status != active`.

**Exit criteria**
- 50/50 resolved; list approved by human (approval happens at the STOP).

🛑 **STOP — validate, report, wait for approval.** *(Include the proposed 50-company list in the report.)*

---

### Stage 3 — Raw fact ingestion

**Goal:** Every XBRL fact for the Tier 1 universe lands in `facts_raw` with full provenance.

**Tasks**
- Parse `companyfacts` JSON into `facts_raw` rows (all taxonomies: `us-gaap`, `dei`, custom).
- Capture `accession`, `form`, `fy`, `fp`, `filed` → `filed_at`. Where only a date is available, resolve the precise acceptance timestamp from submissions data; document the method.
- Capture dimensional facts (segments) where available; if the companyfacts endpoint lacks dimensions, document the gap and design the hook for filing-level XBRL parsing later.
- Deterministic `fact_id` hash; re-ingesting the same data inserts **zero** new rows.
- Ingest `dei:EntityCommonStockSharesOutstanding` and cover-page facts.

**Validation**
- Row counts per company; distribution of forms (10-K, 10-Q, amendments).
- Idempotency test: ingest twice → identical row count.
- Spot check: for 5 companies, one revenue fact and one total-assets fact match the filing's HTML (human-readable verification printed in report with links).
- Every row has non-null `accession` and `filed_at`.

**Exit criteria**
- 50/50 companies ingested; 0 null provenance fields; idempotent.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 4 — Point-in-time store

**Goal:** The append-only store and the "as of date D" query that every downstream product depends on.

**Tasks**
- Store layer enforces append-only (writes that would modify/delete existing rows raise).
- Restatement detection: same (cik, tag, unit, period, dims) reported with a different value in a later filing → both rows kept; flag on the later one.
- Query functions:
  - `as_of(cik, date)` → latest value per fact **filed at or before** `date`
  - `latest(cik)` → current best values
  - `history(cik, tag, period)` → all versions with filing times
- Look-ahead guard: `as_of` must never return a fact with `filed_at > date`.

**Validation**
- Property test: for random (cik, date) pairs, `as_of` returns zero facts filed after `date`.
- For the restatement companies in Tier 1, `history()` shows ≥ 2 versions of at least one fact, originals intact.
- Report restatement counts per company.

**Exit criteria**
- Look-ahead property test passes on ≥ 1,000 random samples.
- Append-only guard test passes.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 5 — Canonical template + deterministic mapping

**Goal:** Map standard `us-gaap` tags to a fixed model template with plain rules. No LLM yet.

**Tasks**
- Define `config/canonical_template.yaml`: ~60–100 lines across IS / BS / CF, each with statement, sign convention, parent (for subtotal rollups), and whether it is required.
  - Include: revenue, COGS, gross profit, opex lines, SBC, D&A, operating income, interest, pre-tax, tax, net income, EPS (basic/diluted), share counts; cash, receivables, inventory, PP&E, goodwill, intangibles, total assets, payables, debt (current/LT), leases, total liabilities, equity, total L+E; CFO, capex, CFI, CFF, dividends, buybacks, net change in cash.
- `config/standard_mappings.yaml`: ordered list of candidate tags per line (e.g., revenue: `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`, …), with precedence rules.
- Write mapped values to `facts_canonical` with `mapping_source = standard`.
- Coverage report: per company, % of required lines filled; list of unmapped tags that appear on face statements.

**Validation**
- Coverage table for all 50 companies.
- No canonical line receives two conflicting values for the same period from different tags (conflict = flagged, not silently chosen).

**Exit criteria**
- Median required-line coverage reported (no hard threshold — this sets the baseline the LLM mapper must improve).
- Zero silent conflicts.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 6 — Period derivation

**Goal:** Produce clean standalone quarters and annuals.

**Tasks**
- **Q4 derivation:** Q4 = FY (10-K) − 9M YTD (Q3 10-Q) for duration items. Instant (balance sheet) items take the FY-end value directly.
- **De-cumulate cash flows:** Q2 = H1 − Q1; Q3 = 9M − H1 (filers report YTD).
- Handle fiscal years not ending in December, 52/53-week years, and the first year after an IPO (missing prior quarters → leave null, never estimate).
- TTM series for duration items.
- Mark all derived values `derived = true` with `derivation_inputs`.
- Point-in-time correctness: a derived value's `filed_at` = the latest `filed_at` among its inputs.

**Validation**
- For every company-year with all four quarters: Q1 + Q2 + Q3 + Q4 = FY (exact, by construction — test confirms no arithmetic bugs).
- 10 hand-picked cases where the company *does* disclose Q4 in an 8-K: derived Q4 matches.
- Derived `filed_at` never earlier than any input.

**Exit criteria**
- 100% of derived values have inputs recorded; sum check passes everywhere it applies.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 7 — Identity validator

**Goal:** The deterministic fact-checker.

**Tasks**
- Checks per company-period (each with a tolerance equal to the filing's reporting rounding, configurable):
  1. Total assets = total liabilities + total equity (incl. noncontrolling interest)
  2. Net income (IS) = net income at top of CF (allowing for NCI presentation differences)
  3. Beginning cash + net change in cash (+ FX effect) = ending cash (CF) = cash on BS (allowing for restricted cash definitions)
  4. Quarterly sum = annual (Stage 6 re-check)
  5. Subtotals = sum of children per the template's parent structure
  6. Gross profit = revenue − COGS where both present
- Write every result to `validation_results`; failures create rows in `exceptions` with status `open`.
- Summary report: pass rate per check, per company; top failing companies.

**Validation**
- Unit tests with synthetic statements that pass and fail each check.
- Run on all 50 companies.

**Exit criteria**
- Validator runs on 100% of Tier 1 periods.
- **Report** the exception rate (% of company-periods with ≥ 1 failure). No threshold yet — this is the baseline for Stages 9–10.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 8 — Ground-truth evaluation harness

**Goal:** A way to measure accuracy against human-verified values. Without this, no later change can be judged.

**Tasks (Claude Code)**
- Define the ground-truth CSV format: `cik, canonical_line, period_end, period_type, value, units_as_presented, source_page_or_url`.
- Build a transcription helper: for a given company, generate a CSV pre-filled with line names and periods (values blank) plus links to the source filings.
- Build `eval` command: compares `facts_canonical` (current view) to ground truth; tolerance = presentation rounding (e.g., ±0.5 of the unit presented in thousands/millions).
- Metrics: accuracy (% of ground-truth cells matched), coverage (% of cells we produced at all), and a list of every mismatch.

**Tasks (Human)**
- Transcribe ground truth for **15–20 of the 50** companies (mix of large, small, restated, delisted), 3 fiscal years each, from the filings. Claude Code must not fill these values.

**Validation**
- Harness tested with a small synthetic ground truth (known matches and mismatches).
- Once human data arrives: baseline accuracy and coverage reported.

**Exit criteria**
- Harness works. Baseline numbers recorded in `reports/stage_08.md`.

🛑 **STOP — validate, report, wait for approval.** *(This stage may pause for days while ground truth is transcribed.)*

---

### Stage 9 — LLM tag mapper

**Goal:** Map custom and unusual tags that rules can't handle — once per tag, cached forever.

**Tasks**
- Input per unmapped tag: tag name, label(s), company, statement location, calculation parent/children if available, sample values, nearby mapped lines.
- Output (strict JSON): `canonical_line | "unmapped"`, `confidence (0–1)`, `rationale`.
- Store every decision in `tag_mappings` with `source = llm`. Never re-ask for a tag already decided unless explicitly invalidated.
- Confidence < threshold (default 0.8) → `review/` queue for human, not applied.
- Post-mapping, re-run Stage 7 validator and Stage 8 eval automatically.
- Cost and token logging per run.

**Validation**
- Eval harness: accuracy and coverage **before vs. after** LLM mapping.
- Validator exception rate before vs. after.
- Random sample of 30 LLM mappings printed in report for human audit.
- Re-running the mapper produces zero new LLM calls (cache works).

**Exit criteria**
- Coverage improves vs. Stage 5 baseline.
- Accuracy does **not** decrease vs. Stage 8 baseline.
- Exception rate does not increase.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 10 — Exception resolver + human review queue

**Goal:** Explain and fix validation failures, with evidence, or escalate them.

**Tasks**
- Agent runs only on `exceptions` with status `open`.
- Agent may read: the failing values, their source filings (fetched via the Stage 1 client), related facts, prior periods.
- Agent may propose: a mapping change, a missing-tag mapping, a sign correction, a reclassification note, or "genuine filer error / cannot resolve."
- Every proposal must include **evidence** (accession + location or quoted text ≤ 1 sentence) and confidence.
- High confidence + passes re-validation → `auto_resolved` (fix applied as new rows / mapping version; nothing overwritten).
- Otherwise → `needs_review`, exported to `review/queue.csv` with everything a human needs to decide in under 2 minutes.
- Human decisions ingested back from the queue file.

**Validation**
- Exception rate after resolver vs. Stage 7/9 baseline.
- Eval accuracy unchanged or improved.
- Audit sample: 20 `auto_resolved` exceptions printed with evidence for human review.
- Zero auto-resolutions without evidence.

**Exit criteria**
- ≥ 90% of Tier 1 company-periods pass all identity checks (after auto + human resolution).
- Ground-truth accuracy ≥ 99% on covered cells.
- Review queue volume reported (items per company per year) — this number decides scale-up feasibility.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 11 — Exports: xlsx scaffolds + Parquet

**Goal:** The two customer-facing outputs.

**Tasks**
- **xlsx scaffold** per company:
  - Tabs: IS, BS, CF (annual and quarterly), Drivers, Sources.
  - Historical values hardcoded (blue font convention); every cell has a comment or adjacent column with accession + tag.
  - **Drivers tab** with live formulas: revenue growth, gross/EBIT/net margins, SBC % revenue, D&A % revenue, capex % revenue, NWC days (DSO, DIO, DPO), effective tax rate, share count change.
  - Blank forecast columns with formulas linked to driver assumptions (black font), so the analyst fills in assumptions and the statements flow.
  - Basic internal checks in-sheet (BS balances, cash ties).
- **Parquet exports:**
  - `current_view/` — latest values, wide or long format
  - `point_in_time/` — full `facts_canonical` history with `filed_at`
- Regenerate only companies whose data changed (content hash).

**Validation**
- Open 5 generated workbooks programmatically: formulas present (not values) in driver and forecast cells; no `#REF!`/`#DIV/0!` in historical periods.
- Recalculate with LibreOffice headless; in-sheet checks evaluate to TRUE.
- Parquet round-trip: point-in-time export reproduces Stage 4 `as_of` results exactly for 100 random samples.

**Exit criteria**
- 50/50 workbooks generated and pass checks.

🛑 **STOP — validate, report, wait for approval.** *(Attach 2 sample workbooks to the report.)*

---

### Stage 12 — KPI extractor (8-K earnings releases)

**Goal:** Capture non-XBRL metrics (segment KPIs, ARR, net retention, same-store sales, guidance, non-GAAP reconciliations).

**Tasks**
- Identify earnings-release exhibits (8-K Item 2.02, Exhibit 99.1).
- Per company, a KPI definition list (human-approved) — start with the 15–20 ground-truth companies.
- Agent extracts each KPI → `kpis` with a **verbatim source quote ≤ 1 sentence** and location. No quote → not stored.
- Reconstruct company-reported adjusted EBITDA / FCF from GAAP reconciliation tables, each adjustment linked to source.
- Cross-period consistency check: a KPI's definition change (flagged by the agent) creates a review item.

**Validation**
- Human spot-checks 30 extracted KPIs against source documents.
- Reconciliation check: reconstructed adjusted metric = GAAP figure + listed adjustments (arithmetic exact).

**Exit criteria**
- ≥ 98% of spot-checked KPIs correct; 100% have source quotes.

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 13 — Incremental update pipeline

**Goal:** New filings flow through automatically; nothing is recomputed that didn't change.

**Tasks**
- Poll the EDGAR daily index (and/or recent-filings feed) for 10-K, 10-Q, 10-K/A, 10-Q/A, 8-K from in-universe CIKs.
- For each new filing: ingest → map → derive → validate → resolve → regenerate that company's exports.
- Idempotent and resumable (crash mid-run → rerun continues safely).
- Earnings-season load test: simulate a burst of 500 filings in one day; measure wall time, EDGAR calls, LLM cost.
- Run log + daily summary (filings processed, exceptions opened/resolved, queue size).

**Validation**
- Replay test: process last quarter's filings for Tier 1 in date order; final state equals a full rebuild.
- Kill-and-resume test.
- Burst test results reported.

**Exit criteria**
- Replay = full rebuild (exact).
- Burst of 500 filings completes within an agreed time budget (human sets the budget at this STOP).

🛑 **STOP — validate, report, wait for approval.**

---

### Stage 14 — Scale-up gates

**Goal:** Expand coverage only when quality holds.

**Gate A: Tier 1 (50) → Tier 2 (S&P 500 non-financials)**
- Prerequisite: Stage 10 exit criteria met.
- Run full pipeline; measure exception rate, review-queue items per company, LLM cost per company, ground-truth accuracy on 10 newly transcribed Tier 2 companies.
- 🛑 **STOP — report Tier 2 metrics vs. Tier 1. Wait for approval.**

**Gate B: Tier 2 → Tier 3 (Russell 3000 non-financials)**
- Prerequisite: Tier 2 accuracy ≥ 99%, review load sustainable (human decides threshold).
- Expect higher exception rates in small caps; report by market-cap bucket.
- Historical index membership populated; delisted companies retained.
- 🛑 **STOP — report Tier 3 metrics by size bucket. Wait for approval.**

**Gate C: Financials (banks, insurers, REITs)**
- Separate canonical templates per industry; own ground-truth set; own validator rules.
- 🛑 **STOP after design proposal, before building.**

---

### Stage 15 — Read-only serving layer

**Goal:** Customers get instant results without touching the write side.

**Tasks**
- Publish exports (Parquet + xlsx) to object storage (S3 / R2).
- Thin read-only API (FastAPI):
  - `GET /companies` · `GET /companies/{ticker}/statements?view=current|asof&date=…`
  - `GET /companies/{ticker}/scaffold.xlsx`
  - `GET /bulk/point_in_time?universe=…`
- API keys, per-key rate limits, request logging.
- **No EDGAR calls and no LLM calls on any request path** (enforced by test).
- Deploy target: small cloud host; the laptop runs only the write side.

**Validation**
- Load test: 4 concurrent clients each pulling 10 companies × full history → p95 latency reported (target: well under 1 s per request).
- Test asserting request handlers import nothing from `edgar/`, `agents/`, or `mapping/`.
- `asof` endpoint passes the Stage 4 look-ahead property test through the API.

**Exit criteria**
- Latency target met; zero write-side dependencies on the read path.

🛑 **STOP — validate, report, wait for approval.**

---

## 8. Out of scope / future phases

- **Pre-XBRL history (before ~2009–2011):** requires parsing HTML/text filings; high error risk. Phase 2, with its own ground truth.
- **Prices / market data redistribution:** not included. Users join their own prices. Licensing for redistribution is a separate business decision.
- **Valuation outputs (DCF/LBO/DDM):** not shipped as answers. The xlsx scaffold provides drivers and forecast structure; assumptions belong to the analyst. Operating comps (growth, margins, ROIC from filings) are a candidate later feature.
- **Excel add-in that refreshes a user's own model:** high-value future product built on the Stage 15 API.
- **Non-US / IFRS filers (20-F, 40-F).**

---

## 9. Glossary

- **As-reported:** values exactly as the company filed them, not reclassified into a vendor's standard template.
- **Point-in-time (PIT):** the dataset as it was known at a past moment, using filing acceptance timestamps and preserving original values after restatements.
- **Look-ahead bias:** using information in a backtest or model that wasn't available at the simulated time.
- **Survivorship bias:** testing only on companies that still exist today, inflating results.
- **Restatement:** a company revising previously reported figures in a later filing.
- **De-cumulation:** converting year-to-date cash flow figures into standalone quarters.
- **Exception:** a company-period that fails one or more accounting identity checks.
- **Accession number:** the unique ID of an SEC filing; the anchor for provenance.
