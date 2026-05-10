"""Tests for the multi-identity keystore registry.

Covers:
- reload_from_db loads stored identities into in-memory slots
- get_slots_for_first_byte indexes by public_key[0]
- get_active_slot returns the row with is_active=1, or None
- Legacy single-key API (get_private_key, get_public_key, has_private_key)
  delegates to the active slot
"""

import pytest

from app.decoder import derive_public_key
from app.repository.identities import IdentityRepository

ALICE_PRIV = bytes.fromhex(
    "58BA1940E97099CBB4357C62CE9C7F4B245C94C90D722E67201B989F9FEACF7B"
    "77ACADDB84438514022BDB0FC3140C2501859BE1772AC7B8C7E41DC0F40490A1"
)
ALICE_PUB = derive_public_key(ALICE_PRIV)
BOB_PRIV = bytes.fromhex(
    "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
    "ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100"
)
BOB_PUB = derive_public_key(BOB_PRIV)


@pytest.fixture(autouse=True)
def _plaintext(monkeypatch):
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")


async def _seed_identity(*, name: str, priv: bytes, is_active: bool = False) -> int:
    """Insert an identity row directly via the repo (bypasses the encryption-at-rest
    path so tests don't depend on the master-key file machinery)."""
    pub_hex = derive_public_key(priv).hex()
    new_id = await IdentityRepository.create(
        name=name,
        public_key=pub_hex,
        private_key_enc=priv,  # plaintext stored under KDF tag
        private_key_kdf="plaintext",
    )
    if is_active:
        await IdentityRepository.set_active(new_id)
    return new_id


@pytest.mark.asyncio
async def test_reload_from_db_loads_all_slots(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=True)
    await _seed_identity(name="Bob", priv=BOB_PRIV)

    await keystore.reload_from_db()
    slots = keystore.get_all_slots()
    names = [s.name for s in slots]
    assert "Alice" in names
    assert "Bob" in names


@pytest.mark.asyncio
async def test_get_active_slot_returns_active(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=True)
    await _seed_identity(name="Bob", priv=BOB_PRIV)

    await keystore.reload_from_db()
    active = keystore.get_active_slot()
    assert active is not None
    assert active.name == "Alice"


@pytest.mark.asyncio
async def test_get_slots_for_first_byte_narrows_correctly(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=True)
    await _seed_identity(name="Bob", priv=BOB_PRIV)

    await keystore.reload_from_db()

    alice_slots = keystore.get_slots_for_first_byte(ALICE_PUB[0])
    bob_slots = keystore.get_slots_for_first_byte(BOB_PUB[0])

    alice_ids = {s.name for s in alice_slots}
    bob_ids = {s.name for s in bob_slots}
    assert "Alice" in alice_ids
    assert "Bob" in bob_ids
    # An unrelated byte returns nothing.
    assert keystore.get_slots_for_first_byte(0xFE) == [] or not any(
        s.public_key[0] != 0xFE for s in keystore.get_slots_for_first_byte(0xFE)
    )


@pytest.mark.asyncio
async def test_legacy_api_delegates_to_active_slot(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=True)
    await _seed_identity(name="Bob", priv=BOB_PRIV)

    await keystore.reload_from_db()
    assert keystore.has_private_key()
    assert keystore.get_private_key() == ALICE_PRIV
    assert keystore.get_public_key() == ALICE_PUB


@pytest.mark.asyncio
async def test_clear_keys_empties_registry(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=True)
    await keystore.reload_from_db()
    assert keystore.has_private_key()

    keystore.clear_keys()
    assert not keystore.has_private_key()
    assert keystore.get_active_slot() is None
    assert keystore.get_all_slots() == []


@pytest.mark.asyncio
async def test_no_active_slot_when_none_marked_active(test_db):
    from app import keystore

    await _seed_identity(name="Alice", priv=ALICE_PRIV, is_active=False)
    await keystore.reload_from_db()
    assert keystore.get_active_slot() is None
    assert not keystore.has_private_key()
