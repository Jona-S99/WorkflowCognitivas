from contextlib import asynccontextmanager
from app.inference import ServerSettings
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes.pages import router as pages_router
from app.api.routes.uploads import router as uploads_router
from app.api.routes.workflow import router as workflow_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.database import init_database
    init_database()
    app.state.inference_settings = ServerSettings.load()
    from app.observability import configure_observability, shutdown_observability
    provider = configure_observability(app.state.inference_settings.phoenix_enabled,
                                       app.state.inference_settings.phoenix_endpoint)
    try:
        yield
    finally:
        shutdown_observability(provider)


app = FastAPI(title="Agente EC", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

from app.api.routes.projects import router as projects_router
app.include_router(projects_router)
app.include_router(pages_router)
app.include_router(uploads_router)
app.include_router(workflow_router)

from app.api.routes.codebooks import router as codebooks_router
app.include_router(codebooks_router)

from app.api.routes.classification import router as classification_router
app.include_router(classification_router)
