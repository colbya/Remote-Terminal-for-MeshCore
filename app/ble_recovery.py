"""Windows BLE recovery helpers.

Wraps WinRT pairing/unpairing APIs so RemoteTerm can self-heal from the two
Windows BLE failure modes the bleak library can't handle on its own:

1. Stale bonding cache (``unpair``) — Windows holds bonding info that the radio
   no longer agrees with, and every fresh attempt fails until the user removes
   the device manually under Settings > Bluetooth.
2. Just-Works-only pairing (``pair_with_pin``) — bleak's ``BleakClient.pair()``
   ignores any PIN and uses ``DevicePairingKinds.CONFIRM_ONLY``, which yields a
   bond too weak for the radio's UART RX char (writes fail with GATT 0x05).

On non-Windows platforms every public function is a no-op returning ``False`` /
``None`` so callers don't need to platform-guard at every call site.
"""

from __future__ import annotations

import logging
import platform
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncIterator

if TYPE_CHECKING:
    from winrt.windows.devices.bluetooth import BluetoothLEDevice

logger = logging.getLogger(__name__)

_IS_WINDOWS = platform.system() == "Windows"

# Addresses successfully PIN-paired in this process. A pre-existing Windows
# bond that we did NOT establish here may be from bleak's Just-Works flow
# (insufficient encryption for the radio's UART RX char), so we re-pair it
# the first time we encounter it. Cleared by ``unpair``.
_pin_paired_this_process: set[str] = set()


def _parse_address(address: str) -> int | None:
    """Convert ``"64:E8:33:6A:2A:49"`` to the 64-bit int form WinRT expects."""
    if not address:
        return None
    try:
        return int(address.replace(":", "").replace("-", ""), 16)
    except ValueError:
        return None


@asynccontextmanager
async def _open_device(address: str) -> AsyncIterator["BluetoothLEDevice | None"]:
    """Yield a WinRT BLE device handle for ``address``, or ``None`` if unavailable.

    Yields ``None`` on non-Windows hosts, malformed addresses, missing winrt
    package, or devices not visible to Windows — letting callers handle the
    "can't do anything" case with a simple ``if device is None: ...``. Always
    closes the handle on exit so the OS releases the GATT session.
    """
    if not _IS_WINDOWS:
        yield None
        return

    addr_int = _parse_address(address)
    if addr_int is None:
        logger.warning("Malformed BLE address %r", address)
        yield None
        return

    try:
        from winrt.windows.devices.bluetooth import BluetoothLEDevice
    except ImportError:
        logger.warning("winrt BLE module not importable")
        yield None
        return

    try:
        device = await BluetoothLEDevice.from_bluetooth_address_async(addr_int)
    except Exception:
        logger.warning("Could not resolve BLE device %s", address, exc_info=True)
        yield None
        return

    try:
        yield device
    finally:
        if device is not None:
            try:
                device.close()
            except Exception:
                pass


async def is_paired(address: str) -> bool:
    """Return True if Windows currently has a BLE pairing for ``address``."""
    async with _open_device(address) as device:
        if device is None:
            return False
        try:
            return bool(device.device_information.pairing.is_paired)
        except Exception:
            logger.debug("Reading pairing.is_paired failed", exc_info=True)
            return False


async def unpair(address: str) -> bool:
    """Remove the Windows BLE pairing for ``address``.

    Returns True only when an unpair operation actually executed against
    Windows. False when nothing was paired, the device was invisible, or the
    call failed — caller uses this to decide whether a retry is warranted.
    """
    try:
        from winrt.windows.devices.enumeration import DeviceUnpairingResultStatus
    except ImportError:
        logger.warning("winrt enumeration module not importable; cannot unpair")
        return False

    async with _open_device(address) as device:
        if device is None:
            return False
        try:
            pairing = device.device_information.pairing
            if not pairing.is_paired:
                logger.info("BLE device %s is not paired in Windows; nothing to unpair", address)
                return False

            result = await pairing.unpair_async()
            status = getattr(result, "status", None)
            if status in (
                DeviceUnpairingResultStatus.UNPAIRED,
                DeviceUnpairingResultStatus.ALREADY_UNPAIRED,
            ):
                _pin_paired_this_process.discard(address)
                logger.info("Unpaired BLE device %s from Windows (status=%s)", address, status)
                return True
            logger.warning("Unpair returned non-success status=%s for %s", status, address)
            return False
        except Exception:
            logger.warning("Unpair failed for %s", address, exc_info=True)
            return False


