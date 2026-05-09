"""Tests for migration 062: advert_observations table for the Key Directory."""

import aiosqlite
import pytest

from app.migrations import get_version, run_migrations, set_version
from tests.test_migrations.conftest import LATEST_SCHEMA_VERSION


class TestMigration062:
    """Migration 062 should create the advert_observations table and indexes."""

    @pytest.mark.asyncio
    async def test_creates_advert_observations_table(self):
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        try:
            await set_version(conn, 61)
            await conn.commit()

            applied = await run_migrations(conn)

            assert applied == LATEST_SCHEMA_VERSION - 61
            assert await get_version(conn) == LATEST_SCHEMA_VERSION

            cursor = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='advert_observations'"
            )
            row = await cursor.fetchone()
            assert row is not None, "advert_observations table should exist"

            cursor = await conn.execute("PRAGMA table_info(advert_observations)")
            cols = {row["name"] for row in await cursor.fetchall()}
            for required in (
                "public_key",
                "name",
                "first_seen",
                "last_seen",
                "heard_count",
                "last_path",
                "last_path_len",
                "last_role",
                "last_lat",
                "last_lon",
            ):
                assert required in cols, f"missing column {required}"
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_idempotent(self):
        """Running migration 062 twice should not error."""
        conn = await aiosqlite.connect(":memory:")
        conn.row_factory = aiosqlite.Row
        try:
            await set_version(conn, 61)
            await conn.commit()

            from app.migrations._062_advert_observations import migrate

            await migrate(conn)
            # Second invocation must not raise — CREATE TABLE IF NOT EXISTS.
            await migrate(conn)
        finally:
            await conn.close()
