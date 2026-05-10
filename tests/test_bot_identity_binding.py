"""Tests for the FanoutModule bot_identity_id binding (Phase 2).

Covers:
- Unbound module runs for any active identity (legacy default)
- Bound module runs only when the bound identity is active
- Bot tick loop honors the binding (user choice: silent when bot key inactive)
"""

import pytest

from app.fanout.base import FanoutModule


class _StubModule(FanoutModule):
    """Concrete subclass for tests — overrides the abstract status property."""

    @property
    def status(self) -> str:
        return "connected"


def test_unbound_module_runs_for_any_identity():
    module = _StubModule("test", {}, name="unbound")
    assert module.bot_identity_id is None
    assert module.is_active_for_identity(None) is True
    assert module.is_active_for_identity(1) is True
    assert module.is_active_for_identity(42) is True


def test_bound_module_runs_only_when_matched():
    module = _StubModule("test", {"bot_identity_id": 7}, name="bound")
    assert module.bot_identity_id == 7
    assert module.is_active_for_identity(7) is True
    assert module.is_active_for_identity(8) is False
    assert module.is_active_for_identity(None) is False


def test_bound_module_runs_for_any_identity_when_per_key_send_supported():
    """Phase 3: forked firmware lets bound bots send under their own slot
    regardless of which identity is the radio's "active" one."""
    from app.services import firmware_capabilities

    module = _StubModule("test", {"bot_identity_id": 7}, name="bound")
    firmware_capabilities.update_from_device_info(
        {"features_v2": firmware_capabilities.FEATURE_PER_KEY_SEND}
    )
    try:
        assert module.is_active_for_identity(7) is True
        # On stock this would be False; with per-key send the binding
        # collapses to a no-op gate.
        assert module.is_active_for_identity(8) is True
        assert module.is_active_for_identity(None) is True
    finally:
        firmware_capabilities.reset()


def test_invalid_bot_identity_id_falls_back_to_unbound():
    """Garbage in the JSON shouldn't break dispatch — treat as unbound."""
    module = _StubModule("test", {"bot_identity_id": "not-a-number"}, name="garbled")
    assert module.bot_identity_id is None
    assert module.is_active_for_identity(1) is True


@pytest.mark.asyncio
async def test_helper_bot_skips_tick_when_not_active(test_db, monkeypatch):
    """When the bot is bound to identity X but the radio's active identity is
    Y, the helper bot tick exits without sending anything."""
    from app.fanout import helper_bot
    from app.services import radio_runtime

    # Arrange: bot bound to id=99, active identity is id=1.
    bot = helper_bot.HelperBotModule(
        config_id="hb",
        config={"bot_identity_id": 99, "channels": [{"channel_key": "ABC"}]},
        name="hb",
    )

    class _StubRuntime:
        is_connected = True

    monkeypatch.setattr(radio_runtime, "radio_runtime", _StubRuntime())

    class _StubSlot:
        identity_id = 1

    monkeypatch.setattr(
        "app.keystore.get_active_slot",
        lambda: _StubSlot(),
    )

    # Should-send-for-rule must NOT be reached. Patch it to fail loudly.
    async def _fail(_rule):
        raise AssertionError("Bot ran a rule despite identity binding mismatch")

    monkeypatch.setattr(bot, "_maybe_send_for_rule", _fail)

    # Run one process pass — should exit silently.
    await bot._process_all_rules()
