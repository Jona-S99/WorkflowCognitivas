"""Codebook configuration is separate from questionnaire uploads."""
import hashlib
from typing import Literal
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response, JSONResponse
from pydantic import BaseModel

from app import database
from app.database import Project
from app.api.runtime import WORKFLOW_LOCK
from app.api.routes.projects import require_project, ensure_editable
from app.codebook import CatalogError, parse_catalog, project_book, template_bytes

router = APIRouter()


@router.get('/api/codebooks/template')
def template():
    return Response(template_bytes(), media_type='text/csv; charset=utf-8', headers={'Content-Disposition': 'attachment; filename="libro_codigos.csv"'})


@router.get('/api/projects/{project}/codebook')
def state(project_id: str = Depends(require_project)):
    with database.Session() as db:
        return {'success': True, **project_book(db.get(Project, project_id))}


class Mode(BaseModel):
    mode: Literal['default', 'custom']


@router.patch('/api/projects/{project}/codebook')
def select_mode(payload: Mode, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK:
        ensure_editable(project_id)
        with database.Session.begin() as db:
            project = db.get(Project, project_id)
            project.codebook_mode = payload.mode
            db.flush()
            return {'success': True, **project_book(project)}


@router.post('/api/projects/{project}/codebook')
async def upload(file: UploadFile = File(...), project_id: str = Depends(require_project)):
    # Read outside the lock, then recheck project and running state before persisting.
    content = await file.read(5 * 1024 * 1024 + 1)
    with WORKFLOW_LOCK:
        ensure_editable(project_id)
        try:
            if len(content) > 5 * 1024 * 1024:
                raise CatalogError([{'row': None, 'column': None, 'message': 'El archivo supera los 5 MB.'}])
            catalog = parse_catalog(content)
        except CatalogError as error:
            return JSONResponse(status_code=422, content={'success': False, 'message': 'No se reemplazó el libro activo', 'errors': error.errors})
        with database.Session.begin() as db:
            project = db.get(Project, project_id)
            project.codebook_catalog = catalog
            project.codebook_name = Path(file.filename or 'libro.csv').name
            project.codebook_hash = hashlib.sha256(content).hexdigest()
            project.codebook_mode = 'custom'
            db.flush()
            return {'success': True, 'message': 'Libro de códigos activado.', **project_book(project)}
