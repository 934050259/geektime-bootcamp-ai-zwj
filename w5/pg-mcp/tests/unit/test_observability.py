"""Unit tests for observability helpers and server health tool."""

from unittest.mock import MagicMock

import pytest

from pg_mcp.observability.metrics import MetricsCollector
from pg_mcp.observability.tracing import (
    clear_request_id,
    generate_request_id,
    get_request_id,
    request_context,
    set_request_id,
)


class TestTracing:
    def test_generate_request_id_unique(self) -> None:
        assert generate_request_id() != generate_request_id()

    def test_set_get_clear_request_id(self) -> None:
        clear_request_id()
        assert get_request_id() is None
        set_request_id("req-123")
        assert get_request_id() == "req-123"
        clear_request_id()
        assert get_request_id() is None

    @pytest.mark.asyncio
    async def test_request_context_sets_and_resets(self) -> None:
        clear_request_id()
        async with request_context("fixed-id") as req_id:
            assert req_id == "fixed-id"
            assert get_request_id() == "fixed-id"
        assert get_request_id() is None


class TestMetricsCollector:
    def test_increment_helpers_do_not_raise(self) -> None:
        metrics = MetricsCollector()
        metrics.increment_query_request("success", "blog_small")
        metrics.increment_llm_call("generate_sql")
        metrics.observe_llm_latency("generate_sql", 0.5)
        metrics.increment_llm_tokens("generate_sql", 10)
        metrics.increment_sql_rejected("SecurityViolationError")
        metrics.set_db_connections_active("blog_small", 3)
        metrics.observe_db_query_duration(0.02)
        metrics.set_schema_cache_age("blog_small", 12.0)


class TestHealthTool:
    @pytest.mark.asyncio
    async def test_health_ready_when_orchestrator_and_pools_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pg_mcp import server

        pool = MagicMock()
        pool.get_size.return_value = 4
        pool.get_idle_size.return_value = 2
        pool.get_min_size.return_value = 1
        pool.get_max_size.return_value = 10

        monkeypatch.setattr(server, "_orchestrator", MagicMock())
        monkeypatch.setattr(server, "_pools", {"blog_small": pool})
        monkeypatch.setattr(server, "_schema_cache", MagicMock())
        monkeypatch.setattr(server, "_metrics", MagicMock())
        monkeypatch.setattr(server, "_rate_limiter", MagicMock())
        monkeypatch.setattr(server, "_circuit_breaker", MagicMock())

        result = await server.health()

        assert result["status"] == "ok"
        assert result["ready"] is True
        assert result["databases"] == ["blog_small"]
        assert result["pools"]["blog_small"]["size"] == 4
        assert result["components"]["orchestrator"] is True

    @pytest.mark.asyncio
    async def test_health_degraded_when_not_initialized(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pg_mcp import server

        monkeypatch.setattr(server, "_orchestrator", None)
        monkeypatch.setattr(server, "_pools", None)
        monkeypatch.setattr(server, "_schema_cache", None)
        monkeypatch.setattr(server, "_metrics", None)
        monkeypatch.setattr(server, "_rate_limiter", None)
        monkeypatch.setattr(server, "_circuit_breaker", None)

        result = await server.health()

        assert result["status"] == "degraded"
        assert result["ready"] is False
        assert result["databases"] == []
