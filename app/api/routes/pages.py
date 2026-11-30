from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.api.runtime import templates


router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(
        "home.html",
        {"request": request, "titulo_page": "Workflow EC - Inicio"},
    )


@router.get("/config", response_class=HTMLResponse)
async def config_page(request: Request, project: str | None = None):
    from app.database import Session, Project
    with Session() as db:
        record = db.get(Project, project) if project else None
    if record is None or record.deleted:
        return RedirectResponse(url="/projects", status_code=303)
    return templates.TemplateResponse(
        "config.html",
        {"request": request, "titulo_page": "Workflow EC - Configuración"},
    )


@router.get("/projects", response_class=HTMLResponse)
async def projects_page(request: Request):
    return templates.TemplateResponse(
        "projects.html",
        {"request": request, "titulo_page": "Workflow EC - Proyectos"},
    )


@router.get("/workflow", response_class=HTMLResponse)
async def workflow_page(request: Request):
    return templates.TemplateResponse(
        "workflow.html",
        {"request": request, "titulo_page": "Workflow EC - Flujo"},
    )
