"""Encryption of stored connector credentials.

Each value names the row it belongs to, so that a ciphertext copied to another row is refused.
To change keys, put the new one first in CONNECTOR_ENCRYPTION_KEYS and keep the old one until
every connection has synchronized or reconnected. Generate a key with:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class Unreadable(Exception):
    """Stored with a key that is no longer configured, or altered."""


def cipher(keys: str) -> MultiFernet:
    try:
        return MultiFernet([Fernet(key.strip()) for key in keys.split(",") if key.strip()])
    except ValueError:
        # Without the value: it may be most of a real key.
        raise ValueError("CONNECTOR_ENCRYPTION_KEYS must be comma-separated Fernet keys") from None


def encrypt(keys: str, owner: str, value: dict) -> str:
    return cipher(keys).encrypt(json.dumps([owner, value]).encode()).decode()


def decrypt(keys: str, owner: str, token: str) -> dict:
    try:
        stored_owner, value = json.loads(cipher(keys).decrypt(token.encode()))
    except (InvalidToken, ValueError):
        raise Unreadable from None
    if stored_owner != owner:
        raise Unreadable
    return value
