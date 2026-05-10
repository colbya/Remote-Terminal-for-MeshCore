"""
Firmware capability detection (Phase 3).

Forked MeshCore firmware exposes a ``features_v2`` bitfield in the
``GET_DEVICE_INFO`` response (v11+). ``FEATURE_PER_KEY_SEND`` (0x01)
means the firmware supports the new ``LOAD_KEY_SLOT`` /
``SEND_MSG_WITH_KEY`` / ``SEND_ADVERT_WITH_KEY`` commands. On stock
firmware the field is absent and the backend falls back to the legacy
hot-swap path implemented in Phase 2.

Detection sources (any one is sufficient — bool OR):
  1. ``device_info["features_v2"]`` bitfield — the canonical signal,
     populated once the upstream meshcore Python SDK starts parsing the
     trailing v11+ field.
  2. ``device_info["ver"]`` (firmware version string) ending in the
     ``+pks<N>`` suffix — fallback used until the SDK is updated. The
     fork's MyMesh.h sets FIRMWARE_VERSION to ``v1.15.0+pks1``.

Detected capability is process-global, refreshed on every post-connect
setup. Code that wants to vary behavior asks ``has_per_key_send()``;
code driving the new commands directly uses ``app/services/per_key_send.py``.
"""

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

FEATURE_PER_KEY_SEND = 0x01

# Sentinel suffix the per-key-send firmware fork appends to FIRMWARE_VERSION.
# Bumped as ``+pks1``, ``+pks2``, ... when the firmware breaks compat with
# its prior version. Match the prefix only — any suffix counts as supported.
_PKS_VERSION_RE = re.compile(r"\+pks\d+", re.IGNORECASE)


@dataclass
class FirmwareCapabilities:
    per_key_send: bool = False
    raw_features_v2: int = 0
    detection_source: str = "none"  # "features_v2", "version_suffix", or "none"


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

    via_features = bool(features_v2 & FEATURE_PER_KEY_SEND)

    via_version = False
    version_str = device_info.get("ver") or device_info.get("firmware_version") or ""
    if isinstance(version_str, str) and _PKS_VERSION_RE.search(version_str):
        via_version = True

    if via_features:
        source = "features_v2"
    elif via_version:
        source = "version_suffix"
    else:
        source = "none"

    new_caps = FirmwareCapabilities(
        per_key_send=via_features or via_version,
        raw_features_v2=features_v2,
        detection_source=source,
    )
    if new_caps.per_key_send and not _capabilities.per_key_send:
        logger.info(
            "Detected forked firmware with per-key send support (source=%s, features_v2=0x%02x, ver=%r)",
            source,
            features_v2,
            version_str,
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
