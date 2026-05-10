"""Tests for the Phase 2 advert gates in radio_sync.send_advertisement.

The function returns False without calling the radio when:
- The global ``adverts_globally_disabled`` flag is set
- No active identity is loaded in the keystore
- The active identity has ``advertise_enabled=0``

When all gates pass, the existing throttle logic still applies, but those
paths are covered by pre-existing send_advertisement tests.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import BackgroundTasks

from app import keystore
from app.models import IdentityCreate
from app.repository import AppSettingsRepository
from app.repository.identities import IdentityRepository
from app.routers.identities import create_identity

ALICE_PRIV_HEX = (
    "58BA1940E97099CBB4357C62CE9C7F4B245C94C90D722E67201B989F9FEACF7B"
    "77ACADDB84438514022BDB0FC3140C2501859BE1772AC7B8C7E41DC0F40490A1"
)


@pytest.fixture(autouse=True)
def _plaintext(monkeypatch):
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")


def _stub_mc():
    """Mock MeshCore that never gets to fire send_advert when gates work."""
    mc = MagicMock()
    mc.commands.send_advert = AsyncMock()
    return mc


@pytest.mark.asyncio
async def test_advert_skipped_when_globally_disabled(test_db):
    from app.radio_sync import send_advertisement

    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(identity.id)
    await IdentityRepository.update(identity.id, advertise_enabled=True)
    await keystore.reload_from_db()
    await AppSettingsRepository.set_adverts_globally_disabled(True)

    mc = _stub_mc()
    result = await send_advertisement(mc, force=True, mode="flood")
    assert result is False
    mc.commands.send_advert.assert_not_awaited()


@pytest.mark.asyncio
async def test_advert_skipped_when_no_active_identity(test_db):
    from app.radio_sync import send_advertisement

    keystore.clear_keys()
    mc = _stub_mc()
    result = await send_advertisement(mc, force=True, mode="flood")
    assert result is False
    mc.commands.send_advert.assert_not_awaited()


@pytest.mark.asyncio
async def test_advert_skipped_when_per_identity_disabled(test_db):
    """Active identity with advertise_enabled=0 suppresses adverts."""
    from app.radio_sync import send_advertisement

    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(identity.id)
    # advertise_enabled defaults to False — leave it that way.
    await keystore.reload_from_db()

    mc = _stub_mc()
    result = await send_advertisement(mc, force=True, mode="flood")
    assert result is False
    mc.commands.send_advert.assert_not_awaited()


@pytest.mark.asyncio
async def test_force_does_not_override_kill_switches(test_db):
    """force=True bypasses the time-interval throttle, NOT the kill switches.

    A user clicking "Send advertisement" should still be told no when their
    geo-fence has globally disabled adverts — that's the whole point of the
    geo-fence integration.
    """
    from app.radio_sync import send_advertisement

    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(identity.id)
    await IdentityRepository.update(identity.id, advertise_enabled=True)
    await keystore.reload_from_db()
    await AppSettingsRepository.set_adverts_globally_disabled(True)

    mc = _stub_mc()
    result = await send_advertisement(mc, force=True, mode="flood")
    assert result is False


@pytest.mark.asyncio
async def test_global_disable_endpoint_persists_via_settings(test_db):
    """The router endpoint goes through AppSettingsRepository, so a get() round-trip works."""
    from app.routers.identities import set_adverts_globally_disabled

    await set_adverts_globally_disabled({"disabled": True})
    settings = await AppSettingsRepository.get()
    assert settings.adverts_globally_disabled is True

    await set_adverts_globally_disabled({"disabled": False})
    settings = await AppSettingsRepository.get()
    assert settings.adverts_globally_disabled is False
