import threading
import time
import uuid

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, SecretStr
from app.inference import InferenceConfig, InferenceError, resolve_context, public_error, test_inference


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contexto_estudio: str = ""
    inference: InferenceConfig = InferenceConfig()
    api_key: SecretStr | None = None


async def parse_request(request):
    try:
        return StartRequest.model_validate(await request.json())
    except Exception:
        # Do not publish Pydantic input values: they may contain a web credential.
        raise InferenceError("Configuración inválida. Revisa URL, modelos y bloques simultáneos (1–256).") from None


from app.api.runtime import (
    ALLOWED_DOC_EXTENSIONS,
    CSV_DIR,
    DOCS_DIR,
    WORKFLOW_LOCK,
    WORKFLOW_STATE,
    append_workflow_log,
    list_files,
    remove_stale_markdown_files,
    run_workflow_job,
    snapshot_workflow_state,
)


router = APIRouter(prefix="/workflow")


@router.get("/inference-capabilities")
async def inference_capabilities(request: Request):
    return request.app.state.inference_settings.capabilities()


@router.post("/test-inference")
async def workflow_test_inference(request: Request):
    try:
        payload = await parse_request(request)
        context = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
        return await run_in_threadpool(test_inference, context)
    except Exception as error:
        return {"success": False, "message": public_error(error), "stages": []}


@router.post("/start")
async def workflow_start(request: Request):
    try:
        payload = await parse_request(request)
        inference = resolve_context(payload.inference, payload.api_key, request.app.state.inference_settings)
    except Exception as error:
        return {"success": False, "message": public_error(error)}
    contexto_estudio = payload.contexto_estudio.strip()

    if not contexto_estudio:
        return {
            "success": False,
            "message": "Debes ingresar el contexto del estudio antes de codificar.",
        }

    # Los Markdown son derivados de las transcripciones. Si una carga se borró,
    # el workflow no debe arrancar con restos de conversiones anteriores.
    removed_markdown = remove_stale_markdown_files()
    if removed_markdown:
        append_workflow_log(
            f"Se eliminaron {removed_markdown} Markdown huérfano(s) antes de codificar.",
            "warning",
        )

    docs = list_files(DOCS_DIR, ALLOWED_DOC_EXTENSIONS)
    csv_files = list_files(CSV_DIR, {".csv"})

    if not docs:
        return {
            "success": False,
            "message": "No hay transcripciones cargadas para codificar.",
        }
    if not csv_files:
        return {"success": False, "message": "No hay CSV cargado para codificar."}

    with WORKFLOW_LOCK:
        if WORKFLOW_STATE["running"]:
            return {
                "success": False,
                "running": True,
                "message": "Ya existe una codificación en curso.",
            }

        job_id = str(uuid.uuid4())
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
    append_workflow_log("Solicitud de codificación recibida desde la interfaz.")
    cfg = inference.config
    append_workflow_log(f"Motor={cfg.mode}/{cfg.profile if cfg.mode == 'local' else 'openai'}; modelos={cfg.extraction_model}, {cfg.coding_model}, {cfg.review_model}; bloques simultáneos={cfg.local_concurrency if cfg.mode == 'local' else 'todos'}.")

    threading.Thread(
        target=run_workflow_job,
        args=(job_id, contexto_estudio, inference),
        daemon=True,
    ).start()

    return {
        "success": True,
        "job_id": job_id,
        "message": "Codificación iniciada.",
    }


@router.get("/status")
async def workflow_status():
    return snapshot_workflow_state()
