"""The endpoints take JSON, and still accept the forms sent by apps from before v1.6.0."""
# pylint: disable=redefined-outer-name

import logging
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app

GUID = str(uuid4())
DELETE_HEADERS = {"X-Delete-Key": "key"}

ONBOARDING = {
    "guid": GUID,
    "consent_accepted": True,
    "consent_timestamp": "2026-01-02T03:04:05Z",
    "finnish_self_assessment": "A2",
}

# method, path, the service the endpoint calls, JSON body, the same body as a form
ENDPOINTS = [
    ("POST", "/onboarding", "create_onboarding_user",
     {**ONBOARDING, "app_version": None, "moved_to_finland": 2020,
      "native_languages": ["Finnish", "English"], "other_languages": [],
      "background_form_completed": False},
     {**ONBOARDING, "consent_accepted": "true", "app_version": "", "moved_to_finland": "2020",
      "native_languages": ["Finnish", "English"], "other_languages": "",
      "background_form_completed": "false"}),
    ("POST", "/feedback", "record_feedback",
     {"guid": GUID, "assessment_id": 3, "reaction_value": 5,
      "feedback_classification": "result_accuracy", "comment": "Hyvä!"},
     {"guid": GUID, "assessment_id": "3", "reaction_value": "5",
      "feedback_classification": "result_accuracy", "comment": "Hyvä!"}),
    ("POST", "/feedback", "record_feedback",
     {"guid": GUID, "assessment_id": None, "reaction_value": 5,
      "feedback_classification": "comparison_ui", "comment": None},
     {"guid": GUID, "assessment_id": "", "reaction_value": "5",
      "feedback_classification": "comparison_ui", "comment": ""}),
    ("POST", "/analytics/comparison", "get_comparison",
     {"guid": GUID, "days": 30}, {"guid": GUID, "days": "30"}),
    ("POST", "/analytics/comparison", "get_comparison",
     {"guid": GUID, "days": None}, {"guid": GUID, "days": ""}),
    ("PATCH", "/users/level", "update_user_cefr_level",
     {"guid": GUID, "cefr_level": "B1"}, {"guid": GUID, "cefr_level": "B1"}),
    ("DELETE", "/users", "delete_user", {"guid": GUID}, {"guid": GUID}),
]


@pytest.fixture
def client():
    """Provide a FastAPI test client."""

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def received(monkeypatch: pytest.MonkeyPatch) -> list:
    """Replace the services, and collect the request models the endpoints pass to them."""

    from fastapi.responses import Response

    models: list = []

    def _service(data) -> Response:
        models.append(data)
        return Response(status_code=204)

    for service in {endpoint[2] for endpoint in ENDPOINTS}:
        monkeypatch.setattr(f"app.main.{service}", _service)
    return models


@pytest.mark.parametrize("method,path,_service,json_body,form", ENDPOINTS)
def test_json_and_both_form_encodings_are_equivalent(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    client: TestClient, received: list, method, path, _service, json_body, form,
):
    """An old app's form and a new app's JSON must reach the service as the same model."""

    responses = [
        client.request(method, path, json=json_body, headers=DELETE_HEADERS),
        client.request(method, path, data=form, headers=DELETE_HEADERS),
        # An extra file part makes httpx send multipart, as Unity does.
        client.request(method, path, data=form, headers=DELETE_HEADERS,
                       files={"ignored": ("x.txt", b"x")}),
    ]

    assert [response.status_code for response in responses] == [204] * 3
    from_json, from_urlencoded, from_multipart = received
    assert from_json == from_urlencoded == from_multipart


@pytest.mark.parametrize("method,path", sorted({endpoint[:2] for endpoint in ENDPOINTS}))
def test_json_and_form_validation_errors_are_the_same(client: TestClient, method, path):
    """The error format is part of the contract, whichever format the client sends."""

    by_json = client.request(method, path, json={"guid": "x"}, headers=DELETE_HEADERS)
    by_form = client.request(method, path, data={"guid": "x"}, headers=DELETE_HEADERS)

    assert by_json.status_code == by_form.status_code == 422
    assert by_json.json() == by_form.json()
    assert ["body", "guid"] in [error["loc"] for error in by_json.json()["detail"]["errors"]]


@pytest.mark.parametrize("method,path", sorted({endpoint[:2] for endpoint in ENDPOINTS}))
def test_openapi_documents_json_only(method, path):
    """Generated clients must not be steered to the deprecated form encoding."""

    operation = app.openapi()["paths"][path][method.lower()]

    assert list(operation["requestBody"]["content"]) == ["application/json"]


def test_speech_assess_still_takes_multipart():
    operation = app.openapi()["paths"]["/speech/assess"]["post"]

    assert list(operation["requestBody"]["content"]) == ["multipart/form-data"]


@pytest.mark.parametrize("body", [
    {"json": {**ONBOARDING, "native_languages": "Finnish\nEnglish"}},
    {"data": {**ONBOARDING, "native_languages": "Finnish\nEnglish"}},
])
def test_newline_separated_languages_are_split(client: TestClient, received: list, body):
    """Documented in FRONTEND.md, but form values used to be stored as one language."""

    assert client.post("/onboarding", **body).status_code == 204
    assert received[0].native_languages == ["Finnish", "English"]


def test_empty_strings_in_json_are_null(client: TestClient, received: list):
    """Stored the same as an empty form field, so the data does not depend on the format."""

    client.post("/onboarding", json={**ONBOARDING, "app_version": "", "gender": ""})
    client.post("/feedback", json={
        "guid": GUID, "reaction_value": 1, "feedback_classification": "comparison_ui",
        "comment": ""})

    assert received[0].app_version is None
    assert received[0].gender is None
    assert received[1].comment is None


def test_the_last_value_of_a_repeated_scalar_field_wins(client: TestClient, received: list):
    client.patch("/users/level", data={"guid": GUID, "cefr_level": ["A1", "B1"]})

    assert received[0].cefr_level == "B1"


def test_a_file_in_place_of_a_text_field_is_rejected(client: TestClient):
    response = client.post("/feedback", data={
        "guid": GUID, "reaction_value": "1", "feedback_classification": "comparison_ui",
    }, files={"comment": ("comment.txt", b"text")})

    assert response.status_code == 422


@pytest.mark.parametrize("content_type,content,status", [
    ("application/json", b"{", 422),
    ("application/json", b"[]", 422),
    ("text/plain", b"{}", 422),
    ("multipart/form-data", b"garbage", 400),
])
def test_malformed_bodies_use_the_error_envelope(client: TestClient, content_type, content, status):
    response = client.post(
        "/feedback", content=content, headers={"Content-Type": content_type})

    assert response.status_code == status
    assert {"type", "message"} <= response.json()["detail"].keys()


def test_only_form_requests_are_logged_as_deprecated(
    client: TestClient, received: list, monkeypatch: pytest.MonkeyPatch,
):  # pylint: disable=unused-argument
    """The log shows when the last old apps are gone."""

    logged = []
    monkeypatch.setattr(logging.getLogger("app.utils.form_request"), "info",
                        lambda message, *args: logged.append(message % args))
    body = {"guid": GUID, "cefr_level": "A2"}

    client.patch("/users/level", json=body)
    assert not logged

    client.patch("/users/level", data=body)
    assert logged == ["Deprecated form body: PATCH /users/level"]
