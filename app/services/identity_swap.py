"""
Identity swap (Phase 2): change which identity the radio firmware is loaded with.

Calls ``mc.commands.import_private_key`` to write the target identity's
scalar+prefix into firmware flash, then re-exports to refresh the keystore
and broadcasts a fresh advert. Single-flight via a process-local asyncio
lock; the radio operation lock serializes this against bot sends.

Cost: each swap is a flash write. The firmware's Ed25519 storage is in
configured nRF52/STM32 flash; lifetime is on the order of 10K-100K erase
cycles. We track ``activation_count`` per identity so the UI can warn
operators who are swapping aggressively (e.g. via repeated bot toggles)
that they're spending flash budget.

If the firmware is already loaded with the target identity (e.g. the
operator imported the key out-of-band via the SDK CLI), the swap is a no-op
DB update — no flash write.
"""

import asyncio
import logging

from fastapi import HTTPException

from app import keystore
from app.repository.identities import IdentityRepository
from app.services.radio_commands import (
    KeystoreRefreshError,
    RadioCommandRejectedError,
    import_private_key_and_refresh_keystore,
)
from app.services.radio_runtime import radio_runtime as radio_manager
from app.websocket import broadcast_event

logger = logging.getLogger(__name__)


# Single-flight: a state lock guards the in-progress flag (set/clear is atomic).
# The flag enforces "reject second caller immediately" semantics; the inner
# work then runs without re-acquiring the state lock so it can do its own IO.
_swap_state_lock = asyncio.Lock()
_swap_in_progress = False


class IdentityNotFoundError(LookupError):
    """The requested identity_id doesn't exist or is soft-deleted."""


class IdentitySwapBusyError(RuntimeError):
    """Another swap is already in progress (single-flight)."""


async def activate_identity(identity_id: int):
    """Make ``identity_id`` the radio's active identity.

    Returns the updated ``Identity`` model. Raises:
    - ``IdentityNotFoundError`` if the id doesn't resolve to a live identity
    - ``IdentitySwapBusyError`` if another swap is in progress
    - ``HTTPException(423)`` if the radio isn't connected
    - ``HTTPException(422)`` if the firmware rejects the import
    """
    global _swap_in_progress
    # Atomic check-and-set under the state lock — a second concurrent caller
    # either acquires _swap_state_lock first (and sees the flag clear) or
    # second (and sees it set, raising busy).
    async with _swap_state_lock:
        if _swap_in_progress:
            raise IdentitySwapBusyError("Another identity swap is in progress")
        _swap_in_progress = True

    try:
        target = await IdentityRepository.get_by_id(identity_id)
        if target is None:
            raise IdentityNotFoundError(f"Identity {identity_id} not found")

        # Already-active fast path: idempotent regardless of radio state. The
        # DB is the source of truth for "which identity is active"; verifying
        # that against the firmware is best-effort only.
        if target.is_active:
            return target

        slot = keystore.get_slot_by_id(identity_id)
        if slot is None:
            raise IdentityNotFoundError(
                f"Identity {identity_id} not loaded in keystore (was it just deleted?)"
            )

        if not radio_manager.is_connected:
            raise HTTPException(
                status_code=423,
                detail="Radio is not connected; cannot swap identity",
            )

        async with radio_manager.radio_operation("activate_identity") as mc:
            self_info_pubkey = ""
            if mc.self_info:
                self_info_pubkey = (mc.self_info.get("public_key") or "").lower()
            else:
                # mc.self_info can be None right after connect (post-connect
                # setup hasn't populated it yet). The no-op fast path can't
                # distinguish "firmware already has this key" from "we don't
                # know what's on the firmware," so we conservatively walk the
                # flash-write branch. Logged here so operators tracing a
                # "why did this swap write flash" question see the cause.
                logger.info(
                    "self_info unavailable; cannot verify if radio already has identity %s loaded — proceeding with flash write",
                    target.name,
                )

            if self_info_pubkey == slot.public_key.hex():
                # Firmware is already loaded with this identity; just sync DB
                # state without rewriting flash. This covers the case where
                # the operator imported a key out-of-band via the SDK CLI
                # before reaching the activate endpoint.
                logger.info(
                    "Identity %s (id=%d) already loaded on radio; updating DB only",
                    target.name,
                    identity_id,
                )
                await IdentityRepository.set_active(identity_id)
                await keystore.reload_from_db()
            else:
                logger.info(
                    "Activating identity %s (id=%d): writing private key to radio flash",
                    target.name,
                    identity_id,
                )
                try:
                    await import_private_key_and_refresh_keystore(
                        mc,
                        slot.private_key,
                        export_and_store_private_key_fn=keystore.export_and_store_private_key,
                    )
                except RadioCommandRejectedError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                except KeystoreRefreshError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc

                # export_and_store_private_key already set the new identity
                # active and reloaded the keystore. Bump activation_count for
                # the flash-wear visibility warning.
                await IdentityRepository.increment_activation_count(identity_id)

                # Broadcast a fresh advert so the mesh learns about the new
                # identity. Non-fatal if it doesn't go out — caller cares
                # about the swap, not the advert.
                from app.radio_sync import send_advertisement

                try:
                    await send_advertisement(mc, force=True, mode="flood")
                except Exception as exc:
                    logger.warning(
                        "Post-swap advert failed for identity %s: %s",
                        target.name,
                        exc,
                    )

        broadcast_event("identity_changed", {"identity_id": identity_id})

        # Return the freshly-loaded view from the DB (activation_count etc).
        refreshed = await IdentityRepository.get_by_id(identity_id)
        return refreshed if refreshed is not None else target
    finally:
        async with _swap_state_lock:
            _swap_in_progress = False
