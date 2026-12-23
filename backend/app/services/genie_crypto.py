"""Authenticated encryption for server-side Twiggy bearer-token custody."""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.app.core.config import settings

NONCE_BYTES = 12
KEY_BYTES = 32


class GenieCryptoError(RuntimeError):
    """Base error for Genie token cryptography; never includes key material."""


class GenieCryptoUnavailable(GenieCryptoError):
    """Raised when the configured encryption key is missing or invalid."""


class GenieTokenDecryptionError(GenieCryptoError):
    """Raised when ciphertext is corrupted, moved, or encrypted with another key."""


def session_aad(session_id: uuid.UUID, user_id: uuid.UUID) -> bytes:
    """Bind ciphertext to its Genie session and Twiggy user context."""
    return f"genie-session:{session_id}:{user_id}".encode("ascii")


def decode_key(encoded: str | None) -> bytes:
    if not isinstance(encoded, str) or not encoded.strip():
        raise GenieCryptoUnavailable("Genie token encryption key is not configured")
    try:
        key = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise GenieCryptoUnavailable("Genie token encryption key is invalid") from None
    if len(key) != KEY_BYTES:
        raise GenieCryptoUnavailable("Genie token encryption key is invalid")
    return key


class TokenCipher:
    """AES-256-GCM wrapper with a fresh 12-byte nonce for every encryption."""

    def __init__(self, key: bytes):
        if not isinstance(key, bytes) or len(key) != KEY_BYTES:
            raise GenieCryptoUnavailable("Genie token encryption key is invalid")
        self._aead = AESGCM(key)

    @classmethod
    def from_setting(cls, encoded: str | None = None) -> TokenCipher:
        value = settings.genie_token_encryption_key if encoded is None else encoded
        return cls(decode_key(value))

    def encrypt(self, plaintext: str, *, aad: bytes) -> tuple[bytes, bytes]:
        if not isinstance(plaintext, str) or not plaintext:
            raise GenieCryptoError("cannot encrypt an empty bearer token")
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, plaintext.encode("utf-8"), aad)
        return nonce, ciphertext

    def decrypt(self, nonce: bytes, ciphertext: bytes, *, aad: bytes) -> str:
        if not isinstance(nonce, bytes) or len(nonce) != NONCE_BYTES:
            raise GenieTokenDecryptionError("invalid token nonce")
        if not isinstance(ciphertext, bytes) or not ciphertext:
            raise GenieTokenDecryptionError("invalid token ciphertext")
        try:
            plaintext = self._aead.decrypt(nonce, ciphertext, aad)
            return plaintext.decode("utf-8")
        except (InvalidTag, UnicodeDecodeError, ValueError):
            raise GenieTokenDecryptionError("unable to decrypt stored bearer token") from None


def get_token_cipher() -> TokenCipher:
    return TokenCipher.from_setting()


def constant_time_equals(left: str | None, right: str | None) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
