import hmac
from uuid import UUID

from app.config import SETTINGS
from app.db import get_user_consent, get_user_token
from app.error_handlers import AppError, ErrorType
from app.models.user_requests import DeleteUserRequest, GetUserConsentInput
from app.utils.tokens import hash_token


def _key_matches(provided: str | None, expected: str) -> bool:
    """Compare a key with a configured one. An unset key matches nothing, not even ""."""

    # Bytes, because compare_digest raises TypeError on non-ASCII str
    return bool(expected) and provided is not None and hmac.compare_digest(
        provided.encode(), expected.encode())


def validate_delete_access(data: DeleteUserRequest) -> None:
    """Validate that a request may erase the user it names.

    Accepted are the user's own token, MAINTAINER_DELETE_KEY, and SERVER_DELETE_KEY for a
    user without a confirmed token. SERVER_DELETE_KEY ships inside older apps, so it must not
    open the accounts of users who can authorise their own deletion.
    """

    if data.token is not None:
        stored = get_user_token(data.guid)
        if stored and hmac.compare_digest(stored.token_hash, hash_token(data.token)):
            return
        raise AppError(
            status_code=403,
            error_type=ErrorType.INVALID_TOKEN,
            message="Invalid token",
        )

    if _key_matches(data.delete_key, SETTINGS.maintainer_delete_key):
        return

    if _key_matches(data.delete_key, SETTINGS.server_delete_key):
        stored = get_user_token(data.guid)
        if not (stored and stored.confirmed):
            return

    raise AppError(
        status_code=403,
        error_type=ErrorType.INVALID_API_KEY,
        message="Invalid API key",
    )


def validate_user_access(guid: UUID) -> None:
    """Validate that a user exists and has accepted consent.

    Both failures return 404 USER_NOT_FOUND, so a guid's registration is not revealed.
    """

    if not get_user_consent(GetUserConsentInput(guid=guid)):
        raise AppError(
            status_code=404,
            error_type=ErrorType.USER_NOT_FOUND,
            message="User not found",
        )
