import logging

import aiosqlite

logger = logging.getLogger(__name__)


async def migrate(conn: aiosqlite.Connection) -> None:
    """Create the identities table and add identity_id to messages.

    The identities table holds N Ed25519 keypairs the base station can decrypt
    DMs for and (in Phase 2) send as. ``is_active`` marks the identity currently
    loaded into the radio firmware; the partial unique index enforces "at most
    one active live identity." Soft-deleted rows (``deleted_at IS NOT NULL``)
    are excluded so a tombstoned-but-historically-active identity doesn't
    block a new activation.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS identities (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            name               TEXT    NOT NULL,
            public_key         TEXT    NOT NULL UNIQUE,
            private_key_enc    BLOB    NOT NULL,
            private_key_kdf    TEXT    NOT NULL DEFAULT 'secretbox-v1',
            is_bot             INTEGER NOT NULL DEFAULT 0,
            advertise_enabled  INTEGER NOT NULL DEFAULT 0,
            is_active          INTEGER NOT NULL DEFAULT 0,
            notes              TEXT,
            activation_count   INTEGER NOT NULL DEFAULT 0,
            created_at         INTEGER NOT NULL,
            last_active_at     INTEGER,
            deleted_at         INTEGER
        )
        """
    )
    await conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_identities_one_active
            ON identities(is_active)
            WHERE is_active = 1 AND deleted_at IS NULL
        """
    )
    await conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_identities_pubkey_first_byte
            ON identities(SUBSTR(public_key, 1, 2))
            WHERE deleted_at IS NULL
        """
    )

    # Best-effort add column. Cases handled:
    # - duplicate column name: fresh DB created via SCHEMA_TABLES which now
    #   includes identity_id (column already there).
    # - no such table: legacy migration tests run against an empty connection
    #   without the runtime schema. The runtime startup applies SCHEMA_TABLES
    #   first, so the column will be present there.
    try:
        await conn.execute("ALTER TABLE messages ADD COLUMN identity_id INTEGER")
    except aiosqlite.OperationalError as exc:
        msg = str(exc).lower()
        if "duplicate column name" not in msg and "no such table" not in msg:
            raise

    cursor = await conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
    )
    has_messages = await cursor.fetchone()
    await cursor.close()
    if has_messages:
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_identity_id_received
                ON messages(identity_id, received_at DESC)
            """
        )
    await conn.commit()
    logger.info("Created identities table and messages.identity_id column")
