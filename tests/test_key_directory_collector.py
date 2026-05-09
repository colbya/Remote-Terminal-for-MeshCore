"""Tests for KeyDirectoryCollectorModule.on_raw."""

from unittest.mock import AsyncMock, patch

import pytest

from app.fanout.key_directory_collector import KeyDirectoryCollectorModule


@pytest.fixture
def mod():
    return KeyDirectoryCollectorModule("cfg-1", {}, name="kd-collector")


class TestOnRaw:
    @pytest.mark.asyncio
    async def test_skips_non_advert(self, mod):
        with patch(
            "app.repository.advert_observations.AdvertObservationRepository.record",
            new=AsyncMock(),
        ) as record:
            await mod.on_raw({"payload_type": "GROUP_TEXT", "data": "00"})
        assert record.await_count == 0

    @pytest.mark.asyncio
    async def test_skips_invalid_hex(self, mod):
        with patch(
            "app.repository.advert_observations.AdvertObservationRepository.record",
            new=AsyncMock(),
        ) as record:
            await mod.on_raw({"payload_type": "ADVERT", "data": "not-hex"})
        assert record.await_count == 0

    @pytest.mark.asyncio
    async def test_skips_unparseable_packet(self, mod):
        with (
            patch("app.fanout.key_directory_collector.parse_packet", return_value=None),
            patch(
                "app.repository.advert_observations.AdvertObservationRepository.record",
                new=AsyncMock(),
            ) as record,
        ):
            await mod.on_raw({"payload_type": "ADVERT", "data": "00" * 8})
        assert record.await_count == 0

    @pytest.mark.asyncio
    async def test_skips_advert_without_name(self, mod):
        from types import SimpleNamespace

        fake_packet = SimpleNamespace(payload=b"\x00", path=b"", path_length=0)
        fake_advert = SimpleNamespace(
            public_key="aa" * 32,
            name=None,
            timestamp=1000,
            device_role=1,
            lat=None,
            lon=None,
        )
        with (
            patch("app.fanout.key_directory_collector.parse_packet", return_value=fake_packet),
            patch(
                "app.fanout.key_directory_collector.parse_advertisement",
                return_value=fake_advert,
            ),
            patch(
                "app.repository.advert_observations.AdvertObservationRepository.record",
                new=AsyncMock(),
            ) as record,
        ):
            await mod.on_raw({"payload_type": "ADVERT", "data": "ff"})
        assert record.await_count == 0

    @pytest.mark.asyncio
    async def test_records_named_advert(self, mod):
        from types import SimpleNamespace

        fake_packet = SimpleNamespace(payload=b"\x00", path=b"\xab", path_length=1)
        fake_advert = SimpleNamespace(
            public_key="aa" * 32,
            name="Alice",
            timestamp=1000,
            device_role=2,
            lat=12.5,
            lon=-77.0,
        )
        with (
            patch("app.fanout.key_directory_collector.parse_packet", return_value=fake_packet),
            patch(
                "app.fanout.key_directory_collector.parse_advertisement",
                return_value=fake_advert,
            ),
            patch(
                "app.repository.advert_observations.AdvertObservationRepository.record",
                new=AsyncMock(),
            ) as record,
        ):
            await mod.on_raw({"payload_type": "ADVERT", "data": "ff"})
        assert record.await_count == 1
        kwargs = record.await_args.kwargs
        assert kwargs["public_key"] == "aa" * 32
        assert kwargs["name"] == "Alice"
        assert kwargs["last_role"] == 2
        assert kwargs["last_lat"] == 12.5
        assert kwargs["last_path_len"] == 1

    @pytest.mark.asyncio
    async def test_role_filter_drops_disallowed_roles(self):
        from types import SimpleNamespace

        mod = KeyDirectoryCollectorModule("cfg", {"roles": [2, 3]}, name="x")
        fake_packet = SimpleNamespace(payload=b"\x00", path=b"", path_length=0)
        fake_advert = SimpleNamespace(
            public_key="aa" * 32,
            name="Alice",
            timestamp=1000,
            device_role=1,
            lat=None,
            lon=None,
        )
        with (
            patch("app.fanout.key_directory_collector.parse_packet", return_value=fake_packet),
            patch(
                "app.fanout.key_directory_collector.parse_advertisement",
                return_value=fake_advert,
            ),
            patch(
                "app.repository.advert_observations.AdvertObservationRepository.record",
                new=AsyncMock(),
            ) as record,
        ):
            await mod.on_raw({"payload_type": "ADVERT", "data": "ff"})
        assert record.await_count == 0
