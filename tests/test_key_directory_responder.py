"""Tests for KeyDirectoryResponderModule.on_message."""

from unittest.mock import AsyncMock, patch

import pytest

from app.fanout.key_directory_responder import KeyDirectoryResponderModule


@pytest.fixture
def mod():
    return KeyDirectoryResponderModule(
        "cfg-1", {"prefixes": ["?", "!"], "cooldown_seconds": 0}, name="kd-responder"
    )


class TestOnMessage:
    @pytest.mark.asyncio
    async def test_outgoing_ignored(self, mod):
        with patch("app.fanout.bot_exec._send_single_bot_message", new=AsyncMock()) as send:
            await mod.on_message({"outgoing": True, "type": "PRIV", "text": "?stats"})
        assert send.await_count == 0

    @pytest.mark.asyncio
    async def test_unknown_command_no_reply(self, mod):
        with patch("app.fanout.bot_exec._send_single_bot_message", new=AsyncMock()) as send:
            await mod.on_message({"type": "PRIV", "text": "?ping", "sender_key": "aa" * 32})
        assert send.await_count == 0

    @pytest.mark.asyncio
    async def test_dm_help_replies_dm(self, mod):
        with patch("app.fanout.bot_exec._send_single_bot_message", new=AsyncMock()) as send:
            await mod.on_message(
                {
                    "type": "PRIV",
                    "text": "?help",
                    "sender_key": "aa" * 32,
                    "conversation_key": "aa" * 32,
                }
            )
        assert send.await_count == 1
        args = send.await_args.args
        # _send_single_bot_message(message_text, is_dm, sender_key, channel_key)
        assert args[1] is True
        assert args[2] == "aa" * 32
        assert args[3] is None
        assert "?key" in args[0]

    @pytest.mark.asyncio
    async def test_channel_query_replies_on_channel(self, mod):
        with patch("app.fanout.bot_exec._send_single_bot_message", new=AsyncMock()) as send:
            # ?help avoids the DB so this test only exercises dispatch routing.
            await mod.on_message(
                {
                    "type": "CHAN",
                    "text": "Alice: ?help",
                    "sender_name": "Alice",
                    "sender_key": "aa" * 32,
                    "conversation_key": "cc" * 16,
                }
            )
        assert send.await_count == 1
        args = send.await_args.args
        # is_dm=False and channel_key set
        assert args[1] is False
        assert args[3] == "cc" * 16

    @pytest.mark.asyncio
    async def test_cooldown_blocks_second_query(self):
        mod = KeyDirectoryResponderModule(
            "cfg", {"cooldown_seconds": 60, "prefixes": ["?"]}, name="x"
        )
        sender = "aa" * 32
        with patch("app.fanout.bot_exec._send_single_bot_message", new=AsyncMock()) as send:
            for _ in range(2):
                await mod.on_message(
                    {
                        "type": "PRIV",
                        "text": "?help",
                        "sender_key": sender,
                        "conversation_key": sender,
                    }
                )
        # Second call should be throttled — only one send.
        assert send.await_count == 1


class TestParsePrefixes:
    def test_default_when_unset(self):
        mod = KeyDirectoryResponderModule("cfg", {}, name="x")
        assert mod._prefixes == ["?", "!"]

    def test_custom_prefixes(self):
        mod = KeyDirectoryResponderModule("cfg", {"prefixes": ["/"]}, name="x")
        assert mod._prefixes == ["/"]

    def test_blank_entries_dropped(self):
        mod = KeyDirectoryResponderModule("cfg", {"prefixes": ["?", "  ", ""]}, name="x")
        assert mod._prefixes == ["?"]
