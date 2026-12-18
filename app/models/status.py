from pydantic import BaseModel

from app.config import AppEnv


class PingResponse(BaseModel):
    """Response for `GET /ping`."""

    message: str


class StatusResponse(BaseModel):
    """Response for `GET /status`.

    Attributes:
        version: The release, for client feature detection. "0.0.0-dev" outside CI builds.
    """

    status: str
    env: AppEnv
    version: str
    uptime_seconds: float
