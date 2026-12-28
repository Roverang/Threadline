from fastapi import Depends, FastAPI

from app.config import get_settings
from app.deps import demo_guard
from app.routers import answers, auth, documents, health, search, workspaces

settings = get_settings()  # fail at startup, not on the first request, if configuration is missing

app = FastAPI(
    title="Threadline API",
    version="0.1.0",
    docs_url=None if settings.demo_mode else "/api/docs",
    redoc_url=None,
    openapi_url=None if settings.demo_mode else "/api/openapi.json",
)
for module in (health, auth, workspaces, documents, search, answers):
    app.include_router(module.router, prefix="/api/v1", dependencies=[Depends(demo_guard)])
