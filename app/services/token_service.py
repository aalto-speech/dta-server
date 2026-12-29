import sqlite3

from fastapi.responses import JSONResponse, Response

from app.db import confirm_user_token, issue_user_token
from app.error_handlers import AppError, ErrorType
from app.models.user_tokens import (
    ConfirmUserTokenRequest,
    IssueUserTokenRequest,
    UserTokenInput,
    UserTokenResponse,
)
from app.utils.logger import get_logger
from app.utils.tokens import generate_token, hash_token

logger = get_logger(__name__)


def issue_token(data: IssueUserTokenRequest) -> JSONResponse:
    """Issue a token to a user who has not confirmed one yet.

    An unconfirmed token is replaced, because the response that carried it may have been
    lost. Consent is not checked: a user without it must still be able to erase their data.

    Args:
        data: The user to issue a token to.

    Returns:
        JSONResponse: 201 with the token.

    Raises:
        AppError: 404 for an unknown user, 409 when a token is already confirmed.
    """

    token = generate_token()
    try:
        issued = issue_user_token(
            UserTokenInput(guid=data.guid, token_hash=hash_token(token)))
    except sqlite3.IntegrityError as err:
        # The foreign key: the values themselves are always valid.
        raise AppError(
            status_code=404,
            error_type=ErrorType.USER_NOT_FOUND,
            message="User not found",
        ) from err

    if not issued:
        logger.warning("Token refused: user %s already confirmed one", data.guid)
        raise AppError(
            status_code=409,
            error_type=ErrorType.TOKEN_ALREADY_CONFIRMED,
            message="This user already has a token.",
        )

    logger.info("Issued a token to user %s", data.guid)
    return JSONResponse(
        content=UserTokenResponse(token=token).model_dump(), status_code=201)


def confirm_token(data: ConfirmUserTokenRequest) -> Response:
    """Record that the client holds its token. Repeating it changes nothing.

    From here on the user's token cannot be replaced, and SERVER_DELETE_KEY no longer
    deletes them.

    Args:
        data: The user, and the token the client holds.

    Returns:
        Response: 204 when the token is confirmed.

    Raises:
        AppError: 403 when the token is missing or is not the user's current one.
    """

    if data.token is None or not confirm_user_token(
            UserTokenInput(guid=data.guid, token_hash=hash_token(data.token))):
        raise AppError(
            status_code=403,
            error_type=ErrorType.INVALID_TOKEN,
            message="Invalid token",
        )

    logger.info("User %s confirmed their token", data.guid)
    return Response(status_code=204)
