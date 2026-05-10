"""
Firmware capability detection (Phase 3).

Forked MeshCore firmware exposes a ``features_v2`` bitfield in the
``GET_DEVICE_INFO`` response. ``FEATURE_PER_KEY_SEND`` (0x01) means the
firmware supports the new ``LOAD_KEY_SLOT`` / ``SEND_MSG_WITH_KEY`` /
``SEND_ADVERT_WITH_KEY`` commands. On stock firmware this bit is absent
(or the field doesn't exist), and the backend falls back to the legacy
hot-swap path implemented in Phase 2.

The detected capability is process-global state, refreshed on every
post-connect setup. Code that wants to vary behavior asks
``has_per_key_send()``; code that wants to drive the new commands
directly uses ``app/services/per_key_send.py``.
"""

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

FEATURE_PER_KEY_SEND = 0x01


@dataclass
class FirmwareCapabilities:
    per_key_send: bool = False
    raw_features_v2: int = 0


_capabilities = FirmwareCapabilities()


def get_capabilities() -> FirmwareCapabilities:
    """Return the most recent capability snapshot."""
    return _capabilities


def has_per_key_send() -> bool:
    """Whether the connected firmware supports per-key send commands.

    Returns False on stock firmware or when the radio hasn't connected
    yet — callers can use this as a feature gate without worrying about
    None.
    """
    return _capabilities.per_key_send


def update_from_device_info(device_info: dict | None) -> FirmwareCapabilities:
    """Refresh capabilities from a freshly-fetched ``device_info`` payload.

    Called by the radio lifecycle after ``GET_DEVICE_INFO``. Tolerant of
    stock firmware (missing ``features_v2``) — sets per_key_send=False
    silently.
    """
    global _capabilities
    if not device_info:
        _capabilities = FirmwareCapabilities()
        return _capabilities

    features_v2 = 0
    try:
        raw = device_info.get("features_v2")
        if isinstance(raw, int):
            features_v2 = raw
        elif isinstance(raw, str):
            features_v2 = int(raw, 0)
    except (TypeError, ValueError):
        features_v2 = 0

    new_caps = FirmwareCapabilities(
        per_key_send=bool(features_v2 & FEATURE_PER_KEY_SEND),
        raw_features_v2=features_v2,
    )
    if new_caps.per_key_send and not _capabilities.per_key_send:
        logger.info(
            "Detected forked firmware with per-key send support (features_v2=0x%02x)",
            features_v2,
        )
    elif _capabilities.per_key_send and not new_caps.per_key_send:
        logger.warning(
            "Lost per-key send capability (firmware downgraded? reconnect to a different device?)"
        )
    _capabilities = new_caps
    return _capabilities


def reset() -> None:
    """Clear capability state (used on disconnect and in tests)."""
    global _capabilities
    _capabilities = FirmwareCapabilities()
