import sqlite3

from fastapi.responses import Response

from app.db import create_user
from app.error_handlers import AppError, ErrorType
from app.models.onboarding import CreateUserInput, OnboardingRequest
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_onboarding_user(data: OnboardingRequest) -> Response:
    """Create a user from onboarding data.

    A 409 always means the guid is taken, so the client can retry with a new one. `guid` is
    the only unique column in `users`; if another is added, this must tell them apart.

    Args:
        data: Onboarding payload containing profile and language background fields.

    Returns:
        Response: 201 when the user is created.

    Raises:
        AppError: 409 when the guid is already registered.
    """

    try:
        create_user(CreateUserInput(
            app_version=data.app_version,
            age_group=data.age_group,
            finnish_learning_duration=data.finnish_learning_duration,
            finnish_self_assessment=data.finnish_self_assessment,
            gender=data.gender,
            moved_to_finland=data.moved_to_finland,
            native_languages=data.native_languages,
            other_languages=data.other_languages,
            consent_accepted=data.consent_accepted,
            consent_timestamp=data.consent_timestamp,
            guid=data.guid,
        ))
    except sqlite3.IntegrityError as err:
        # Info, not error: in practice this is a retried or duplicated request.
        logger.info("Onboarding rejected: guid %s is already registered", data.guid)
        raise AppError(
            status_code=409,
            error_type=ErrorType.GUID_ALREADY_REGISTERED,
            message="This guid is already registered.",
        ) from err

    logger.info("Created onboarding user %s", data.guid)
    return Response(status_code=201)
