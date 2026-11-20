# Stage 00 Report — Project scaffolding

## Status
PASS

## What was built
- Repository layout per README Section 5: `src/fundamentals/{edgar,universe,ingest,store,mapping,derive,validate,agents,export,pipeline,api}` (empty packages), `config/`, `ground_truth/`, `review/`, `reports/`, `tests/`, `scripts/`.
- `pyproject.toml`: src-layout package `fundamentals`, Python ≥ 3.11, hatchling build, `[dev]` extra (pytest, ruff), pytest + ruff config, `live` marker reserved for Stage 1 integration tests.
- `.env.example` (`SEC_USER_AGENT`, `ANTHROPIC_API_KEY`, `DATA_DIR`), `.gitignore` (excludes `data/`, `.env`, venv, caches).
- `CLAUDE.md` with the exact one-line instruction.
- `Makefile` (`install`, `lint`, `test`, `check`) and `scripts/check.py`, a cross-platform equivalent of `make check` (ruff check + ruff format --check + pytest).
- `src/fundamentals/config.py`: `load_settings()` reads `.env` (real env vars take precedence) and raises `ConfigError` with a clear message if `SEC_USER_AGENT` is missing, blank, has no email address, or has an email but no name.
- `tests/test_config.py`: 16 tests.

## Validation results
| Check | Target | Result | Pass? |
|---|---|---|---|
| Install with one command | `pip install -e ".[dev]"` succeeds | Installed into fresh `.venv` (Python 3.11.15) via `uv pip install -e ".[dev]"` | ✅ |
| Lint | ruff clean | `All checks passed!`, 18 files formatted | ✅ |
| Config test: missing `SEC_USER_AGENT` | clear error | `ConfigError: SEC_USER_AGENT is not set...` | ✅ |
| Config test: malformed `SEC_USER_AGENT` | clear error | no-email and no-name cases raise `ConfigError` | ✅ |
| `make check` green | passes | Run as `python scripts/check.py` (same steps); `make` is not installed on this machine | ✅ (see issues) |

Test suite: 16 passed, 0 failed, 0 skipped.

## Sample output
```
$ python scripts/check.py
$ -m ruff check .            -> All checks passed!
$ -m ruff format --check .   -> 18 files already formatted
$ -m pytest                  -> 16 passed in 0.95s
check passed
```

## Issues and edge cases found
- Neither `make` nor `just` is installed on this Windows machine, so `make check` could not be run literally. The Makefile `check` target only calls `scripts/check.py`, so the two are identical.
- Only `python-dotenv` is a runtime dependency so far. The rest of the stack (httpx, pandas/polars, pyarrow, duckdb, openpyxl, pydantic, anthropic, fastapi) will be added in the stage that first needs each one.
- `config/` is empty (`.gitkeep`). Its YAML/CSV files belong to Stages 2 and 5.

## Changes to earlier stages
- None.

## Decisions needing human input
1. Task runner on Windows: keep `python scripts/check.py` as the portable entry point, or install `make` (e.g. `winget install ezwinports.make`)? **Recommended:** keep the script; installing make is optional.
2. Git: the repo is initialized on `main` and all Stage 0 files are staged, but **not committed**. No git `user.name`/`user.email` is configured on this machine. Set them (e.g. `git config --global user.name "..."` and `user.email`), then I'll commit `stage 00: project scaffolding` and tag `stage-00`.
3. Create your real `.env` from `.env.example` with your name and email before Stage 1. The live integration tests need it.

## Proposed next step
Build Stage 1 (EDGAR access layer: rate-limited, cached, User-Agent-enforcing client). STOP — waiting for approval.

## Human decisions (recorded 2026-11-20)
- Q1: keep `python scripts/check.py` as the task runner (README D1).
- Q2/Q3: resolved. Git identity was set and the stage was committed and tagged `stage-00`.
