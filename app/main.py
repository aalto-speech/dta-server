from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import JSONResponse, Response

from app.config import SETTINGS, api_docs_urls
from app.db import initialize_database
from app.error_handlers import register_error_handlers
from app.models.analytics import (
    AssessmentUnavailable,
    CohortSizeTooLow,
    ComparisonRequest,
    ComparisonResponse,
    NoRankAvailable,
)
from app.models.errors import ErrorEnvelope, ValidationErrorEnvelope
from app.models.events import EventBatchRequest
from app.models.feedback import FeedbackRequest, FeedbackResponse
from app.models.onboarding import OnboardingRequest
from app.models.speech_assessment import (
    SpeechAssessmentRequest,
    SpeechAssessmentResponse,
)
from app.models.status import PingResponse, StatusResponse
from app.models.user_requests import DeleteUserRequest
from app.models.user_tokens import (
    ConfirmUserTokenRequest,
    IssueUserTokenRequest,
    UserTokenResponse,
)
from app.models.users import SetUserCEFRLevelRequest, SetUserCEFRLevelResponse
from app.services.admin_service import delete_user
from app.services.analytics_service import get_comparison
from app.services.event_service import record_events
from app.services.feedback_service import record_feedback
from app.services.onboarding_service import create_onboarding_user
from app.services.speech_assessment_service import assess_speech_request
from app.services.token_service import confirm_token, issue_token
from app.services.user_service import update_user_cefr_level
from app.utils import rate_limit
from app.utils.form_request import FormCompatRoute
from app.utils.gzip_request import GzipRequestRoute
from app.utils.logger import configure_app_logging, get_logger

