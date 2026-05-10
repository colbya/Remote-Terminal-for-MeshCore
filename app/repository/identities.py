import logging
import time
from dataclasses import dataclass

import aiosqlite

from app.database import db
from app.models import Identity

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoredIdentity:
    """An identity row including the encrypted private key.

    The repository returns ``Identity`` (no key material) for read APIs and
    ``StoredIdentity`` only for the keystore loader, which decrypts and holds
    keys in memory.
    """

    id: int
    name: str
    public_key: str
    private_key_enc: bytes
    private_key_kdf: str
    is_bot: bool
    advertise_enabled: bool
    is_active: bool
    notes: str | None
    activation_count: int
    created_at: int
    last_active_at: int | None


def _row_to_identity(row: aiosqlite.Row) -> Identity:
    return Identity(
        id=row["id"],
        name=row["name"],
        public_key=row["public_key"],
        is_bot=bool(row["is_bot"]),
        advertise_enabled=bool(row["advertise_enabled"]),
        is_active=bool(row["is_active"]),
        notes=row["notes"],
        activation_count=row["activation_count"],
        created_at=row["created_at"],
        last_active_at=row["last_active_at"],
    )


def _row_to_stored(row: aiosqlite.Row) -> StoredIdentity:
    return StoredIdentity(
        id=row["id"],
        name=row["name"],
        public_key=row["public_key"],
        private_key_enc=row["private_key_enc"],
        private_key_kdf=row["private_key_kdf"],
        is_bot=bool(row["is_bot"]),
        advertise_enabled=bool(row["advertise_enabled"]),
        is_active=bool(row["is_active"]),
        notes=row["notes"],
        activation_count=row["activation_count"],
        created_at=row["created_at"],
        last_active_at=row["last_active_at"],
    )


