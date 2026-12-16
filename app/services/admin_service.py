
import sqlite3

from fastapi.responses import Response

from app.db import create_user_request, delete_user_data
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
    """Delete all user data after validating admin access, and record that it happened.

    The record in `user_requests` is all that survives. It tells holders of earlier exports
    which GUIDs they may no longer use.

    Args:
        data: Delete payload containing target GUID and admin API key.

    Returns:
        Response: 204 when deletion succeeds.

    Raises:
        AppError: 500 if the recordings cannot be removed, or if the deletion cannot be
            recorded. Either way the user row is left in place, so the deletion stays
            visibly outstanding and can be retried.
    """

    try:
        auth.validate_delete_access(data.delete_key)
    except AppError:
        # Log the guid: the client wipes its copy either way, so this is the only trace of whose
        # deletion was refused.
        logger.warning(
            "DELETION REJECTED for guid=%s: the delete key did not match. This cannot "
            "succeed on retry -- check the client build's key against SERVER_DELETE_KEY.",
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
        "Admin deleted all data for user: %s (%d recording(s) removed, user_requests.id=%s)",
        data.guid,
        removed,
        request_id,
    )
    return Response(status_code=204)
