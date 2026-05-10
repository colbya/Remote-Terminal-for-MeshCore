"""Tests for app/services/identity_swap.py — Phase 2 active identity swap.

Without a real radio attached, these tests cover the logic paths that don't
require firmware: not-found, already-active fast path, single-flight lock,
disconnected radio, and the increment-on-real-swap counter. End-to-end
flash-write verification belongs to manual radio-attached testing.
"""

import pytest
from fastapi import BackgroundTasks, HTTPException

from app import keystore
from app.models import IdentityCreate
from app.repository.identities import IdentityRepository
from app.routers.identities import create_identity
from app.services.identity_swap import (
    IdentityNotFoundError,
    IdentitySwapBusyError,
    activate_identity,
)

ALICE_PRIV_HEX = (
    "58BA1940E97099CBB4357C62CE9C7F4B245C94C90D722E67201B989F9FEACF7B"
    "77ACADDB84438514022BDB0FC3140C2501859BE1772AC7B8C7E41DC0F40490A1"
)


@pytest.fixture(autouse=True)
def _plaintext(monkeypatch):
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")


@pytest.mark.asyncio
async def test_activate_unknown_id_raises_not_found(test_db):
    with pytest.raises(IdentityNotFoundError):
        await activate_identity(99999)


@pytest.mark.asyncio
async def test_activate_already_active_is_idempotent_offline(test_db):
    """Already-active path returns immediately even with no radio connected."""
    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await IdentityRepository.set_active(identity.id)

    refreshed = await activate_identity(identity.id)
    assert refreshed.is_active is True


@pytest.mark.asyncio
async def test_activate_disconnected_radio_returns_423(test_db):
    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await keystore.reload_from_db()
    with pytest.raises(HTTPException) as exc_info:
        await activate_identity(identity.id)
    assert exc_info.value.status_code == 423


@pytest.mark.asyncio
async def test_concurrent_swaps_single_flight(test_db):
    """Second concurrent swap raises IdentitySwapBusyError immediately."""
    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await keystore.reload_from_db()

    # Set the in-progress flag so the second call sees it.
    from app.services import identity_swap

    identity_swap._swap_in_progress = True
    try:
        with pytest.raises(IdentitySwapBusyError):
            await activate_identity(identity.id)
    finally:
        identity_swap._swap_in_progress = False


@pytest.mark.asyncio
async def test_activation_count_increments_on_real_swap_path(test_db, monkeypatch):
    """The increment is gated on a real flash write — verify the counter
    bumps when we exercise that path with stub radio plumbing.

    Mocks ``import_private_key_and_refresh_keystore``, ``radio_runtime.is_connected``,
    and ``radio_operation`` so the swap service walks the real-swap branch
    without a physical radio.
    """
    from app.services import identity_swap as swap_module

    identity = await create_identity(
        IdentityCreate(name="Alice", private_key_hex=ALICE_PRIV_HEX),
        BackgroundTasks(),
    )
    await keystore.reload_from_db()

    class _StubRadio:
        is_connected = True
        meshcore = type("MC", (), {"self_info": {"public_key": "deadbeef"}})()

        def radio_operation(self, _label):
            class _Ctx:
                async def __aenter__(self_inner):
                    return _StubRadio.meshcore

                async def __aexit__(self_inner, *_):
                    return None

            return _Ctx()

    monkeypatch.setattr(swap_module, "radio_manager", _StubRadio())

    async def _fake_import(_mc, _key, *, export_and_store_private_key_fn):
        # Mark the row active in DB to mimic the real export flow.
        await IdentityRepository.set_active(identity.id)
        await keystore.reload_from_db()

    monkeypatch.setattr(
        swap_module,
        "import_private_key_and_refresh_keystore",
        _fake_import,
    )

    async def _fake_advert(*_args, **_kwargs):
        return True

    # send_advertisement is imported inside the function; patch via the module.
    import app.radio_sync

    monkeypatch.setattr(app.radio_sync, "send_advertisement", _fake_advert)

    result = await activate_identity(identity.id)
    assert result.activation_count == 1
    assert result.is_active is True
