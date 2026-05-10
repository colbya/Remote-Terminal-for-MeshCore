"""Tests for /api/identities CRUD + activate stub.

Covers:
- POST creates a new identity, returns it without exposing private key
- POST with duplicate pubkey collides with 409
- POST with soft-deleted matching pubkey restores in place
- DELETE soft-deletes; active rows require ?force=1
- PATCH updates name + advertise_enabled + notes
- GET returns all live rows
- POST /{id}/activate is 501 in Phase 1 unless already active
"""

import pytest
from fastapi import BackgroundTasks

from app.decoder import derive_public_key
from app.repository.identities import IdentityRepository

# 64-byte clamped scalar + prefix; valid for derive_public_key
ALICE_PRIV_HEX = (
    "58BA1940E97099CBB4357C62CE9C7F4B245C94C90D722E67201B989F9FEACF7B"
    "77ACADDB84438514022BDB0FC3140C2501859BE1772AC7B8C7E41DC0F40490A1"
)
ALICE_PRIV = bytes.fromhex(ALICE_PRIV_HEX)
ALICE_PUB_HEX = derive_public_key(ALICE_PRIV).hex()


@pytest.fixture(autouse=True)
def _plaintext_keys(monkeypatch):
    """Skip master-key file generation for test isolation."""
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")


@pytest.mark.asyncio
async def test_create_identity_persists_and_hides_private_key(test_db):
    from app.routers import identities as identities_router

    payload = identities_router.IdentityCreate(
        name="Alice's phone",
        private_key_hex=ALICE_PRIV_HEX,
        is_bot=False,
    )
    created = await identities_router.create_identity(payload, BackgroundTasks())
    assert created.name == "Alice's phone"
    assert created.public_key == ALICE_PUB_HEX

    # Pydantic Identity should not expose the private key (no field for it).
    assert "private_key" not in created.model_dump()


@pytest.mark.asyncio
async def test_create_identity_duplicate_pubkey_returns_409(test_db):
    from fastapi import HTTPException

    from app.models import IdentityCreate
    from app.routers.identities import create_identity

    await create_identity(
        IdentityCreate(name="Original", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )

    with pytest.raises(HTTPException) as exc_info:
        await create_identity(
            IdentityCreate(name="Duplicate", private_key_hex=ALICE_PRIV_HEX),
            BackgroundTasks(),
        )
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_soft_delete_then_re_create_restores_row(test_db):
    from app.models import IdentityCreate
    from app.routers.identities import create_identity, delete_identity

    first = await create_identity(
        IdentityCreate(name="First", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await delete_identity(first.id)

    restored = await create_identity(
        IdentityCreate(name="Restored", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    # Same row id — soft-deleted row was un-deleted, not a new INSERT.
    assert restored.id == first.id
    assert restored.name == "Restored"


@pytest.mark.asyncio
async def test_delete_active_requires_force(test_db):
    from fastapi import HTTPException

    from app.models import IdentityCreate
    from app.routers.identities import create_identity, delete_identity

    created = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(created.id)

    with pytest.raises(HTTPException) as exc_info:
        await delete_identity(created.id)
    assert exc_info.value.status_code == 409

    # With force=1, succeeds
    result = await delete_identity(created.id, force=True)
    assert result == {"status": "ok"}


@pytest.mark.asyncio
async def test_update_identity_changes_advertise_and_notes(test_db):
    from app.models import IdentityCreate, IdentityUpdate
    from app.routers.identities import create_identity, update_identity

    created = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    updated = await update_identity(
        created.id, IdentityUpdate(advertise_enabled=True, notes="primary device")
    )
    assert updated.advertise_enabled is True
    assert updated.notes == "primary device"


@pytest.mark.asyncio
async def test_list_identities_returns_live_rows(test_db):
    from app.models import IdentityCreate
    from app.routers.identities import create_identity, delete_identity, list_identities

    a = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    bob_priv = bytes.fromhex(
        "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
        "ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100"
    )
    await create_identity(
        IdentityCreate(name="Bob", private_key_hex=bob_priv.hex()),
        BackgroundTasks(),
    )
    await delete_identity(a.id)  # soft-deleted

    listed = await list_identities()
    names = [i.name for i in listed]
    assert "Alice" not in names
    assert "Bob" in names


@pytest.mark.asyncio
async def test_activate_returns_423_when_radio_not_connected(test_db):
    """Phase 2: activating a non-active identity needs a connected radio."""
    from fastapi import HTTPException

    from app.models import IdentityCreate
    from app.routers.identities import activate_identity, create_identity

    created = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )

    with pytest.raises(HTTPException) as exc_info:
        await activate_identity(created.id)
    assert exc_info.value.status_code == 423


@pytest.mark.asyncio
async def test_activate_already_active_is_noop(test_db):
    """Already-active identity returns immediately without touching the radio."""
    from app.models import IdentityCreate
    from app.routers.identities import activate_identity, create_identity

    created = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(created.id)
    # Reload keystore so the swap service finds the slot.
    from app import keystore

    await keystore.reload_from_db()
    refreshed = await activate_identity(created.id)
    assert refreshed.is_active is True


@pytest.mark.asyncio
async def test_global_disable_endpoint_stores_value(test_db):
    from app.repository import AppSettingsRepository
    from app.routers.identities import set_adverts_globally_disabled

    result = await set_adverts_globally_disabled({"disabled": True})
    assert result == {"global_disabled": True}
    settings = await AppSettingsRepository.get()
    assert settings.adverts_globally_disabled is True

    await set_adverts_globally_disabled({"disabled": False})
    settings = await AppSettingsRepository.get()
    assert settings.adverts_globally_disabled is False
