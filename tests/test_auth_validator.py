import dataclasses
from uuid import uuid4

import pytest

from app.config import SETTINGS
from app.error_handlers import AppError, ErrorType
from app.models.user_requests import DeleteUserRequest
from app.models.user_tokens import StoredUserToken
from app.utils.tokens import hash_token
from app.validators.auth import validate_delete_access, validate_user_access


DELETE_KEY = "test-delete-key"
MAINTAINER_KEY = "test-maintainer-key"
TOKEN = "test-token"
UNCONFIRMED = StoredUserToken(token_hash=hash_token(TOKEN), confirmed=False)
CONFIRMED = StoredUserToken(token_hash=hash_token(TOKEN), confirmed=True)


def _set_delete_keys(monkeypatch: pytest.MonkeyPatch, shipped: str, maintainer: str) -> None:
    monkeypatch.setattr("app.validators.auth.SETTINGS", dataclasses.replace(
        SETTINGS, server_delete_key=shipped, maintainer_delete_key=maintainer))


def _request(**credentials) -> DeleteUserRequest:
    return DeleteUserRequest(guid=uuid4(), **credentials)


@pytest.mark.parametrize("delete_key", [
    None, "", "anything", f"{MAINTAINER_KEY}-invalid",
    # compare_digest raises TypeError on non-ASCII str
    "kéy",
])
@pytest.mark.parametrize("configured", [("", ""), (DELETE_KEY, MAINTAINER_KEY)])
def test_validate_delete_access_rejects_invalid_keys(
    monkeypatch: pytest.MonkeyPatch, configured: tuple[str, str], delete_key: str | None,
) -> None:
    """A wrong key is a typed 403. With no keys configured, not even an empty one passes."""

    _set_delete_keys(monkeypatch, *configured)

    with pytest.raises(AppError) as err:
        validate_delete_access(_request(delete_key=delete_key))

    assert err.value.status_code == 403
    assert err.value.error_type == ErrorType.INVALID_API_KEY
    assert err.value.message == "Invalid API key"


@pytest.mark.parametrize("stored", [None, UNCONFIRMED, CONFIRMED])
def test_maintainer_key_deletes_any_user(
    monkeypatch: pytest.MonkeyPatch, stored: StoredUserToken | None,
) -> None:
    _set_delete_keys(monkeypatch, DELETE_KEY, MAINTAINER_KEY)
    monkeypatch.setattr("app.validators.auth.get_user_token", lambda _: stored)

    validate_delete_access(_request(delete_key=MAINTAINER_KEY))


@pytest.mark.parametrize("stored", [None, UNCONFIRMED])
def test_shipped_key_still_deletes_users_of_older_apps(
    monkeypatch: pytest.MonkeyPatch, stored: StoredUserToken | None,
) -> None:
    """An older app ignores the token from onboarding, so an unconfirmed one must not count."""

    _set_delete_keys(monkeypatch, DELETE_KEY, "")
    monkeypatch.setattr("app.validators.auth.get_user_token", lambda _: stored)

    validate_delete_access(_request(delete_key=DELETE_KEY))


def test_shipped_key_does_not_delete_a_user_with_a_confirmed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The point of tokens: the key extracted from an app opens nobody else's account."""

    _set_delete_keys(monkeypatch, DELETE_KEY, MAINTAINER_KEY)
    monkeypatch.setattr("app.validators.auth.get_user_token", lambda _: CONFIRMED)

    with pytest.raises(AppError) as err:
        validate_delete_access(_request(delete_key=DELETE_KEY))

    assert err.value.error_type == ErrorType.INVALID_API_KEY


@pytest.mark.parametrize("stored", [UNCONFIRMED, CONFIRMED])
def test_own_token_authorises_deletion(
    monkeypatch: pytest.MonkeyPatch, stored: StoredUserToken,
) -> None:
    monkeypatch.setattr("app.validators.auth.get_user_token", lambda _: stored)

    validate_delete_access(_request(token=TOKEN))


@pytest.mark.parametrize("stored", [None, CONFIRMED])
def test_wrong_token_is_rejected_even_with_a_valid_key(
    monkeypatch: pytest.MonkeyPatch, stored: StoredUserToken | None,
) -> None:
    _set_delete_keys(monkeypatch, DELETE_KEY, MAINTAINER_KEY)
    monkeypatch.setattr("app.validators.auth.get_user_token", lambda _: stored)

    with pytest.raises(AppError) as err:
        validate_delete_access(_request(token="wrong", delete_key=MAINTAINER_KEY))

    assert err.value.status_code == 403
    assert err.value.error_type == ErrorType.INVALID_TOKEN


def test_validate_user_access_rejects_unknown_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """User access should fail with USER_NOT_FOUND when the user does not exist."""

    monkeypatch.setattr("app.validators.auth.get_user_consent", lambda _: False)

    with pytest.raises(AppError) as err:
        validate_user_access(uuid4())

    assert err.value.status_code == 404
    assert err.value.error_type == ErrorType.USER_NOT_FOUND
    assert err.value.message == "User not found"


def test_validate_user_access_hides_missing_consent_behind_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A registered user without consent gets the same 404 as an unknown guid."""

    monkeypatch.setattr("app.validators.auth.get_user_consent", lambda _: False)

    with pytest.raises(AppError) as err:
        validate_user_access(uuid4())

    assert err.value.status_code == 404
    assert err.value.error_type == ErrorType.USER_NOT_FOUND


def test_validate_user_access_accepts_existing_user_with_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User access should pass when the user exists and has consented."""

    captured = {"consent_guid": None}

    def _fake_get_user_consent(payload):
        captured["consent_guid"] = payload.guid
        return True

    guid = uuid4()
    monkeypatch.setattr(
        "app.validators.auth.get_user_consent", _fake_get_user_consent)

    validate_user_access(guid)

    assert captured["consent_guid"] == guid
