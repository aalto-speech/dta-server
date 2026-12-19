from fastapi import Request
from starlette.types import Message


def replace_body(request: Request, body: bytes, content_type: str | None = None) -> Request:
    """Return a copy of the request that delivers `body`.

    Args:
        request: The original request, whose body has already been read.
        body: The body to deliver instead.
        content_type: The new Content-Type, or None to leave the headers unchanged.

    Returns:
        Request: The request to pass on to FastAPI.
    """

    delivered = False

    async def receive() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        # Later messages, such as a disconnect, come from the server.
        return await request.receive()

    scope = request.scope
    if content_type is not None:
        headers = [(name, value) for name, value in scope["headers"]
                   if name.lower() not in {b"content-type", b"content-length"}]
        headers += [(b"content-type", content_type.encode()),
                    (b"content-length", str(len(body)).encode())]
        scope = {**scope, "headers": headers}

    return Request(scope, receive)
