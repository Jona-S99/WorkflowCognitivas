from pathlib import Path
import hashlib
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select, delete

from app.api.runtime import ALLOWED_DOC_EXTENSIONS, clean_filename_stem, WORKFLOW_LOCK
from app import database
from app.database import Document, project_dirs
from app.api.routes.projects import require_project, ensure_editable

router = APIRouter(prefix="/upload")


def file_dict(record):
    return {"name": record.name, "size": record.size, "modified_at": record.modified_at}


@router.get("/state")
def upload_state(project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session() as db:
        files = list(db.scalars(select(Document).where(Document.project_id == project_id).order_by(Document.modified_at.desc())))
        from app.interviews import interview_states
        documents = interview_states(db, project_id)
        return {"success": True, "documents": documents, "counts": {"pending": sum(d["status"] != "completed" for d in documents), "completed": sum(d["status"] == "completed" for d in documents)}, "csv": next((file_dict(f) for f in files if f.kind == "csv"), None)}


async def store_upload(file, project_id, kind):
    ensure_editable(project_id)
    extension = Path(file.filename or "").suffix.lower()
    allowed = {".csv"} if kind == "csv" else ALLOWED_DOC_EXTENSIONS
    if extension not in allowed:
        raise HTTPException(400, "Formato de archivo no permitido.")
    contents = await file.read()
    if not contents:
        raise HTTPException(400, "El archivo está vacío.")
    digest = hashlib.sha256(contents).hexdigest()
    directory = project_dirs(project_id)[1 if kind == "csv" else 0]
    # Unique physical names keep historical inputs intact across replacements.
    name = f"{clean_filename_stem(file.filename)}_{digest[:8]}_{uuid.uuid4().hex[:8]}{extension}"
    path = directory / name
    with WORKFLOW_LOCK, database.Session.begin() as db:
        ensure_editable(project_id)
        duplicate = db.scalar(select(Document).where(Document.project_id == project_id, Document.kind == kind, Document.sha256 == digest))
        if duplicate:
            return {"success": False, "duplicate": True, "message": f"Archivo duplicado: {duplicate.name}", "existing_file": duplicate.name}
        replaced = 0
        if kind == "csv":
            replaced = db.execute(delete(Document).where(Document.project_id == project_id, Document.kind == "csv")).rowcount
        path.write_bytes(contents)
        try:
            db.add(Document(project_id=project_id, kind=kind, name=name, original_name=file.filename, sha256=digest, path=str(path), size=len(contents), modified_at=path.stat().st_mtime))
            db.flush()
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"success": True, "filename": name, "original_filename": file.filename, "size": len(contents), "hash": digest, "replaced_count": replaced, "message": f"Archivo '{file.filename}' guardado."}


@router.post("/document")
async def upload_document(file: UploadFile = File(...), project_id: str = Depends(require_project)):
    return await store_upload(file, project_id, "document")


@router.post("/csv")
async def upload_csv(file: UploadFile = File(...), project_id: str = Depends(require_project)):
    return await store_upload(file, project_id, "csv")


def remove_uploads(project_id, kind, filename=None):
    ensure_editable(project_id)
    with WORKFLOW_LOCK, database.Session.begin() as db:
        ensure_editable(project_id)
        query = select(Document).where(Document.project_id == project_id, Document.kind == kind)
        if filename is not None:
            query = query.where(Document.name == filename)
        records = list(db.scalars(query))
        if filename is not None and not records:
            raise HTTPException(404, "Archivo no encontrado.")
        for record in records:
            db.delete(record)
    # Retain underlying inputs for execution history; remove them from active inputs.
    return {"success": True, "deleted_count": len(records), "deleted_markdown_count": 0, "deleted_markdown": False, "message": "Archivos retirados del proyecto."}


@router.delete("/document/{filename}")
def delete_document(filename: str, project_id: str = Depends(require_project)):
    return remove_uploads(project_id, "document", filename)


@router.delete("/documents")
def delete_documents(project_id: str = Depends(require_project)):
    return remove_uploads(project_id, "document")


@router.delete("/csv")
def delete_csv(project_id: str = Depends(require_project)):
    return remove_uploads(project_id, "csv")
