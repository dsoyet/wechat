from collections import deque
from contextlib import asynccontextmanager
from hashlib import sha256
from hmac import compare_digest
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .config import secret
from .store import Conflict

BODY_LIMIT = 65536


class Notification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str | None = Field(None, max_length=96)
    level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    title: str = Field("", max_length=200)
    message: str = Field(min_length=1, max_length=16000)
    idempotency_key: str | None = Field(None, min_length=1, max_length=128)


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            chunk = event.get("body", b"")
            if len(body) + len(chunk) > BODY_LIMIT:
                await JSONResponse({"detail": "body_too_large"}, status_code=413)(scope, receive, send)
                return
            body.extend(chunk)
            if not event.get("more_body"):
                break

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            result = {"type": "http.request", "body": bytes(body), "more_body": False}
            body = None
            return result

        await self.app(scope, replay, send)


def create_app(service, *, manage_workers=True):
    config = service.config
    digests = {name: sha256(secret(policy.key_file).encode()).digest() for name, policy in config.clients.items()}
    if len(set(digests.values())) != len(digests) or any(name.startswith("!") for name in digests):
        raise ValueError("client_names_and_keys_must_be_distinct")
    rates = {name: deque() for name in digests}
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(_):
        if manage_workers:
            service.start()
        try:
            yield
        finally:
            if manage_workers:
                await service.close()

    app = FastAPI(title="WeChat Service", lifespan=lifespan)
    app.add_middleware(BodyLimit)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, _exc):
        return JSONResponse({"detail": "invalid_request"}, status_code=422)

    def authorize(permission):
        async def allow(auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
            digest = sha256(auth.credentials.encode()).digest() if auth else b""
            name = next((key for key, value in digests.items() if compare_digest(value, digest)), None)
            if name is None:
                raise HTTPException(401, "authentication_required", headers={"WWW-Authenticate": "Bearer"})
            policy = config.clients[name]
            if permission not in policy.permissions:
                raise HTTPException(403, "permission_denied")
            bucket, now = rates[name], monotonic()
            while bucket and now - bucket[0] >= 60:
                bucket.popleft()
            if len(bucket) >= policy.rate_per_minute:
                raise HTTPException(429, "client_rate_limit", headers={"Retry-After": "60"})
            bucket.append(now)
            return name

        return allow

    @app.get("/healthz")
    async def health():
        healthy = not service.failed()
        return JSONResponse({"alive": healthy}, status_code=200 if healthy else 503)

    @app.get("/readyz")
    async def ready():
        value = service.status()["ready"]
        return JSONResponse({"ready": value}, status_code=200 if value else 503)

    @app.get("/api/v1/status")
    async def status(_client: str = Depends(authorize("status"))):
        return service.status()

    @app.post("/api/v1/notifications", status_code=202)
    async def submit(body: Notification, client: str = Depends(authorize("submit"))):
        if body.source is not None and body.source != client:
            raise HTTPException(403, "source_mismatch")
        binding = service.binding
        if not binding:
            raise HTTPException(503, "wechat_unbound")
        message = "\n".join(form for form in (body.title, body.message) if form)
        try:
            ident = service.store.enqueue(client, body.idempotency_key or uuid4().hex, binding.bot, binding.owner,
                                          body.level, message, config.message_chars)
        except Conflict:
            raise HTTPException(409, "idempotency_conflict") from None
        return service.store.summarize(ident, client)

    @app.get("/api/v1/notifications/{ident}")
    async def lookup(ident: str, client: str = Depends(authorize("read"))):
        result = service.store.summarize(ident, client)
        if result is None:
            raise HTTPException(404, "notification_not_found")
        return result

    return app
