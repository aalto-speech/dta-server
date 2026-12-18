import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from app.utils.logger import get_logger
from app.utils.request_body import replace_body

logger = get_logger(__name__)

_FORM_CONTENT_TYPES = {"multipart/form-data", "application/x-www-form-urlencoded"}

# Form fields that may be repeated, once per value. For any other field the last value wins.
_REPEATABLE_FIELDS = {"native_languages", "other_languages"}


def form_to_dict(form: FormData) -> dict[str, object]:
    """Convert form fields to the equivalent JSON object.

    Empty fields are left out, since a form has no other way to send null. Values stay
    strings: the request models convert them.
    """

    data: dict[str, object] = {}
    for name in form:
        # No field takes a file, so a file becomes an object for validation to reject.
        values = [value if isinstance(value, str) else {} for value in form.getlist(name)]
        if name in _REPEATABLE_FIELDS and len(values) > 1:
            data[name] = values
        elif values[-1] != "":
            data[name] = values[-1]

    return data


async def form_to_json_request(request: Request) -> Request:
    """Return the request with its form body converted to JSON, or unchanged if not a form.

    Raises:
        HTTPException: 400 for a form that cannot be parsed.
    """

    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type not in _FORM_CONTENT_TYPES:
        return request

    try:
        async with request.form() as form:
            data = form_to_dict(form)
    except ClientDisconnect as err:
        # As FastAPI does, so a dropped connection is not logged as a server error.
        raise HTTPException(
            status_code=400, detail="There was an error parsing the body") from err

    # Shows when the last form clients are gone, so that this module can be removed.
    logger.info("Deprecated form body: %s %s", request.method, request.url.path)

    return replace_body(request, json.dumps(data).encode(), content_type="application/json")


class FormCompatRoute(APIRoute):
    """JSON route that also accepts form bodies, which apps sent before v1.6.0.

    The endpoints and the OpenAPI schema know only about JSON. To drop form support, use the
    default route class instead and delete this module.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def form_aware_handler(request: Request) -> Response:
            return await handler(await form_to_json_request(request))

        return form_aware_handler
