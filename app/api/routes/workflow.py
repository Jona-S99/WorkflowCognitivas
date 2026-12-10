import copy
from pathlib import Path
import threading
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Request, HTTPException
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, SecretStr, Field
from app.inference import InferenceConfig, InferenceError, resolve_context, public_error, test_inference, list_local_models, check_connection
from app.coding_policy import CodingPolicy, resolve_policy


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str | None = None
    mode: Literal["pending", "selected"] = "pending"
    document_ids: list[str] = Field(default_factory=list)
    contexto_estudio: str = Field(default="", max_length=200000)
    coding_policy: CodingPolicy | None = None
    inference: InferenceConfig = InferenceConfig()
    api_key: SecretStr | None = None


def require_models(config):
    if not all(getattr(config, stage + "_model").strip() for stage in ("extraction", "coding", "review")):
        raise InferenceError("Selecciona un modelo para extracción, codificación y revisión.")


async def parse_request(request):
    try:
        return StartRequest.model_validate(await request.json())
    except Exception:
        # Do not publish Pydantic input values: they may contain a web credential.
        raise InferenceError("Configuración inválida. Revisa URL, modelos y bloques simultáneos (1–256).") from None


from app.api.runtime import (
    WORKFLOW_LOCK,
    WORKFLOW_STATE,
    append_workflow_log,
    run_workflow_job,
    persist_workflow_state,
)


router = APIRouter(prefix="/workflow")


@router.get("/inference-capabilities")
async def inference_capabilities(request: Request):
    return request.app.state.inference_settings.capabilities()


@router.post("/local-models")
async def local_models(request: Request):
    try:
        payload = await parse_request(request)
        context = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
        return {"success": True, "models": await run_in_threadpool(list_local_models, context)}
    except Exception as error:
        return {"success": False, "message": public_error(error), "models": []}


@router.post("/test-connection")
async def workflow_test_connection(request: Request):
    try:
        payload = await parse_request(request)
        context = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
        return await run_in_threadpool(check_connection, context)
    except Exception as error:
        return {"success": False, "message": public_error(error)}


@router.post("/test-inference")
async def workflow_test_inference(request: Request):
    try:
        payload = await parse_request(request)
        require_models(payload.inference)
        context = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
        return await run_in_threadpool(test_inference, context)
    except Exception as error:
        return {"success": False, "message": public_error(error), "stages": []}


