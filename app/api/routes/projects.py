from pathlib import Path
import shutil

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, delete

from app import database
from app.database import Project, Document, Execution, Result, project_dict
from app.api.runtime import WORKFLOW_LOCK, WORKFLOW_STATE
from app.coding_policy import CodingPolicy, resolve_policy

router = APIRouter(prefix="/api/projects")


def require_project(project: str) -> str:
    with database.Session() as db:
        record = db.get(Project, project)
        if record is None or record.deleted:
            raise HTTPException(404, "Proyecto no encontrado.")
    return project


def ensure_editable(project_id):
    with WORKFLOW_LOCK:
        require_project(project_id)
        if WORKFLOW_STATE.get("project_id") == project_id and WORKFLOW_STATE["running"]:
            raise HTTPException(409, "Espera a que termine la codificación para modificar los archivos o eliminar el proyecto.")


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=300)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Escribe un nombre.")
        return value.strip()


class ProjectUpdate(BaseModel):
    context: str = Field(default="", max_length=200000)
    coding_policy: CodingPolicy = Field(default_factory=CodingPolicy)


@router.get("")
def projects():
    with database.Session() as db:
        return {"success": True, "projects": [project_dict(p) for p in db.scalars(select(Project).where(Project.deleted == False).order_by(Project.created_at.desc()))]}


@router.get("/summary")
def project_summary():
    from app.interviews import interview_states
    counts = {"pending": 0, "running": 0, "completed": 0, "attention": 0}
    active = []
    # Use live state while a job is starting or finishing, before its snapshot is saved.
    with WORKFLOW_LOCK, database.Session() as db:
        latest = select(Execution.snapshot).where(
            Execution.project_id == Project.id
        ).order_by(Execution.created_at.desc(), Execution.id.desc()).limit(1).scalar_subquery()
        rows = db.execute(select(Project.id, Project.name, latest).where(Project.deleted == False)).all()
        for project_id, name, snapshot in rows:
            state = snapshot or {}
            if WORKFLOW_STATE.get("project_id") == project_id and WORKFLOW_STATE.get("job_id"):
                state = WORKFLOW_STATE
            status = state.get("status", "idle")
            interviews = interview_states(db, project_id)
            if state.get("running"):
                key = "running"
                active.append({"id": project_id, "name": name})
            elif any(d["status"] == "error" for d in interviews):
                key = "attention"
            elif any(d["status"] != "completed" for d in interviews):
                key = "pending"
            elif status == "completed":
                key = "completed"
            elif status in {"failed", "completed_with_errors", "interrupted"}:
                key = "attention"
            else:
                key = "pending"
            counts[key] += 1
    return {"success": True, "total": len(rows), "counts": counts, "active": active}


@router.post("", status_code=201)
def create_project(payload: ProjectCreate):
    with database.Session.begin() as db:
        project = Project(**payload.model_dump())
        db.add(project)
        db.flush()
        return {"success": True, "project": project_dict(project)}


@router.get("/{project}")
def get_project(project_id: str = Depends(require_project)):
    with database.Session() as db:
        return {"success": True, "project": project_dict(db.get(Project, project_id))}


@router.patch("/{project}")
def update_project(payload: ProjectUpdate, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session.begin() as db:
        if "coding_policy" in payload.model_fields_set:
            ensure_editable(project_id)
        project = db.get(Project, project_id)
        if "context" in payload.model_fields_set:
            project.context = payload.context
        if "coding_policy" in payload.model_fields_set:
            project.coding_policy = payload.coding_policy.model_dump()
        return {"success": True, "project": project_dict(project)}


@router.delete("/{project}")
def delete_project(project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK:
        ensure_editable(project_id)
        try:
            with database.Session.begin() as db:
                execution_ids = select(Execution.id).where(Execution.project_id == project_id)
                db.execute(delete(Result).where(Result.execution_id.in_(execution_ids)))
                db.execute(delete(Execution).where(Execution.project_id == project_id))
                db.execute(delete(Document).where(Document.project_id == project_id))
                db.execute(delete(Project).where(Project.id == project_id))

                # Include replaced/removed inputs and all historical exports.
                project_root = database.DATA_DIR / "projects" / project_id
                if project_root.exists() or project_root.is_symlink():
                    shutil.rmtree(project_root)
        except OSError as error:
            # Keep the database records if filesystem cleanup fails, so deletion
            # can be retried instead of leaving inaccessible project files.
            raise HTTPException(500, "No se pudieron eliminar todos los archivos del proyecto. Revisa los permisos e inténtalo de nuevo.") from error

        if WORKFLOW_STATE.get("project_id") == project_id:
            from app.api.runtime import set_summary_from_files
            WORKFLOW_STATE.update(
                project_id=None, job_id=None, running=False, status="idle",
                message="Sin codificación activa", started_at=None, finished_at=None,
                files=[], logs=[], inference=None, summary=set_summary_from_files([]),
            )
    return {"success": True, "message": "Proyecto eliminado definitivamente."}


@router.get("/{project}/executions")
def history(project_id: str = Depends(require_project)):
    with database.Session() as db:
        return {"success": True, "executions": [{"id": e.id, "context": e.context, **e.snapshot, "codebook": e.inputs.get("codebook"),
                "coding_policy": resolve_policy(e.inputs.get("coding_policy")).model_dump()}
                for e in db.scalars(select(Execution).where(Execution.project_id == project_id).order_by(Execution.created_at.desc()))]}


@router.get("/{project}/executions/{execution_id}/results")
def results(execution_id: str, project_id: str = Depends(require_project)):
    with database.Session() as db:
        execution = db.get(Execution, execution_id)
        if not execution or execution.project_id != project_id:
            raise HTTPException(404, "Ejecución no encontrada.")
        return {"success": True, "results": [{"id": r.id, "document": r.document_name, "rows": r.rows, "markdown": r.markdown, "download_url": f"/api/projects/{project_id}/results/{r.id}/download"} for r in db.scalars(select(Result).where(Result.execution_id == execution_id))]}


@router.get("/{project}/results/{result_id}/download")
def download(result_id: str, project_id: str = Depends(require_project)):
    with database.Session() as db:
        record = db.scalar(select(Result).join(Execution, Execution.id == Result.execution_id).where(Result.id == result_id, Execution.project_id == project_id))
        if record is None or not Path(record.export_path).is_file():
            raise HTTPException(404, "Resultado no encontrado.")
        return FileResponse(record.export_path, filename=Path(record.export_path).name)
