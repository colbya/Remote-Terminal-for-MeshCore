import logging
import time

import aiosqlite

logger = logging.getLogger(__name__)

PENDING_NAME = "__pending_radio_export__"


async def migrate(conn: aiosqlite.Connection) -> None:
    """Seed a placeholder identity and backfill messages.identity_id.

    Migrations run before the radio connects, so we cannot read the radio's
    private key here. Instead, insert a placeholder row marked is_active=1 and
    backfill ``messages.identity_id`` to that row. After the radio connects,
    ``keystore.export_and_store_private_key`` replaces the placeholder in
    place (same id, real public_key + private_key_enc) and the backfill stays
    correct.

    Skips entirely if any identity already exists (manual seed, cross-machine
    sync, prior partial migration).
    """
    cursor = await conn.execute("SELECT COUNT(*) FROM identities")
    row = await cursor.fetchone()
    await cursor.close()
    existing = row[0] if row else 0
    if existing > 0:
        logger.info("Skipping placeholder seed: %d identities already present", existing)
        return

    now = int(time.time())
    cursor = await conn.execute(
        """
        INSERT INTO identities (
            name, public_key, private_key_enc, private_key_kdf,
            is_bot, advertise_enabled, is_active, created_at
        ) VALUES (?, ?, ?, ?, 0, 0, 1, ?)
        """,
        (PENDING_NAME, "", b"", "__pending__", now),
    )
    placeholder_id = cursor.lastrowid
    await cursor.close()

    if placeholder_id is None:
        logger.error("Failed to seed placeholder identity")
        return

    # Backfill existing messages only if the messages table exists. Migration
    # tests run against bare connections without the runtime schema; the
    # backfill is only meaningful for production DBs that already have rows.
    has_messages_cursor = await conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
    )
    has_messages = await has_messages_cursor.fetchone()
    await has_messages_cursor.close()
    if has_messages:
        await conn.execute(
            "UPDATE messages SET identity_id = ? WHERE identity_id IS NULL",
            (placeholder_id,),
        )
    await conn.commit()
    logger.info(
        "Seeded placeholder identity id=%d and backfilled existing messages",
        placeholder_id,
    )
