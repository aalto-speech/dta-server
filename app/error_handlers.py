import logging
import sqlite3
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

type ErrorHandler = Callable[[Request, Exception], Awaitable[JSONResponse]]


class ErrorType(StrEnum):
    """Canonical error types emitted by backend endpoints."""

    BAD_REQUEST = "BAD_REQUEST"
    INVALID_API_KEY = "INVALID_API_KEY"
    # 403: the user's own token is missing or wrong.
    INVALID_TOKEN = "INVALID_TOKEN"
    # 409 on /users/token: a confirmed token is never replaced.
    TOKEN_ALREADY_CONFIRMED = "TOKEN_ALREADY_CONFIRMED"
    USER_NOT_FOUND = "USER_NOT_FOUND"
    # Unused since v1.6.0 (missing consent returns USER_NOT_FOUND); kept for old clients.
    USER_CONSENT_MISSING = "USER_CONSENT_MISSING"
    # 404 on /feedback: assessment missing or not the user's (deliberately the same).
    ASSESSMENT_NOT_FOUND = "ASSESSMENT_NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    # 413 for a gzip body that inflates past the limit. FILE_TOO_LARGE is for recordings.
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    AUDIO_TOO_SHORT = "AUDIO_TOO_SHORT"
    AUDIO_TOO_LONG = "AUDIO_TOO_LONG"
    SCORING_UNAVAILABLE = "SCORING_UNAVAILABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    # 409 on /onboarding: the guid is taken, so retry with a new one.
    GUID_ALREADY_REGISTERED = "GUID_ALREADY_REGISTERED"
    DATABASE_CONSTRAINT_ERROR = "DATABASE_CONSTRAINT_ERROR"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    DATABASE_ERROR = "DATABASE_ERROR"
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"
    HTTP_ERROR = "HTTP_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"


