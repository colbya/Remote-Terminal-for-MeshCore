"""
Encryption at rest for identity private keys.

Stored ciphertext format: ``nonce || crypto_secretbox(key, nonce, master_key)``.
The master key lives in ``data/identity_kek.bin`` (mode 0600), generated on
first run. ``private_key_kdf`` is tagged on each row so future schemes can be
introduced without a schema migration — the loader picks the decoder by tag.

Operator opt-out: setting ``MESHCORE_IDENTITY_PLAINTEXT_KEYS=1`` stores private
keys verbatim with ``private_key_kdf='plaintext'``. The app logs a warning at
startup when any plaintext rows exist; encryption-at-rest is then the operator's
responsibility (FDE, encrypted volume, etc.).
"""

import logging
import os
import secrets
import stat
from pathlib import Path

import nacl.bindings

logger = logging.getLogger(__name__)

KDF_SECRETBOX_V1 = "secretbox-v1"
KDF_PLAINTEXT = "plaintext"

_MASTER_KEY_BYTES = 32
_NONCE_BYTES = nacl.bindings.crypto_secretbox_NONCEBYTES
_PLAINTEXT_OPT_OUT_ENV = "MESHCORE_IDENTITY_PLAINTEXT_KEYS"


class IdentityCryptoError(RuntimeError):
    """Raised when private-key encryption or decryption fails."""


def _master_key_path(database_path: str) -> Path:
    return Path(database_path).parent / "identity_kek.bin"


def _plaintext_mode() -> bool:
    return os.environ.get(_PLAINTEXT_OPT_OUT_ENV, "").lower() in ("1", "true", "yes")


def ensure_master_key(database_path: str) -> bytes | None:
    """Return the 32-byte master key for `crypto_secretbox`.

    Generates the key file on first run with mode 0600 (POSIX) or default
    Windows ACLs. Returns ``None`` when the operator has opted into plaintext
    storage. Raises ``IdentityCryptoError`` if the file exists but cannot be
    read — refusing to start beats silently falling back to plaintext.
    """
    if _plaintext_mode():
        logger.warning(
            "%s=1 — identity private keys will be stored unencrypted. "
            "Ensure the database file is on encrypted storage.",
            _PLAINTEXT_OPT_OUT_ENV,
        )
        return None

    path = _master_key_path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.exists():
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise IdentityCryptoError(
                f"Identity master key at {path} exists but cannot be read: {exc}. "
                f"Fix the file permissions or remove it (will reset all stored "
                f"identities) before restarting."
            ) from exc
        if len(data) != _MASTER_KEY_BYTES:
            raise IdentityCryptoError(
                f"Identity master key at {path} is {len(data)} bytes, expected {_MASTER_KEY_BYTES}."
            )
        return data

    logger.info("Generating new identity master key at %s", path)
    key = secrets.token_bytes(_MASTER_KEY_BYTES)
    path.write_bytes(key)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        # Windows-style filesystems may not honor chmod; fall back silently.
        logger.debug("chmod 0600 not supported on this filesystem, leaving default ACL")
    return key


def encrypt_private_key(private_key: bytes, master_key: bytes | None) -> tuple[bytes, str]:
    """Encrypt a 64-byte MeshCore private key for storage.

    Returns ``(ciphertext, kdf_tag)``. When ``master_key`` is ``None`` (operator
    opted into plaintext), returns the raw bytes with kdf=plaintext.
    """
    if len(private_key) != 64:
        raise IdentityCryptoError(f"Private key must be 64 bytes, got {len(private_key)}")
    if master_key is None:
        return private_key, KDF_PLAINTEXT
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ciphertext = nacl.bindings.crypto_secretbox(private_key, nonce, master_key)
    return nonce + ciphertext, KDF_SECRETBOX_V1


def decrypt_private_key(stored: bytes, kdf: str, master_key: bytes | None) -> bytes:
    """Decrypt a stored private key.

    The legacy entries with kdf='plaintext' bypass the master key entirely so
    operators who chose disk-level encryption keep working without ceremony.
    """
    if kdf == KDF_PLAINTEXT:
        if len(stored) != 64:
            raise IdentityCryptoError(f"Plaintext private key must be 64 bytes, got {len(stored)}")
        return stored
    if kdf == KDF_SECRETBOX_V1:
        if master_key is None:
            raise IdentityCryptoError(
                "Stored identity is encrypted (secretbox-v1) but the master key "
                "is unavailable. Restore data/identity_kek.bin or set "
                f"{_PLAINTEXT_OPT_OUT_ENV}=1 only if you intend to wipe identities."
            )
        if len(stored) < _NONCE_BYTES + nacl.bindings.crypto_secretbox_MACBYTES:
            raise IdentityCryptoError(f"Encrypted private key blob too short ({len(stored)} bytes)")
        nonce = stored[:_NONCE_BYTES]
        ciphertext = stored[_NONCE_BYTES:]
        try:
            return nacl.bindings.crypto_secretbox_open(ciphertext, nonce, master_key)
        except Exception as exc:
            raise IdentityCryptoError(
                f"Identity private-key decryption failed: {exc}. The master "
                "key may have changed or the ciphertext is corrupted."
            ) from exc
    raise IdentityCryptoError(f"Unknown private_key_kdf: {kdf!r}")
