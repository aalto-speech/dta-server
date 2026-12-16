from typing import Annotated, Self
from uuid import UUID

from fastapi import Form
from pydantic import BaseModel

from app.models.onboarding import CEFRLevel


class SetUserCEFRLevelRequest(BaseModel):
    """Form payload for `PATCH /users/level`.

    Attributes:
        guid: The user's GUID.
        cefr_level: The level the learner wants to work at from now on.
    """

    guid: UUID
    cefr_level: CEFRLevel

    @classmethod
    def as_form(
        cls,
        guid: Annotated[UUID, Form()],
        cefr_level: Annotated[CEFRLevel, Form()],
    ) -> Self:
        """Build the model from form fields.

        Takes a target level, not a direction, so a retried request changes nothing.
        """

        return cls(guid=guid, cefr_level=cefr_level)


class SetUserCEFRLevelResponse(BaseModel):
    """Response for `PATCH /users/level`: the level as stored."""

    guid: UUID
    cefr_level: CEFRLevel


class SetUserCEFRLevelInput(BaseModel):
    """Internal DB input for moving a user's working CEFR level."""

    guid: UUID
    cefr_level: CEFRLevel
