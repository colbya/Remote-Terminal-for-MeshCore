"""Tests for the helper_bot fanout module: scheduling, rotation, validation."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

import app.repository.fanout as fanout_mod
from app.database import Database
from app.fanout.helper_bot import (
    HelperBotModule,
    _RuleState,
    pick_message,
    should_send_now,
)
from app.fanout.manager import FanoutManager
from app.repository.fanout import FanoutConfigRepository

# ---------------------------------------------------------------------------
# Pure scheduling/rotation helpers
# ---------------------------------------------------------------------------


class TestShouldSendNow:
    def test_returns_false_when_interval_zero(self):
        rule = {"interval_seconds": 0}
        state = _RuleState(last_send_at=0.0)
        assert not should_send_now(rule, state, now_mono=10_000.0)

    def test_returns_false_before_interval_elapsed(self):
        rule = {"interval_seconds": 60}
        state = _RuleState(last_send_at=10_000.0)
        assert not should_send_now(rule, state, now_mono=10_059.0)

    def test_returns_true_after_interval_elapsed(self):
        rule = {"interval_seconds": 60}
        state = _RuleState(last_send_at=10_000.0)
        assert should_send_now(rule, state, now_mono=10_061.0)

    def test_returns_false_when_interval_is_invalid(self):
        rule = {"interval_seconds": "oops"}
        state = _RuleState(last_send_at=0.0)
        assert not should_send_now(rule, state, now_mono=10_000.0)


class TestPickMessage:
    def test_returns_none_when_pool_empty(self):
        rule = {"messages": [], "rotation": "sequential"}
        state = _RuleState()
        assert pick_message(rule, state, remote_pool=[]) is None

    def test_filters_empty_strings(self):
        rule = {"messages": ["", "  ", "tip"], "rotation": "sequential"}
        state = _RuleState()
        assert pick_message(rule, state, remote_pool=[]) == "tip"

    def test_sequential_rotation_round_robin(self):
        rule = {"messages": ["a", "b", "c"], "rotation": "sequential"}
        state = _RuleState()
        picks = [pick_message(rule, state, remote_pool=[]) for _ in range(7)]
        assert picks == ["a", "b", "c", "a", "b", "c", "a"]

    def test_random_rotation_returns_value_from_pool(self):
        rule = {"messages": ["a", "b"], "rotation": "random"}
        state = _RuleState()
        # Patch random.choice deterministically.
        with patch("app.fanout.helper_bot.random.choice", return_value="b"):
            assert pick_message(rule, state, remote_pool=[]) == "b"
        # Random rotation must NOT advance the rotation_index (only sequential does).
        assert state.rotation_index == 0

    def test_remote_pool_appends_when_use_remote_pool_true(self):
        rule = {
            "messages": ["local"],
            "rotation": "sequential",
            "use_remote_pool": True,
        }
        state = _RuleState()
        picks = [pick_message(rule, state, remote_pool=["remote"]) for _ in range(3)]
        assert picks == ["local", "remote", "local"]

    def test_remote_pool_ignored_when_use_remote_pool_false(self):
        rule = {
            "messages": ["local"],
            "rotation": "sequential",
            "use_remote_pool": False,
        }
        state = _RuleState()
        assert pick_message(rule, state, remote_pool=["remote"]) == "local"


# ---------------------------------------------------------------------------
# Router-level validation + scope enforcement
# ---------------------------------------------------------------------------


def _valid_rule(channel_key: str = "AB" * 16) -> dict:
    return {
        "channel_key": channel_key,
        "interval_seconds": 3600,
        "skip_if_active_within_seconds": 0,
        "rotation": "sequential",
        "messages": ["tip one"],
        "use_remote_pool": False,
    }


class TestHelperBotValidator:
    def test_accepts_minimal_valid_config(self):
        from app.routers.fanout import _validate_helper_bot_config

        config = {"channels": [_valid_rule()]}
        _validate_helper_bot_config(config)
        assert len(config["channels"]) == 1
        # channel_key normalized to upper-case.
        assert config["channels"][0]["channel_key"] == ("AB" * 16).upper()

    def test_rejects_short_channel_key(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule(channel_key="abcd")
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule]})
        assert exc.value.status_code == 400
        assert "channel_key" in exc.value.detail

    def test_rejects_interval_below_minimum(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule()
        rule["interval_seconds"] = 30  # below 60s minimum
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule]})
        assert exc.value.status_code == 400

    def test_rejects_invalid_rotation(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule()
        rule["rotation"] = "spiral"
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule]})
        assert exc.value.status_code == 400

    def test_rejects_empty_messages_when_remote_pool_disabled(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule()
        rule["messages"] = []
        rule["use_remote_pool"] = False
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule]})
        assert exc.value.status_code == 400

    def test_allows_empty_messages_when_remote_pool_enabled(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule()
        rule["messages"] = []
        rule["use_remote_pool"] = True
        config = {
            "channels": [rule],
            "remote_pool_url": "https://example.com/pool.json",
        }
        _validate_helper_bot_config(config)
        assert config["channels"][0]["messages"] == []

    def test_rejects_use_remote_pool_without_url(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule = _valid_rule()
        rule["use_remote_pool"] = True
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule]})
        assert exc.value.status_code == 400
        assert "remote_pool_url" in exc.value.detail

    def test_rejects_invalid_remote_pool_url_scheme(self):
        from app.routers.fanout import _validate_helper_bot_config

        config = {
            "channels": [_valid_rule()],
            "remote_pool_url": "ftp://nope.example.com",
        }
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config(config)
        assert exc.value.status_code == 400

    def test_rejects_duplicate_channel_keys(self):
        from app.routers.fanout import _validate_helper_bot_config

        rule_a = _valid_rule()
        rule_b = _valid_rule()
        with pytest.raises(HTTPException) as exc:
            _validate_helper_bot_config({"channels": [rule_a, rule_b]})
        assert exc.value.status_code == 400

    def test_enforce_scope_forces_none_none(self):
        from app.routers.fanout import _enforce_scope

        scope = _enforce_scope("helper_bot", {"messages": "all", "raw_packets": "all"})
        assert scope == {"messages": "none", "raw_packets": "none"}


# ---------------------------------------------------------------------------
# Module behavior: start/stop, scheduling, send seam
# ---------------------------------------------------------------------------


@pytest.fixture
async def in_memory_db():
    """In-memory DB so ChannelRepository / MessageRepository queries work."""
    from app.repository import channels as channels_mod
    from app.repository import messages as messages_mod

    db = Database(":memory:")
    await db.connect()

    originals = (
        fanout_mod.db,
        channels_mod.db,
        messages_mod.db,
    )
    fanout_mod.db = db
    channels_mod.db = db
    messages_mod.db = db
    try:
        yield db
    finally:
        (
            fanout_mod.db,
            channels_mod.db,
            messages_mod.db,
        ) = originals
        await db.disconnect()


class TestModuleLifecycle:
    @pytest.mark.asyncio
    async def test_status_disconnected_before_start(self):
        mod = HelperBotModule("hb-1", {"channels": []})
        assert mod.status == "disconnected"

    @pytest.mark.asyncio
    async def test_start_spawns_task_then_stop_cancels(self):
        mod = HelperBotModule("hb-1", {"channels": []})
        await mod.start()
        try:
            assert mod._tick_task is not None
            assert not mod._tick_task.done()
            assert mod.status == "connected"
        finally:
            await mod.stop()
        assert mod._tick_task is None
        assert mod.status == "disconnected"


class TestMaybeSendForRule:
    @pytest.mark.asyncio
    async def test_skips_when_interval_not_elapsed(self):
        rule = {
            "channel_key": "CC" * 16,
            "interval_seconds": 3600,
            "skip_if_active_within_seconds": 0,
            "rotation": "sequential",
            "messages": ["tip"],
        }
        mod = HelperBotModule("hb-1", {"channels": [rule]})
        # Fresh module: last_send_at = monotonic() at start, so interval has not elapsed.
        await mod.start()
        try:
            with patch("app.fanout.helper_bot.HelperBotModule._maybe_send_for_rule") as _:
                pass  # we'll bypass and call directly
            # Manually verify the gate without actually sending:
            from app.fanout.helper_bot import should_send_now

            state = mod._states[(rule["channel_key"]).upper()]
            assert not should_send_now(rule, state, now_mono=time.monotonic())
        finally:
            await mod.stop()

    @pytest.mark.asyncio
    async def test_defers_when_channel_recently_active(self, in_memory_db):
        from app.repository.channels import ChannelRepository
        from app.repository.messages import MessageRepository

        channel_key = "DD" * 16
        await ChannelRepository.upsert(
            key=channel_key,
            name="#test",
            is_hashtag=True,
            on_radio=True,
        )
        # Drop a recent CHAN message into the DB so the activity check finds it.
        now = int(time.time())
        await MessageRepository.create(
            msg_type="CHAN",
            conversation_key=channel_key.upper(),
            text="hello",
            received_at=now,
            sender_timestamp=now,
        )

        rule = {
            "channel_key": channel_key,
            "interval_seconds": 60,
            "skip_if_active_within_seconds": 600,
            "rotation": "sequential",
            "messages": ["tip"],
        }
        mod = HelperBotModule("hb-1", {"channels": [rule]})
        await mod.start()
        try:
            # Force the interval to look elapsed.
            state = mod._states[channel_key.upper()]
            state.last_send_at -= 7200

            sent = False
            with patch(
                "app.services.message_send.send_channel_message_to_channel",
                new=AsyncMock(),
            ) as mock_send:
                sent = await mod._maybe_send_for_rule(rule)
                assert not sent
                mock_send.assert_not_called()
            # Deferral must NOT update last_send_at — re-evaluate next tick.
            assert state.last_send_at == pytest.approx(time.monotonic() - 7200, abs=1.0)
        finally:
            await mod.stop()

    @pytest.mark.asyncio
    async def test_sends_when_interval_elapsed_and_channel_quiet(self, in_memory_db):
        from app.repository.channels import ChannelRepository

        channel_key = "EE" * 16
        await ChannelRepository.upsert(
            key=channel_key,
            name="#test",
            is_hashtag=True,
            on_radio=True,
        )

        rule = {
            "channel_key": channel_key,
            "interval_seconds": 60,
            "skip_if_active_within_seconds": 0,
            "rotation": "sequential",
            "messages": ["broadcast me"],
        }
        mod = HelperBotModule("hb-1", {"channels": [rule]})
        await mod.start()
        try:
            state = mod._states[channel_key.upper()]
            state.last_send_at -= 7200  # interval definitely elapsed

            mock_send = AsyncMock()
            with patch(
                "app.services.message_send.send_channel_message_to_channel",
                new=mock_send,
            ):
                sent = await mod._maybe_send_for_rule(rule)
            assert sent is True
            mock_send.assert_awaited_once()
            kwargs = mock_send.await_args.kwargs
            assert kwargs["channel_key_upper"] == channel_key.upper()
            assert kwargs["text"] == "broadcast me"
            # Successful send updates last_send_at.
            assert state.last_send_at == pytest.approx(time.monotonic(), abs=1.0)
        finally:
            await mod.stop()

    @pytest.mark.asyncio
    async def test_send_failure_does_not_advance_last_send_at(self, in_memory_db):
        from app.repository.channels import ChannelRepository

        channel_key = "FF" * 16
        await ChannelRepository.upsert(
            key=channel_key,
            name="#test",
            is_hashtag=True,
            on_radio=True,
        )

        rule = {
            "channel_key": channel_key,
            "interval_seconds": 60,
            "skip_if_active_within_seconds": 0,
            "rotation": "sequential",
            "messages": ["will fail"],
        }
        mod = HelperBotModule("hb-1", {"channels": [rule]})
        await mod.start()
        try:
            state = mod._states[channel_key.upper()]
            old_last_send = state.last_send_at - 7200
            state.last_send_at = old_last_send

            with patch(
                "app.services.message_send.send_channel_message_to_channel",
                new=AsyncMock(side_effect=RuntimeError("radio busy")),
            ):
                sent = await mod._maybe_send_for_rule(rule)

            assert sent is False
            assert state.last_send_at == old_last_send  # unchanged on failure
            assert "radio busy" in (mod.last_error or "")
        finally:
            await mod.stop()


# ---------------------------------------------------------------------------
# Remote pool fetcher
# ---------------------------------------------------------------------------


def _http_response(*, status_code: int = 200, json_body=None) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        json=json_body if json_body is not None else [],
        request=httpx.Request("GET", "https://example.com/pool.json"),
    )


class TestRemotePoolFetch:
    @pytest.mark.asyncio
    async def test_skipped_when_no_rule_uses_remote_pool(self):
        config = {
            "channels": [
                {
                    "channel_key": "AB" * 16,
                    "interval_seconds": 60,
                    "skip_if_active_within_seconds": 0,
                    "rotation": "sequential",
                    "messages": ["x"],
                    "use_remote_pool": False,
                }
            ],
            "remote_pool_url": "https://example.com/pool.json",
        }
        mod = HelperBotModule("hb-1", config)
        await mod.start()
        try:
            fake_client = MagicMock()
            fake_client.get = AsyncMock()
            fake_client.aclose = AsyncMock()
            mod._client = fake_client
            await mod._maybe_refresh_remote_pool()
            fake_client.get.assert_not_called()
        finally:
            await mod.stop()

    @pytest.mark.asyncio
    async def test_fetch_success_populates_pool(self):
        config = {
            "channels": [
                {
                    "channel_key": "AB" * 16,
                    "interval_seconds": 60,
                    "skip_if_active_within_seconds": 0,
                    "rotation": "sequential",
                    "messages": [],
                    "use_remote_pool": True,
                }
            ],
            "remote_pool_url": "https://example.com/pool.json",
            "remote_pool_refresh_seconds": 60,
        }
        mod = HelperBotModule("hb-1", config)
        await mod.start()
        try:
            fake_client = MagicMock()
            fake_client.get = AsyncMock(return_value=_http_response(json_body=["one", "two"]))
            fake_client.aclose = AsyncMock()
            mod._client = fake_client
            await mod._maybe_refresh_remote_pool()
            assert mod._remote.pool == ["one", "two"]
            assert mod._remote.fetched_at > 0
            assert mod.last_error is None
        finally:
            await mod.stop()

    @pytest.mark.asyncio
    async def test_fetch_failure_keeps_previous_pool(self):
        config = {
            "channels": [
                {
                    "channel_key": "AB" * 16,
                    "interval_seconds": 60,
                    "skip_if_active_within_seconds": 0,
                    "rotation": "sequential",
                    "messages": ["fallback"],
                    "use_remote_pool": True,
                }
            ],
            "remote_pool_url": "https://example.com/pool.json",
            "remote_pool_refresh_seconds": 60,
        }
        mod = HelperBotModule("hb-1", config)
        await mod.start()
        try:
            # Seed a previously cached pool so we can confirm it survives a failure.
            mod._remote.pool = ["previous"]
            mod._remote.fetched_at = 0.0  # force re-fetch

            fake_client = MagicMock()
            fake_client.get = AsyncMock(side_effect=httpx.ConnectError("boom"))
            fake_client.aclose = AsyncMock()
            mod._client = fake_client

            await mod._maybe_refresh_remote_pool()
            # Previous pool retained; error recorded.
            assert mod._remote.pool == ["previous"]
            assert "remote pool" in (mod.last_error or "")
        finally:
            await mod.stop()


# ---------------------------------------------------------------------------
# Manager-level integration: load + start + stop a helper_bot config
# ---------------------------------------------------------------------------


@pytest.fixture
async def integration_db():
    db = Database(":memory:")
    await db.connect()
    original = fanout_mod.db
    fanout_mod.db = db
    try:
        yield db
    finally:
        fanout_mod.db = original
        await db.disconnect()


class TestHelperBotIntegration:
    @pytest.mark.asyncio
    async def test_manager_loads_and_stops_helper_bot(self, integration_db):
        cfg = await FanoutConfigRepository.create(
            config_type="helper_bot",
            name="Helper",
            config={
                "channels": [
                    {
                        "channel_key": ("AB" * 16).upper(),
                        "interval_seconds": 3600,
                        "skip_if_active_within_seconds": 0,
                        "rotation": "sequential",
                        "messages": ["hello"],
                        "use_remote_pool": False,
                    }
                ],
                "remote_pool_url": "",
                "remote_pool_refresh_seconds": 3600,
            },
            scope={"messages": "none", "raw_packets": "none"},
            enabled=True,
        )

        manager = FanoutManager()
        await manager.load_from_db()
        try:
            assert cfg["id"] in manager._modules
            module, scope = manager._modules[cfg["id"]]
            assert isinstance(module, HelperBotModule)
            assert scope == {"messages": "none", "raw_packets": "none"}
            assert module.status == "connected"
            assert module._tick_task is not None
        finally:
            await manager.stop_all()
        # After stop_all, the module's tick task should be done/cancelled.
        assert module._tick_task is None or module._tick_task.done()

    @pytest.mark.asyncio
    async def test_disabled_helper_bot_not_loaded(self, integration_db):
        await FanoutConfigRepository.create(
            config_type="helper_bot",
            name="Helper Disabled",
            config={
                "channels": [
                    {
                        "channel_key": ("CD" * 16).upper(),
                        "interval_seconds": 3600,
                        "skip_if_active_within_seconds": 0,
                        "rotation": "sequential",
                        "messages": ["nope"],
                        "use_remote_pool": False,
                    }
                ],
                "remote_pool_url": "",
                "remote_pool_refresh_seconds": 3600,
            },
            scope={"messages": "none", "raw_packets": "none"},
            enabled=False,
        )

        manager = FanoutManager()
        await manager.load_from_db()
        try:
            assert len(manager._modules) == 0
        finally:
            await manager.stop_all()

    @pytest.mark.asyncio
    async def test_helper_bot_does_not_receive_messages_or_raw(self, integration_db):
        """Scope is locked to none/none so no events should reach the module."""
        cfg = await FanoutConfigRepository.create(
            config_type="helper_bot",
            name="Helper",
            config={
                "channels": [
                    {
                        "channel_key": ("EF" * 16).upper(),
                        "interval_seconds": 3600,
                        "skip_if_active_within_seconds": 0,
                        "rotation": "sequential",
                        "messages": ["hi"],
                        "use_remote_pool": False,
                    }
                ],
                "remote_pool_url": "",
                "remote_pool_refresh_seconds": 3600,
            },
            scope={"messages": "none", "raw_packets": "none"},
            enabled=True,
        )

        manager = FanoutManager()
        await manager.load_from_db()
        try:
            module, _ = manager._modules[cfg["id"]]
            on_message_spy = AsyncMock()
            on_raw_spy = AsyncMock()
            module.on_message = on_message_spy  # type: ignore[method-assign]
            module.on_raw = on_raw_spy  # type: ignore[method-assign]

            await manager.broadcast_message(
                {"type": "CHAN", "conversation_key": "anything", "text": "ignored"}
            )
            await manager.broadcast_raw({"id": 1, "observation_id": 1})
            await asyncio.sleep(0)

            on_message_spy.assert_not_called()
            on_raw_spy.assert_not_called()
        finally:
            await manager.stop_all()
