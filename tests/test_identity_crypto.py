"""Tests for app/services/identity_crypto.py — at-rest encryption of private keys.

Coverage:
- Round-trip encrypt/decrypt under secretbox-v1 with a generated master key
- Plaintext mode opt-out via MESHCORE_IDENTITY_PLAINTEXT_KEYS=1
- KDF-tag dispatch (rejecting unknown tags, mixing tags safely)
- Master-key file regeneration semantics
"""

import os

import pytest

from app.services.identity_crypto import (
    KDF_PLAINTEXT,
    KDF_SECRETBOX_V1,
    IdentityCryptoError,
    decrypt_private_key,
    encrypt_private_key,
    ensure_master_key,
)

VALID_KEY = bytes(range(64))  # 64 bytes; content doesn't matter for round-trip


def test_encrypt_decrypt_round_trip(tmp_path, monkeypatch):
    monkeypatch.delenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", raising=False)
    db_path = tmp_path / "db.sqlite"

    master = ensure_master_key(str(db_path))
    assert master is not None
    assert len(master) == 32

    enc, kdf = encrypt_private_key(VALID_KEY, master)
    assert kdf == KDF_SECRETBOX_V1
    assert enc != VALID_KEY  # actually encrypted
    assert len(enc) > len(VALID_KEY)  # nonce + MAC overhead

    decrypted = decrypt_private_key(enc, kdf, master)
    assert decrypted == VALID_KEY


def test_master_key_file_persists(tmp_path):
    """Second call returns the same key (read from disk, not regenerated)."""
    db_path = tmp_path / "db.sqlite"
    first = ensure_master_key(str(db_path))
    second = ensure_master_key(str(db_path))
    assert first == second


def test_master_key_file_mode_is_owner_only(tmp_path):
    """Generated master key file should be 0600 on POSIX. On Windows the
    chmod is a best-effort no-op — we just verify the file exists."""
    db_path = tmp_path / "db.sqlite"
    ensure_master_key(str(db_path))
    kek_path = tmp_path / "identity_kek.bin"
    assert kek_path.exists()
    if os.name == "posix":
        mode = kek_path.stat().st_mode & 0o777
        assert mode == 0o600


def test_plaintext_opt_out(tmp_path, monkeypatch):
    """MESHCORE_IDENTITY_PLAINTEXT_KEYS=1 returns no master key and stores raw."""
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")
    db_path = tmp_path / "db.sqlite"

    master = ensure_master_key(str(db_path))
    assert master is None

    enc, kdf = encrypt_private_key(VALID_KEY, master)
    assert kdf == KDF_PLAINTEXT
    assert enc == VALID_KEY  # plaintext

    decrypted = decrypt_private_key(enc, kdf, master)
    assert decrypted == VALID_KEY


def test_decrypt_fails_with_wrong_master_key(tmp_path, monkeypatch):
    """A ciphertext encrypted under one master key won't decrypt under another.

    The master key file lives next to the database. Use two separate
    directories so each gets its own kek file.
    """
    monkeypatch.delenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", raising=False)
    dir_a = tmp_path / "site-a"
    dir_b = tmp_path / "site-b"
    dir_a.mkdir()
    dir_b.mkdir()

    master_a = ensure_master_key(str(dir_a / "db.sqlite"))
    master_b = ensure_master_key(str(dir_b / "db.sqlite"))
    assert master_a != master_b

    enc, kdf = encrypt_private_key(VALID_KEY, master_a)
    with pytest.raises(IdentityCryptoError):
        decrypt_private_key(enc, kdf, master_b)


def test_decrypt_unknown_kdf_raises(tmp_path):
    master = ensure_master_key(str(tmp_path / "db.sqlite"))
    enc, _ = encrypt_private_key(VALID_KEY, master)
    with pytest.raises(IdentityCryptoError, match="Unknown private_key_kdf"):
        decrypt_private_key(enc, "future-scheme-v9", master)


def test_decrypt_secretbox_without_master_raises(tmp_path):
    master = ensure_master_key(str(tmp_path / "db.sqlite"))
    enc, kdf = encrypt_private_key(VALID_KEY, master)

    with pytest.raises(IdentityCryptoError, match="master key is unavailable"):
        decrypt_private_key(enc, kdf, None)


def test_encrypt_rejects_wrong_length(tmp_path, monkeypatch):
    """Validates input length so a corrupted DB row doesn't get re-encrypted as 'OK'."""
    monkeypatch.setenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", "1")
    with pytest.raises(IdentityCryptoError, match="64 bytes"):
        encrypt_private_key(b"\x00" * 32, None)


def test_unreadable_master_key_file_refuses_to_start(tmp_path, monkeypatch):
    """If the kek file exists but is unreadable, we refuse — no silent plaintext fallback."""
    if os.name != "posix":
        pytest.skip("permission semantics differ on Windows")

    monkeypatch.delenv("MESHCORE_IDENTITY_PLAINTEXT_KEYS", raising=False)
    db_path = tmp_path / "db.sqlite"
    ensure_master_key(str(db_path))
    kek = tmp_path / "identity_kek.bin"
    os.chmod(kek, 0o000)
    try:
        with pytest.raises(IdentityCryptoError, match="cannot be read"):
            ensure_master_key(str(db_path))
    finally:
        os.chmod(kek, 0o600)
