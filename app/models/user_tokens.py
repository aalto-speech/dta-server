from dataclasses import dataclass
from typing import Annotated, Self
from uuid import UUID

from fastapi import Body, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

# auto_error is off so that a missing token gets the app's own 403.
BEARER = HTTPBearer(
    auto_error=False, scheme_name="UserToken", description="The user's own token.")


def bearer_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)],
) -> str | None:
    """Return the token from `Authorization: Bearer <token>`, or None without one."""

    return credentials.credentials if credentials else None


class UserTokenResponse(BaseModel):
    """A newly issued token. This is the only time the server can show it.

    Attributes:
        token: The token, which the client stores and then confirms.
    """

    token: str


class IssueUserTokenRequest(BaseModel):
    """Payload for `POST /users/token`."""

    guid: UUID


class ConfirmUserTokenRequest(BaseModel):
    """Payload for `POST /users/token/confirm`.

    Attributes:
        guid: The user's GUID.
        token: The token from the Authorization header, or None without one.
    """

    guid: UUID
    token: str | None

    @classmethod
    def from_request(
        cls,
        token: Annotated[str | None, Depends(bearer_token)],
        guid: Annotated[UUID, Body(embed=True)],
    ) -> Self:
        """Build the model from the JSON body and the Authorization header."""

        return cls(guid=guid, token=token)


class UserTokenInput(BaseModel):
    """Internal DB input naming a user and the hash of one of their tokens."""

    guid: UUID
    token_hash: str


@dataclass(frozen=True)
class StoredUserToken:
    """A user's token as stored.

    Attributes:
        token_hash: Hex SHA-256 of the token.
        confirmed: Whether the client has proved it holds the token.
    """

    token_hash: str
    confirmed: bool
