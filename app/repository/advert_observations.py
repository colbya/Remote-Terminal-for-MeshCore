"""Repository for advert_observations (Key Directory).

Each row is one (public_key, name) pair we have heard from the radio.
Repeat observations bump heard_count and last_seen — first_seen is frozen.
A node that rebrands (Alice → Alice_v2) gets a second row, preserving the
rebrand history. A name claimed by multiple keys produces multiple rows
under the same name (impersonation indicator).
"""

from __future__ import annotations

import time

from app.database import db
from app.models import AdvertObservation


class AdvertObservationRepository:
    """Repository for the advert_observations table."""

    @staticmethod
    def _escape_like(value: str) -> str:
        """Escape LIKE metacharacters so user input is matched literally."""
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _row_to_observation(row) -> AdvertObservation:
        return AdvertObservation(
            public_key=row["public_key"],
            name=row["name"],
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            heard_count=row["heard_count"],
            last_path=row["last_path"],
            last_path_len=row["last_path_len"],
            last_role=row["last_role"],
            last_lat=row["last_lat"],
            last_lon=row["last_lon"],
        )

    @staticmethod
    async def record(
        *,
        public_key: str,
        name: str,
        timestamp: int | None = None,
        last_path: str | None = None,
        last_path_len: int | None = None,
        last_role: int | None = None,
        last_lat: float | None = None,
        last_lon: float | None = None,
    ) -> None:
        """Insert a new observation, or bump heard_count + last_seen on conflict.

        first_seen is frozen on initial insert and never overwritten.
        last_* metadata is updated on every observation so the row reflects
        the most recent advert.

        Both public_key and name are required (we don't store nameless adverts;
        the directory is a name↔key mapping). Caller should skip ingestion
        for adverts without a name.
        """
        ts = timestamp if timestamp is not None else int(time.time())
        key = public_key.lower()
        async with db.tx() as conn:
            async with conn.execute(
                """
                INSERT INTO advert_observations
                    (public_key, name, first_seen, last_seen, heard_count,
                     last_path, last_path_len, last_role, last_lat, last_lon)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(public_key, name) DO UPDATE SET
                    last_seen     = MAX(advert_observations.last_seen, excluded.last_seen),
                    -- Only count fresh observations (advert ts >= our stored last_seen).
                    -- Stale or replayed packets that arrive after a newer one were already
                    -- captured; counting them again would inflate heard_count.
                    heard_count   = advert_observations.heard_count + CASE
                        WHEN excluded.last_seen >= advert_observations.last_seen THEN 1
                        ELSE 0
                    END,
                    last_path     = COALESCE(excluded.last_path, advert_observations.last_path),
                    last_path_len = COALESCE(
                        excluded.last_path_len, advert_observations.last_path_len
                    ),
                    last_role     = COALESCE(excluded.last_role, advert_observations.last_role),
                    last_lat      = COALESCE(excluded.last_lat, advert_observations.last_lat),
                    last_lon      = COALESCE(excluded.last_lon, advert_observations.last_lon)
                """,
                (key, name, ts, ts, last_path, last_path_len, last_role, last_lat, last_lon),
            ):
                pass

    @staticmethod
    async def get_by_name(name: str, *, limit: int = 25) -> list[AdvertObservation]:
        """Return all rows whose name matches exactly (case-insensitive).

        Ordered by last_seen DESC. If multiple keys share the name, all are
        returned — the caller (or the responder) decides how to surface that
        as a conflict.
        """
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT * FROM advert_observations
                WHERE LOWER(name) = LOWER(?)
                ORDER BY last_seen DESC
                LIMIT ?
                """,
                (name, limit),
            ) as cursor:
                rows = await cursor.fetchall()
        return [AdvertObservationRepository._row_to_observation(r) for r in rows]

    @staticmethod
    async def get_by_key_prefix(prefix: str, *, limit: int = 25) -> list[AdvertObservation]:
        """Return all rows whose public_key starts with prefix (case-insensitive).

        Returns one row per (public_key, name) pair — the caller may want to
        deduplicate by public_key for terse replies.
        """
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT * FROM advert_observations
                WHERE public_key LIKE ?
                ORDER BY last_seen DESC
                LIMIT ?
                """,
                (f"{prefix.lower()}%", limit),
            ) as cursor:
                rows = await cursor.fetchall()
        return [AdvertObservationRepository._row_to_observation(r) for r in rows]

    @staticmethod
    async def get_names_for_key(public_key: str) -> list[AdvertObservation]:
        """Return every (public_key, name) row recorded for this key.

        Used for cross-name discovery: 'Alice' resolves to a key that has
        also advertised as 'Alice_v2' and 'AliceMobile'.
        """
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT * FROM advert_observations
                WHERE public_key = ?
                ORDER BY last_seen DESC
                """,
                (public_key.lower(),),
            ) as cursor:
                rows = await cursor.fetchall()
        return [AdvertObservationRepository._row_to_observation(r) for r in rows]

    @staticmethod
    async def list_paginated(
        *,
        q: str | None = None,
        role: int | None = None,
        since: int | None = None,
        conflicts_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AdvertObservation], int]:
        """Paginated browse query for the Key Directory UI.

        ``q`` matches a name substring (case-insensitive) OR a public_key prefix
        (lowercased). ``role`` filters on ``last_role``. ``since`` filters on
        ``last_seen >= since``. ``conflicts_only=True`` restricts results to
        rows whose ``name`` is associated with more than one distinct key
        (case-insensitive — uses LOWER(name) so 'Alice' and 'alice' collide).

        Returns ``(rows, total)`` so the UI can paginate and show a total.
        """
        where: list[str] = []
        params: list[object] = []

        cleaned = (q or "").strip().lower()
        if cleaned:
            escaped = AdvertObservationRepository._escape_like(cleaned)
            where.append(
                "(LOWER(name) LIKE ? ESCAPE '\\' OR public_key LIKE ? ESCAPE '\\')"
            )
            params.append(f"%{escaped}%")
            params.append(f"{escaped}%")
        if role is not None:
            where.append("last_role = ?")
            params.append(role)
        if since is not None:
            where.append("last_seen >= ?")
            params.append(since)
        if conflicts_only:
            where.append(
                "LOWER(name) IN ("
                "  SELECT LOWER(name) FROM advert_observations"
                "  GROUP BY LOWER(name)"
                "  HAVING COUNT(DISTINCT public_key) > 1"
                ")"
            )

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""

        async with db.readonly() as conn:
            async with conn.execute(
                f"SELECT COUNT(*) AS c FROM advert_observations{where_sql}",
                params,
            ) as cursor:
                count_row = await cursor.fetchone()
            total = int(count_row["c"]) if count_row else 0

            page_params = list(params) + [limit, offset]
            async with conn.execute(
                f"""
                SELECT * FROM advert_observations{where_sql}
                ORDER BY last_seen DESC, public_key ASC
                LIMIT ? OFFSET ?
                """,
                page_params,
            ) as cursor:
                rows = await cursor.fetchall()
        return [AdvertObservationRepository._row_to_observation(r) for r in rows], total

    @staticmethod
    async def stats() -> dict[str, int]:
        """Aggregate counts for ?stats / GET /api/key-directory/stats."""
        cutoff_1h = int(time.time()) - 3600
        cutoff_24h = int(time.time()) - 86400
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT
                    COUNT(*)                          AS total_pairs,
                    COUNT(DISTINCT public_key)        AS distinct_keys,
                    COUNT(DISTINCT LOWER(name))       AS distinct_names,
                    COALESCE(SUM(heard_count), 0)     AS total_observations,
                    SUM(CASE WHEN last_seen >= ? THEN 1 ELSE 0 END)  AS pairs_last_1h,
                    SUM(CASE WHEN last_seen >= ? THEN 1 ELSE 0 END)  AS pairs_last_24h
                FROM advert_observations
                """,
                (cutoff_1h, cutoff_24h),
            ) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return {
                "total_pairs": 0,
                "distinct_keys": 0,
                "distinct_names": 0,
                "total_observations": 0,
                "pairs_last_1h": 0,
                "pairs_last_24h": 0,
            }
        return {
            "total_pairs": int(row["total_pairs"] or 0),
            "distinct_keys": int(row["distinct_keys"] or 0),
            "distinct_names": int(row["distinct_names"] or 0),
            "total_observations": int(row["total_observations"] or 0),
            "pairs_last_1h": int(row["pairs_last_1h"] or 0),
            "pairs_last_24h": int(row["pairs_last_24h"] or 0),
        }
