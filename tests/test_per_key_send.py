"""Tests for the per-key send wrappers.

The wrappers no-op safely on stock firmware (the common case in tests
and on every backend that hasn't flashed the firmware patch). When the
capability flag is on, they build the new commands and send via the SDK.
"""

from unittest.mock import AsyncMock

import pytest

from app.services import firmware_capabilities
from app.services.per_key_send import (
    CMD_LOAD_KEY_SLOT,
    CMD_SEND_ADVERT_WITH_KEY,
    CMD_SEND_MSG_WITH_KEY,
    HOST_SLOT_MAX,
    HOST_SLOT_MIN,
    load_key_into_slot,
    send_advert_with_key,
    send_dm_with_key,
)


@pytest.fixture(autouse=True)
def _reset_caps():
    firmware_capabilities.reset()
    yield
    firmware_capabilities.reset()


def _enable_per_key_send():
    firmware_capabilities.update_from_device_info(
        {"features_v2": firmware_capabilities.FEATURE_PER_KEY_SEND}
    )


@pytest.mark.asyncio
async def test_load_key_into_slot_returns_false_on_stock_firmware():
    """No firmware support → no command goes out."""
    mc = AsyncMock()
    mc.send_only = AsyncMock()
    result = await load_key_into_slot(mc, HOST_SLOT_MIN, b"\x00" * 64)
    assert result is False
    mc.send_only.assert_not_called()


@pytest.mark.asyncio
async def test_load_key_into_slot_sends_command_when_supported():
    _enable_per_key_send()
    mc = AsyncMock()
    mc.send_only = AsyncMock(return_value=None)

    private_key = b"\x42" * 64
    result = await load_key_into_slot(mc, HOST_SLOT_MIN, private_key)
    assert result is True

    sent_payload = mc.send_only.call_args.args[0]
    assert sent_payload[0] == CMD_LOAD_KEY_SLOT
    assert sent_payload[1] == HOST_SLOT_MIN
    assert sent_payload[2:] == private_key


@pytest.mark.asyncio
async def test_load_key_rejects_out_of_range_slot():
    _enable_per_key_send()
    mc = AsyncMock()
    with pytest.raises(ValueError, match="out of range"):
        await load_key_into_slot(mc, 0, b"\x00" * 64)
    with pytest.raises(ValueError, match="out of range"):
        await load_key_into_slot(mc, HOST_SLOT_MAX + 1, b"\x00" * 64)


@pytest.mark.asyncio
async def test_load_key_rejects_wrong_length():
    _enable_per_key_send()
    mc = AsyncMock()
    with pytest.raises(ValueError, match="64 bytes"):
        await load_key_into_slot(mc, HOST_SLOT_MIN, b"\x00" * 32)


@pytest.mark.asyncio
async def test_send_dm_with_key_serializes_correctly():
    _enable_per_key_send()
    mc = AsyncMock()
    mc.send_only = AsyncMock(return_value=None)

    dest = b"\xab" * 32
    timestamp = 0x12345678
    result = await send_dm_with_key(
        mc, HOST_SLOT_MIN, dest_pubkey=dest, text="hi", timestamp=timestamp
    )
    assert result is True
    payload = mc.send_only.call_args.args[0]
    assert payload[0] == CMD_SEND_MSG_WITH_KEY
    assert payload[1] == HOST_SLOT_MIN
    assert payload[2] == 0  # attempt
    assert int.from_bytes(payload[3:7], "little") == timestamp
    # Firmware uses 6-byte pubkey prefix (lookupContactByPubKey convention).
    assert payload[7:13] == dest[:6]
    assert payload[13:] == b"hi"


@pytest.mark.asyncio
async def test_send_advert_with_key_flood_flag():
    _enable_per_key_send()
    mc = AsyncMock()
    mc.send_only = AsyncMock(return_value=None)

    await send_advert_with_key(mc, HOST_SLOT_MIN, flood=True)
    flood_payload = mc.send_only.call_args.args[0]
    assert flood_payload[0] == CMD_SEND_ADVERT_WITH_KEY
    assert flood_payload[1] == HOST_SLOT_MIN
    assert flood_payload[2] == 1

    await send_advert_with_key(mc, HOST_SLOT_MIN, flood=False)
    zero_payload = mc.send_only.call_args.args[0]
    assert zero_payload[2] == 0


@pytest.mark.asyncio
async def test_send_dm_with_key_returns_false_on_stock_firmware():
    mc = AsyncMock()
    mc.send_only = AsyncMock()
    result = await send_dm_with_key(
        mc, HOST_SLOT_MIN, dest_pubkey=b"\x00" * 32, text="x", timestamp=1
    )
    assert result is False
    mc.send_only.assert_not_called()