@router.post("/start")
async def workflow_start(request: Request):
    try:
        payload = await parse_request(request)
        require_models(payload.inference)
        inference = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
    except Exception as error:
        return {"success": False, "message": public_error(error)}
    contexto_estudio = payload.contexto_estudio.strip()

    if not contexto_estudio:
        return {
            "success": False,
            "message": "Debes ingresar el contexto del estudio antes de codificar.",
        }

    from app.api.routes.projects import require_project
    from app.database import Session, Project, Document, Execution
    from sqlalchemy import select
    project_id = require_project(payload.project_id or "")

    with WORKFLOW_LOCK:
        require_project(project_id)
        if WORKFLOW_STATE["running"]:
            return {"success": False, "running": True, "message": "Ya existe una codificación en curso."}
        # Mutations use the same lock, so each job captures a coherent input set.
        with Session() as db:
            from app.codebook import effective_book
            try:
                project = db.get(Project, project_id)
                codebook = copy.deepcopy(effective_book(project))
                coding_policy = (payload.coding_policy or resolve_policy(project.coding_policy)).model_dump()
            except ValueError as error:
                return {"success": False, "message": str(error)}
            records = list(db.scalars(select(Document).where(Document.project_id == project_id).order_by(Document.modified_at.desc())))
            from app.interviews import interview_states
            states = interview_states(db, project_id)
            if payload.mode == "selected":
                chosen = set(payload.document_ids)
                eligible = {d["id"] for d in states if d["download_url"]}
                if not chosen or not chosen.issubset(eligible):
                    return {"success": False, "message": "Selecciona entrevistas del proyecto con resultados previos válidos."}
            else:
                if payload.document_ids:
                    return {"success": False, "message": "La selección requiere el modo selected."}
                chosen = {d["id"] for d in states if d["status"] != "completed"}
            docs = [{"id": r.id, "name": r.name, "original_name": r.original_name, "hash": r.sha256} for r in records if r.kind == "document" and r.id in chosen]
            csv_files = [r for r in records if r.kind == "csv"]
            if not docs:
                return {"success": False, "message": "No hay entrevistas pendientes o seleccionadas para codificar."}
            if not csv_files:
                return {"success": False, "message": "No hay CSV cargado para codificar."}
            csv_text = Path(csv_files[0].path).read_text(encoding="utf-8", errors="ignore")

        job_id = str(uuid.uuid4())
        WORKFLOW_STATE["project_id"] = project_id
        WORKFLOW_STATE["job_id"] = job_id
        WORKFLOW_STATE["running"] = True
        WORKFLOW_STATE["status"] = "starting"
        WORKFLOW_STATE["message"] = "Iniciando codificación..."
        WORKFLOW_STATE["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        WORKFLOW_STATE["finished_at"] = None
        WORKFLOW_STATE["files"] = []
        WORKFLOW_STATE["logs"] = []
        WORKFLOW_STATE["inference"] = inference.config.model_dump()
        WORKFLOW_STATE["summary"] = {
            "total": 0,
            "processed": 0,
            "completed": 0,
            "errors": 0,
            "processing": 0,
            "pending": 0,
        }
        try:
            with Session.begin() as db:
                db.get(Project, project_id).context = contexto_estudio
                db.get(Project, project_id).coding_policy = coding_policy
                db.add(Execution(id=job_id, project_id=project_id, context=contexto_estudio,
                                 snapshot=copy.deepcopy(WORKFLOW_STATE), inputs={"mode": payload.mode, "coding_policy": coding_policy, "codebook": codebook, "documents": docs, "csv_text": csv_text, "csv_name": csv_files[0].name, "csv_hash": csv_files[0].sha256}))
        except Exception:
            WORKFLOW_STATE["running"] = False
            WORKFLOW_STATE["status"] = "failed"
            raise
    append_workflow_log("Solicitud de codificación recibida desde la interfaz.")
    append_workflow_log("Preguntas que reciben código: " + ("evaluadas y sondeos." if coding_policy["code_probes"] else "solo evaluadas."))
    cfg = inference.config
    append_workflow_log(f"Motor={cfg.mode}/{cfg.profile if cfg.mode == 'local' else 'openai'}; modelos={cfg.extraction_model}, {cfg.coding_model}, {cfg.review_model}; bloques simultáneos={cfg.local_concurrency if cfg.mode == 'local' else 'todos'}.")

    try:
        threading.Thread(
            target=run_workflow_job,
            args=(job_id, contexto_estudio, inference, project_id),
            daemon=True,
        ).start()
    except Exception:
        with WORKFLOW_LOCK:
            WORKFLOW_STATE.update(running=False, status="failed", message="No se pudo iniciar la ejecución. Intenta nuevamente.", finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            persist_workflow_state()
        return {"success": False, "message": WORKFLOW_STATE["message"]}

    return {
        "success": True,
        "job_id": job_id,
        "message": "Codificación iniciada.",
    }


@router.get("/status")
async def workflow_status(project: str | None = None):
    from app.api.routes.projects import require_project
    from app.database import Session, Execution
    from sqlalchemy import select
    if project is None:
        raise HTTPException(422, "Selecciona un proyecto.")
    require_project(project)
    with Session() as db:
        job = db.scalar(select(Execution).where(Execution.project_id == project).order_by(Execution.created_at.desc()))
        if job:
            return {"success": True, **job.snapshot}
    return {"success": True, "project_id": project, "job_id": None, "running": False, "status": "idle", "message": "Sin codificación activa", "files": [], "logs": [], "summary": {}, "inference": None}