class AppError(Exception):
    """Application exception carrying status code and standardized type.

    `extra` keys are merged into the response's `detail`, and `headers` are set on the
    response.
    """

    def __init__(self, status_code: int, error_type: ErrorType, message: str,
                 extra: dict[str, object] | None = None,
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type
        self.message = message
        self.extra = extra
        self.headers = headers


def build_error_detail(error_type: ErrorType | str, message: str) -> dict[str, str]:
    """Build the standardized payload returned under the `detail` key."""

    return {"type": str(error_type), "message": message}


def _make_json_error_handler(
    logger: logging.Logger,
    log_message: str,
    error_type: ErrorType,
    detail: str,
    status_code: int,
) -> ErrorHandler:
    """Create a JSON error handler with consistent logging and responses."""

    async def _handler(request: Request, err: Exception) -> JSONResponse:
        logger.exception(
            "%s (%s %s): %s", log_message, request.method, request.url.path, err
        )
        return JSONResponse(
            content={"detail": build_error_detail(error_type, detail)},
            status_code=status_code,
        )

    return _handler


async def _app_error_handler(
    request: Request, err: Exception, logger: logging.Logger
) -> JSONResponse:
    app_err = err if isinstance(err, AppError) else AppError(
        500, ErrorType.INTERNAL_SERVER_ERROR, "Internal server error"
    )

    log_message = "Application error"
    if app_err.status_code >= 500:
        logger.exception(
            "%s (%s %s): %s",
            log_message,
            request.method,
            request.url.path,
            app_err,
        )
    else:
        logger.warning(
            "%s (%s %s): %s",
            log_message,
            request.method,
            request.url.path,
            app_err,
        )

    detail: dict[str, object] = dict(build_error_detail(
        app_err.error_type, app_err.message))
    if app_err.extra:
        # Extra keys never override the canonical envelope fields.
        detail.update(
            {k: v for k, v in app_err.extra.items() if k not in detail})

    return JSONResponse(
        content={"detail": detail},
        status_code=app_err.status_code,
        headers=app_err.headers,
    )


async def _http_exception_handler(
    request: Request, err: Exception, logger: logging.Logger
) -> JSONResponse:
    http_err = err if isinstance(err, HTTPException) else HTTPException(
        status_code=500,
        detail="Internal server error",
    )

    if isinstance(http_err.detail, dict) and {"type", "message"}.issubset(http_err.detail):
        detail_dict = cast(dict[str, object], http_err.detail)
        detail = {
            "type": str(detail_dict["type"]),
            "message": str(detail_dict["message"]),
        }
    else:
        detail = build_error_detail(ErrorType.HTTP_ERROR, str(http_err.detail))

    if http_err.status_code >= 500:
        logger.exception(
            "HTTP exception (%s %s): %s",
            request.method,
            request.url.path,
            http_err,
        )
    else:
        # Unrouted requests are not rate limited, so a scanner could fill the log.
        unrouted = http_err.status_code in {404, 405}
        logger.log(
            logging.DEBUG if unrouted else logging.WARNING,
            "HTTP exception (%s %s): %s",
            request.method,
            request.url.path,
            http_err,
        )

    return JSONResponse(
        content={"detail": detail},
        status_code=http_err.status_code,
        headers=http_err.headers,
    )


async def _validation_exception_handler(
    request: Request, err: Exception, logger: logging.Logger
) -> JSONResponse:
    validation_err = err if isinstance(err, RequestValidationError) else RequestValidationError(
        errors=[],
    )

    logger.warning(
        "Validation error (%s %s): %s issue(s)",
        request.method,
        request.url.path,
        len(validation_err.errors()),
    )

    detail = build_error_detail(
        ErrorType.VALIDATION_ERROR,
        "Invalid request payload",
    )
    # Drop `input` so errors never echo the client's value (up to 1 MB) back.
    encoded_errors = cast(list[dict[str, object]], jsonable_encoder([
        {key: value for key, value in error.items() if key != "input"}
        for error in validation_err.errors()
    ]))

    return JSONResponse(
        content={"detail": {
            **detail,
            "errors": encoded_errors,
        }},
        status_code=422,
    )


def register_error_handlers(app: FastAPI, logger: logging.Logger) -> None:
    """Register application-level exception handlers."""

    async def app_error_handler(request: Request, err: Exception) -> JSONResponse:
        return await _app_error_handler(request, err, logger)

    async def http_exception_handler(request: Request, err: Exception) -> JSONResponse:
        return await _http_exception_handler(request, err, logger)

    async def validation_exception_handler(request: Request, err: Exception) -> JSONResponse:
        return await _validation_exception_handler(request, err, logger)

    app.add_exception_handler(
        AppError,
        app_error_handler,
    )

    # Starlette's base class, since the router and form parser do not raise FastAPI's subclass.
    app.add_exception_handler(
        HTTPException,
        http_exception_handler,
    )

    app.add_exception_handler(
        RequestValidationError,
        validation_exception_handler,
    )

    app.add_exception_handler(
        sqlite3.IntegrityError,
        _make_json_error_handler(
            logger,
            log_message="Integrity error",
            error_type=ErrorType.DATABASE_CONSTRAINT_ERROR,
            detail="Request data violates database constraints",
            status_code=409,
        ),
    )

    app.add_exception_handler(
        sqlite3.OperationalError,
        _make_json_error_handler(
            logger,
            log_message="Operational DB error",
            error_type=ErrorType.DATABASE_UNAVAILABLE,
            detail="Database temporarily unavailable",
            status_code=503,
        ),
    )

    app.add_exception_handler(
        sqlite3.DatabaseError,
        _make_json_error_handler(
            logger,
            log_message="Database error",
            error_type=ErrorType.DATABASE_ERROR,
            detail="Database error",
            status_code=500,
        ),
    )

    app.add_exception_handler(
        Exception,
        _make_json_error_handler(
            logger,
            log_message="Unhandled server error",
            error_type=ErrorType.INTERNAL_SERVER_ERROR,
            detail="Internal server error",
            status_code=500,
        ),
    )
