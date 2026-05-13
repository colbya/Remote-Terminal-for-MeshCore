"""Unit tests for app.ble_recovery.pair_with_pin and its process-level bond cache.

These tests inject a fake WinRT device via ``_open_device`` so the pairing
internals run without touching a real Bluetooth adapter. They require the
``winrt.windows.devices.enumeration`` enums to be importable, which is only
the case on Windows.
"""

from __future__ import annotations

import platform
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

pytestmark = pytest.mark.skipif(
    platform.system() != "Windows",
    reason="ble_recovery pairing internals only run on Windows",
)


def _make_fake_device(*, is_paired: bool, can_pair: bool = True):
    """Build a MagicMock that quacks like a WinRT BluetoothLEDevice for our use."""
    pairing = MagicMock()
    pairing.is_paired = is_paired
    pairing.can_pair = can_pair
    pairing.unpair_async = AsyncMock()
    pairing.custom.add_pairing_requested = MagicMock(return_value="token")
    pairing.custom.remove_pairing_requested = MagicMock()
    pairing.custom.pair_with_protection_level_async = AsyncMock()
    device = MagicMock()
    device.device_information.pairing = pairing
    return device


def _patch_open_device(monkeypatch, device):
    @asynccontextmanager
    async def _fake_open(_address: str):
        yield device

    monkeypatch.setattr("app.ble_recovery._open_device", _fake_open)


def _clear_cache():
    from app import ble_recovery

    ble_recovery._pin_paired_this_process.clear()


@pytest.fixture(autouse=True)
def _reset_cache_between_tests():
    _clear_cache()
    yield
    _clear_cache()


@pytest.mark.asyncio
async def test_pair_with_pin_unpaired_device_calls_winrt_pair(monkeypatch):
    """On a fresh (unpaired) device, pair_with_pin invokes the WinRT pair flow."""
    from app import ble_recovery
    from winrt.windows.devices.enumeration import DevicePairingResultStatus

    device = _make_fake_device(is_paired=False)
    device.device_information.pairing.custom.pair_with_protection_level_async.return_value = MagicMock(
        status=DevicePairingResultStatus.PAIRED
    )
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is True
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_awaited_once()
    device.device_information.pairing.unpair_async.assert_not_awaited()
    assert "AA:BB:CC:DD:EE:FF" in ble_recovery._pin_paired_this_process


@pytest.mark.asyncio
async def test_pair_with_pin_cached_address_short_circuits(monkeypatch):
    """If the address is in the process cache and Windows says paired, do nothing."""
    from app import ble_recovery

    ble_recovery._pin_paired_this_process.add("AA:BB:CC:DD:EE:FF")
    device = _make_fake_device(is_paired=True)
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is True
    device.device_information.pairing.unpair_async.assert_not_awaited()
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_pair_with_pin_foreign_bond_triggers_unpair_then_repair(monkeypatch):
    """A paired device not in our cache must be unpaired and re-paired."""
    from app import ble_recovery
    from winrt.windows.devices.enumeration import (
        DevicePairingResultStatus,
        DeviceUnpairingResultStatus,
    )

    device = _make_fake_device(is_paired=True)
    device.device_information.pairing.unpair_async.return_value = MagicMock(
        status=DeviceUnpairingResultStatus.UNPAIRED
    )
    device.device_information.pairing.custom.pair_with_protection_level_async.return_value = MagicMock(
        status=DevicePairingResultStatus.PAIRED
    )
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is True
    device.device_information.pairing.unpair_async.assert_awaited_once()
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_awaited_once()
    assert "AA:BB:CC:DD:EE:FF" in ble_recovery._pin_paired_this_process


