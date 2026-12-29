
import sqlite3

from fastapi.responses import Response

from app.db import create_user_request, delete_user_data, user_exists
from app.error_handlers import AppError, ErrorType
from app.models.user_requests import (
    CreateUserRequestInput,
    DeleteUserDataInput,
    DeleteUserRequest,
    RequestStatus,
    RequestType,
)
from app.utils.logger import get_logger
from app.utils.storage import delete_user_audio
from app.validators import auth

logger = get_logger(__name__)


def delete_user(data: DeleteUserRequest) -> Response:
    """Delete all user data after validating access, and record that it happened.

    The record in `user_requests` is all that survives. It tells holders of earlier exports
    which GUIDs they may no longer use.

    Args:
        data: Delete payload containing the target GUID and what authorises it.

    Returns:
        Response: 204 when deletion succeeds, or when a token's user is already gone.

    Raises:
        AppError: 403 if the token or key does not authorise it. 500 if the recordings cannot
            be removed, or if the deletion cannot be recorded. On a 500 the user row is left
            in place, so the deletion stays visibly outstanding and can be retried.
    """

    # The token went with the user, so a retry after a lost 204 can no longer be verified. A 403
    # would tell the client that the data is still here. Nothing is recorded, because nobody
    # has been authorised.
    if data.token is not None and not user_exists(data.guid):
        logger.info("Nothing to delete for user %s", data.guid)
        return Response(status_code=204)

    try:
        auth.validate_delete_access(data)
    except AppError:
        # Log the guid: the client wipes its copy either way, so this is the only trace of whose
        # deletion was refused.
        logger.warning(
            "DELETION REJECTED for guid=%s: the token or delete key was not accepted. This "
            "cannot succeed on retry -- if the user asked for it, erase them with "
            "MAINTAINER_DELETE_KEY.",
            data.guid,
        )
        raise

    # Recordings go first: if this fails, the user row remains and the deletion can be
    # retried. The other order could leave recordings that nothing points at.
    try:
        removed = delete_user_audio(data.guid)
    except (OSError, ValueError) as err:
        logger.error("Failed to delete recordings for user %s: %s", data.guid, err)
        # Also recorded in the database, in case nobody reads the log.
        try:
            create_user_request(CreateUserRequestInput(
                guid=data.guid, type=RequestType.DELETE))
        except Exception as record_err:  # pylint: disable=broad-exception-caught
            logger.error(
                "Could not record the failed deletion for guid=%s: %s -- the log line "
                "above is the only trace",
                data.guid,
                record_err,
            )
        raise AppError(
            status_code=500,
            error_type=ErrorType.INTERNAL_SERVER_ERROR,
            message="Could not delete the user's recordings; no data was deleted.",
        ) from err

    # Recorded before the user row is removed. A crash in between leaves a wrong record, which
    # export_server_data.sh reports, rather than a deletion nobody can prove happened.
    try:
        request_id = create_user_request(CreateUserRequestInput(
            guid=data.guid,
            type=RequestType.DELETE,
            status=RequestStatus.COMPLETED,
            admin_notes=f"{removed} recording(s) removed",
        ))
    except sqlite3.Error as err:
        logger.error(
            "Refusing to delete user %s: the deletion could not be recorded (%s). The "
            "user's recordings are already gone; re-run the deletion to finish it.",
            data.guid,
            err,
        )
        raise AppError(
            status_code=500,
            error_type=ErrorType.INTERNAL_SERVER_ERROR,
            message="Could not record the deletion; the user was not deleted.",
        ) from err

    delete_user_data(DeleteUserDataInput(guid=data.guid))
    # The request id ties this line to `user_requests` once the guid is gone.
    logger.info(
        "Deleted all data for user: %s (%d recording(s) removed, user_requests.id=%s)",
        data.guid,
        removed,
        request_id,
    )
    return Response(status_code=204)
