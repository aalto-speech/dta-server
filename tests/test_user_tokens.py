# pylint: disable=redefined-outer-name

"""The life of a user's token, end to end against a real database."""

import dataclasses
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import SETTINGS
from app.main import app

SHIPPED_KEY = {"X-Delete-Key": "shipped"}
MAINTAINER_KEY = {"X-Delete-Key": "maintainer"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    """Provide a test client for a server with both delete keys set."""

    monkeypatch.setattr("app.validators.auth.SETTINGS", dataclasses.replace(
        SETTINGS, server_delete_key="shipped", maintainer_delete_key="maintainer"))
    with TestClient(app) as test_client:
        yield test_client


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _onboard(client: TestClient) -> tuple[str, str]:
    guid = str(uuid4())
    response = client.post("/onboarding", json={
        "guid": guid,
        "consent_accepted": True,
        "consent_timestamp": "2026-01-02T03:04:05Z",
        "finnish_self_assessment": "A2",
    })
    assert response.status_code == 201
    return guid, response.json()["token"]


def _issue(client: TestClient, guid: str):
    return client.post("/users/token", json={"guid": guid})


def _confirm(client: TestClient, guid: str, headers: dict[str, str]):
    return client.post("/users/token/confirm", json={"guid": guid}, headers=headers)


def _delete(client: TestClient, guid: str, headers: dict[str, str]):
    return client.request("DELETE", "/users", json={"guid": guid}, headers=headers)


def _query(sql: str, *params) -> list:
    with sqlite3.connect(SETTINGS.database) as db:
        return db.execute(sql, params).fetchall()


def _forget_token(guid: str) -> None:
    """Make the user look like one from before v1.7.0."""

    with sqlite3.connect(SETTINGS.database) as db:
        db.execute("DELETE FROM user_tokens WHERE guid = ?", (guid,))


def test_only_the_hash_is_stored(client: TestClient):
    guid, token = _onboard(client)

    (stored,), = _query("SELECT token_hash FROM user_tokens WHERE guid = ?", guid)

    assert len(token) >= 43
    assert token not in stored


def test_a_user_deletes_themselves_with_their_token(client: TestClient):
    guid, token = _onboard(client)
    assert _confirm(client, guid, _bearer(token)).status_code == 204

    assert _delete(client, guid, _bearer(token)).status_code == 204

    assert not _query("SELECT 1 FROM users")
    assert not _query("SELECT 1 FROM user_tokens")
    assert _query("SELECT guid, status FROM user_requests") == [(guid, "completed")]


def test_one_users_token_does_not_delete_another(client: TestClient):
    guid, _ = _onboard(client)
    _, other_token = _onboard(client)

    response = _delete(client, guid, _bearer(other_token))

    assert response.status_code == 403
    assert response.json()["detail"]["type"] == "INVALID_TOKEN"
    assert len(_query("SELECT 1 FROM users")) == 2


def test_the_shipped_key_stops_working_once_the_token_is_confirmed(client: TestClient):
    guid, token = _onboard(client)
    _confirm(client, guid, _bearer(token))

    assert _delete(client, guid, SHIPPED_KEY).status_code == 403
    assert _delete(client, guid, MAINTAINER_KEY).status_code == 204


def test_a_new_user_of_an_older_app_can_still_be_deleted(client: TestClient):
    """The older app ignores the token in the onboarding reply, so it never confirms it."""

    guid, _ = _onboard(client)

    assert _delete(client, guid, SHIPPED_KEY).status_code == 204


def test_an_existing_user_gets_a_token(client: TestClient):
    guid, _ = _onboard(client)
    _forget_token(guid)

    response = _issue(client, guid)

    assert response.status_code == 201
    assert _confirm(client, guid, _bearer(response.json()["token"])).status_code == 204


def test_a_lost_token_is_replaced_until_it_is_confirmed(client: TestClient):
    guid, lost = _onboard(client)

    token = _issue(client, guid).json()["token"]

    assert _confirm(client, guid, _bearer(lost)).status_code == 403
    # Repeated, as when the first reply is lost.
    assert _confirm(client, guid, _bearer(token)).status_code == 204
    assert _confirm(client, guid, _bearer(token)).status_code == 204

    response = _issue(client, guid)
    assert response.status_code == 409
    assert response.json()["detail"]["type"] == "TOKEN_ALREADY_CONFIRMED"
    # The refused request did not touch the confirmed token.
    assert _delete(client, guid, _bearer(token)).status_code == 204


def test_a_retried_deletion_reports_success_and_records_nothing(client: TestClient):
    """The first 204 may be lost. A 403 on the retry would say the data is still here."""

    guid, token = _onboard(client)
    _delete(client, guid, _bearer(token))

    assert _delete(client, guid, _bearer(token)).status_code == 204
    assert len(_query("SELECT 1 FROM user_requests")) == 1


def test_a_user_without_consent_can_still_get_a_token(client: TestClient):
    """Accounts from before v1.6.0 may lack consent, and must still be erasable."""

    guid, _ = _onboard(client)
    with sqlite3.connect(SETTINGS.database) as db:
        db.execute("UPDATE users SET consent_accepted = 0")

    assert _issue(client, guid).status_code == 201


def test_unknown_users_get_no_token(client: TestClient):
    response = _issue(client, str(uuid4()))

    assert response.status_code == 404
    assert response.json()["detail"]["type"] == "USER_NOT_FOUND"
    assert _confirm(client, str(uuid4()), _bearer("t")).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}])
def test_confirming_needs_a_bearer_token(client: TestClient, headers: dict[str, str]):
    guid, _ = _onboard(client)

    response = _confirm(client, guid, headers)

    assert response.status_code == 403
    assert response.json()["detail"]["type"] == "INVALID_TOKEN"
