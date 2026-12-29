from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from fastapi import Body, Depends, Header
from pydantic import BaseModel

from app.models.user_tokens import bearer_token


class RequestType(StrEnum):
    """Row types in `user_requests`.

    `EXPORT` is no longer created, but historical rows may hold it.
    """

    DELETE = "delete"
    EXPORT = "export"


class RequestStatus(StrEnum):
    """Processing state of a `user_requests` row.

    The app writes only PENDING (a failed deletion) and COMPLETED. Historical rows may hold
    the others.
    """

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    COMPLETED = "completed"


class DeleteUserRequest(BaseModel):
    """Delete-user request payload, authorised by the user's token or by a delete key.

    Attributes:
        guid: The user's GUID.
        token: The user's own token. When present, the delete key is ignored.
        delete_key: MAINTAINER_DELETE_KEY, or SERVER_DELETE_KEY from older apps.
    """

    guid: UUID
    token: str | None = None
    delete_key: str | None = None

    @classmethod
    def from_request(
        cls,
        token: Annotated[str | None, Depends(bearer_token)],
        guid: Annotated[UUID, Body(embed=True)],
        x_delete_key: Annotated[str | None, Header(alias="X-Delete-Key")] = None,
    ) -> Self:
        """Build the model from the JSON body and the headers."""

        return cls(guid=guid, token=token, delete_key=x_delete_key)


class CreateUserRequestInput(BaseModel):
    """Internal DB input for creating a user request row.

    Attributes:
        guid: The subject of the request, who may no longer exist as a user.
        type: What was asked for.
        status: Where the request stands.
        admin_notes: Free text, such as how many recordings a deletion removed.
    """

    guid: UUID
    type: RequestType
    status: RequestStatus = RequestStatus.PENDING
    admin_notes: str | None = None


class DeleteUserDataInput(BaseModel):
    """Internal DB input for deleting all data for a user."""

    guid: UUID


class GetUserConsentInput(BaseModel):
    """Internal DB input for checking user consent state."""

    guid: UUID
