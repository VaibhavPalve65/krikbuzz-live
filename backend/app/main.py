from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.ask import router as ask_router
from app.api.routes.auth import router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.commentary import router as commentary_router
from app.api.routes.health import router as health_router
from app.api.routes.leaderboard import router as leaderboard_router
from app.api.routes.matches import router as matches_router
from app.api.routes.predictions import router as predictions_router
from app.api.routes.realtime import router as realtime_router
from app.core import config
from app.services.embedded_workers import EmbeddedWorkersRuntime


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage optional embedded workers for single-process deployments."""
    existing: EmbeddedWorkersRuntime | None = getattr(
        app.state, "embedded_workers", None
    )
    if not config.RUN_EMBEDDED_WORKERS:
        app.state.embedded_workers = None
        yield
        return

    if existing is not None and existing.started:
        yield
        return

    from app.db.session import engine

    runtime = EmbeddedWorkersRuntime(engine)
    app.state.embedded_workers = runtime
    try:
        runtime.start()
        yield
    finally:
        runtime.stop()
        app.state.embedded_workers = None


app = FastAPI(title="Krikbuzz Live API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(config.CORS_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(health_router, prefix="/api")
app.include_router(ask_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(commentary_router, prefix="/api")
app.include_router(matches_router, prefix="/api")
app.include_router(predictions_router, prefix="/api")
app.include_router(leaderboard_router)
app.include_router(realtime_router)
