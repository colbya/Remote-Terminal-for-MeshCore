"""
In-memory registry of MeshCore identities the base station can decrypt as.

The registry holds N identity slots. Each slot is one Ed25519 keypair with
its DB row id, name, and operational flags. ``is_active`` marks the identity
the radio firmware is currently loaded with — that's the one outgoing
messages are sent under, and the one the firmware ACKs DMs for.

The legacy single-key API (``get_private_key``, ``get_public_key``,
``has_private_key``, ``export_and_store_private_key``) is preserved by
delegating to the active slot. Existing callers — packet_processor,
radio_commands, radio_lifecycle — keep working unchanged.

Multi-identity callers use the new API: ``get_active_slot``, ``get_all_slots``,
``get_slots_for_first_byte`` (for narrowing DM decryption candidates),
``get_slot_by_id``, ``get_slot_by_pubkey``, ``reload_from_db``, ``set_active``.

Concurrency: ``reload_from_db`` builds a new registry into local dicts and
swaps them with single assignments — single assignment is atomic in CPython,
so concurrent decrypt callers reading via ``get_all_slots()`` see either old or
new state, never interleaved. Writes to the DB happen in the calling code
(IdentityRepository); the keystore is read-mostly and refreshed when those
writes complete.
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import nacl.bindings
from meshcore import EventType

from app.config import settings as app_settings
from app.decoder import derive_public_key
from app.repository.identities import IdentityRepository, StoredIdentity
from app.services.identity_crypto import (
    KDF_PLAINTEXT,
    KDF_SECRETBOX_V1,
    decrypt_private_key,
    encrypt_private_key,
    ensure_master_key,
)

if TYPE_CHECKING:
    from meshcore import MeshCore

logger = logging.getLogger(__name__)

NO_EVENT_RECEIVED_GUIDANCE = (
    "Radio command channel is unresponsive (no_event_received). Ensure that your firmware is not "
    "incompatible, outdated, or wrong-mode (e.g. repeater, not client), and that "
    "serial/TCP/BLE connectivity is successful (try another app and see if that one works?). The app cannot proceed because it cannot "
    "issue commands to the radio."
)

# Ed25519 group order (L) — used in the expanded signing primitive below
_L = 2**252 + 27742317777372353535851937790883648493


@dataclass(frozen=True)
class IdentitySlot:
    """An identity loaded into memory from the DB.

    ``private_key`` is the 64-byte MeshCore expanded format (scalar||prefix).
    ``public_key`` is the 32-byte Ed25519 key derived from the scalar.
    """

    identity_id: int
    name: str
    public_key: bytes
    private_key: bytes
    is_active: bool
    is_bot: bool
    advertise_enabled: bool
    last_active_at: int | None

    @property
    def public_key_hex(self) -> str:
        return self.public_key.hex()


# Registry state — replaced atomically by reload_from_db.
_slots_by_id: dict[int, IdentitySlot] = {}
_slots_by_first_byte: dict[int, list[IdentitySlot]] = {}
_active_slot_id: int | None = None


def ed25519_sign_expanded(message: bytes, scalar: bytes, prefix: bytes, public_key: bytes) -> bytes:
    """Sign a message using MeshCore's expanded Ed25519 key format.

    MeshCore stores 64-byte keys as scalar(32) || prefix(32). Standard Ed25519
    libraries expect seed format and would re-SHA-512 the key, so we perform
    the signing manually using the already-expanded key material.

    Port of meshcore-packet-capture's ed25519_sign_with_expanded_key().
    """
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    R = nacl.bindings.crypto_scalarmult_ed25519_base_noclamp(r.to_bytes(32, "little"))
    k = int.from_bytes(hashlib.sha512(R + public_key + message).digest(), "little") % _L
    s = (r + k * int.from_bytes(scalar, "little")) % _L
    return R + s.to_bytes(32, "little")


def clear_keys() -> None:
    """Clear all identity slots from the in-memory registry.

    Does NOT touch the DB. Used on disconnect so we don't keep keys in memory
    while the radio is gone, and during tests for isolation.
    """
    global _slots_by_id, _slots_by_first_byte, _active_slot_id
    had_keys = bool(_slots_by_id)
    _slots_by_id = {}
    _slots_by_first_byte = {}
    _active_slot_id = None
    if had_keys:
        logger.info("Cleared in-memory keystore")


def get_active_slot() -> IdentitySlot | None:
    """Return the active identity slot, or None if no key is loaded."""
    if _active_slot_id is None:
        return None
    return _slots_by_id.get(_active_slot_id)


def get_all_slots() -> list[IdentitySlot]:
    """Return all loaded slots, active first then most-recently-used."""
    slots = list(_slots_by_id.values())
    slots.sort(
        key=lambda s: (
            not s.is_active,
            -(s.last_active_at or 0),
            s.identity_id,
        )
    )
    return slots


def get_slots_for_first_byte(first_byte: int) -> list[IdentitySlot]:
    """Return slots whose public_key starts with this byte.

    Used by the DM decryption fast path: dest_hash and src_hash in DM packets
    are the first byte of the destination/source pubkey. This narrows the set
    of identities to try without doing N ECDH operations.
    """
    return list(_slots_by_first_byte.get(first_byte, ()))


def get_slot_by_id(identity_id: int) -> IdentitySlot | None:
    return _slots_by_id.get(identity_id)


def get_slot_by_pubkey(public_key_hex: str) -> IdentitySlot | None:
    target = public_key_hex.lower()
    for slot in _slots_by_id.values():
        if slot.public_key_hex == target:
            return slot
    return None


# ---- Legacy single-key API (active-slot delegation) ----


def get_private_key() -> bytes | None:
    slot = get_active_slot()
    return slot.private_key if slot else None


def get_public_key() -> bytes | None:
    slot = get_active_slot()
    return slot.public_key if slot else None


def has_private_key() -> bool:
    return _active_slot_id is not None and _active_slot_id in _slots_by_id


def set_private_key(key: bytes) -> None:
    """Install an in-memory-only synthetic active slot from a 64-byte key.

    Pre-multi-identity callers (tests, harnesses with no DB) used this to seed
    the keystore directly. New code should go through ``IdentityRepository``
    + ``reload_from_db``; this shim exists so legacy tests keep working
    without DB ceremony. The synthetic slot has identity_id=0 so it can never
    collide with a real DB row.
    """
    global _slots_by_id, _slots_by_first_byte, _active_slot_id
    if len(key) != 64:
        raise ValueError(f"Private key must be 64 bytes, got {len(key)}")
    public_key = derive_public_key(key)
    slot = IdentitySlot(
        identity_id=0,
        name="__synthetic__",
        public_key=public_key,
        private_key=key,
        is_active=True,
        is_bot=False,
        advertise_enabled=False,
        last_active_at=None,
    )
    _slots_by_id = {0: slot}
    _slots_by_first_byte = {public_key[0]: [slot]}
    _active_slot_id = 0
    logger.info("Synthetic identity slot installed (pubkey: %s...)", public_key.hex()[:12])


# ---- Registry mutation ----


async def reload_from_db() -> None:
    """Rebuild the registry from the identities table.

    Decrypts each row's private key, derives the public key, and indexes the
    slot by id and by public_key first byte. The new registry is built in
    local variables and assigned to the module globals atomically — concurrent
    readers see either the old or new view, never a half-built state.
    """
    global _slots_by_id, _slots_by_first_byte, _active_slot_id

    master_key = ensure_master_key(app_settings.database_path)
    stored = await IdentityRepository.list_stored()

    new_by_id: dict[int, IdentitySlot] = {}
    new_by_first_byte: dict[int, list[IdentitySlot]] = {}
    new_active: int | None = None

    for row in stored:
        slot = _stored_to_slot(row, master_key)
        if slot is None:
            continue
        new_by_id[slot.identity_id] = slot
        new_by_first_byte.setdefault(slot.public_key[0], []).append(slot)
        if slot.is_active:
            new_active = slot.identity_id

    _slots_by_id = new_by_id
    _slots_by_first_byte = new_by_first_byte
    _active_slot_id = new_active

    if new_active is not None:
        active_slot = new_by_id[new_active]
        logger.info(
            "Keystore loaded %d identities, active=%s (pubkey %s...)",
            len(new_by_id),
            active_slot.name,
            active_slot.public_key_hex[:12],
        )
    else:
        logger.info("Keystore loaded %d identities, no active slot", len(new_by_id))


def _stored_to_slot(row: StoredIdentity, master_key: bytes | None) -> IdentitySlot | None:
    """Decrypt a stored row into an in-memory slot. Logs and skips on failure."""
    try:
        private_key = decrypt_private_key(row.private_key_enc, row.private_key_kdf, master_key)
    except Exception as exc:
        logger.error(
            "Skipping identity %d (%s): cannot decrypt private key: %s",
            row.id,
            row.name,
            exc,
        )
        return None

    try:
        public_key = derive_public_key(private_key)
    except Exception as exc:
        logger.error(
            "Skipping identity %d (%s): cannot derive public key: %s",
            row.id,
            row.name,
            exc,
        )
        return None

    if public_key.hex() != row.public_key:
        logger.error(
            "Skipping identity %d (%s): pubkey mismatch (DB=%s, derived=%s)",
            row.id,
            row.name,
            row.public_key[:12],
            public_key.hex()[:12],
        )
        return None

    return IdentitySlot(
        identity_id=row.id,
        name=row.name,
        public_key=public_key,
        private_key=private_key,
        is_active=row.is_active,
        is_bot=row.is_bot,
        advertise_enabled=row.advertise_enabled,
        last_active_at=row.last_active_at,
    )


# ---- Radio key import path ----


async def export_and_store_private_key(mc: "MeshCore") -> bool:
    """Export the radio's private key and persist it as an identity row.

    On first run, the placeholder identity seeded by migration 064 is replaced
    in place — same row id, so ``messages.identity_id`` backfilled to the
    placeholder stays correct. On subsequent runs, the existing row matching
    the radio's pubkey is just marked active and refreshed in the registry.

    If the firmware reports a pubkey we've never seen, a new identity is
    created and marked active (Phase 2 swap-to-existing path covers the case
    where the user manually imported a key via the SDK CLI; this path covers
    fresh installs).

    Returns True on success, False if the firmware can't export.
    """
    logger.info("Exporting private key from radio...")
    try:
        result = await mc.commands.export_private_key()
    except Exception as exc:
        logger.error("Error exporting private key: %s", exc)
        return False

    if result.type == EventType.DISABLED:
        logger.warning(
            "Private key export disabled on radio firmware. "
            "Server-side DM decryption will not be available. "
            "Enable ENABLE_PRIVATE_KEY_EXPORT=1 in firmware to enable this feature."
        )
        return False

    if result.type != EventType.PRIVATE_KEY:
        reason = result.payload.get("reason") if isinstance(result.payload, dict) else None
        if result.type == EventType.ERROR and reason == "no_event_received":
            logger.error("%s Raw response: %s", NO_EVENT_RECEIVED_GUIDANCE, result.payload)
            raise RuntimeError(NO_EVENT_RECEIVED_GUIDANCE)
        logger.error("Failed to export private key: %s", result.payload)
        return False

    private_key_bytes = result.payload["private_key"]
    if len(private_key_bytes) != 64:
        logger.error("Radio returned %d-byte private key (expected 64)", len(private_key_bytes))
        return False

    public_key_hex = derive_public_key(private_key_bytes).hex()

    master_key = ensure_master_key(app_settings.database_path)
    enc, kdf = encrypt_private_key(private_key_bytes, master_key)

    # Check live AND soft-deleted rows: a soft-deleted row with this pubkey
    # would otherwise collide on the UNIQUE(public_key) index when
    # replace_pending UPDATEs the placeholder.
    existing_live = await IdentityRepository.get_by_pubkey(public_key_hex)
    if existing_live is not None:
        await IdentityRepository.set_active(existing_live.id)
    else:
        existing_any = await IdentityRepository.get_by_pubkey(public_key_hex, include_deleted=True)
        if existing_any is not None:
            # Soft-deleted match: restore in place rather than rewriting the
            # placeholder (which would crash on the UNIQUE constraint).
            await IdentityRepository.restore_soft_deleted(
                public_key=public_key_hex,
                name=_default_name_for_radio(public_key_hex),
                private_key_enc=enc,
                private_key_kdf=kdf,
                is_bot=False,
                notes=None,
            )
            await IdentityRepository.set_active(existing_any.id)
        else:
            replaced = await IdentityRepository.replace_pending(
                name=_default_name_for_radio(public_key_hex),
                public_key=public_key_hex,
                private_key_enc=enc,
                private_key_kdf=kdf,
            )
            if replaced is None:
                new_id = await IdentityRepository.create(
                    name=_default_name_for_radio(public_key_hex),
                    public_key=public_key_hex,
                    private_key_enc=enc,
                    private_key_kdf=kdf,
                )
                await IdentityRepository.set_active(new_id)

    await reload_from_db()
    return True


def _default_name_for_radio(public_key_hex: str) -> str:
    return f"Radio ({public_key_hex[:8]})"


# ---- Re-exported KDF tags (for callers who want to inspect storage) ----

__all__ = [
    "IdentitySlot",
    "KDF_PLAINTEXT",
    "KDF_SECRETBOX_V1",
    "NO_EVENT_RECEIVED_GUIDANCE",
    "clear_keys",
    "ed25519_sign_expanded",
    "export_and_store_private_key",
    "get_active_slot",
    "get_all_slots",
    "get_private_key",
    "get_public_key",
    "get_slot_by_id",
    "get_slot_by_pubkey",
    "get_slots_for_first_byte",
    "has_private_key",
    "reload_from_db",
    "set_private_key",
]
