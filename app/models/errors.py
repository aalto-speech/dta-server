"""Response envelope models, published in the OpenAPI schema.

Clients branch on these shapes; see docs/FRONTEND.md.
"""
from typing import Any

from pydantic import BaseModel, Field

from app.error_handlers import ErrorType


class ErrorDetail(BaseModel):
    """The `detail` object every error response carries."""

    type: ErrorType
    message: str

    # Some errors add keys, such as `reason` or `max_size_bytes`; see docs/FRONTEND.md.
    model_config = {"extra": "allow"}


class ErrorEnvelope(BaseModel):
    """Error response body for every status except 422."""

    detail: ErrorDetail


class ValidationErrorDetail(ErrorDetail):
    """422 detail: the same object, plus field-level issues."""

    errors: list[dict[str, Any]] = Field(
        description="FastAPI/pydantic issues; each has type, loc, msg.")


class ValidationErrorEnvelope(BaseModel):
    """Error response body for 422 VALIDATION_ERROR."""

    detail: ValidationErrorDetail