configure_app_logging(SETTINGS.logs_save_dir, SETTINGS.log_level)
logger = get_logger(__name__)
APP_START_MONOTONIC = monotonic()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Run startup/shutdown logic for the FastAPI app."""

    db_initialized = initialize_database()
    db_status_message = "initialized" if db_initialized else "already exists"

    logger.info("Database %s at %s", db_status_message, SETTINGS.database)
    logger.info("Application started in %s environment", SETTINGS.env)

    yield


# Every error uses this envelope; 422 adds an `errors` array.
ERROR_RESPONSE = {"model": ErrorEnvelope}
VALIDATION_RESPONSE = {"model": ValidationErrorEnvelope}


# Handlers that touch SQLite or the disk are plain `def`: FastAPI runs those in a
# threadpool, while blocking in an `async def` stalls every other request.

# The reverse proxy serves the app under /api/v1.
app = FastAPI(
    lifespan=lifespan,
    root_path="/api/v1",
    **api_docs_urls(SETTINGS.env),
    # Per-IP safety net on every route but the docs; stricter limits are set per route.
    dependencies=[Depends(rate_limit.per_ip(rate_limit.GLOBAL_PER_IP))],
    title="DTA Server",
    # Set by CI. /status serves the same value, for client feature detection.
    version=SETTINGS.server_version,
    responses={422: VALIDATION_RESPONSE, 429: ERROR_RESPONSE},
)
register_error_handlers(app, logger)

# Own routers, since @app.post cannot set a route class.
# JSON endpoints that still accept form bodies, for apps installed before v1.6.0.
json_router = APIRouter(route_class=FormCompatRoute)
events_router = APIRouter(route_class=GzipRequestRoute)


@app.get("/ping")
async def ping() -> PingResponse:
    """Health-check endpoint.

    Returns:
        PingResponse: 200 with a static pong message.
    """

    return PingResponse(message="Pong!")


@app.get("/status")
async def status() -> StatusResponse:
    """Application status endpoint with uptime.

    Returns:
        StatusResponse: 200 with environment and process uptime in seconds.
    """

    return StatusResponse(
        status="ok",
        env=SETTINGS.env,
        version=SETTINGS.server_version,
        uptime_seconds=round(monotonic() - APP_START_MONOTONIC, 3),
    )


@json_router.post(
    "/analytics/comparison",
    response_model=(ComparisonResponse | AssessmentUnavailable
                    | CohortSizeTooLow | NoRankAvailable),
    responses={404: ERROR_RESPONSE, 503: ERROR_RESPONSE},
)
def analytics_comparison(data: ComparisonRequest) -> JSONResponse:
    """Return cohort comparison stats for the requesting user.

    The "not available" responses are also HTTP 200. `status` is present on those and never on
    a successful comparison, so branch on that.

    Args:
        data: Comparison request payload including user GUID and window options.

    Returns:
        JSONResponse: 200 with percentile/rank data or comparison unavailable status.
    """

    return get_comparison(data)


@json_router.post(
    "/feedback",
    status_code=201,
    response_model=FeedbackResponse,
    responses={404: ERROR_RESPONSE, 409: ERROR_RESPONSE, 503: ERROR_RESPONSE},
)
def feedback(data: FeedbackRequest) -> JSONResponse:
    """Submit assessment or experience feedback.

    `assessment_id` is required for `self_assessment`, `result_accuracy` and
    `result_understanding`. It must be omitted or null, not 0, for `comparison_ui` and
    `overall_experience`. Violations return 422.

    Args:
        data: Feedback payload including classification, score, and optional comment.

    Returns:
        JSONResponse: 201 when feedback is accepted.
    """

    return record_feedback(data)


@events_router.post(
    "/events",
    status_code=202,
    response_class=Response,
    responses={
        202: {"description": "Batch received. Drop it from the buffer; send nothing again."},
        400: ERROR_RESPONSE, 404: ERROR_RESPONSE,
        409: ERROR_RESPONSE, 413: ERROR_RESPONSE, 415: ERROR_RESPONSE,
        503: ERROR_RESPONSE,
    },
)
def events(data: EventBatchRequest) -> Response:
    """Record a batch of 1-200 behaviour events.

    The JSON body may be sent with `Content-Encoding: gzip` or uncompressed.
    Invalid events are dropped and logged on the server; the response does not say which.
    A resent `event_id` is stored once.

    Args:
        data: Events payload including user GUID and the raw events.

    Returns:
        Response: 202 with no body.
    """

    return record_events(data)


@app.post(
    "/speech/assess",
    response_model=SpeechAssessmentResponse,
    responses={
        400: ERROR_RESPONSE, 404: ERROR_RESPONSE,
        413: ERROR_RESPONSE, 415: ERROR_RESPONSE, 503: ERROR_RESPONSE,
    },
    dependencies=[Depends(rate_limit.per_ip(rate_limit.SPEECH_PER_IP))],
)
async def assess_speech(
    data: Annotated[SpeechAssessmentRequest, Depends(SpeechAssessmentRequest.as_form)],
) -> JSONResponse:
    """Assess uploaded speech audio and return scores with transcript.

    Args:
        data: Speech assessment form payload with user GUID and WAV file.

    Returns:
        JSONResponse: 200 with generated scores and transcription result.
    """

    return await assess_speech_request(data)


@json_router.post(
    "/onboarding",
    status_code=201,
    response_model=UserTokenResponse,
    responses={409: ERROR_RESPONSE, 503: ERROR_RESPONSE},
    dependencies=[Depends(rate_limit.per_ip(rate_limit.ONBOARDING_PER_IP))],
)
def onboarding(data: OnboardingRequest) -> JSONResponse:
    """Create a new user from the onboarding answers.

    Only `guid`, `consent_accepted`, `consent_timestamp` and `finnish_self_assessment` are
    required. Other fields are stored as null when omitted or empty, and unknown fields are
    ignored.

    Args:
        data: Onboarding payload containing profile and language background fields.

    Returns:
        JSONResponse: 201 with the user's token, which the app must store and confirm.
    """

    return create_onboarding_user(data)


@app.post(
    "/users/token",
    status_code=201,
    response_model=UserTokenResponse,
    responses={404: ERROR_RESPONSE, 409: ERROR_RESPONSE, 503: ERROR_RESPONSE},
    dependencies=[Depends(rate_limit.per_ip(rate_limit.TOKEN_PER_IP))],
)
def create_token(data: IssueUserTokenRequest) -> JSONResponse:
    """Issue a token to a user from before tokens existed, or whose token never arrived.

    Works until a token is confirmed, and each call replaces the previous token.

    Args:
        data: The user to issue a token to.

    Returns:
        JSONResponse: 201 with the token.
    """

    return issue_token(data)


@app.post(
    "/users/token/confirm",
    status_code=204,
    responses={403: ERROR_RESPONSE, 503: ERROR_RESPONSE},
    dependencies=[Depends(rate_limit.per_ip(rate_limit.TOKEN_PER_IP))],
)
def confirm_user_token(
    data: Annotated[ConfirmUserTokenRequest, Depends(ConfirmUserTokenRequest.from_request)],
) -> Response:
    """Confirm that the app has stored its token, sent as `Authorization: Bearer <token>`.

    Args:
        data: The user, and the token the app holds.

    Returns:
        Response: 204 when the token is confirmed. Safe to repeat.
    """

    return confirm_token(data)


# Not `PATCH /users`, where a client that mixes up the verb would erase the account.
@json_router.patch(
    "/users/level",
    status_code=200,
    response_model=SetUserCEFRLevelResponse,
    responses={404: ERROR_RESPONSE, 503: ERROR_RESPONSE},
)
def set_user_level(data: SetUserCEFRLevelRequest) -> JSONResponse:
    """Move the CEFR level a user is working at, from the profile screen.

    The onboarding self-assessment is not changed. Cohort ranking in /analytics/comparison
    follows the new level.

    Args:
        data: Target level (not a direction) and the guid it applies to.

    Returns:
        JSONResponse: 200 with the level as stored.
    """

    return update_user_cefr_level(data)


@json_router.delete(
    "/users",
    status_code=204,
    responses={403: ERROR_RESPONSE, 500: ERROR_RESPONSE, 503: ERROR_RESPONSE},
    dependencies=[Depends(rate_limit.per_ip(rate_limit.DELETE_PER_IP))],
)
def delete_users(
    data: Annotated[DeleteUserRequest, Depends(DeleteUserRequest.from_request)],
) -> Response:
    """Delete all persisted data for a user.

    Send the user's token as `Authorization: Bearer <token>`. `X-Delete-Key` is for
    maintainers, and for apps from before v1.7.0.

    Args:
        data: Delete payload containing the target GUID and what authorises it.

    Returns:
        Response: 204 when deletion succeeds.
    """

    return delete_user(data)


app.include_router(json_router)
app.include_router(events_router)
