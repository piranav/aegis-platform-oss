"""Small encryption helper for tenant-owned provider secrets."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet


class SecretCipher:
    def __init__(self, key_material: str | None) -> None:
        if not key_material:
            raise ValueError("AEGIS_SECRET_ENCRYPTION_KEY is required")
        self._fernet = Fernet(_fernet_key(key_material))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._fernet.decrypt(token.encode()).decode()


def fingerprint_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()[:16]


def key_hint(secret: str) -> str:
    if len(secret) <= 8:
        return "****"
    return f"{secret[:4]}...{secret[-4:]}"


def _fernet_key(key_material: str) -> bytes:
    try:
        decoded = base64.urlsafe_b64decode(key_material.encode())
        if len(decoded) == 32:
            return key_material.encode()
    except Exception:
        pass
    digest = hashlib.sha256(key_material.encode()).digest()
    return base64.urlsafe_b64encode(digest)
