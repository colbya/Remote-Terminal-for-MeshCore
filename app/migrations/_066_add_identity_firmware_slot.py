import logging

import aiosqlite

logger = logging.getLogger(__name__)


async def migrate(conn: aiosqlite.Connection) -> None:
    """Add identities.firmware_slot_idx for Phase 3 per-key send tracking.

    Forked MeshCore firmware (see firmware-patch/) exposes a 4-slot RAM
    key cache. Slot 0 is the device's flash identity; slots 1..3 are
    loaded/cleared by the host. This column tracks which firmware slot
    each identity occupies (NULL = not loaded into firmware).

    On stock (unmodified) firmware, this column is unused — Phase 2's
    hot-swap mechanism is the only path. Capability detection in
    ``app/services/firmware_capabilities.py`` flips the runtime mode.
    """
    try:
        await conn.execute("ALTER TABLE identities ADD COLUMN firmware_slot_idx INTEGER")
    except aiosqlite.OperationalError as exc:
        msg = str(exc).lower()
        if "duplicate column name" not in msg and "no such table" not in msg:
            raise
    await conn.commit()
    logger.info("Added identities.firmware_slot_idx column (Phase 3 per-key send)")
