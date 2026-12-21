# pylint: disable=redefined-outer-name

import logging
import sqlite3

import pytest
from fastapi import FastAPI, Form, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.error_handlers import (
    AppError,
    ErrorType,
    build_error_detail,
    register_error_handlers,
)


class ValidationPayload(BaseModel):
    """Payload model used to trigger request validation behavior in tests."""

    count: int


@pytest.fixture
def app() -> FastAPI:
    """Create an app with routes that exercise all registered error handlers."""

    test_app = FastAPI()
    register_error_handlers(test_app, logging.getLogger("test.error_handlers"))

    @test_app.get("/app-error")
    async def app_error_route() -> None:
        raise AppError(
            status_code=403,
            error_type=ErrorType.INVALID_API_KEY,
            message="Invalid API key",
        )

    @test_app.get("/http-error-string")
    async def http_error_string_route() -> None:
        raise HTTPException(status_code=400, detail="Malformed request")

    @test_app.get("/http-error-typed")
    async def http_error_typed_route() -> None:
        raise HTTPException(
            status_code=422,
            detail={
                "type": "VALIDATION_ERROR",
                "message": "Validation failed",
                "extra": "ignored",
            },
        )

    @test_app.get("/http-error-500")
    async def http_error_500_route() -> None:
        raise HTTPException(status_code=500, detail="Upstream failed")

    @test_app.get("/sqlite-integrity")
    async def sqlite_integrity_route() -> None:
        raise sqlite3.IntegrityError("constraint failed")

    @test_app.get("/sqlite-operational")
    async def sqlite_operational_route() -> None:
        raise sqlite3.OperationalError("database is locked")

    @test_app.get("/sqlite-database")
    async def sqlite_database_route() -> None:
        raise sqlite3.DatabaseError("generic database error")

    @test_app.get("/unhandled")
    async def unhandled_route() -> None:
        raise RuntimeError("unexpected failure")

    @test_app.post("/validation-error")
    async def validation_error_route(payload: ValidationPayload) -> dict[str, int]:
        return {"count": payload.count}

    return test_app


@pytest.fixture
def client(app: FastAPI):
    """Provide a FastAPI test client."""

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_build_error_detail_with_enum_type() -> None:
    """Serialize enum error types into the standard detail payload."""

    detail = build_error_detail(ErrorType.BAD_REQUEST, "Invalid request")

    assert detail == {
        "type": "BAD_REQUEST",
        "message": "Invalid request",
    }


def test_build_error_detail_with_string_type() -> None:
    """Accept custom string error types for detail payloads."""

    detail = build_error_detail("CUSTOM_ERROR", "Something custom happened")

    assert detail == {
        "type": "CUSTOM_ERROR",
        "message": "Something custom happened",
    }


def test_app_error_handler_returns_typed_detail(client: TestClient) -> None:
    """Return standardized typed detail for AppError exceptions."""

    response = client.get("/app-error")

    assert response.status_code == 403
    assert response.json() == {
        "detail": {
            "type": "INVALID_API_KEY",
            "message": "Invalid API key",
        }
    }


def test_http_exception_with_string_detail_is_normalized(client: TestClient) -> None:
    """Normalize plain HTTPException detail strings into typed payloads."""

    response = client.get("/http-error-string")

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "type": "HTTP_ERROR",
            "message": "Malformed request",
        }
    }


def test_http_exception_with_typed_detail_preserves_type_and_message(
    client: TestClient,
) -> None:
    """Preserve explicit type/message fields from HTTPException detail dictionaries."""

    response = client.get("/http-error-typed")

    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "type": "VALIDATION_ERROR",
            "message": "Validation failed",
        }
    }


def test_http_exception_500_uses_http_error_detail(client: TestClient) -> None:
    """Map 500 HTTPException details into the standard HTTP_ERROR payload."""

    response = client.get("/http-error-500")

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "type": "HTTP_ERROR",
            "message": "Upstream failed",
        }
    }


def test_sqlite_integrity_error_mapping(client: TestClient) -> None:
    """Map sqlite integrity failures to a 409 typed response."""

    response = client.get("/sqlite-integrity")

    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "type": "DATABASE_CONSTRAINT_ERROR",
            "message": "Request data violates database constraints",
        }
    }


def test_sqlite_operational_error_mapping(client: TestClient) -> None:
    """Map sqlite operational failures to a 503 typed response."""

    response = client.get("/sqlite-operational")

    assert response.status_code == 503
    assert response.json() == {
        "detail": {
            "type": "DATABASE_UNAVAILABLE",
            "message": "Database temporarily unavailable",
        }
    }


def test_sqlite_database_error_mapping(client: TestClient) -> None:
    """Map sqlite database failures to a 500 typed response."""

    response = client.get("/sqlite-database")

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "type": "DATABASE_ERROR",
            "message": "Database error",
        }
    }


def test_unhandled_exception_mapping(client: TestClient) -> None:
    """Map uncaught exceptions to internal server error payloads."""

    response = client.get("/unhandled")

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "type": "INTERNAL_SERVER_ERROR",
            "message": "Internal server error",
        }
    }


def test_request_validation_error_mapping(client: TestClient) -> None:
    """Map request validation errors to a standardized typed payload."""

    response = client.post("/validation-error", json={"count": "not-an-int"})

    assert response.status_code == 422
    payload = response.json()
    assert payload["detail"]["type"] == "VALIDATION_ERROR"
    assert payload["detail"]["message"] == "Invalid request payload"
    assert isinstance(payload["detail"]["errors"], list)
    assert payload["detail"]["errors"]


def test_request_validation_error_does_not_echo_the_input(client: TestClient) -> None:
    """A 422 names the field and the problem, never the value the client sent."""

    sent = "x" * 10_000
    response = client.post("/validation-error", json={"count": sent})

    assert response.status_code == 422
    errors = response.json()["detail"]["errors"]
    assert errors
    for error in errors:
        assert "input" not in error
        assert "loc" in error and "type" in error
    assert sent not in response.text


def test_unknown_route_uses_the_error_envelope(client: TestClient) -> None:
    """Errors raised by the router use the envelope too."""

    response = client.get("/no-such-route")

    assert response.status_code == 404
    assert response.json() == {"detail": {"type": "HTTP_ERROR", "message": "Not Found"}}


def test_wrong_method_uses_the_error_envelope_and_keeps_allow(client: TestClient) -> None:
    """A 405 must still say which methods the route accepts."""

    response = client.get("/validation-error")

    assert response.status_code == 405
    assert response.json() == {
        "detail": {"type": "HTTP_ERROR", "message": "Method Not Allowed"}}
    assert response.headers["Allow"] == "POST"


def test_unrouted_requests_are_not_logged_as_warnings(
    client: TestClient, caplog: pytest.LogCaptureFixture,
) -> None:
    """Unrouted requests are not rate limited, so they must not fill the log."""

    with caplog.at_level(logging.INFO, logger="test.error_handlers"):
        client.get("/no-such-route")

    assert not caplog.records


def test_malformed_multipart_uses_the_error_envelope(app: FastAPI, client: TestClient) -> None:
    """Errors raised by the form parser use the envelope too."""

    @app.post("/form")
    async def form_route(name: str = Form()) -> str:
        return name

    response = client.post(
        "/form", content=b"garbage", headers={"Content-Type": "multipart/form-data"})

    assert response.status_code == 400
    assert response.json()["detail"]["type"] == "HTTP_ERROR"
