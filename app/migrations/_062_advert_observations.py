import logging

import aiosqlite

logger = logging.getLogger(__name__)


async def migrate(conn: aiosqlite.Connection) -> None:
    """Create advert_observations table for the Key Directory feature.

    Stores append-only-style observations of (public_key, name) pairs heard
    from the radio. Independent of the contacts table — observations survive
    contact deletion. Each distinct (public_key, name) pair is one row;
    repeat observations bump heard_count and last_seen.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS advert_observations (
            public_key    TEXT    NOT NULL,
            name          TEXT    NOT NULL,
            first_seen    INTEGER NOT NULL,
            last_seen     INTEGER NOT NULL,
            heard_count   INTEGER NOT NULL DEFAULT 1,
            last_path     TEXT,
            last_path_len INTEGER,
            last_role     INTEGER,
            last_lat      REAL,
            last_lon      REAL,
            PRIMARY KEY (public_key, name)
        )
        """
    )
    await conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_advert_obs_name_last_seen
            ON advert_observations(name, last_seen DESC)
        """
    )
    await conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_advert_obs_key_last_seen
            ON advert_observations(public_key, last_seen DESC)
        """
    )
    await conn.commit()
    logger.info("Created advert_observations table for Key Directory")
