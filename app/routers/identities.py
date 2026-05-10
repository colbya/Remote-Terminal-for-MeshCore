"""
REST API for managing local identities.

Phase 1 endpoints:
- GET    /identities                              list live identities
- POST   /identities                              import a new identity from hex private key
- GET    /identities/{id}                         single
- PATCH  /identities/{id}                         rename / toggle bot / advertise / notes
- DELETE /identities/{id}                         soft-delete
- POST   /identities/{id}/activate                returns 501 (real swap is Phase 2)
- POST   /identities/adverts/global-disable       store flag (gate is Phase 2)

The private key is never serialized to clients. Imports validate the 128-char
hex, derive the public key, encrypt the private key, then trigger a
background scan that re-decrypts historical DMs against the new key.
"""

import asyncio
import logging

import aiosqlite
from fastapi import APIRouter, BackgroundTasks, HTTPException

from app.config import settings as app_settings
from app.decoder import derive_public_key
from app.models import Identity, IdentityCreate, IdentityUpdate
from app.repository.identities import IdentityRepository
from app.services.identity_crypto import (
    IdentityCryptoError,
    encrypt_private_key,
    ensure_master_key,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/identities", tags=["identities"])


def _hex_to_private_key(hex_str: str) -> bytes:
    try:
        key = bytes.fromhex(hex_str)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid hex: {exc}") from exc
    if len(key) != 64:
        raise HTTPException(
            status_code=400,
            detail=f"Private key must be 64 bytes (128 hex chars), got {len(key)} bytes",
        )
    return key


@router.get("", response_model=list[Identity])
async def list_identities() -> list[Identity]:
    return await IdentityRepository.list_all()


@router.post("", response_model=Identity, status_code=201)
async def create_identity(
    payload: IdentityCreate,
    background_tasks: BackgroundTasks,
) -> Identity:
    """Import a new identity by 128-char hex private key.

    On UNIQUE collision against an existing live row: 409.
    On collision against a soft-deleted row: restore that row in place.
    """
    private_key = _hex_to_private_key(payload.private_key_hex)
    try:
        public_key_hex = derive_public_key(private_key).hex()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid private key: {exc}") from exc

    try:
        master_key = ensure_master_key(app_settings.database_path)
        enc, kdf = encrypt_private_key(private_key, master_key)
    except IdentityCryptoError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    restored_id = await IdentityRepository.restore_soft_deleted(
        public_key=public_key_hex,
        name=payload.name,
        private_key_enc=enc,
        private_key_kdf=kdf,
        is_bot=payload.is_bot,
        notes=payload.notes,
    )
    if restored_id is not None:
        new_id = restored_id
    else:
        try:
            new_id = await IdentityRepository.create(
                name=payload.name,
                public_key=public_key_hex,
                private_key_enc=enc,
                private_key_kdf=kdf,
                is_bot=payload.is_bot,
                notes=payload.notes,
            )
        except aiosqlite.IntegrityError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"An identity with public key {public_key_hex[:12]}... already exists",
            ) from exc

    await _refresh_keystore_async()
    _schedule_historical_decrypt(background_tasks, new_id)

    identity = await IdentityRepository.get_by_id(new_id)
    if identity is None:
        raise HTTPException(status_code=500, detail="Created identity vanished")
    return identity


@router.get("/{identity_id}", response_model=Identity)
async def get_identity(identity_id: int) -> Identity:
    identity = await IdentityRepository.get_by_id(identity_id)
    if identity is None:
        raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
    return identity


@router.patch("/{identity_id}", response_model=Identity)
async def update_identity(identity_id: int, payload: IdentityUpdate) -> Identity:
    updated = await IdentityRepository.update(
        identity_id,
        name=payload.name,
        is_bot=payload.is_bot,
        advertise_enabled=payload.advertise_enabled,
        notes=payload.notes,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
    await _refresh_keystore_async()
    return updated


@router.delete("/{identity_id}")
async def delete_identity(identity_id: int, force: bool = False) -> dict:
    """Soft-delete an identity. Active identities require ?force=1.

    The radio still has whatever key was loaded into firmware — soft-delete
    only removes our DB record. Phase 2 swap UX should warn before active
    deletion since the radio's flash will retain the now-orphaned key.
    """
    existing = await IdentityRepository.get_by_id(identity_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
    if existing.is_active and not force:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete the active identity without ?force=1. "
            "Activate another identity first, or pass force to acknowledge that "
            "the radio's loaded key will be orphaned.",
        )
    deleted = await IdentityRepository.soft_delete(identity_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
    if existing.is_active:
        logger.warning(
            "Force-deleted active identity %d (%s); radio still has its key loaded",
            identity_id,
            existing.name,
        )
    await _refresh_keystore_async()
    return {"status": "ok"}


@router.post("/{identity_id}/activate", response_model=Identity)
async def activate_identity(identity_id: int) -> Identity:
    """Phase 1: returns 501 unless already active.

    Real swap (firmware import_private_key + advert) lands in Phase 2 via
    app/services/identity_swap.py. We keep the route shape stable so the
    frontend can ship the same client code now and the backend lights up the
    behavior later.
    """
    existing = await IdentityRepository.get_by_id(identity_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
    if existing.is_active:
        return existing
    raise HTTPException(
        status_code=501,
        detail="Active identity swap is not yet implemented (Phase 2). "
        "Use the radio firmware's import_private_key flow to switch identities for now.",
    )


@router.post("/adverts/global-disable")
async def set_adverts_globally_disabled(payload: dict) -> dict:
    """Store the global advert-disable flag (Phase 1: stored, not gated).

    Phase 2 wires this into ``send_advertisement`` so an external geo-fence
    trigger (systemd timer with GPS, Home Assistant automation) can disable
    all adverts when the operator is away from home. Lands here in Phase 1 so
    the integrator can wire up early without waiting on the gating change.
    """
    disabled = bool(payload.get("disabled"))
    # Store on app_settings — but the column doesn't exist until migration 065
    # in Phase 2. Until then, accept the request and stash on a module global so
    # Phase 2 can read it from process state if it lands without the migration.
    _AdvertGlobalDisable.value = disabled
    logger.info("Global advert disable set to %s (Phase 1: stored, gating in Phase 2)", disabled)
    return {"global_disabled": disabled}


class _AdvertGlobalDisable:
    """Process-global mailbox for the advert disable flag, pre-Phase-2.

    Survives nothing across restarts — Phase 2 migration moves this to
    app_settings.adverts_globally_disabled. Tests and Phase 2 wiring read
    ``_AdvertGlobalDisable.value`` directly.
    """

    value: bool = False


async def _refresh_keystore_async() -> None:
    """Reload the keystore from the DB after a write.

    Lazy import avoids the circular dependency (keystore -> identity_crypto ->
    config; routers/identities -> keystore would close the loop).
    """
    from app.keystore import reload_from_db

    await reload_from_db()


def _schedule_historical_decrypt(background_tasks: BackgroundTasks, identity_id: int) -> None:
    from app.packet_processor import run_historical_dm_decryption_for_identity

    if background_tasks is None:
        asyncio.create_task(run_historical_dm_decryption_for_identity(identity_id))
    else:
        background_tasks.add_task(run_historical_dm_decryption_for_identity, identity_id)
