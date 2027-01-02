from fastapi import Depends, FastAPI

from app.config import get_settings
from app.deps import demo_guard
from app.routers import (
    answers,
    auth,
    connectors,
    documents,
    health,
    members,
    search,
    workspaces,
)

settings = get_settings()  # fail at startup, not on the first request, if configuration is missing

app = FastAPI(
    title="Threadline API",
    version="0.1.0",
    docs_url=None if settings.demo_mode else "/api/docs",
    redoc_url=None,
    openapi_url=None if settings.demo_mode else "/api/openapi.json",
)
routers = [
    module.router
    for module in (health, auth, workspaces, members, documents, connectors, search, answers)
]
for router in (*routers, members.invitations, connectors.callbacks):
    app.include_router(router, prefix="/api/v1", dependencies=[Depends(demo_guard)])
