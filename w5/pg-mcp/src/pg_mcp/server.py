"""FastMCP server for PostgreSQL natural language query interface.

This module implements the MCP server using FastMCP, exposing the query
functionality as an MCP tool. It includes complete lifespan management for
initializing and cleaning up all components.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from asyncpg import Pool
from mcp.server.fastmcp import FastMCP

from pg_mcp.cache.schema_cache import SchemaCache
from pg_mcp.config.settings import Settings
from pg_mcp.db.pool import close_pools, create_pools
from pg_mcp.models.query import QueryRequest, QueryResponse, ReturnType
from pg_mcp.observability.logging import configure_logging, get_logger
from pg_mcp.observability.metrics import MetricsCollector
from pg_mcp.resilience.circuit_breaker import CircuitBreaker
from pg_mcp.resilience.rate_limiter import MultiRateLimiter
from pg_mcp.services.orchestrator import QueryOrchestrator
from pg_mcp.services.result_validator import ResultValidator
from pg_mcp.services.sql_executor import SQLExecutor
from pg_mcp.services.sql_generator import SQLGenerator
from pg_mcp.services.sql_validator import SQLValidator

logger = get_logger(__name__)

# Global state for lifespan management
_settings: Settings | None = None
_pools: dict[str, Pool] | None = None
_schema_cache: SchemaCache | None = None
_orchestrator: QueryOrchestrator | None = None
_metrics: MetricsCollector | None = None
_circuit_breaker: CircuitBreaker | None = None
_rate_limiter: MultiRateLimiter | None = None


@asynccontextmanager
async def lifespan(_app: FastMCP) -> AsyncIterator[None]:  # type: ignore[type-arg]
    """Lifespan context manager for server initialization and cleanup."""
    global _settings, _pools, _schema_cache, _orchestrator, _metrics
    global _circuit_breaker, _rate_limiter

    logger.info("Starting PostgreSQL MCP Server initialization...")

    try:
        logger.info("Loading configuration...")
        _settings = Settings()

        logger.info("Configuring logging...")
        configure_logging(
            level=_settings.observability.log_level,
            log_format=_settings.observability.log_format,
            enable_sensitive_filter=True,
        )

        logger.info(
            "Configuration loaded",
            extra={
                "environment": _settings.environment,
                "log_level": _settings.observability.log_level,
                "databases": [db.name for db in _settings.databases],
            },
        )

        logger.info("Creating database connection pools...")
        _pools = await create_pools(_settings.databases)
        for db_name in _pools:
            db_config = _settings.get_database_config(db_name)
            logger.info(
                f"Created connection pool for database '{db_name}'",
                extra={
                    "min_size": db_config.min_pool_size,
                    "max_size": db_config.max_pool_size,
                },
            )

        logger.info("Initializing schema cache...")
        _schema_cache = SchemaCache(_settings.cache)

        for db_name, pool in _pools.items():
            logger.info(f"Loading schema for database '{db_name}'...")
            schema = await _schema_cache.load(db_name, pool)
            logger.info(
                f"Schema loaded for '{db_name}'",
                extra={"tables": len(schema.tables)},
            )

        logger.info("Initializing metrics collector...")
        _metrics = MetricsCollector()

        if _settings.observability.metrics_enabled:
            _metrics.start_metrics_server(_settings.observability.metrics_port)
            logger.info(
                f"Metrics server started on port {_settings.observability.metrics_port}"
            )

        logger.info("Initializing service components...")

        sql_generator = SQLGenerator(_settings.openai)

        sql_validator = SQLValidator(config=_settings.security)

        sql_executors: dict[str, SQLExecutor] = {}
        for db_name, pool in _pools.items():
            db_config = _settings.get_database_config(db_name)
            sql_executors[db_name] = SQLExecutor(
                pool=pool,
                security_config=_settings.security,
                db_config=db_config,
            )
            logger.info(f"Created SQL executor for database '{db_name}'")

        result_validator = ResultValidator(
            openai_config=_settings.openai,
            validation_config=_settings.validation,
        )

        logger.info("Initializing resilience components...")
        _circuit_breaker = CircuitBreaker(
            failure_threshold=_settings.resilience.circuit_breaker_threshold,
            recovery_timeout=_settings.resilience.circuit_breaker_timeout,
        )
        _rate_limiter = MultiRateLimiter(
            query_limit=_settings.resilience.max_concurrent_queries,
            llm_limit=_settings.resilience.max_concurrent_llm_calls,
        )

        logger.info("Creating query orchestrator...")
        _orchestrator = QueryOrchestrator(
            sql_generator=sql_generator,
            sql_validator=sql_validator,
            sql_executors=sql_executors,
            result_validator=result_validator,
            schema_cache=_schema_cache,
            pools=_pools,
            resilience_config=_settings.resilience,
            validation_config=_settings.validation,
            circuit_breaker=_circuit_breaker,
            rate_limiter=_rate_limiter,
            metrics=_metrics,
        )

        logger.info("PostgreSQL MCP Server initialization complete!")
        logger.info(
            "Server ready to accept requests",
            extra={
                "databases": list(_pools.keys()),
                "cache_enabled": _settings.cache.enabled,
                "metrics_enabled": _settings.observability.metrics_enabled,
            },
        )

        yield

    finally:
        logger.info("Starting PostgreSQL MCP Server shutdown...")

        if _schema_cache is not None:
            try:
                import asyncio

                await asyncio.wait_for(_schema_cache.stop_auto_refresh(), timeout=3.0)
                logger.info("Schema auto-refresh stopped")
            except TimeoutError:
                logger.warning("Schema auto-refresh stop timed out")
            except Exception as e:
                logger.warning(f"Error stopping schema auto-refresh: {e!s}")

        if _pools is not None:
            try:
                await close_pools(_pools, timeout=5.0)
                logger.info("Database connection pools closed")
            except Exception as e:
                logger.error(f"Error closing connection pools: {e!s}")

        logger.info("PostgreSQL MCP Server shutdown complete")


# Create FastMCP server instance with lifespan
mcp = FastMCP("pg-mcp", lifespan=lifespan)


@mcp.tool()
async def query(
    question: str,
    database: str | None = None,
    return_type: str = "result",
) -> dict[str, Any]:
    """Execute a natural language query against PostgreSQL database.

    This tool converts natural language questions into SQL queries and executes
    them against the specified PostgreSQL database. It includes comprehensive
    security validation, result verification, and error handling.

    Args:
        question: Natural language description of the query.
        database: Target database name (optional if only one database is configured).
        return_type: ``sql`` to return generated SQL only, or ``result`` (default)
            to execute and return rows.

    Returns:
        dict: Query response with success flag, SQL, data/error, confidence, tokens.
    """
    global _orchestrator

    if _orchestrator is None:
        return {
            "success": False,
            "error": {
                "code": "SERVER_NOT_INITIALIZED",
                "message": "Server not initialized properly",
                "details": None,
            },
            "tokens_used": 0,
        }

    if return_type not in ("sql", "result"):
        return {
            "success": False,
            "error": {
                "code": "INVALID_PARAMETER",
                "message": f"Invalid return_type: '{return_type}'. Must be 'sql' or 'result'.",
                "details": {"return_type": return_type},
            },
            "tokens_used": 0,
        }

    try:
        request = QueryRequest(
            question=question,
            database=database,
            return_type=ReturnType(return_type),
        )
    except Exception as e:
        return {
            "success": False,
            "error": {
                "code": "INVALID_REQUEST",
                "message": f"Invalid request parameters: {e!s}",
                "details": {"error": str(e)},
            },
            "tokens_used": 0,
        }

    try:
        response: QueryResponse = await _orchestrator.execute_query(request)
        return response.to_dict()
    except Exception as e:
        logger.exception("Unexpected error in query tool")
        return {
            "success": False,
            "error": {
                "code": "INTERNAL_ERROR",
                "message": f"Internal server error: {e!s}",
                "details": {"error_type": type(e).__name__},
            },
            "tokens_used": 0,
        }


@mcp.tool()
async def health() -> dict[str, Any]:
    """Report server health, configured databases, and pool availability.

    Returns:
        dict: Health status including ready flag, database list, and component flags.
    """
    databases = list(_pools.keys()) if _pools else []
    ready = _orchestrator is not None and bool(databases)

    pool_stats: dict[str, Any] = {}
    if _pools is not None:
        for name, pool in _pools.items():
            try:
                pool_stats[name] = {
                    "size": pool.get_size(),
                    "free": pool.get_idle_size(),
                    "min": pool.get_min_size(),
                    "max": pool.get_max_size(),
                }
            except Exception as e:
                pool_stats[name] = {"error": str(e)}

    return {
        "status": "ok" if ready else "degraded",
        "ready": ready,
        "databases": databases,
        "pools": pool_stats,
        "components": {
            "orchestrator": _orchestrator is not None,
            "schema_cache": _schema_cache is not None,
            "metrics": _metrics is not None,
            "rate_limiter": _rate_limiter is not None,
            "circuit_breaker": _circuit_breaker is not None,
        },
    }


if __name__ == "__main__":
    """Run the server when executed directly."""
    import anyio

    anyio.run(mcp.run_stdio_async)
