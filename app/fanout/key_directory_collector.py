"""Fanout module: Key Directory Collector.

Listens on the raw-packet stream, filters for ADVERT packets, decodes them
via ``parse_advertisement``, and appends each (public_key, name) observation
to the ``advert_observations`` table.

The collector is intentionally passive — it never sends RF traffic. Pair
with ``KeyDirectoryResponderModule`` to expose the data over a query bot.
We make NO authenticity claims about what we record; the Ed25519 signature
on adverts is not verified here, mirroring the existing radio behaviour.

Scope is fixed: ``{"messages": "none", "raw_packets": "all"}`` — enforced
in ``_enforce_scope`` of ``app/routers/fanout.py``.

Configuration (all optional):
    roles : list[int]
        Device roles to record. Defaults to ``[1, 2, 3, 4]`` (all known
        roles). Example: ``[2, 3]`` to mirror the map-upload behaviour and
        only record repeaters and rooms.
"""

from __future__ import annotations

import logging

from app.decoder import parse_advertisement, parse_packet
from app.fanout.base import FanoutModule

logger = logging.getLogger(__name__)

_DEFAULT_ROLES: frozenset[int] = frozenset({1, 2, 3, 4})


class KeyDirectoryCollectorModule(FanoutModule):
    """Records ADVERT packets into advert_observations."""

    def __init__(self, config_id: str, config: dict, *, name: str = "") -> None:
        super().__init__(config_id, config, name=name)
        roles_raw = config.get("roles")
        if isinstance(roles_raw, list) and roles_raw:
            cleaned = {int(r) for r in roles_raw if isinstance(r, int) and r in _DEFAULT_ROLES}
            self._allowed_roles: frozenset[int] = frozenset(cleaned) if cleaned else _DEFAULT_ROLES
        else:
            self._allowed_roles = _DEFAULT_ROLES

    async def on_raw(self, data: dict) -> None:
        if data.get("payload_type") != "ADVERT":
            return

        raw_hex = data.get("data", "")
        if not raw_hex:
            return
        try:
            raw_bytes = bytes.fromhex(raw_hex)
        except ValueError:
            return

        packet = parse_packet(raw_bytes)
        if packet is None:
            return

        advert = parse_advertisement(packet.payload, raw_packet=raw_bytes)
        if advert is None:
            return

        # Skip nameless adverts: the directory is a name↔key mapping.
        if not advert.name:
            return

        if advert.device_role not in self._allowed_roles:
            return

        last_path: str | None = packet.path.hex() if packet.path else None
        last_path_len: int | None = (
            packet.path_length
            if packet.path_length is not None and packet.path_length >= 0
            else None
        )

        try:
            from app.repository.advert_observations import AdvertObservationRepository

            await AdvertObservationRepository.record(
                public_key=advert.public_key,
                name=advert.name,
                last_path=last_path,
                last_path_len=last_path_len,
                last_role=advert.device_role,
                last_lat=advert.lat,
                last_lon=advert.lon,
            )
            logger.debug(
                "KeyDir: recorded %s name=%r role=%d",
                advert.public_key[:12],
                advert.name,
                advert.device_role,
            )
        except Exception:
            logger.exception("KeyDir collector: failed to record advert observation")

    @property
    def status(self) -> str:
        return "connected"
