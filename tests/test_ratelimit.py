import asyncio
import multiprocessing as mp
import time

import pytest

from fundamentals.edgar.ratelimit import RateLimiter, max_in_window


def test_max_in_window():
    assert max_in_window([]) == 0
    assert max_in_window([0.0, 0.5, 0.99, 1.0, 1.5]) == 3
    assert max_in_window([0.0, 0.1, 0.2]) == 3


@pytest.mark.parametrize("rate", [0, -1, 10.01, 50])
def test_rejects_rates_outside_sec_limit(rate, tmp_path):
    with pytest.raises(ValueError, match="rate must be"):
        RateLimiter(rate, state_file=tmp_path / "s")


async def _run_tasks(limiter: RateLimiter, n: int) -> tuple[list[float], list[float]]:
    grants: list[float] = []
    observed: list[float] = []

    async def task() -> None:
        grants.append(await limiter.acquire_async())
        observed.append(time.time())

    await asyncio.gather(*(task() for _ in range(n)))
    return grants, observed


def test_default_rate_50_concurrent_tasks(tmp_path):
    limiter = RateLimiter(state_file=tmp_path / "s")  # default 8 req/s
    grants, observed = asyncio.run(_run_tasks(limiter, 50))
    assert len(grants) == 50
    assert max_in_window(grants) <= 8
    # Timestamps taken by the tasks themselves, after the limiter released them.
    assert max_in_window(observed) <= 10


def test_sec_max_rate_50_concurrent_tasks(tmp_path):
    limiter = RateLimiter(10, state_file=tmp_path / "s")
    grants, observed = asyncio.run(_run_tasks(limiter, 50))
    assert max_in_window(grants) <= 10
    gaps = [b - a for a, b in zip(sorted(grants), sorted(grants)[1:], strict=False)]
    assert min(gaps) >= 0.1 - 1e-6
    assert max_in_window(observed) <= 11  # scheduler jitter only; grants are the guarantee


def _worker(state_file: str, n: int, out) -> None:
    limiter = RateLimiter(10, state_file=state_file)
    out.put([limiter.acquire() for _ in range(n)])


def test_limit_is_shared_across_processes(tmp_path):
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    state = str(tmp_path / "s")
    procs = [ctx.Process(target=_worker, args=(state, 12, out)) for _ in range(3)]
    for p in procs:
        p.start()
    grants = [t for _ in procs for t in out.get(timeout=60)]
    for p in procs:
        p.join(timeout=10)
    assert len(grants) == 36
    assert max_in_window(grants) <= 10
