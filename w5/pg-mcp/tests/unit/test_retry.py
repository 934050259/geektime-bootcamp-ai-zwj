"""Unit tests for async retry helpers."""

import pytest

from pg_mcp.resilience.retry import async_retry, compute_backoff_delay


class TestComputeBackoffDelay:
    def test_first_retry_uses_base_delay(self) -> None:
        assert compute_backoff_delay(0, delay=1.0, backoff_factor=2.0) == 1.0

    def test_exponential_growth(self) -> None:
        assert compute_backoff_delay(1, delay=1.0, backoff_factor=2.0) == 2.0
        assert compute_backoff_delay(2, delay=1.0, backoff_factor=2.0) == 4.0

    def test_rejects_negative_attempt(self) -> None:
        with pytest.raises(ValueError):
            compute_backoff_delay(-1, delay=1.0, backoff_factor=2.0)


class TestAsyncRetry:
    @pytest.mark.asyncio
    async def test_succeeds_without_retry(self) -> None:
        calls = {"n": 0}

        async def op() -> str:
            calls["n"] += 1
            return "ok"

        assert await async_retry(op, max_attempts=3, delay=0.01) == "ok"
        assert calls["n"] == 1

    @pytest.mark.asyncio
    async def test_retries_then_succeeds(self) -> None:
        calls = {"n": 0}

        async def op() -> str:
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("transient")
            return "recovered"

        result = await async_retry(
            op,
            max_attempts=3,
            delay=0.01,
            backoff_factor=2.0,
            retry_on=(ConnectionError,),
        )
        assert result == "recovered"
        assert calls["n"] == 3

    @pytest.mark.asyncio
    async def test_exhausts_attempts(self) -> None:
        async def op() -> str:
            raise TimeoutError("still failing")

        with pytest.raises(TimeoutError, match="still failing"):
            await async_retry(
                op,
                max_attempts=2,
                delay=0.01,
                retry_on=(TimeoutError,),
            )

    @pytest.mark.asyncio
    async def test_does_not_retry_other_exceptions(self) -> None:
        calls = {"n": 0}

        async def op() -> str:
            calls["n"] += 1
            raise ValueError("permanent")

        with pytest.raises(ValueError, match="permanent"):
            await async_retry(
                op,
                max_attempts=5,
                delay=0.01,
                retry_on=(TimeoutError,),
            )
        assert calls["n"] == 1
