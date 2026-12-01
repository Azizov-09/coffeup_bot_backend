from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class BodyLimitMiddleware:
    """Bound raw multipart and JSON input before FastAPI buffers or parses it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = 9 * 1024 * 1024 if scope["method"] in {"POST", "PUT", "PATCH"} else 262144
        headers = dict(scope.get("headers", []))
        try:
            length = int(headers.get(b"content-length", b"0"))
        except ValueError:
            length = limit+1
        if length > limit:
            return await JSONResponse({"code": "UPLOAD_TOO_LARGE", "message": "So‘rov hajmi chegaradan katta", "details": {}}, status_code=413)(scope, receive, send)
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "Request body is too large")
            return message

        return await self.app(scope, bounded_receive, send)
