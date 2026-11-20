# Stage 01 Report — EDGAR access layer

## Status
PASS

## What was built
- `src/fundamentals/edgar/ratelimit.py`: `RateLimiter`, a global single-token bucket shared by every coroutine, thread and process on the machine. Its state is one timestamp in a lock-guarded file in the OS temp dir. The default is 8 req/s, and anything above 10 is refused. Grants are decided against the clock at the moment of the grant, never reserved ahead, so a stalled event loop can't release a burst of saved-up slots. `max_in_window()` is the measurement helper.
- `src/fundamentals/edgar/cache.py`: `RawCache` keyed by sha256(URL), storing the body plus a meta file (url, fetched_at, status, bytes, filed_date) under `data/raw/<kind>/`. `CachePolicy`:
  - JSON, index files and bulk ZIPs are always cached.
  - Filing documents are cached only inside a rolling window (default 4 years).
  - `prune()` evicts documents once they age out of the window.
- `src/fundamentals/edgar/endpoints.py`: URL builders for submissions, companyfacts, bulk `companyfacts.zip` / `submissions.zip`, and the daily and quarterly form indexes. `normalize_cik()` is here too.
- `src/fundamentals/edgar/client.py`: async `EdgarClient`.
  - Construction fails with `ConfigError` unless the User-Agent is valid.
  - Every request sends `User-Agent` and `Accept-Encoding: gzip, deflate`.
  - Every attempt, retries included, goes through the limiter.
  - Exponential backoff with jitter on 429/5xx/transport errors, honoring `Retry-After` (seconds or HTTP-date). If SEC asks for a wait above a cap (default 120 s), the client raises `RetryAfterTooLong` instead of waiting less than asked.
  - Circuit breaker: opens after N consecutive failures (default 10), with a cooldown and a half-open retry.
  - Bulk ZIPs stream to disk in 1 MB chunks and are never held in memory.
  - Each request is logged (URL, status, bytes, wire bytes, latency, cache hit/miss/bypass, attempt, User-Agent) to the `fundamentals.edgar` logger and to `data/logs/edgar_requests.jsonl`.
  - All failures surface as `EdgarError` subclasses.
- Methods: `get_submissions`, `get_companyfacts`, `get_daily_index`, `get_quarterly_index`, `get_document(url, filed_date)`, `download_bulk(name)`, and a `refresh=True` option to bypass the cache.
- Tests: `tests/test_ratelimit.py` (8), `tests/test_edgar_client.py` (23), `tests/test_edgar_live.py` (1, marker `live`, skipped if no User-Agent is configured).
- New dependencies: `httpx`, `filelock`.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Limiter, 50 concurrent tasks, default rate | ≤ 10 req/s | Peak 8 grants in any 1 s window; task-observed timestamps ≤ 10 | ✅ |
| Limiter, 50 concurrent tasks, rate = 10 | ≤ 10 req/s | Peak 10; minimum gap between grants ≥ 100 ms | ✅ |
| Limiter shared across 3 processes (36 requests) | ≤ 10 req/s combined | ≤ 10 | ✅ |
| Live: submissions + companyfacts for AAPL, MSFT, PANW (+1 daily index) | all succeed | 7/7 HTTP 200, CIKs match, `us-gaap` facts present | ✅ |
| Live: second fetch | cache hit | 7/7 hits, 0 extra network requests | ✅ |
| Live: User-Agent on every request (recorded at the transport) | 100% | 7/7 | ✅ |
| Live: measured peak rate | ≤ 10 req/s | 7 in any 1 s window | ✅ |
| Client without User-Agent | impossible | `None`, blank, no-email and no-name all raise `ConfigError` | ✅ |
| Simulated 429/503 | zero unhandled exceptions | Retries, `Retry-After`, give-up, breaker, transport errors and a 30-request random 429/503 storm all end in success or an `EdgarError` subclass | ✅ |

Test suite: 49 passed, 0 failed, 0 skipped (live test included; ~30 s, mostly the real-time limiter tests).

## Sample output
Live run (`python -m pytest -m live -s`):
```
network requests: 7, with User-Agent: 7
peak requests in any 1s window: 7
  miss  200     164217B    173.6ms https://data.sec.gov/submissions/CIK0000320193.json
  miss  200    3859564B    210.1ms https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json
  miss  200    4938072B     94.0ms https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json
  miss  200     957657B    455.9ms https://www.sec.gov/Archives/edgar/daily-index/2025/QTR4/form.20251103.idx
  ...
  hit   200     164217B      0.0ms https://data.sec.gov/submissions/CIK0000320193.json
  hit   200    3859564B      0.0ms https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json
```

## Issues and edge cases found
- **Bulk ZIPs weren't downloaded live.** `companyfacts.zip` is over 1 GB. Streaming, caching and retry on 503 are tested against a mock server only. The first real download will happen in Stage 3, if we use bulk there.
- **The quarterly `full-index` isn't tested live** (tens of MB). The URL format is unit-tested.
- **The rate limit is per machine, not per IP.** It covers every process on this computer. Other computers on the same network would need their own coordination. That's fine for a single laptop.
- **Cached JSON never expires on its own.** Submissions and companyfacts change when a company files, so later stages must pass `refresh=True` when they need fresh data. Stage 13's incremental pipeline is the natural owner.
- **Non-business days return 404** for daily indexes. These raise `EdgarHTTPError` with no retry, which is expected.

## Changes to earlier stages
- `config.py`: with no file argument, `load_settings()` now reads `.env`, or `myenv.env` if `.env` doesn't exist. This is because your User-Agent lives in `myenv.env`. Added one test.
- `.gitignore`: `.env` became `*.env`, so `myenv.env` can never be committed (`.env.example` is still tracked). Also ignores Office lock files (`~$*`).
- `pyproject.toml`: ruff skips Office lock files. A Word lock file for `reports/stage_00.md` had broken `ruff format --check`.

## Decisions needing human input
1. **Git commits are still pending.** No git `user.name`/`user.email` is configured, so Stage 0 and Stage 1 are staged but not committed. Set them and I'll make `stage 00: ...` and `stage 01: ...` as one commit each with tags. They'll have to be separate commits made back-to-back now, since Stage 0 was never committed on its own. Recommended: set a global git identity.
2. **Should the live SEC test run in every `scripts/check.py` run?** It makes about 7 SEC requests per run. Recommended: keep it in, since it's small and polite. Skip it with `python -m pytest -m "not live"` when offline.

## Proposed next step
Build Stage 2 (universe and identifiers), including the proposed 50-company Tier 1 list. STOP — waiting for approval.

## Human decisions (recorded 2026-11-20)
- Q1: resolved. Committed and tagged `stage-01`.
- Q2: keep the live SEC test in every check run (README D2).
