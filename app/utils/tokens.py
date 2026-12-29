"""Per-user access tokens. Only their hash is stored."""
import hashlib
import secrets


def generate_token() -> str:
    """Return a new random token with 256 bits of entropy."""

    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Return the hex SHA-256 of a token.

    A slow password hash is not needed, since a random token cannot be guessed.
    """

    return hashlib.sha256(token.encode()).hexdigest()
