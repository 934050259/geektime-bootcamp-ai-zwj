"""Query orchestrator for coordinating the complete query flow.

This module provides the QueryOrchestrator class that coordinates all components
of the query processing pipeline: SQL generation, validation, execution, and result
validation. It implements retry logic, error handling, and request tracking.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from asyncpg import Pool

from pg_mcp.cache.schema_cache import SchemaCache
from pg_mcp.config.settings import ResilienceConfig, ValidationConfig
from pg_mcp.models.errors import (
    DatabaseError,
    ErrorCode,
    LLMError,
    PgMcpError,
    RateLimitExceededError,
    SchemaLoadError,
    SecurityViolationError,
    SQLParseError,
)
from pg_mcp.models.query import (
    ErrorDetail,
    QueryRequest,
    QueryResponse,
    QueryResult,
    ReturnType,
    ValidationResult,
)
from pg_mcp.observability.metrics import MetricsCollector
from pg_mcp.observability.tracing import get_tracing_logger, request_context
from pg_mcp.resilience.circuit_breaker import CircuitBreaker
from pg_mcp.resilience.rate_limiter import MultiRateLimiter
from pg_mcp.resilience.retry import async_retry, compute_backoff_delay
from pg_mcp.services.result_validator import ResultValidator
from pg_mcp.services.sql_executor import SQLExecutor
from pg_mcp.services.sql_generator import SQLGenerator
from pg_mcp.services.sql_validator import SQLValidator

logger = get_tracing_logger(__name__)


class QueryOrchestrator:
    """Orchestrates the complete query processing pipeline.

    Coordinates SQL generation, validation, execution, and result validation
    with per-database executors, rate limiting, retries, metrics, and tracing.
    """

    def __init__(
        self,
        sql_generator: SQLGenerator,
        sql_validator: SQLValidator,
        sql_executors: dict[str, SQLExecutor],
        result_validator: ResultValidator,
        schema_cache: SchemaCache,
        pools: dict[str, Pool],
        resilience_config: ResilienceConfig,
        validation_config: ValidationConfig,
        circuit_breaker: CircuitBreaker | None = None,
        rate_limiter: MultiRateLimiter | None = None,
        metrics: MetricsCollector | None = None,
    ) -> None:
        """Initialize query orchestrator.

        Args:
            sql_generator: SQL generation service.
            sql_validator: SQL validation service.
            sql_executors: Mapping of database name to SQL executor.
            result_validator: Result validation service.
            schema_cache: Schema cache instance.
            pools: Dictionary mapping database names to connection pools.
            resilience_config: Resilience configuration for retries and circuit breaker.
            validation_config: Validation configuration including thresholds.
            circuit_breaker: Optional shared circuit breaker (created if omitted).
            rate_limiter: Optional rate limiter for LLM and DB calls.
            metrics: Optional metrics collector.
        """
        self.sql_generator = sql_generator
        self.sql_validator = sql_validator
        self.sql_executors = sql_executors
        self.result_validator = result_validator
        self.schema_cache = schema_cache
        self.pools = pools
        self.resilience_config = resilience_config
        self.validation_config = validation_config
        self.rate_limiter = rate_limiter
        self.metrics = metrics

        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=resilience_config.circuit_breaker_threshold,
            recovery_timeout=resilience_config.circuit_breaker_timeout,
        )

    async def execute_query(self, request: QueryRequest) -> QueryResponse:
        """Execute complete query flow from question to results."""
        async with request_context() as request_id:
            logger.info(
                "Starting query execution",
                extra={"request_id": request_id, "question": request.question[:100]},
            )
            start_seconds = time.perf_counter()
            database_name = "unknown"

            try:
                self._validate_question_length(request.question)

                database_name = self._resolve_database(request.database)
                logger.debug(
                    "Resolved database",
                    extra={"request_id": request_id, "database": database_name},
                )

                schema = self.schema_cache.get(database_name)
                if schema is None:
                    pool = self.pools.get(database_name)
                    if pool is None:
                        raise DatabaseError(
                            message=f"No connection pool available for database '{database_name}'",
                            details={"database": database_name},
                        )
                    try:
                        schema = await self.schema_cache.load(database_name, pool)
                    except Exception as e:
                        raise SchemaLoadError(
                            message=(
                                f"Failed to load schema for database '{database_name}': {e!s}"
                            ),
                            details={"database": database_name, "error": str(e)},
                        ) from e

                logger.debug(
                    "Schema loaded",
                    extra={
                        "request_id": request_id,
                        "database": database_name,
                        "tables": len(schema.tables),
                    },
                )

                generated_sql, validation_result, tokens_used = (
                    await self._generate_sql_with_retry(
                        question=request.question,
                        schema=schema,
                        request_id=request_id,
                    )
                )

                if request.return_type == ReturnType.SQL:
                    logger.info(
                        "Returning SQL only",
                        extra={
                            "request_id": request_id,
                            "sql_length": len(generated_sql),
                        },
                    )
                    self._record_query_metrics("success", database_name, start_seconds)
                    return QueryResponse(
                        success=True,
                        generated_sql=generated_sql,
                        validation=validation_result,
                        data=None,
                        error=None,
                        confidence=100,
                        tokens_used=tokens_used,
                    )

                executor = self._get_executor(database_name)
                logger.debug("Executing SQL", extra={"request_id": request_id})
                exec_start_ms = self._get_current_time_ms()

                results, total_count = await self._execute_with_guards(
                    executor, generated_sql, request_id
                )

                execution_time_ms = self._get_current_time_ms() - exec_start_ms
                if self.metrics is not None:
                    self.metrics.observe_db_query_duration(execution_time_ms / 1000.0)

                logger.info(
                    "SQL executed successfully",
                    extra={
                        "request_id": request_id,
                        "row_count": total_count,
                        "execution_time_ms": execution_time_ms,
                    },
                )

                result_confidence = await self._validate_results_safely(
                    question=request.question,
                    sql=generated_sql,
                    results=results,
                    row_count=total_count,
                    request_id=request_id,
                )

                query_result = QueryResult(
                    columns=list(results[0].keys()) if results else [],
                    rows=results,
                    row_count=len(results),
                    execution_time_ms=execution_time_ms,
                )

                self._record_query_metrics("success", database_name, start_seconds)
                return QueryResponse(
                    success=True,
                    generated_sql=generated_sql,
                    validation=validation_result,
                    data=query_result,
                    error=None,
                    confidence=result_confidence,
                    tokens_used=tokens_used,
                )

            except PgMcpError as e:
                logger.warning(
                    "Query execution failed with known error",
                    extra={
                        "request_id": request_id,
                        "error_code": e.code,
                        "error_message": str(e),
                    },
                )
                status = self._metrics_status_for_error(e)
                self._record_query_metrics(status, database_name, start_seconds)
                if e.code == ErrorCode.SECURITY_VIOLATION and self.metrics is not None:
                    reason = (e.details or {}).get("reason", "security_violation")
                    self.metrics.increment_sql_rejected(str(reason))
                return QueryResponse(
                    success=False,
                    generated_sql=None,
                    validation=None,
                    data=None,
                    error=ErrorDetail(
                        code=e.code.value,
                        message=e.message,
                        details=e.details,
                    ),
                    confidence=0,
                    tokens_used=None,
                )
            except Exception as e:
                logger.exception(
                    "Query execution failed with unexpected error",
                    extra={"request_id": request_id},
                )
                self._record_query_metrics("error", database_name, start_seconds)
                return QueryResponse(
                    success=False,
                    generated_sql=None,
                    validation=None,
                    data=None,
                    error=ErrorDetail(
                        code=ErrorCode.INTERNAL_ERROR.value,
                        message=f"Internal server error: {e!s}",
                        details={"error_type": type(e).__name__},
                    ),
                    confidence=0,
                    tokens_used=None,
                )

    def _validate_question_length(self, question: str) -> None:
        """Reject questions that exceed the configured maximum length."""
        max_len = self.validation_config.max_question_length
        if len(question) > max_len:
            raise PgMcpError(
                message=f"Question exceeds maximum length of {max_len} characters",
                code=ErrorCode.QUESTION_TOO_LONG,
                details={
                    "question_length": len(question),
                    "max_question_length": max_len,
                },
            )

    def _get_executor(self, database_name: str) -> SQLExecutor:
        """Select the executor for the resolved database."""
        executor = self.sql_executors.get(database_name)
        if executor is None:
            raise DatabaseError(
                message=f"No SQL executor available for database '{database_name}'",
                details={
                    "database": database_name,
                    "available_executors": list(self.sql_executors.keys()),
                },
            )
        return executor

    def _resolve_database(self, database: str | None) -> str:
        """Resolve database name from request or auto-select."""
        if database is not None:
            if database not in self.pools:
                raise DatabaseError(
                    message=f"Database '{database}' not found",
                    details={
                        "requested_database": database,
                        "available_databases": list(self.pools.keys()),
                    },
                )
            return database

        available_dbs = list(self.pools.keys())
        if len(available_dbs) == 0:
            raise DatabaseError(
                message="No databases configured",
                details={},
            )
        if len(available_dbs) == 1:
            return available_dbs[0]

        raise DatabaseError(
            message="Multiple databases available, please specify which to query",
            details={"available_databases": available_dbs},
        )

    async def _generate_sql_with_retry(
        self,
        question: str,
        schema: Any,
        request_id: str,
    ) -> tuple[str, ValidationResult, int | None]:
        """Generate and validate SQL with retry logic on validation failures."""
        if not self.circuit_breaker.allow_request():
            raise LLMError(
                message="SQL generation service is temporarily unavailable (circuit breaker open)",
                details={
                    "circuit_state": self.circuit_breaker.state,
                    "failure_count": self.circuit_breaker.failure_count,
                },
            )

        previous_sql: str | None = None
        error_feedback: str | None = None
        max_retries = self.resilience_config.max_retries
        tokens_used: int | None = None

        for attempt in range(max_retries + 1):
            try:
                logger.debug(
                    "Generating SQL",
                    extra={
                        "request_id": request_id,
                        "attempt": attempt + 1,
                        "max_retries": max_retries + 1,
                    },
                )

                llm_start = time.perf_counter()
                generated_sql = await self._call_llm_rate_limited(
                    question=question,
                    schema=schema,
                    previous_sql=previous_sql,
                    error_feedback=error_feedback,
                )
                llm_duration = time.perf_counter() - llm_start
                if self.metrics is not None:
                    self.metrics.increment_llm_call("generate_sql")
                    self.metrics.observe_llm_latency("generate_sql", llm_duration)

                logger.debug(
                    "SQL generated",
                    extra={
                        "request_id": request_id,
                        "sql_length": len(generated_sql),
                    },
                )

                try:
                    self.sql_validator.validate_or_raise(generated_sql)
                except (SecurityViolationError, SQLParseError) as validation_error:
                    if attempt < max_retries:
                        delay = compute_backoff_delay(
                            attempt,
                            delay=self.resilience_config.retry_delay,
                            backoff_factor=self.resilience_config.backoff_factor,
                        )
                        logger.warning(
                            "SQL validation failed, retrying with feedback",
                            extra={
                                "request_id": request_id,
                                "attempt": attempt + 1,
                                "error": str(validation_error),
                                "retry_delay": delay,
                            },
                        )
                        previous_sql = generated_sql
                        error_feedback = str(validation_error)
                        if self.metrics is not None:
                            reason = type(validation_error).__name__
                            self.metrics.increment_sql_rejected(reason)
                        await asyncio.sleep(delay)
                        continue

                    self.circuit_breaker.record_failure()
                    logger.error(
                        "SQL validation failed after all retries",
                        extra={
                            "request_id": request_id,
                            "attempts": attempt + 1,
                            "error": str(validation_error),
                        },
                    )
                    if self.metrics is not None:
                        self.metrics.increment_sql_rejected(type(validation_error).__name__)
                    raise

                self.circuit_breaker.record_success()
                logger.info(
                    "SQL generated and validated successfully",
                    extra={
                        "request_id": request_id,
                        "attempts": attempt + 1,
                    },
                )

                validation_result = ValidationResult(
                    is_valid=True,
                    is_select=True,
                    allows_data_modification=False,
                    uses_blocked_functions=[],
                    error_message=None,
                )
                return generated_sql, validation_result, tokens_used

            except (LLMError, SecurityViolationError, SQLParseError, RateLimitExceededError):
                raise
            except Exception as e:
                self.circuit_breaker.record_failure()
                logger.exception(
                    "Unexpected error during SQL generation",
                    extra={"request_id": request_id},
                )
                raise LLMError(
                    message=f"SQL generation failed unexpectedly: {e!s}",
                    details={"error_type": type(e).__name__},
                ) from e

        self.circuit_breaker.record_failure()
        raise LLMError(
            message="SQL generation failed after all retry attempts",
            details={"max_retries": max_retries},
        )

    async def _call_llm_rate_limited(
        self,
        question: str,
        schema: Any,
        previous_sql: str | None,
        error_feedback: str | None,
    ) -> str:
        """Invoke SQL generator under the LLM rate limiter when configured."""

        async def _generate() -> str:
            return await self.sql_generator.generate(
                question=question,
                schema=schema,
                previous_attempt=previous_sql,
                error_feedback=error_feedback,
            )

        if self.rate_limiter is None:
            return await _generate()

        try:
            async with self.rate_limiter.for_llm(
                timeout=self.resilience_config.rate_limit_timeout
            ):
                return await _generate()
        except TimeoutError as e:
            raise RateLimitExceededError(
                message="LLM rate limit exceeded; try again later",
                details={"resource": "llm"},
            ) from e

    async def _execute_with_guards(
        self,
        executor: SQLExecutor,
        sql: str,
        request_id: str,
    ) -> tuple[list[dict[str, Any]], int]:
        """Execute SQL with rate limiting and transient DB retries."""

        async def _run() -> tuple[list[dict[str, Any]], int]:
            return await executor.execute(sql)

        async def _run_rate_limited() -> tuple[list[dict[str, Any]], int]:
            if self.rate_limiter is None:
                return await _run()
            try:
                async with self.rate_limiter.for_queries(
                    timeout=self.resilience_config.rate_limit_timeout
                ):
                    return await _run()
            except TimeoutError as e:
                raise RateLimitExceededError(
                    message="Query rate limit exceeded; try again later",
                    details={"resource": "query"},
                ) from e

        # max_retries = additional retries after the first attempt
        max_attempts = self.resilience_config.max_retries + 1
        try:
            return await async_retry(
                _run_rate_limited,
                max_attempts=max_attempts,
                delay=self.resilience_config.retry_delay,
                backoff_factor=self.resilience_config.backoff_factor,
                retry_on=(DatabaseError,),
                operation_name=f"db_execute[{request_id}]",
            )
        except DatabaseError:
            raise

    async def _validate_results_safely(
        self,
        question: str,
        sql: str,
        results: list[dict[str, Any]],
        row_count: int,
        request_id: str,
    ) -> int:
        """Validate query results with error handling (non-blocking)."""
        if not self.validation_config.enabled:
            return 100

        try:
            logger.debug("Validating results", extra={"request_id": request_id})
            llm_start = time.perf_counter()
            validation_result = await self.result_validator.validate(
                question=question,
                sql=sql,
                results=results,
                row_count=row_count,
            )
            if self.metrics is not None:
                self.metrics.increment_llm_call("validate_result")
                self.metrics.observe_llm_latency(
                    "validate_result", time.perf_counter() - llm_start
                )

            logger.info(
                "Result validation completed",
                extra={
                    "request_id": request_id,
                    "confidence": validation_result.confidence,
                    "is_acceptable": validation_result.is_acceptable,
                    "min_confidence_score": self.validation_config.min_confidence_score,
                },
            )
            threshold = self.validation_config.min_confidence_score
            if validation_result.confidence < threshold:
                logger.warning(
                    "Result confidence below configured minimum",
                    extra={
                        "request_id": request_id,
                        "confidence": validation_result.confidence,
                        "min_confidence_score": threshold,
                    },
                )
            return validation_result.confidence

        except Exception as e:
            logger.warning(
                "Result validation failed, continuing with low confidence",
                extra={
                    "request_id": request_id,
                    "error": str(e),
                },
            )
            # Do not inflate confidence when validation cannot run.
            return 0

    def _record_query_metrics(
        self, status: str, database: str, start_seconds: float
    ) -> None:
        """Record query request counter and duration histogram."""
        if self.metrics is None:
            return
        self.metrics.increment_query_request(status=status, database=database)
        self.metrics.query_duration.observe(time.perf_counter() - start_seconds)

    @staticmethod
    def _metrics_status_for_error(error: PgMcpError) -> str:
        """Map application errors to metrics status labels."""
        if error.code == ErrorCode.SECURITY_VIOLATION:
            return "validation_failed"
        if error.code == ErrorCode.RATE_LIMIT_EXCEEDED:
            return "rate_limited"
        if error.code == ErrorCode.QUESTION_TOO_LONG:
            return "validation_failed"
        return "error"

    @staticmethod
    def _get_current_time_ms() -> float:
        """Get current time in milliseconds."""
        return time.time() * 1000
