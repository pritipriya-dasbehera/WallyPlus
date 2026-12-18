"""Saved statement passwords: AES-GCM with a key that comes only from the environment (WALLY_FILE_KEY, 32 random bytes as
base64). Without the key nothing is saved. With another key the saved ones cannot be read and are skipped.
The plain password is held in memory only while a file is opened; it is never stored, logged or put in an answer."""
import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_AAD = b"wally-statement-password"


def _key() -> bytes | None:
    raw = os.getenv("WALLY_FILE_KEY", "").strip()
    if not raw:
        return None
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None
    return key if len(key) == 32 else None


def available() -> bool:
    return _key() is not None


def seal(password: str) -> str:
    key = _key()
    if key is None:
        raise RuntimeError("no key")
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM(key).encrypt(nonce, password.encode(), _AAD)).decode()


def unseal(secret: str) -> str | None:
    """The password, or None when the key is missing or is not the one that sealed it."""
    key = _key()
    if key is None:
        return None
    try:
        blob = base64.b64decode(secret)
        return AESGCM(key).decrypt(blob[:12], blob[12:], _AAD).decode()
    except (InvalidTag, binascii.Error, ValueError, UnicodeDecodeError):
        return None
