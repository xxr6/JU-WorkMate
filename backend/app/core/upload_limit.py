from starlette.exceptions import HTTPException


class UploadLimit:
    """Bound the complete multipart body, including chunked requests before spooling."""

    def __init__(self, app, max_bytes):
        self.app, self.max_bytes = app, max_bytes + 256 * 1024

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not any(
            key.lower() == b"content-type" and b"multipart/form-data" in value.lower()
            for key, value in scope.get("headers", [])
        ):
            return await self.app(scope, receive, send)
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise HTTPException(413, "Upload too large")
            return message

        await self.app(scope, bounded_receive, send)
