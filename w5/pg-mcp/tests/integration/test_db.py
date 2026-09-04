"""Integration tests for database pool lifecycle (mocked, no live Postgres)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pg_mcp.config.settings import DatabaseConfig
from pg_mcp.db.pool import close_pools, create_pool, create_pools


@pytest.fixture
def db_configs() -> list[DatabaseConfig]:
    return [
        DatabaseConfig(name="blog_small", host="localhost", min_pool_size=1, max_pool_size=2),
        DatabaseConfig(
            name="ecommerce_medium", host="localhost", min_pool_size=1, max_pool_size=2
        ),
    ]


class TestCreatePools:
    @pytest.mark.asyncio
    async def test_create_pools_maps_by_database_name(
        self, db_configs: list[DatabaseConfig]
    ) -> None:
        pool_a = MagicMock(name="pool_a")
        pool_b = MagicMock(name="pool_b")

        with patch(
            "pg_mcp.db.pool.create_pool",
            new=AsyncMock(side_effect=[pool_a, pool_b]),
        ) as mock_create:
            pools = await create_pools(db_configs)

        assert list(pools.keys()) == ["blog_small", "ecommerce_medium"]
        assert pools["blog_small"] is pool_a
        assert pools["ecommerce_medium"] is pool_b
        assert mock_create.await_count == 2

    @pytest.mark.asyncio
    async def test_create_pool_passes_config_fields(self) -> None:
        config = DatabaseConfig(
            host="db.example",
            port=5433,
            name="saas_crm_large",
            user="reader",
            password="secret",
            min_pool_size=2,
            max_pool_size=8,
            pool_timeout=15.0,
            command_timeout=20.0,
        )
        fake_pool = MagicMock()

        with patch(
            "pg_mcp.db.pool.asyncpg.create_pool",
            new=AsyncMock(return_value=fake_pool),
        ) as mock_asyncpg:
            pool = await create_pool(config)

        assert pool is fake_pool
        mock_asyncpg.assert_awaited_once_with(
            host="db.example",
            port=5433,
            database="saas_crm_large",
            user="reader",
            password="secret",
            min_size=2,
            max_size=8,
            timeout=15.0,
            command_timeout=20.0,
        )

    @pytest.mark.asyncio
    async def test_create_pool_raises_when_asyncpg_returns_none(self) -> None:
        with patch(
            "pg_mcp.db.pool.asyncpg.create_pool",
            new=AsyncMock(return_value=None),
        ):
            with pytest.raises(RuntimeError, match="Failed to create connection pool"):
                await create_pool(DatabaseConfig(name="x"))


class TestClosePools:
    @pytest.mark.asyncio
    async def test_close_pools_closes_each_pool(self) -> None:
        pool_a = MagicMock()
        pool_a.close = AsyncMock()
        pool_b = MagicMock()
        pool_b.close = AsyncMock()

        await close_pools({"a": pool_a, "b": pool_b}, timeout=1.0)

        pool_a.close.assert_awaited_once()
        pool_b.close.assert_awaited_once()
        pool_a.terminate.assert_not_called()
        pool_b.terminate.assert_not_called()

    @pytest.mark.asyncio
    async def test_close_pools_terminates_on_timeout(self) -> None:
        import asyncio

        pool = MagicMock()

        async def slow_close() -> None:
            await asyncio.sleep(5)

        pool.close = AsyncMock(side_effect=slow_close)
        pool.terminate = MagicMock()

        await close_pools({"slow": pool}, timeout=0.01)

        pool.terminate.assert_called_once()
