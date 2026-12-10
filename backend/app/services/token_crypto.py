"""Symmetric token encryption and decryption using Fernet from server-side config."""

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class TokenEncryptionError(RuntimeError):
    """Raised safely when token encryption or decryption cannot succeed."""


def _get_fernet() -> Fernet:
    """Build a Fernet instance from TOKEN_ENCRYPTION_KEY without exposing the key."""
    key = get_settings().token_encryption_key
    if not key:
        raise TokenEncryptionError(
            "TOKEN_ENCRYPTION_KEY is not configured in backend/.env."
        )
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise TokenEncryptionError(
            "TOKEN_ENCRYPTION_KEY is invalid; expected a 32-byte url-safe base64 Fernet key."
        ) from exc


def validate_encryption_key() -> None:
    """Validate that TOKEN_ENCRYPTION_KEY is configured and a valid Fernet key."""
    _get_fernet()


def encrypt_token(plaintext_token: str) -> str:
    """Encrypt a plaintext OAuth token for storage at rest."""
    if not isinstance(plaintext_token, str) or not plaintext_token.strip():
        raise TokenEncryptionError("Cannot encrypt an empty token.")
    fernet = _get_fernet()
    return fernet.encrypt(plaintext_token.encode("utf-8")).decode("utf-8")


def decrypt_token(encrypted_token: str) -> str:
    """Decrypt a stored OAuth token using the configured Fernet key."""
    if not isinstance(encrypted_token, str) or not encrypted_token.strip():
        raise TokenEncryptionError("Cannot decrypt an empty token.")
    fernet = _get_fernet()
    try:
        return fernet.decrypt(encrypted_token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise TokenEncryptionError(
            "Unable to decrypt stored token with the current TOKEN_ENCRYPTION_KEY."
        ) from exc
