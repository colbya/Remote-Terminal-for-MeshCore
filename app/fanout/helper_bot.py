"""Helper bot fanout module: scheduled, proactive channel announcements.

Unlike the reactive ``bot`` fanout type, this module does not consume any of the
fanout event hooks. It owns an internal asyncio ticker that fires once every
``TICK_INTERVAL_SECONDS`` and walks each per-channel rule, deciding whether to
emit the next tip. Per-rule scheduling, rotation cursor, and skip-if-active
behavior live entirely on the module instance — restart-safe within the
operator's tolerance for low-frequency announcements.

Config blob shape (validated by ``app.routers.fanout._validate_helper_bot_config``)::

    {
      "channels": [
        {
          "channel_key": "32-hex",
          "interval_seconds": 21600,
          "skip_if_active_within_seconds": 1800,
          "rotation": "sequential" | "random",
          "messages": ["...", "..."],
          "use_remote_pool": false
        },
        ...
      ],
      "remote_pool_url": "https://...",   // optional
      "remote_pool_refresh_seconds": 3600
    }
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field

import httpx

from app.fanout.base import FanoutModule

logger = logging.getLogger(__name__)

TICK_INTERVAL_SECONDS = 30
SEND_SPACING_SECONDS = 2.0
REMOTE_POOL_HTTP_TIMEOUT = 5.0
DEFAULT_REMOTE_POOL_REFRESH_SECONDS = 3600


@dataclass
class _RuleState:
    """In-memory per-rule cursor. Not persisted across restarts."""

    last_send_at: float = 0.0  # monotonic seconds
    rotation_index: int = 0


@dataclass
class _RemoteCache:
    pool: list[str] = field(default_factory=list)
    fetched_at: float = 0.0  # monotonic seconds; 0 means never fetched


def _normalize_messages(value: object) -> list[str]:
    """Filter to non-empty strings."""
    if not isinstance(value, list):
        return []
    return [m for m in value if isinstance(m, str) and m.strip()]


def should_send_now(rule: dict, state: _RuleState, now_mono: float) -> bool:
    """Return True if the per-rule interval has elapsed since the last send."""
    interval = rule.get("interval_seconds", 0)
    if not isinstance(interval, (int, float)) or interval <= 0:
        return False
    return (now_mono - state.last_send_at) >= interval


def pick_message(rule: dict, state: _RuleState, remote_pool: list[str]) -> str | None:
    """Pick the next message text and advance the rotation cursor on the state.

    Mutates ``state.rotation_index`` only when sequential rotation actually
    selects an entry. Returns None when the effective pool is empty.
    """
    pool = _normalize_messages(rule.get("messages"))
    if rule.get("use_remote_pool") and remote_pool:
        pool.extend(m for m in remote_pool if isinstance(m, str) and m.strip())
    if not pool:
        return None

    if rule.get("rotation") == "random":
        return random.choice(pool)

    idx = state.rotation_index % len(pool)
    state.rotation_index = (idx + 1) % len(pool)
    return pool[idx]


class HelperBotModule(FanoutModule):
    """Periodically broadcasts curated tips to configured channels."""

    def __init__(self, config_id: str, config: dict, *, name: str = "Helper") -> None:
        super().__init__(config_id, config, name=name)
        self._tick_task: asyncio.Task | None = None
        self._client: httpx.AsyncClient | None = None
        self._active = False
        self._states: dict[str, _RuleState] = {}
        self._remote = _RemoteCache()

    async def start(self) -> None:
        self._active = True
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(REMOTE_POOL_HTTP_TIMEOUT))
        self._states.clear()
        self._remote = _RemoteCache()
        now_mono = time.monotonic()
        for rule in self.config.get("channels", []) or []:
            key = rule.get("channel_key")
            if isinstance(key, str) and key:
                # Initialize last_send_at to start time so the first send waits one interval.
                self._states[key.upper()] = _RuleState(last_send_at=now_mono, rotation_index=0)
        self._set_last_error(None)
        self._tick_task = asyncio.create_task(self._tick_loop())

    async def stop(self) -> None:
        self._active = False
        if self._tick_task is not None:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
            self._tick_task = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _tick_loop(self) -> None:
        try:
            while self._active:
                try:
                    await asyncio.sleep(TICK_INTERVAL_SECONDS)
                except asyncio.CancelledError:
                    break
                if not self._active:
                    break
                try:
                    await self._process_all_rules()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.exception("Helper bot '%s' tick error", self.name)
        finally:
            logger.debug("Helper bot '%s' tick loop exited", self.name)

    async def _process_all_rules(self) -> None:
        from app.keystore import get_active_slot
        from app.services.radio_runtime import radio_runtime

        if not radio_runtime.is_connected:
            return

        # Multi-identity gate (Phase 2): if this bot is bound to an identity
        # that isn't currently active, stay silent. Re-checked on every tick
        # so an identity swap immediately starts/stops periodic announcements.
        active = get_active_slot()
        active_id = active.identity_id if active else None
        if not self.is_active_for_identity(active_id):
            logger.debug(
                "Helper bot '%s' tick skipped: bound to identity %s, active=%s",
                self.name,
                self.bot_identity_id,
                active_id,
            )
            return

        rules = self.config.get("channels", []) or []
        if not rules:
            return

        await self._maybe_refresh_remote_pool()

        sent_any = False
        for rule in rules:
            if not self._active:
                break
            if not isinstance(rule, dict):
                continue
            key = rule.get("channel_key")
            if not isinstance(key, str) or not key:
                continue

            if sent_any:
                # Spacing between sends within a single tick — repeaters need
                # time to return to listening mode.
                try:
                    await asyncio.sleep(SEND_SPACING_SECONDS)
                except asyncio.CancelledError:
                    break

            try:
                if await self._maybe_send_for_rule(rule):
                    sent_any = True
            except Exception:
                logger.exception(
                    "Helper bot '%s' rule error for channel %s",
                    self.name,
                    key[:8],
                )

    async def _maybe_send_for_rule(self, rule: dict) -> bool:
        from app.repository import ChannelRepository, MessageRepository

        key = rule["channel_key"].upper()
        state = self._states.setdefault(key, _RuleState(last_send_at=time.monotonic()))
        now_mono = time.monotonic()

        if not should_send_now(rule, state, now_mono):
            return False

        skip_window = rule.get("skip_if_active_within_seconds", 0)
        if isinstance(skip_window, (int, float)) and skip_window > 0:
            recent = await MessageRepository.get_all(limit=1, msg_type="CHAN", conversation_key=key)
            if recent:
                last_received = recent[0].received_at
                if last_received and (time.time() - last_received) < skip_window:
                    logger.debug(
                        "Helper bot '%s' deferring %s (active within %ds)",
                        self.name,
                        key[:8],
                        int(time.time() - last_received),
                    )
                    return False

        text = pick_message(rule, state, self._remote.pool)
        if not text:
            return False

        channel = await ChannelRepository.get_by_key(key)
        if channel is None:
            logger.warning("Helper bot '%s': channel %s not found", self.name, key[:8])
            return False

        try:
            key_bytes = bytes.fromhex(key)
        except ValueError:
            logger.warning("Helper bot '%s': invalid channel key %s", self.name, key[:8])
            return False

        from app.services.message_send import send_channel_message_to_channel
        from app.services.radio_runtime import radio_runtime
        from app.websocket import broadcast_error, broadcast_event

        try:
            await send_channel_message_to_channel(
                channel=channel,
                channel_key_upper=key,
                key_bytes=key_bytes,
                text=text,
                radio_manager=radio_runtime,
                broadcast_fn=broadcast_event,
                error_broadcast_fn=broadcast_error,
                now_fn=time.time,
                temp_radio_slot=0,
                message_repository=MessageRepository,
            )
        except Exception as exc:
            logger.warning(
                "Helper bot '%s' send failed for %s: %s",
                self.name,
                key[:8],
                exc,
            )
            self._set_last_error(f"send to {key[:8]}: {exc}")
            return False

        # Record the timestamp *after* the send completes — `now_mono` was captured
        # before the radio-lock-bound send, which can take seconds under contention.
        state.last_send_at = time.monotonic()
        self._set_last_error(None)
        logger.info("Helper bot '%s' sent to %s: %s", self.name, key[:8], text[:50])
        return True

    async def _maybe_refresh_remote_pool(self) -> None:
        rules = self.config.get("channels", []) or []
        wants_remote = any(isinstance(r, dict) and r.get("use_remote_pool") for r in rules)
        if not wants_remote:
            return

        url = (self.config.get("remote_pool_url") or "").strip()
        if not url:
            return

        refresh = self.config.get("remote_pool_refresh_seconds")
        try:
            refresh_seconds = float(refresh) if refresh else DEFAULT_REMOTE_POOL_REFRESH_SECONDS
        except (TypeError, ValueError):
            refresh_seconds = DEFAULT_REMOTE_POOL_REFRESH_SECONDS
        if refresh_seconds < 60:
            refresh_seconds = 60.0

        now_mono = time.monotonic()
        if self._remote.fetched_at > 0 and (now_mono - self._remote.fetched_at) < refresh_seconds:
            return

        if self._client is None:
            return

        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            # Keep the previously cached pool. Update fetched_at so we don't
            # hammer the URL on every tick.
            logger.warning(
                "Helper bot '%s' remote pool fetch failed: %s",
                self.name,
                exc,
            )
            self._remote.fetched_at = now_mono
            self._set_last_error(f"remote pool: {exc}")
            return

        if not isinstance(data, list):
            logger.warning(
                "Helper bot '%s' remote pool URL did not return a JSON array",
                self.name,
            )
            self._remote.fetched_at = now_mono
            self._set_last_error("remote pool: not a JSON array")
            return

        self._remote.pool = _normalize_messages(data)
        self._remote.fetched_at = now_mono
        self._set_last_error(None)
        logger.info(
            "Helper bot '%s' refreshed remote pool: %d entries",
            self.name,
            len(self._remote.pool),
        )

    @property
    def status(self) -> str:
        if not self._active or self._tick_task is None:
            return "disconnected"
        if self._tick_task.done():
            return "error"
        if self.last_error:
            return "error"
        return "connected"
