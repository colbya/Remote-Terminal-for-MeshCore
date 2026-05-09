"""Fanout module: Key Directory Responder.

Listens on decoded messages, parses query commands like ``?key`` / ``?name``,
and replies in the same context (DM → DM, channel → channel). The replies
are intentionally terse so each fits inside a single LoRa packet.

Configuration:
    prefixes : list[str]
        Command prefix characters/strings. Defaults to ``["?", "!"]``.
    cooldown_seconds : int
        Per-sender minimum seconds between replies. Defaults to 30. Set to 0
        to disable per-sender throttling. The shared bot send lock still
        applies a 2-second global gap regardless.

Scope is operator-configurable via the standard fanout ``messages`` field —
typical deployments set ``{"channels": ["<key_directory_channel>"]}`` to
contain the bot to one channel and reduce noise elsewhere.

We make NO authenticity claims about what we report. The bot replies with
exactly what was heard from the radio; users are responsible for verifying
keys out of band.
"""

from __future__ import annotations

import logging
import time

from app.fanout.base import FanoutModule, get_fanout_message_text
from app.services.key_directory_helpers import (
    MIN_KEY_PREFIX_QUERY,
    build_conflicts_reply,
    build_help_reply,
    build_history_reply,
    build_key_reply,
    build_name_reply,
    build_stats_reply,
    parse_command,
    truncate,
)

logger = logging.getLogger(__name__)

_DEFAULT_PREFIXES: list[str] = ["?", "!"]
_DEFAULT_COOLDOWN_SECONDS = 30
# Cap on _last_reply_at to keep memory bounded on busy meshes; cheapest possible
# eviction (drop earliest-inserted entries until under the cap).
_COOLDOWN_TRACKER_MAX = 1024


class KeyDirectoryResponderModule(FanoutModule):
    """Answers Key Directory query commands over the radio."""

    def __init__(self, config_id: str, config: dict, *, name: str = "") -> None:
        super().__init__(config_id, config, name=name)
        self._prefixes: list[str] = self._parse_prefixes(config)
        self._cooldown: int = max(0, int(config.get("cooldown_seconds", _DEFAULT_COOLDOWN_SECONDS)))
        # Per-sender last-reply timestamp for throttling.
        self._last_reply_at: dict[str, float] = {}

    @staticmethod
    def _parse_prefixes(config: dict) -> list[str]:
        raw = config.get("prefixes")
        if isinstance(raw, list):
            cleaned = [str(p).strip() for p in raw if isinstance(p, str) and p.strip()]
            if cleaned:
                return cleaned
        return list(_DEFAULT_PREFIXES)

    async def on_message(self, data: dict) -> None:
        if data.get("outgoing"):
            return

        msg_type = data.get("type", "")
        is_dm = msg_type == "PRIV"
        is_chan = msg_type == "CHAN"
        if not is_dm and not is_chan:
            return

        text = get_fanout_message_text(data)
        parsed = parse_command(text, self._prefixes)
        if parsed is None:
            return
        cmd, arg = parsed

        sender_key = (data.get("sender_key") or "").lower()
        # Cooldown is per-sender. For channel messages without a sender_key the
        # cooldown is skipped — using conversation_key would throttle the whole
        # channel for one sender's query, which is the wrong granularity. The
        # global 2s bot send lock still applies in that case.
        cooldown_key = sender_key
        if self._cooldown > 0 and cooldown_key:
            last = self._last_reply_at.get(cooldown_key)
            now = time.monotonic()
            if last is not None and (now - last) < self._cooldown:
                logger.debug(
                    "KeyDir responder: throttled %s (cmd=%s)",
                    cooldown_key[:12],
                    cmd,
                )
                return

        try:
            reply = await self._dispatch(cmd, arg)
        except Exception:
            logger.exception("KeyDir responder: error handling cmd=%s", cmd)
            return

        if not reply:
            return

        # Pick the destination and route through the shared bot send lock so
        # we inherit the existing 2-second global rate limit and contact-
        # exists checks. For DMs the sender_key is the destination; for
        # channels we reply on the channel the query came from.
        if is_dm:
            dest_key = data.get("sender_key") or data.get("conversation_key") or ""
            channel_key: str | None = None
        else:
            dest_key = data.get("sender_key") or ""
            channel_key = data.get("conversation_key")

        from app.fanout.bot_exec import _send_single_bot_message

        try:
            await _send_single_bot_message(
                truncate(reply),
                is_dm,
                dest_key,
                channel_key,
            )
        except Exception:
            logger.exception("KeyDir responder: failed to send reply")
            return

        if self._cooldown > 0 and cooldown_key:
            self._last_reply_at[cooldown_key] = time.monotonic()
            if len(self._last_reply_at) > _COOLDOWN_TRACKER_MAX:
                # Drop ~10% of the oldest entries; cheap and bounded.
                excess = len(self._last_reply_at) - (_COOLDOWN_TRACKER_MAX * 9 // 10)
                for stale in list(self._last_reply_at)[:excess]:
                    self._last_reply_at.pop(stale, None)

    async def _dispatch(self, cmd: str, arg: str) -> str:
        from app.repository.advert_observations import AdvertObservationRepository

        if cmd == "help":
            return build_help_reply(self._prefixes)

        if cmd == "stats":
            stats = await AdvertObservationRepository.stats()
            return build_stats_reply(stats)

        if cmd == "key":
            normalized = arg.strip().lower()
            if len(normalized) < MIN_KEY_PREFIX_QUERY:
                return f"key: prefix must be at least {MIN_KEY_PREFIX_QUERY} hex chars"
            rows = await AdvertObservationRepository.get_by_key_prefix(normalized)
            return build_key_reply(arg, rows)

        if cmd == "name":
            if not arg:
                return f"usage: {self._prefixes[0]}name <name>"
            rows = await AdvertObservationRepository.get_by_name(arg)
            return build_name_reply(arg, rows)

        if cmd == "history":
            normalized = arg.strip().lower()
            if len(normalized) < MIN_KEY_PREFIX_QUERY:
                return f"history: prefix must be at least {MIN_KEY_PREFIX_QUERY} hex chars"
            rows = await AdvertObservationRepository.get_by_key_prefix(normalized)
            # Bring all names for the resolved key into the result. If the
            # prefix matches multiple keys, build_history_reply will surface
            # the ambiguity.
            if rows and len({r.public_key for r in rows}) == 1:
                rows = await AdvertObservationRepository.get_names_for_key(rows[0].public_key)
            return build_history_reply(arg, rows)

        if cmd == "conflicts":
            if not arg:
                return f"usage: {self._prefixes[0]}conflicts <name>"
            rows = await AdvertObservationRepository.get_by_name(arg)
            return build_conflicts_reply(arg, rows)

        return ""

    @property
    def status(self) -> str:
        return "connected"
