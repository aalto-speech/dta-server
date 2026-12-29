"""Slow database work in one request must not hold up the others."""

import asyncio
import threading
from uuid import uuid4

import httpx
import pytest

from app.main import app

GUID = str(uuid4())
WAV = b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 32

# The first database call of each request, and a request that reaches it.
CONSENT_CHECK = "app.validators.auth.get_user_consent"
REQUESTS = [
    pytest.param(CONSENT_CHECK, "POST", "/analytics/comparison",
                 {"data": {"guid": GUID}}, id="comparison"),
    pytest.param(CONSENT_CHECK, "POST", "/feedback",
                 {"data": {"guid": GUID, "reaction_value": "3",
                           "feedback_classification": "overall_experience"}}, id="feedback"),
    pytest.param(CONSENT_CHECK, "POST", "/events",
                 {"json": {"guid": GUID, "asa_session_id": str(uuid4()),
                           "app_version": "2.0.0", "events": [{}]}}, id="events"),
    pytest.param(CONSENT_CHECK, "POST", "/speech/assess",
                 {"data": {"guid": GUID, "task_id": "1"},
                  "files": {"file": ("a.wav", WAV, "audio/wav")}}, id="speech"),
    pytest.param(CONSENT_CHECK, "PATCH", "/users/level",
                 {"data": {"guid": GUID, "cefr_level": "A2"}}, id="level"),
    pytest.param("app.services.onboarding_service.create_user", "POST", "/onboarding",
                 {"data": {"guid": GUID, "consent_accepted": "true",
                           "consent_timestamp": "2026-01-01T00:00:00Z",
                           "finnish_self_assessment": "A1"}}, id="onboarding"),
    pytest.param("app.services.admin_service.auth.validate_delete_access", "DELETE", "/users",
                 {"data": {"guid": GUID}, "headers": {"X-Delete-Key": "k"}}, id="delete"),
    pytest.param("app.services.token_service.issue_user_token", "POST", "/users/token",
                 {"json": {"guid": GUID}}, id="token"),
    pytest.param("app.services.token_service.confirm_user_token", "POST",
                 "/users/token/confirm",
                 {"json": {"guid": GUID}, "headers": {"Authorization": "Bearer t"}},
                 id="token confirm"),
]


@pytest.mark.parametrize("blocking_call, method, path, kwargs", REQUESTS)
def test_ping_answers_while_a_request_waits_on_the_database(
    monkeypatch: pytest.MonkeyPatch, blocking_call: str, method: str, path: str, kwargs: dict,
):
    """/ping answers while the other request is still blocked."""

    blocked, release = threading.Event(), threading.Event()
    released_in_time = []

    def _wait(_arg):
        blocked.set()
        # Times out, rather than hanging, if this is running on the event loop.
        released_in_time.append(release.wait(2))
        raise RuntimeError("only the waiting matters")

    monkeypatch.setattr(blocking_call, _wait)

    async def _run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            slow = asyncio.create_task(client.request(method, path, **kwargs))
            assert await asyncio.to_thread(blocked.wait, 5), "never reached the database call"
            assert (await client.get("/ping")).status_code == 200
            release.set()
            await slow

    asyncio.run(_run())

    assert released_in_time == [True], "the event loop was blocked"