class IdentityRepository:
    """CRUD for identities with soft-delete semantics.

    All read methods filter out soft-deleted rows. ``set_active`` enforces the
    "exactly one active live identity" invariant by clearing all other rows'
    active flag in the same transaction; the partial unique index in the schema
    catches violations as a defense-in-depth.

    The ``__pending_radio_export__`` placeholder row (seeded by migration 064)
    is treated as a real row for active-flag purposes but its empty
    ``public_key`` excludes it from first-byte lookups. ``replace_pending`` is
    the migration path that turns it into the real radio identity.
    """

    PENDING_NAME = "__pending_radio_export__"
    PENDING_KDF = "__pending__"

    @staticmethod
    async def list_all(*, include_deleted: bool = False) -> list[Identity]:
        async with db.readonly() as conn:
            sql = "SELECT * FROM identities"
            if not include_deleted:
                sql += " WHERE deleted_at IS NULL"
            sql += " ORDER BY is_active DESC, last_active_at DESC, created_at ASC"
            async with conn.execute(sql) as cursor:
                rows = await cursor.fetchall()
                return [_row_to_identity(row) for row in rows if row["public_key"]]

    @staticmethod
    async def list_stored() -> list[StoredIdentity]:
        """Return all live identities including encrypted key material.

        Used by the keystore registry. Excludes soft-deleted rows AND the
        placeholder (empty ``public_key``) — the latter has no key material
        until ``replace_pending`` runs.
        """
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT * FROM identities
                WHERE deleted_at IS NULL AND public_key != ''
                """
            ) as cursor:
                rows = await cursor.fetchall()
                return [_row_to_stored(row) for row in rows]

    @staticmethod
    async def get_by_id(identity_id: int) -> Identity | None:
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT * FROM identities WHERE id = ? AND deleted_at IS NULL",
                (identity_id,),
            ) as cursor:
                row = await cursor.fetchone()
                return _row_to_identity(row) if row and row["public_key"] else None

    @staticmethod
    async def get_by_pubkey(public_key: str, *, include_deleted: bool = False) -> Identity | None:
        async with db.readonly() as conn:
            sql = "SELECT * FROM identities WHERE public_key = ?"
            params: tuple = (public_key.lower(),)
            if not include_deleted:
                sql += " AND deleted_at IS NULL"
            async with conn.execute(sql, params) as cursor:
                row = await cursor.fetchone()
                return _row_to_identity(row) if row else None

    @staticmethod
    async def get_pending_id() -> int | None:
        """Return the placeholder row id, if it still exists."""
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT id FROM identities WHERE name = ? AND public_key = '' LIMIT 1",
                (IdentityRepository.PENDING_NAME,),
            ) as cursor:
                row = await cursor.fetchone()
                return row["id"] if row else None

    @staticmethod
    async def create(
        *,
        name: str,
        public_key: str,
        private_key_enc: bytes,
        private_key_kdf: str,
        is_bot: bool = False,
        notes: str | None = None,
    ) -> int:
        """Insert a new identity row. Returns the new id.

        Raises ``aiosqlite.IntegrityError`` on UNIQUE collision against an
        existing live ``public_key``. The router layer translates that into a
        409 (or restores a soft-deleted row).
        """
        now = int(time.time())
        async with db.tx() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO identities (
                    name, public_key, private_key_enc, private_key_kdf,
                    is_bot, advertise_enabled, is_active, notes,
                    activation_count, created_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, 0, ?)
                """,
                (name, public_key.lower(), private_key_enc, private_key_kdf, is_bot, notes, now),
            )
            new_id = cursor.lastrowid
            await cursor.close()
        if new_id is None:
            raise RuntimeError("Failed to insert identity row")
        return new_id

    @staticmethod
    async def restore_soft_deleted(
        *,
        public_key: str,
        name: str,
        private_key_enc: bytes,
        private_key_kdf: str,
        is_bot: bool,
        notes: str | None,
    ) -> int | None:
        """Reincarnate a soft-deleted identity by its public key.

        Returns the row id if a soft-deleted row was found and restored,
        else ``None`` (caller falls through to ``create``).
        """
        async with db.tx() as conn:
            cursor = await conn.execute(
                """
                UPDATE identities
                SET name = ?, private_key_enc = ?, private_key_kdf = ?,
                    is_bot = ?, notes = ?, deleted_at = NULL,
                    advertise_enabled = 0, is_active = 0
                WHERE public_key = ? AND deleted_at IS NOT NULL
                RETURNING id
                """,
                (name, private_key_enc, private_key_kdf, is_bot, notes, public_key.lower()),
            )
            row = await cursor.fetchone()
            await cursor.close()
            return row["id"] if row else None

    @staticmethod
    async def replace_pending(
        *,
        name: str,
        public_key: str,
        private_key_enc: bytes,
        private_key_kdf: str,
    ) -> int | None:
        """Convert the placeholder seeded by migration 064 into a real identity.

        Preserves the row id so ``messages.identity_id`` backfilled to the
        placeholder stays correct. Returns the row id if a placeholder was
        replaced, else None (no placeholder to replace).
        """
        pending_id = await IdentityRepository.get_pending_id()
        if pending_id is None:
            return None
        async with db.tx() as conn:
            await conn.execute(
                """
                UPDATE identities
                SET name = ?, public_key = ?, private_key_enc = ?,
                    private_key_kdf = ?, is_active = 1
                WHERE id = ?
                """,
                (name, public_key.lower(), private_key_enc, private_key_kdf, pending_id),
            )
        return pending_id

    @staticmethod
    async def update(
        identity_id: int,
        *,
        name: str | None = None,
        is_bot: bool | None = None,
        advertise_enabled: bool | None = None,
        notes: str | None = None,
    ) -> Identity | None:
        sets = []
        params: list = []
        if name is not None:
            sets.append("name = ?")
            params.append(name)
        if is_bot is not None:
            sets.append("is_bot = ?")
            params.append(int(is_bot))
        if advertise_enabled is not None:
            sets.append("advertise_enabled = ?")
            params.append(int(advertise_enabled))
        if notes is not None:
            sets.append("notes = ?")
            params.append(notes)
        if not sets:
            return await IdentityRepository.get_by_id(identity_id)

        params.append(identity_id)
        async with db.tx() as conn:
            await conn.execute(
                f"UPDATE identities SET {', '.join(sets)} WHERE id = ? AND deleted_at IS NULL",
                params,
            )
        return await IdentityRepository.get_by_id(identity_id)

    @staticmethod
    async def soft_delete(identity_id: int) -> bool:
        now = int(time.time())
        async with db.tx() as conn:
            cursor = await conn.execute(
                """
                UPDATE identities
                SET deleted_at = ?, is_active = 0, advertise_enabled = 0
                WHERE id = ? AND deleted_at IS NULL
                """,
                (now, identity_id),
            )
            changed = cursor.rowcount > 0
            await cursor.close()
        return changed

    @staticmethod
    async def set_active(identity_id: int) -> bool:
        """Mark exactly one identity as active. Bumps last_active_at.

        Returns True if the target row was found and updated. Raises if the
        target id doesn't exist or is soft-deleted, *before* clearing the
        existing active flag — so we never end up with zero active rows when
        the caller passed a bad id.
        """
        now = int(time.time())
        async with db.tx() as conn:
            check = await conn.execute(
                "SELECT 1 FROM identities WHERE id = ? AND deleted_at IS NULL",
                (identity_id,),
            )
            row = await check.fetchone()
            await check.close()
            if row is None:
                return False

            await conn.execute("UPDATE identities SET is_active = 0")
            cursor = await conn.execute(
                """
                UPDATE identities
                SET is_active = 1, last_active_at = ?
                WHERE id = ? AND deleted_at IS NULL
                """,
                (now, identity_id),
            )
            changed = cursor.rowcount > 0
            await cursor.close()
        return changed

    @staticmethod
    async def increment_activation_count(identity_id: int) -> None:
        async with db.tx() as conn:
            await conn.execute(
                "UPDATE identities SET activation_count = activation_count + 1 WHERE id = ?",
                (identity_id,),
            )
