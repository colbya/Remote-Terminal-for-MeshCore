"""Tests for firmware_capabilities feature detection.

The detector parses the ``features_v2`` field from ``GET_DEVICE_INFO``
and exposes a process-global ``has_per_key_send()`` flag. Stock firmware
(no field, or 0) is the safe default — every feature gate stays off.
"""

import pytest

from app.services.firmware_capabilities import (
    FEATURE_PER_KEY_SEND,
    has_per_key_send,
    reset,
    update_from_device_info,
)


@pytest.fixture(autouse=True)
def _reset_caps():
    reset()
    yield
    reset()


def test_default_has_per_key_send_is_false():
    assert has_per_key_send() is False


def test_stock_firmware_no_features_v2_field():
    """device_info missing the field — capability stays False."""
    update_from_device_info({"name": "stock"})
    assert has_per_key_send() is False


def test_stock_firmware_features_v2_zero():
    update_from_device_info({"features_v2": 0})
    assert has_per_key_send() is False


def test_forked_firmware_with_per_key_bit_set():
    update_from_device_info({"features_v2": FEATURE_PER_KEY_SEND})
    assert has_per_key_send() is True


def test_forked_firmware_string_hex_value():
    """Some SDKs serialize bitfields as hex strings — accept those too."""
    update_from_device_info({"features_v2": "0x01"})
    assert has_per_key_send() is True


def test_extra_bits_dont_break_existing_capability():
    """Future bits in features_v2 shouldn't disable per_key_send."""
    update_from_device_info({"features_v2": FEATURE_PER_KEY_SEND | 0x80})
    assert has_per_key_send() is True


def test_garbage_input_falls_back_to_safe_default():
    update_from_device_info({"features_v2": "not-a-number"})
    assert has_per_key_send() is False


def test_disconnect_resets():
    update_from_device_info({"features_v2": FEATURE_PER_KEY_SEND})
    assert has_per_key_send() is True
    update_from_device_info(None)
    assert has_per_key_send() is False


def test_reset_clears_state():
    update_from_device_info({"features_v2": FEATURE_PER_KEY_SEND})
    reset()
    assert has_per_key_send() is False
