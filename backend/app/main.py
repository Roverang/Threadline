from fastapi import FastAPI

from app.config import get_settings
from app.routers import answers, auth, documents, health, search, workspaces

get_settings()  # fail at startup, not on the first request, if configuration is missing

app = FastAPI(
    title="Threadline API",
    version="0.1.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)
for module in (health, auth, workspaces, documents, search, answers):
    app.include_router(module.router, prefix="/api/v1")