@pytest.mark.asyncio
async def test_pair_with_pin_foreign_bond_unpair_failure_aborts(monkeypatch):
    """If the pre-pair unpair fails, we should NOT proceed to re-pair."""
    from app import ble_recovery

    device = _make_fake_device(is_paired=True)
    # Pretend unpair returned an unknown / failure status.
    device.device_information.pairing.unpair_async.return_value = MagicMock(status=99)
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is False
    device.device_information.pairing.unpair_async.assert_awaited_once()
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_not_awaited()
    assert "AA:BB:CC:DD:EE:FF" not in ble_recovery._pin_paired_this_process


@pytest.mark.asyncio
async def test_unpair_invalidates_pair_with_pin_cache(monkeypatch):
    """Calling unpair() must drop the cached PIN-paired marker so we re-pair next time."""
    from app import ble_recovery
    from winrt.windows.devices.enumeration import DeviceUnpairingResultStatus

    ble_recovery._pin_paired_this_process.add("AA:BB:CC:DD:EE:FF")
    device = _make_fake_device(is_paired=True)
    device.device_information.pairing.unpair_async.return_value = MagicMock(
        status=DeviceUnpairingResultStatus.UNPAIRED
    )
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.unpair("AA:BB:CC:DD:EE:FF")

    assert result is True
    assert "AA:BB:CC:DD:EE:FF" not in ble_recovery._pin_paired_this_process


@pytest.mark.asyncio
async def test_pair_with_pin_repair_skips_stale_can_pair_check(monkeypatch):
    """After unpair, the cached pairing view's can_pair goes stale-False; the
    re-pair path must ignore it and proceed to the pair call anyway. Regression
    test for the 50s-on-first-deploy bug.
    """
    from app import ble_recovery
    from winrt.windows.devices.enumeration import (
        DevicePairingResultStatus,
        DeviceUnpairingResultStatus,
    )

    # Simulate WinRT's stale local view: paired=True initially, and even after
    # unpair_async the cached pairing object continues to report can_pair=False.
    device = _make_fake_device(is_paired=True, can_pair=False)
    device.device_information.pairing.unpair_async.return_value = MagicMock(
        status=DeviceUnpairingResultStatus.UNPAIRED
    )
    device.device_information.pairing.custom.pair_with_protection_level_async.return_value = MagicMock(
        status=DevicePairingResultStatus.PAIRED
    )
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is True
    device.device_information.pairing.unpair_async.assert_awaited_once()
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_pair_with_pin_repair_already_paired_warns(monkeypatch, caplog):
    """If Windows returns ALREADY_PAIRED right after a successful unpair, the
    ceremony didn't actually execute — the bond may still be the original bad
    one. We still cache + return True (the downstream GATT failure will trigger
    recovery), but emit a warning so the operator sees the anomaly.
    """
    import logging

    from app import ble_recovery
    from winrt.windows.devices.enumeration import (
        DevicePairingResultStatus,
        DeviceUnpairingResultStatus,
    )

    device = _make_fake_device(is_paired=True)
    device.device_information.pairing.unpair_async.return_value = MagicMock(
        status=DeviceUnpairingResultStatus.UNPAIRED
    )
    device.device_information.pairing.custom.pair_with_protection_level_async.return_value = MagicMock(
        status=DevicePairingResultStatus.ALREADY_PAIRED
    )
    _patch_open_device(monkeypatch, device)

    with caplog.at_level(logging.WARNING, logger="app.ble_recovery"):
        result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is True
    assert "AA:BB:CC:DD:EE:FF" in ble_recovery._pin_paired_this_process
    assert any(
        "ALREADY_PAIRED immediately after unpair" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_pair_with_pin_unsupported_device_returns_false(monkeypatch):
    """can_pair=False short-circuits with False (no WinRT pair call)."""
    from app import ble_recovery

    device = _make_fake_device(is_paired=False, can_pair=False)
    _patch_open_device(monkeypatch, device)

    result = await ble_recovery.pair_with_pin("AA:BB:CC:DD:EE:FF", "123456")

    assert result is False
    device.device_information.pairing.custom.pair_with_protection_level_async.assert_not_awaited()
