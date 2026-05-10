"""
Per-identity send commands (Phase 3, forked firmware).

Wrappers over the proposed ``LOAD_KEY_SLOT`` / ``SEND_MSG_WITH_KEY`` /
``SEND_ADVERT_WITH_KEY`` commands. On stock firmware these wrappers
return None / False and callers fall back to Phase 2's hot-swap path.

The slot manager keeps slots 1..3 mapped to user-managed identities;
slot 0 is reserved for the firmware's flash identity (auto-loaded on
boot). Slot allocation is LRU: when a fourth identity needs a slot, the
least-recently-used slot is reclaimed.
"""

import logging
from typing import TYPE_CHECKING

from app.services.firmware_capabilities import has_per_key_send

if TYPE_CHECKING:
    from meshcore import MeshCore

logger = logging.getLogger(__name__)

# Slot 0 is the device's flash identity. Host-managed slots are 1..3.
HOST_SLOT_MIN = 1
HOST_SLOT_MAX = 3
HOST_SLOT_COUNT = HOST_SLOT_MAX - HOST_SLOT_MIN + 1

# Companion-protocol command bytes — must match the firmware fork's MyMesh.cpp.
# 65/66/67 (decimal) sit just above the highest stock-firmware command (64 =
# CMD_GET_DEFAULT_FLOOD_SCOPE) so the patch is additive on the wire. If
# upstream ever lands a command in this range, bump these constants and the
# matching #defines in MyMesh.cpp at the same time.
CMD_LOAD_KEY_SLOT = 65
CMD_SEND_MSG_WITH_KEY = 66
CMD_SEND_ADVERT_WITH_KEY = 67


async def load_key_into_slot(
    mc: "MeshCore",
    slot_idx: int,
    private_key: bytes,
) -> bool:
    """Load a 64-byte private key into firmware slot ``slot_idx``.

    Returns True on success, False if firmware doesn't support per-key
    send or the radio refuses the command. Slot 0 cannot be overwritten
    (it's the flash identity).
    """
    if not has_per_key_send():
        return False
    if slot_idx < HOST_SLOT_MIN or slot_idx > HOST_SLOT_MAX:
        raise ValueError(f"slot_idx {slot_idx} out of range [{HOST_SLOT_MIN}, {HOST_SLOT_MAX}]")
    if len(private_key) != 64:
        raise ValueError(f"private_key must be 64 bytes, got {len(private_key)}")

    payload = bytes([CMD_LOAD_KEY_SLOT, slot_idx]) + private_key
    try:
        result = await mc.send_only(payload)  # type: ignore[attr-defined]
    except Exception as exc:
        logger.warning("LOAD_KEY_SLOT failed for slot %d: %s", slot_idx, exc)
        return False
    return _result_is_ok(result)


async def send_dm_with_key(
    mc: "MeshCore",
    slot_idx: int,
    *,
    dest_pubkey: bytes,
    text: str,
    timestamp: int,
    attempt: int = 0,
) -> bool:
    """Send a DM signed/encrypted by the keypair in ``slot_idx``.

    Wire format: cmd(1) || slot_idx(1) || attempt(1) || timestamp(4) ||
    dest_pub_key_prefix(6) || text(*). The firmware uses a 6-byte prefix
    to ``lookupContactByPubKey`` (matching the legacy CMD_SEND_TXT_MSG
    convention), so callers can pass either the full 32-byte pubkey or
    just the first 6 bytes.

    Errors the firmware returns:
    - ERR_CODE_ILLEGAL_ARG: slot unloaded or out of range
    - ERR_CODE_NOT_FOUND: recipient pubkey not in contacts
    - ERR_CODE_BAD_STATE: a stock-path send is in flight; retry once it
      resolves. Host should already serialize sends via the bot send
      lock, but the firmware defends against the race anyway.
    - ERR_CODE_TABLE_FULL: packet pool exhausted

    The firmware reply on success is RESP_CODE_SENT followed by 10 bytes
    (was 9 in stock): flood-flag(1) expected_ack(4 LE) est_timeout(4 LE)
    sender_slot(1). The trailing slot byte echoes back the slot the send
    used, so the host can pair RESP_CODE_SENT with the originating outbox
    even if multiple per-key sends are in flight.

    PUSH_CODE_SEND_CONFIRMED similarly grew a trailing sender_slot byte
    (was 9, now 10) so ACKs from the radio can be routed to the right
    per-identity outbox by the host.
    """
    if not has_per_key_send():
        return False
    if slot_idx < HOST_SLOT_MIN or slot_idx > HOST_SLOT_MAX:
        raise ValueError(f"slot_idx {slot_idx} out of range")
    if len(dest_pubkey) < 6:
        raise ValueError(f"dest_pubkey must be at least 6 bytes, got {len(dest_pubkey)}")

    pubkey_prefix = dest_pubkey[:6]
    payload = (
        bytes([CMD_SEND_MSG_WITH_KEY, slot_idx, attempt])
        + timestamp.to_bytes(4, "little")
        + pubkey_prefix
        + text.encode("utf-8")
    )
    try:
        result = await mc.send_only(payload)  # type: ignore[attr-defined]
    except Exception as exc:
        logger.warning("SEND_MSG_WITH_KEY failed for slot %d: %s", slot_idx, exc)
        return False
    return _result_is_ok(result)


async def send_advert_with_key(
    mc: "MeshCore",
    slot_idx: int,
    *,
    flood: bool = True,
) -> bool:
    """Broadcast an advert under the keypair in ``slot_idx``.

    Stock firmware returns False (caller should fall back to the
    Phase 2 hot-swap path).
    """
    if not has_per_key_send():
        return False
    if slot_idx < HOST_SLOT_MIN or slot_idx > HOST_SLOT_MAX:
        raise ValueError(f"slot_idx {slot_idx} out of range")

    payload = bytes([CMD_SEND_ADVERT_WITH_KEY, slot_idx, 1 if flood else 0])
    try:
        result = await mc.send_only(payload)  # type: ignore[attr-defined]
    except Exception as exc:
        logger.warning("SEND_ADVERT_WITH_KEY failed for slot %d: %s", slot_idx, exc)
        return False
    return _result_is_ok(result)


def _result_is_ok(result) -> bool:
    """SDK ``send_only`` may return None, an Event, or raise.

    Until the firmware patch is built and the SDK extended, this is a
    permissive check — anything that didn't raise is treated as OK.
    Replace with strict event-type matching once the firmware exposes a
    well-defined response.
    """
    if result is None:
        return True
    return getattr(result, "type", None) is not None
