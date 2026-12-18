# pylint: disable=redefined-outer-name

import sqlite3
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app, onboarding
from app.models.onboarding import (
    APP_VERSION_MAX_LENGTH,
    LANGUAGE_MAX_LENGTH,
    LANGUAGES_MAX_COUNT,
    OnboardingRequest,
)


@pytest.fixture
def client():
    """Provide a FastAPI test client."""

    with TestClient(app) as test_client:
        yield test_client


def _valid_onboarding_form_data(**overrides):
    data = {
        "app_version": "1.0.0",
        "age_group": "age_29_39",
        "finnish_learning_duration": "months_6_9",
        "finnish_self_assessment": "B1",
        "gender": "woman",
        "moved_to_finland": 2012,
        "native_languages": ["Vietnamese"],
        "other_languages": ["English"],
        "background_form_completed": "true",
        "background_form_timestamp": datetime(2026, 1, 2, 3, 4, 5).isoformat(),
        "consent_accepted": "true",
        "consent_timestamp": datetime(2026, 1, 2, 3, 4, 5).isoformat(),
        "guid": str(uuid4()),
    }
    data.update(overrides)
    return data


def test_onboarding_handler_accepts_valid_native_languages(client: TestClient):
    """Test /onboarding accepts valid native_languages as a list."""

    response = client.post(
        "/onboarding",
        data=_valid_onboarding_form_data(
            native_languages="Vietnamese\nFinnish\nEnglish"),
    )

    assert response.status_code == 201


def test_onboarding_handler_calls_create_user(monkeypatch: pytest.MonkeyPatch):
    """Test handler success path calls create_user and returns 201."""

    called = {}
    logged = []

    def _fake_create_user(data):
        called["guid"] = str(data.guid)
        called["moved_to_finland"] = data.moved_to_finland

    monkeypatch.setattr(
        "app.services.onboarding_service.create_user", _fake_create_user)
    monkeypatch.setattr(
        "app.services.onboarding_service.logger.info",
        lambda message, *args: logged.append((message, args)),
    )
    data = _valid_onboarding_form_data()
    request_model = OnboardingRequest(
        app_version=data["app_version"],
        age_group=data["age_group"],
        finnish_learning_duration=data["finnish_learning_duration"],
        finnish_self_assessment=data["finnish_self_assessment"],
        gender=data["gender"],
        moved_to_finland=data["moved_to_finland"],
        native_languages=data["native_languages"],
        other_languages=data["other_languages"],
        background_form_completed=True,
        background_form_timestamp=data["background_form_timestamp"],
        consent_accepted=True,
        consent_timestamp=data["consent_timestamp"],
        guid=data["guid"],
    )

    response = onboarding(request_model)

    assert response.status_code == 201
    assert called == {
        "guid": data["guid"],
        "moved_to_finland": "before_2015",
    }
    assert logged == [
        ("Created onboarding user %s", (UUID(data["guid"]),)),
    ]


def test_onboarding_endpoint_rejects_invalid_guid(client: TestClient):
    """Test /onboarding returns 422 for invalid guid."""

    response = client.post(
        "/onboarding",
        data=_valid_onboarding_form_data(guid="not-a-guid"),
    )

    assert response.status_code == 422


def test_onboarding_endpoint_rejects_missing_required_tier_fields(client: TestClient):
    """Test /onboarding returns 422 only when a REQUIRED-tier field is missing."""

    for required in ("guid", "consent_accepted", "consent_timestamp",
                     "finnish_self_assessment"):
        data = _valid_onboarding_form_data()
        data.pop(required)

        response = client.post("/onboarding", data=data)

        assert response.status_code == 422, required


def test_onboarding_endpoint_accepts_missing_metadata_fields(client: TestClient):
    """Test dropped research-metadata questions never block account creation.

    The background form changes over the life of the study (moved_to_finland and
    finnish_learning_duration were dropped in 2026-08); a missing or empty metadata
    field must store null, not 422.
    """

    data = _valid_onboarding_form_data()
    for metadata in ("age_group", "gender", "moved_to_finland",
                     "finnish_learning_duration", "native_languages",
                     "other_languages", "background_form_completed",
                     "background_form_timestamp"):
        data.pop(metadata, None)

    response = client.post("/onboarding", data=data)

    assert response.status_code == 201


def test_onboarding_endpoint_treats_empty_metadata_as_null(client: TestClient):
    """Test empty form values (field sent, no answer) are accepted as null."""

    data = _valid_onboarding_form_data()
    data.update(age_group="", gender="", moved_to_finland="",
                finnish_learning_duration="", native_languages="",
                other_languages="")

    response = client.post("/onboarding", data=data)

    assert response.status_code == 201


