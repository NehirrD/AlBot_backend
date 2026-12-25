# Creates the FastAPI app, registers the feature routers and exception handlers,
# and serves as the application entry point.
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from core.config import settings
from core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from core.rabbitmq import declare_topology, get_broker
from core.redis import get_redis
from features.agent.router import router as agent_router
from features.auth.dependencies import CurrentUser, get_current_user, require_role
from features.auth.router import router as auth_router
from features.auth.zitadel import LOGIN_SCOPES
from features.chat.router import router as chat_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The API only publishes to RabbitMQ; it never consumes. Connect once at
    # startup, make sure the queues exist, and close the connection on shutdown.
    broker = get_broker()
    await broker.connect()
    await declare_topology(broker)
    try:
        yield
    finally:
        await broker.stop()
        await get_redis().aclose()  # used by the SSE endpoint; connects lazily on first use


app = FastAPI(
    lifespan=lifespan,
    swagger_ui_init_oauth={
        "clientId": settings.ZITADEL_CLIENT_ID,
        "usePkceWithAuthorizationCodeGrant": True,
        "scopes": LOGIN_SCOPES,
    },
)
# Lets the frontend, which runs on another origin, call the API from the browser.
# allow_credentials stays off: login uses the Authorization header, not cookies.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
)
app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(chat_router)


@app.exception_handler(UnauthorizedError)
async def unauthorized_handler(request: Request, exc: UnauthorizedError):
    return JSONResponse(status_code=401, content={"detail": str(exc)})


@app.exception_handler(ForbiddenError)
async def forbidden_handler(request: Request, exc: ForbiddenError):
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(NotFoundError)
async def not_found_handler(request: Request, exc: NotFoundError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ConflictError)
async def conflict_handler(request: Request, exc: ConflictError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ValidationError)
async def validation_handler(request: Request, exc: ValidationError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


# Test amacıyla geçici endpointler:
@app.get("/me")
async def me(user: CurrentUser = Depends(get_current_user)):
    return {"sub": user.sub, "email": user.email, "roles": sorted(user.roles)}


@app.get("/admin-only")
async def admin_only(user: CurrentUser = Depends(require_role("admin"))):
    return {"message": "Merhaba admin"}
