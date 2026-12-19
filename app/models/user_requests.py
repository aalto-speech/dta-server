from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from fastapi import Body, Header
from pydantic import BaseModel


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
    """Maintainer delete-user request payload.

    Attributes:
        delete_key: The server's SERVER_DELETE_KEY.
        guid: The user's GUID.
    """

    delete_key: str
    guid: UUID

    @classmethod
    def from_request(
        cls,
        x_delete_key: Annotated[str, Header(alias="X-Delete-Key")],
        guid: Annotated[UUID, Body(embed=True)],
    ) -> Self:
        """Build the model from the JSON body and a header."""

        return cls(guid=guid, delete_key=x_delete_key)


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