def test_onboarding_endpoint_ignores_unknown_fields(client: TestClient):
    """Test a newer app sending an undeployed question is a no-op, not a 422."""

    data = _valid_onboarding_form_data()
    data["a_question_from_the_future"] = "some answer"

    response = client.post("/onboarding", data=data)

    assert response.status_code == 201


def test_onboarding_endpoint_accepts_moved_to_finland_under_2015(client: TestClient):
    """Test /onboarding accepts moved_to_finland as a year before 2015."""

    response = client.post(
        "/onboarding",
        data=_valid_onboarding_form_data(moved_to_finland=2010),
    )

    assert response.status_code == 201


def test_onboarding_endpoint_accepts_before_2015_string(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Accept literal 'before_2015' for moved_to_finland and pass through unchanged."""

    captured = {}

    def _fake_create_user(data):
        captured["moved_to_finland"] = data.moved_to_finland

    monkeypatch.setattr(
        "app.services.onboarding_service.create_user", _fake_create_user
    )

    response = client.post(
        "/onboarding", data=_valid_onboarding_form_data(moved_to_finland="before_2015")
    )

    assert response.status_code == 201
    assert captured["moved_to_finland"] == "before_2015"


def test_onboarding_endpoint_accepts_string_year(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Accept numeric year provided as a string and normalize to int."""

    captured = {}

    def _fake_create_user(data):
        captured["moved_to_finland"] = data.moved_to_finland

    monkeypatch.setattr(
        "app.services.onboarding_service.create_user", _fake_create_user
    )

    response = client.post(
        "/onboarding", data=_valid_onboarding_form_data(moved_to_finland="2016")
    )

    assert response.status_code == 201
    assert captured["moved_to_finland"] == 2016


@pytest.mark.parametrize("value", [
    "not-a-year",
    9999,           # past the max year
    "9" * 20,
    "9" * 5000,     # past int()'s digit limit
])
def test_onboarding_endpoint_rejects_invalid_moved_to_finland(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, value: str | int,
):
    """An invalid moved_to_finland is a 422 from the request model, not a 500."""

    calls = []
    monkeypatch.setattr(
        "app.services.onboarding_service.create_user", calls.append)

    response = client.post(
        "/onboarding", data=_valid_onboarding_form_data(moved_to_finland=value))

    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["loc"] == ["body", "moved_to_finland"]
    assert not calls


def test_onboarding_endpoint_other_languages_string_conversion(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Ensure other_languages string is converted into a list when creating the user.

    Use direct invocation of the route handler with an `OnboardingRequest` instance
    so the pydantic field validator runs on normal model construction.
    """

    captured = {}

    def _fake_create_user(data):
        captured["other_languages"] = data.other_languages

    monkeypatch.setattr(
        "app.services.onboarding_service.create_user", _fake_create_user
    )

    data = _valid_onboarding_form_data(other_languages="English\nSwedish")
    request_model = OnboardingRequest(
        app_version=data["app_version"],
        age_group=data["age_group"],
        finnish_learning_duration=data["finnish_learning_duration"],
        finnish_self_assessment=data["finnish_self_assessment"],
        gender=data["gender"],
        moved_to_finland=data["moved_to_finland"],
        native_languages=data["native_languages"],
        other_languages=data["other_languages"],
        background_form_completed=True,
        background_form_timestamp=data["background_form_timestamp"],
        consent_accepted=True,
        consent_timestamp=data["consent_timestamp"],
        guid=data["guid"],
    )

    response = onboarding(request_model)

    assert response.status_code == 201
    assert captured["other_languages"] == ["English", "Swedish"]


def test_duplicate_guid_gets_its_own_error_type(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """409 on /onboarding means the guid is taken, and says so in detail.type.

    The client mints a fresh guid and retries up to three times on 409, so the advice has
    to be actionable: a generic DATABASE_CONSTRAINT_ERROR would send it round three times
    for causes regenerating cannot fix.
    """

    def _collide(_data):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: users.guid")

    monkeypatch.setattr("app.services.onboarding_service.create_user", _collide)

    response = client.post("/onboarding", data=_valid_onboarding_form_data())

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "type": "GUID_ALREADY_REGISTERED",
        "message": "This guid is already registered.",
    }


def _rows_for(guid: str) -> list:
    from app.config import SETTINGS

    with sqlite3.connect(SETTINGS.database) as conn:
        return conn.execute("SELECT guid FROM users WHERE guid = ?", (guid,)).fetchall()


@pytest.mark.parametrize("value", ["false", "0", "no"])
def test_onboarding_refuses_declined_consent_and_stores_nothing(
    client: TestClient, value: str,
):
    """Without consent there is no lawful basis to keep the demographic answers."""

    data = _valid_onboarding_form_data(consent_accepted=value)

    response = client.post("/onboarding", data=data)

    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["loc"] == ["body", "consent_accepted"]
    assert _rows_for(data["guid"]) == []


@pytest.mark.parametrize("timestamp", [
    "9999-12-31T23:59:59",           # far future
    "2099-01-01T00:00:00Z",
    "1970-01-01T00:00:00Z",          # reset device clock
    "2024-12-31T23:59:59Z",          # before the app existed
])
def test_onboarding_refuses_impossible_consent_timestamps(
    client: TestClient, timestamp: str,
):
    data = _valid_onboarding_form_data(consent_timestamp=timestamp)

    response = client.post("/onboarding", data=data)

    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["loc"] == ["body", "consent_timestamp"]
    assert _rows_for(data["guid"]) == []


def test_onboarding_accepts_a_naive_local_time_ahead_of_utc(client: TestClient):
    """A naive timestamp from a UTC+14 device looks 14 hours ahead but is accepted."""

    from datetime import timedelta, timezone

    ahead = (datetime.now(timezone.utc) + timedelta(hours=14)).replace(tzinfo=None)

    response = client.post(
        "/onboarding",
        data=_valid_onboarding_form_data(consent_timestamp=ahead.isoformat()),
    )

    assert response.status_code == 201


@pytest.mark.parametrize("field, value", [
    ("app_version", "1" * (APP_VERSION_MAX_LENGTH + 1)),
    ("native_languages", "x" * (LANGUAGE_MAX_LENGTH + 1)),
    ("other_languages", "x" * (LANGUAGE_MAX_LENGTH + 1)),
    # Repeated form fields.
    ("other_languages", ["Finnish"] * (LANGUAGES_MAX_COUNT + 1)),
    # Form values arrive as a list, so this is one over-long entry, not split.
    ("native_languages", "Finnish\n" * LANGUAGE_MAX_LENGTH),
])
def test_onboarding_refuses_oversized_free_text_and_stores_nothing(
    client: TestClient, field: str, value: str | list[str],
):
    """Free-text metadata is bounded, so one request cannot store megabytes in a row."""

    data = _valid_onboarding_form_data(**{field: value})

    response = client.post("/onboarding", data=data)

    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["loc"] == ["body", field]
    assert _rows_for(data["guid"]) == []


def test_onboarding_accepts_free_text_at_the_limits(client: TestClient):
    """Values exactly at each limit are accepted; padding whitespace does not count."""

    sentence = "English and a little Swedish ".ljust(LANGUAGE_MAX_LENGTH, "!")
    data = _valid_onboarding_form_data(
        app_version="2.1.0+build.7".ljust(APP_VERSION_MAX_LENGTH, "0"),
        native_languages=[f"  {sentence}  "],
        other_languages="\n".join(["Swedish"] * LANGUAGES_MAX_COUNT),
    )

    response = client.post("/onboarding", data=data)

    assert response.status_code == 201
    assert _rows_for(data["guid"]) == [(data["guid"],)]


def test_onboarding_model_bounds_languages_after_splitting_a_string():
    """A newline-separated string is split before the count limit is applied."""

    data = _valid_onboarding_form_data(
        native_languages="\n".join(["Finnish"] * (LANGUAGES_MAX_COUNT + 1)))

    with pytest.raises(ValueError, match="at most"):
        OnboardingRequest(**data)

    data["native_languages"] = "\n".join(["Finnish"] * LANGUAGES_MAX_COUNT)
    assert OnboardingRequest(**data).native_languages == ["Finnish"] * LANGUAGES_MAX_COUNT


def test_learning_duration_is_deprecated_but_still_stored(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
):
    """Older app versions still send it, so marking it deprecated must not drop the value."""

    captured = {}
    monkeypatch.setattr(
        "app.services.onboarding_service.create_user",
        lambda data: captured.update(duration=data.finnish_learning_duration),
    )

    response = client.post("/onboarding", data=_valid_onboarding_form_data())

    assert response.status_code == 201
    assert captured["duration"] == "months_6_9"

    schema = client.get("/openapi.json").json()["components"]["schemas"]["OnboardingRequest"]
    assert schema["properties"]["finnish_learning_duration"]["deprecated"] is True
