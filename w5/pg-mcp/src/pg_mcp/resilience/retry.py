"""Async retry helpers with exponential backoff.

Used for transient LLM and database failures. Permanent application errors
(security violations, validation failures) should not be retried via this
module.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


async def async_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    max_attempts: int,
    delay: float,
    backoff_factor: float = 2.0,
    retry_on: Sequence[type[BaseException]] = (Exception,),
    operation_name: str = "operation",
) -> T:
    """Execute an async operation with exponential backoff retries.

    Args:
        operation: Zero-arg async callable to invoke.
        max_attempts: Total attempts including the first try (>= 1).
        delay: Initial delay in seconds before the first retry.
        backoff_factor: Multiplier applied to delay after each failure.
        retry_on: Exception types that trigger a retry.
        operation_name: Label used in log messages.

    Returns:
        Result of the successful operation.

    Raises:
        The last exception if all attempts fail, or any exception not in
        ``retry_on``.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    attempt = 0
    current_delay = delay
    last_error: BaseException | None = None

    while attempt < max_attempts:
        attempt += 1
        try:
            return await operation()
        except retry_on as exc:
            last_error = exc
            if attempt >= max_attempts:
                break
            logger.warning(
                "%s failed (attempt %s/%s): %s; retrying in %.2fs",
                operation_name,
                attempt,
                max_attempts,
                exc,
                current_delay,
            )
            await asyncio.sleep(current_delay)
            current_delay *= backoff_factor

    assert last_error is not None
    raise last_error


def compute_backoff_delay(
    attempt: int,
    *,
    delay: float,
    backoff_factor: float,
) -> float:
    """Compute sleep duration before the next retry.

    Args:
        attempt: Zero-based index of the upcoming retry (0 = first retry).
        delay: Initial delay in seconds.
        backoff_factor: Exponential multiplier.

    Returns:
        Delay in seconds for this attempt.
    """
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    return delay * (backoff_factor**attempt)