async def pair_with_pin(address: str, pin: str) -> bool:
    """Pair the BLE device using a static PIN passkey, via WinRT directly.

    Returns True on success or if we've already PIN-paired this device in
    this process. False on any failure; the caller should log and fall back
    to the normal connect path.

    If Windows reports the device as already paired but the bond wasn't
    established by this process, we treat it as untrusted (could be a
    Just-Works bond from bleak) and unpair-then-repair to guarantee the
    link reaches EncryptionAndAuthentication.
    """
    try:
        from winrt.windows.devices.enumeration import (
            DevicePairingKinds,
            DevicePairingProtectionLevel,
            DevicePairingResultStatus,
            DeviceUnpairingResultStatus,
        )
    except ImportError:
        logger.warning("winrt enumeration module not importable; cannot pair")
        return False

    async with _open_device(address) as device:
        if device is None:
            return False
        try:
            pairing = device.device_information.pairing
            just_unpaired = False

            if pairing.is_paired:
                if address in _pin_paired_this_process:
                    return True
                logger.info(
                    "Device %s has a pre-existing bond of unknown origin; "
                    "re-pairing with PIN to ensure proper encryption level",
                    address,
                )
                unpair_result = await pairing.unpair_async()
                unpair_status = getattr(unpair_result, "status", None)
                if unpair_status not in (
                    DeviceUnpairingResultStatus.UNPAIRED,
                    DeviceUnpairingResultStatus.ALREADY_UNPAIRED,
                ):
                    logger.warning(
                        "Pre-pair unpair returned status=%s for %s",
                        unpair_status,
                        address,
                    )
                    return False
                just_unpaired = True

            # Skip can_pair when we just unpaired: the cached pairing view is
            # stale after unpair_async and reports can_pair=False even though
            # the device clearly supports pairing (it was paired moments ago).
            if not just_unpaired and not pairing.can_pair:
                logger.warning("Device %s does not support pairing", address)
                return False

            custom = pairing.custom

            def on_pairing_requested(_sender, args):
                try:
                    if args.pairing_kind == DevicePairingKinds.PROVIDE_PIN:
                        args.accept_with_pin(pin)
                    else:
                        args.accept()
                except Exception:
                    logger.warning("Pairing-requested handler raised", exc_info=True)

            token = custom.add_pairing_requested(on_pairing_requested)
            try:
                result = await custom.pair_with_protection_level_async(
                    DevicePairingKinds.PROVIDE_PIN,
                    DevicePairingProtectionLevel.ENCRYPTION_AND_AUTHENTICATION,
                )
            finally:
                try:
                    custom.remove_pairing_requested(token)
                except Exception:
                    pass

            status = getattr(result, "status", None)
            if status in (
                DevicePairingResultStatus.PAIRED,
                DevicePairingResultStatus.ALREADY_PAIRED,
            ):
                if just_unpaired and status == DevicePairingResultStatus.ALREADY_PAIRED:
                    # No ceremony actually executed even though we just unpaired —
                    # Windows may have restored the bond from a cache the unpair
                    # didn't reach. Bond quality is uncertain; downstream GATT
                    # writes may still fail with 0x05, triggering the unpair
                    # recovery path which fully clears state.
                    logger.warning(
                        "Pair returned ALREADY_PAIRED immediately after unpair for %s; "
                        "bond quality is uncertain",
                        address,
                    )
                _pin_paired_this_process.add(address)
                logger.info("PIN-paired BLE device %s (status=%s)", address, status)
                return True
            logger.warning("PIN pairing for %s returned status=%s", address, status)
            return False
        except Exception:
            logger.warning("PIN pairing failed for %s", address, exc_info=True)
            return False


async def is_bluetooth_radio_on() -> bool | None:
    """Return True if the host Bluetooth radio is enabled, False if off, None if unknown."""
    if not _IS_WINDOWS:
        return None

    try:
        from winrt.windows.devices.radios import Radio, RadioKind, RadioState
    except ImportError:
        return None

    try:
        radios = await Radio.get_radios_async()
    except Exception:
        logger.debug("Radio.get_radios_async failed", exc_info=True)
        return None

    for radio in radios:
        try:
            if radio.kind == RadioKind.BLUETOOTH:
                return radio.state == RadioState.ON
        except Exception:
            continue

    return None
