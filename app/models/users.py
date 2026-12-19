from uuid import UUID

from pydantic import BaseModel

from app.models.onboarding import CEFRLevel


class SetUserCEFRLevelRequest(BaseModel):
    """Payload for `PATCH /users/level`.

    Takes a target level, not a direction, so a retried request changes nothing.

    Attributes:
        guid: The user's GUID.
        cefr_level: The level the learner wants to work at from now on.
    """

    guid: UUID
    cefr_level: CEFRLevel


class SetUserCEFRLevelResponse(BaseModel):
    """Response for `PATCH /users/level`: the level as stored."""

    guid: UUID
    cefr_level: CEFRLevel


class SetUserCEFRLevelInput(BaseModel):
    """Internal DB input for moving a user's working CEFR level."""

    guid: UUID
    cefr_level: CEFRLevel
