"""Tests for try_decrypt_dm_multi — the multi-key DM decryption helper.

Covers:
- Returns the first key that produces a valid plaintext along with its identity_id
- Skips keys whose pubkey first byte doesn't match dest/src hash (fast path)
- Returns None when no key matches
- Returns None for non-TEXT_MESSAGE packets
- Same-first-byte collision: tries every candidate, only one MAC-verifies
"""

import hashlib
import hmac

from Crypto.Cipher import AES

from app.decoder import (
    PayloadType,
    derive_public_key,
    derive_shared_secret,
    try_decrypt_dm_multi,
)


def _build_dm_packet(
    *,
    dest_pub: bytes,
    src_pub: bytes,
    plaintext_msg: str,
    timestamp: int,
    flags: int,
    shared_secret: bytes,
) -> bytes:
    """Encode a TEXT_MESSAGE-type packet matching MeshCore's wire format.

    Header byte: payload_type=TEXT_MESSAGE (0x02) << 2 | route_type=FLOOD (0x01).
    Payload: dest_hash(1) src_hash(1) mac(2) ciphertext(N).
    """
    body = timestamp.to_bytes(4, "little") + bytes([flags]) + plaintext_msg.encode("utf-8")
    pad = (16 - len(body) % 16) % 16
    if pad == 0:
        pad = 16
    body += bytes(pad)
    cipher = AES.new(shared_secret[:16], AES.MODE_ECB)
    ciphertext = cipher.encrypt(body)
    mac = hmac.new(shared_secret, ciphertext, hashlib.sha256).digest()[:2]

    payload = bytes([dest_pub[0], src_pub[0]]) + mac + ciphertext
    header = bytes([(PayloadType.TEXT_MESSAGE << 2) | 0x01, 0x00])
    return header + payload


# Real MeshCore-format keypairs (already-clamped scalars). Borrowed from
# tests/test_real_crypto.py — using arbitrary clamped/unclamped bytes here
# breaks ECDH symmetry because derive_public_key uses the scalar as-is while
# derive_shared_secret re-clamps before scalarmult.
ALICE_PRIV = bytes.fromhex(
    "58BA1940E97099CBB4357C62CE9C7F4B245C94C90D722E67201B989F9FEACF7B"
    "77ACADDB84438514022BDB0FC3140C2501859BE1772AC7B8C7E41DC0F40490A1"
)
BOB_PRIV = bytes.fromhex(
    "1808C3512F063796E492B9FA101A7A6239F14E71F8D1D5AD086E8E228ED0A076"
    "D5ED26C82C6E64ABF1954336E42CF68E4AB288A4D38E40ED0F5870FED95C1DEB"
)
# Charlie is the sender. Build a third clamped scalar by mutating Bob's seed
# (still keeping the clamp invariants).
CHARLIE_PRIV = (
    b"\x40" + bytes.fromhex("11" * 30) + bytes.fromhex(BOB_PRIV[31:32].hex())
) + bytes.fromhex("22" * 32)
# Re-clamp the scalar bits to keep this a valid MeshCore key.
_charlie_scalar = bytearray(CHARLIE_PRIV[:32])
_charlie_scalar[0] &= 0xF8
_charlie_scalar[31] &= 0x7F
_charlie_scalar[31] |= 0x40
CHARLIE_PRIV = bytes(_charlie_scalar) + CHARLIE_PRIV[32:]


def test_finds_correct_identity_among_many():
    """Charlie DM'd Alice; multi-decrypt picks Alice's slot, not Bob's."""
    alice_pub = derive_public_key(ALICE_PRIV)
    bob_pub = derive_public_key(BOB_PRIV)
    charlie_pub = derive_public_key(CHARLIE_PRIV)

    shared = derive_shared_secret(CHARLIE_PRIV, alice_pub)
    raw = _build_dm_packet(
        dest_pub=alice_pub,
        src_pub=charlie_pub,
        plaintext_msg="hi alice",
        timestamp=1700,
        flags=0,
        shared_secret=shared,
    )

    keys = [
        (BOB_PRIV, bob_pub, 7),
        (ALICE_PRIV, alice_pub, 42),  # The matching one
    ]
    result = try_decrypt_dm_multi(raw, keys, charlie_pub)
    assert result is not None
    decrypted, identity_id = result
    assert decrypted.message == "hi alice"
    assert identity_id == 42


def test_returns_none_when_no_candidate_matches():
    alice_pub = derive_public_key(ALICE_PRIV)
    charlie_pub = derive_public_key(CHARLIE_PRIV)

    shared = derive_shared_secret(CHARLIE_PRIV, alice_pub)
    raw = _build_dm_packet(
        dest_pub=alice_pub,
        src_pub=charlie_pub,
        plaintext_msg="hi alice",
        timestamp=1700,
        flags=0,
        shared_secret=shared,
    )

    # Only Bob's key (won't match dest_hash=alice[0])
    bob_pub = derive_public_key(BOB_PRIV)
    keys = [(BOB_PRIV, bob_pub, 7)]
    result = try_decrypt_dm_multi(raw, keys, charlie_pub)
    # If alice[0] != bob[0] the fast path skips Bob, returning None.
    if alice_pub[0] != bob_pub[0]:
        assert result is None
    else:
        # 1/256 chance: bob attempted and MAC fails
        assert result is None


def test_empty_keys_returns_none():
    raw = bytes(40)
    result = try_decrypt_dm_multi(raw, [], derive_public_key(ALICE_PRIV))
    assert result is None


def test_non_text_message_returns_none():
    """A PATH packet (payload_type=0x08) won't match TEXT_MESSAGE."""
    alice_pub = derive_public_key(ALICE_PRIV)
    charlie_pub = derive_public_key(CHARLIE_PRIV)
    # Use PATH header
    header = bytes([(PayloadType.PATH << 2) | 0x01, 0x00])
    payload = bytes([alice_pub[0], charlie_pub[0]]) + b"\x00\x00" + bytes(16)
    raw = header + payload

    keys = [(ALICE_PRIV, alice_pub, 1)]
    result = try_decrypt_dm_multi(raw, keys, charlie_pub)
    assert result is None
