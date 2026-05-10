"""
Phase 3 firmware validation harness.

Run against a radio flashed with the firmware patch in firmware-patch/. The
harness verifies that the new per-key send commands work end-to-end before
the backend's capability detector flips on.

Usage:
    PYTHONPATH=. uv run python scripts/test_per_key_send.py --transport serial --port /dev/ttyACM0

If the harness passes, the backend's `firmware_capabilities` module will
detect the support automatically on next radio connect — no further action
needed.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from pathlib import Path

# Ensure ``app`` is importable when run from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.decoder import derive_public_key  # noqa: E402
from app.services.firmware_capabilities import (  # noqa: E402
    update_from_device_info,
)
from app.services.per_key_send import (  # noqa: E402
    HOST_SLOT_MIN,
    load_key_into_slot,
    send_advert_with_key,
)


def _make_clamped_key() -> bytes:
    """A 64-byte MeshCore-format keypair (clamped scalar + random prefix)."""
    scalar = bytearray(secrets.token_bytes(32))
    scalar[0] &= 0xF8
    scalar[31] &= 0x7F
    scalar[31] |= 0x40
    return bytes(scalar) + secrets.token_bytes(32)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=["serial", "tcp", "ble"], required=True)
    parser.add_argument("--port", help="Serial port path (e.g. /dev/ttyACM0)")
    parser.add_argument("--host", help="TCP host")
    parser.add_argument("--tcp-port", type=int, default=5000)
    parser.add_argument("--ble-address", help="BLE address")
    parser.add_argument("--ble-pin", help="BLE pairing PIN")
    args = parser.parse_args()

    from meshcore import MeshCore

    if args.transport == "serial":
        if not args.port:
            parser.error("--port required for serial")
        mc = await MeshCore.create_serial(args.port)
    elif args.transport == "tcp":
        if not args.host:
            parser.error("--host required for tcp")
        mc = await MeshCore.create_tcp(args.host, args.tcp_port)
    else:
        if not args.ble_address or not args.ble_pin:
            parser.error("--ble-address and --ble-pin required for ble")
        mc = await MeshCore.create_ble(args.ble_address, args.ble_pin)

    print("[1/4] Reading device_info...")
    device_info = mc.self_info or {}
    caps = update_from_device_info(device_info)
    print(f"  features_v2 = 0x{caps.raw_features_v2:02x}, per_key_send = {caps.per_key_send}")
    if not caps.per_key_send:
        print("  FAIL: firmware does not advertise FEATURE_PER_KEY_SEND.")
        print("  Confirm the firmware fork is flashed and GET_DEVICE_INFO returns features_v2.")
        return 1

    print("[2/4] Generating fresh test keypair...")
    test_priv = _make_clamped_key()
    test_pub = derive_public_key(test_priv)
    print(f"  test pubkey: {test_pub.hex()[:16]}...")

    print(f"[3/4] LOAD_KEY_SLOT(slot={HOST_SLOT_MIN}, private_key=test_priv)...")
    ok = await load_key_into_slot(mc, HOST_SLOT_MIN, test_priv)
    if not ok:
        print("  FAIL: firmware rejected LOAD_KEY_SLOT.")
        return 1
    print("  OK")

    print(f"[4/4] SEND_ADVERT_WITH_KEY(slot={HOST_SLOT_MIN}, flood=True)...")
    ok = await send_advert_with_key(mc, HOST_SLOT_MIN, flood=True)
    if not ok:
        print("  FAIL: firmware rejected SEND_ADVERT_WITH_KEY.")
        return 1
    print(f"  OK — advert sent under {test_pub.hex()[:16]}...")
    print()
    print("PASS. Sniff with a second radio to confirm the advert was signed by")
    print(f"the test key ({test_pub.hex()}) and not the device's flash identity.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
