import logging

import aiosqlite

logger = logging.getLogger(__name__)


async def migrate(conn: aiosqlite.Connection) -> None:
    """Add app_settings.adverts_globally_disabled (Phase 2 advert gate).

    Hit by an external geo-fence trigger via
    ``POST /api/identities/adverts/global-disable`` to suppress all adverts
    when away from home. Per-identity advertise_enabled is AND'd with this
    column inside ``radio_sync.send_advertisement``.
    """
    try:
        await conn.execute(
            "ALTER TABLE app_settings ADD COLUMN adverts_globally_disabled INTEGER DEFAULT 0"
        )
    except aiosqlite.OperationalError as exc:
        msg = str(exc).lower()
        # Idempotent: column already added (fresh DBs) or table missing
        # (early migration tests run before SCHEMA_TABLES applies).
        if "duplicate column name" not in msg and "no such table" not in msg:
            raise
    await conn.commit()
    logger.info("Added app_settings.adverts_globally_disabled column")
