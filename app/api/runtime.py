from app.inference import InferenceContext, InferenceError, public_error, test_inference
from pathlib import Path
import copy
import threading
import time

from fastapi.templating import Jinja2Templates


templates = Jinja2Templates(directory="app/templates")

DOCS_DIR = Path("app/docs/transcripciones")
CSV_DIR = Path("app/docs/csv")
MARKDOWN_DIR = Path("app/docs/markdown")
ALLOWED_DOC_EXTENSIONS = {".doc", ".docx", ".pdf"}

WORKFLOW_LOCK = threading.RLock()
WORKFLOW_STATE = {
    "project_id": None,
    "job_id": None,
    "running": False,
    "status": "idle",
    "message": "Sin codificación activa",
    "started_at": None,
    "finished_at": None,
    "summary": {
        "total": 0,
        "processed": 0,
        "completed": 0,
        "errors": 0,
        "processing": 0,
        "pending": 0,
    },
    "files": [],
    "logs": [],
    "inference": None,
}


def clean_filename_stem(filename: str, max_len: int = 50) -> str:
    stem = Path(filename).stem
    clean_name = "".join(c for c in stem if c.isalnum() or c in (" ", "-", "_"))
    clean_name = clean_name.strip()[:max_len]
    return clean_name or "archivo"


def list_files(directory: Path, allowed_extensions: set[str]) -> list[dict]:
    directory.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []

    for file_path in directory.iterdir():
        if (
            not file_path.is_file()
            or file_path.suffix.lower() not in allowed_extensions
        ):
            continue

        stats = file_path.stat()
        items.append(
            {
                "name": file_path.name,
                "size": stats.st_size,
                "modified_at": stats.st_mtime,
            }
        )

    items.sort(key=lambda x: x["modified_at"], reverse=True)
    return items


def remove_stale_markdown_files() -> int:
    """Elimina Markdown huérfanos cuando ya no existe su transcripción fuente."""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)

    active_document_stems = {
        file_path.stem
        for file_path in DOCS_DIR.iterdir()
        if file_path.is_file() and file_path.suffix.lower() in ALLOWED_DOC_EXTENSIONS
    }
    deleted = 0

    for markdown_path in MARKDOWN_DIR.iterdir():
        if (
            markdown_path.is_file()
            and markdown_path.suffix.lower() == ".md"
            and markdown_path.stem not in active_document_stems
        ):
            markdown_path.unlink()
            deleted += 1

    return deleted


def snapshot_workflow_state() -> dict:
    with WORKFLOW_LOCK:
        return {
            "project_id": WORKFLOW_STATE.get("project_id"),
            "success": True,
            "inference": WORKFLOW_STATE.get("inference"),
            "job_id": WORKFLOW_STATE["job_id"],
            "running": WORKFLOW_STATE["running"],
            "status": WORKFLOW_STATE["status"],
            "message": WORKFLOW_STATE["message"],
            "started_at": WORKFLOW_STATE["started_at"],
            "finished_at": WORKFLOW_STATE["finished_at"],
            "summary": dict(WORKFLOW_STATE["summary"]),
            "files": [dict(item) for item in WORKFLOW_STATE["files"]],
            "logs": [dict(item) for item in WORKFLOW_STATE["logs"]],
        }


def persist_workflow_state():
    from app.database import Session, Execution
    with WORKFLOW_LOCK:
        if not WORKFLOW_STATE.get("project_id"):
            return
        state = copy.deepcopy(WORKFLOW_STATE)
    with Session.begin() as db:
        job = db.get(Execution, state["job_id"])
        if job:
            job.snapshot = state


def append_workflow_log(message: str, level: str = "info") -> None:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    entry = {"timestamp": timestamp, "level": level, "message": message}
    print(f"[workflow][{timestamp}][{level}] {message}")

    with WORKFLOW_LOCK:
        WORKFLOW_STATE["logs"].append(entry)
        if len(WORKFLOW_STATE["logs"]) > 500:
            WORKFLOW_STATE["logs"] = WORKFLOW_STATE["logs"][-500:]
        persist_workflow_state()


def read_latest_csv_text() -> str:
    csv_files = list_files(CSV_DIR, {".csv"})
    if not csv_files:
        raise FileNotFoundError("No se encontró archivo CSV para codificar.")

    latest_csv_name = csv_files[0]["name"]
    csv_path = CSV_DIR / latest_csv_name
    return csv_path.read_text(encoding="utf-8", errors="ignore")


def set_summary_from_files(file_items: list[dict]) -> dict:
    total = len(file_items)
    completed = sum(1 for f in file_items if f["status"] == "completed")
    errors = sum(1 for f in file_items if f["status"] == "error")
    processing = sum(1 for f in file_items if f["status"] == "processing")
    pending = sum(1 for f in file_items if f["status"] == "pending")
    processed = completed + errors

    return {
        "total": total,
        "processed": processed,
        "completed": completed,
        "errors": errors,
        "processing": processing,
        "pending": pending,
    }


def run_workflow_job(job_id: str, contexto_estudio: str, inference: InferenceContext, project_id: str | None = None) -> None:
    try:
        check = test_inference(inference)
        if not check["success"]:
            failed = next(item for item in check["stages"] if not item["success"])
            raise InferenceError("Prueba previa fallida en " + failed["stage"] + ": " + failed["message"])
        from app.workflow.agentic_workflow import workflow_app
        from app.codebook import default_catalog

        with WORKFLOW_LOCK:
            if WORKFLOW_STATE["job_id"] != job_id:
                return
            WORKFLOW_STATE["status"] = "running"
            WORKFLOW_STATE["message"] = "Iniciando codificación por archivo..."
        append_workflow_log("Job iniciado. Preparando lectura de CSV y transcripciones.")

        if project_id:
            from app.database import Session, Execution, project_dirs
            with Session() as db:
                inputs = db.get(Execution, job_id).inputs
            csv_text = inputs["csv_text"]
            docs = inputs["documents"]
            docs_dir, _, markdown_dir, output_dir = project_dirs(project_id)
            output_dir = output_dir / job_id
            output_dir.mkdir(parents=True, exist_ok=True)
        else:
            csv_text = read_latest_csv_text()
        append_workflow_log("CSV leído correctamente.")
        if not project_id:
            docs = list_files(DOCS_DIR, ALLOWED_DOC_EXTENSIONS)
        append_workflow_log(f"Se detectaron {len(docs)} transcripción(es) para procesar.")

        with WORKFLOW_LOCK:
            if WORKFLOW_STATE["job_id"] != job_id:
                return

            WORKFLOW_STATE["files"] = [
                {"id": doc.get("id"), "name": doc["name"], "status": "pending", "error": None}
                for doc in docs
            ]
            WORKFLOW_STATE["summary"] = set_summary_from_files(
                WORKFLOW_STATE["files"]
            )
            WORKFLOW_STATE["message"] = "Iniciando codificación por archivo..."

        if not docs:
            with WORKFLOW_LOCK:
                if WORKFLOW_STATE["job_id"] != job_id:
                    return
                WORKFLOW_STATE["running"] = False
                WORKFLOW_STATE["status"] = "failed"
                WORKFLOW_STATE["message"] = "No hay transcripciones para codificar."
                WORKFLOW_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            append_workflow_log("No hay transcripciones para codificar.", "error")
            return

        for index, doc in enumerate(docs):
            doc_name = doc["name"]
            doc_path = (docs_dir if project_id else DOCS_DIR) / doc_name

            with WORKFLOW_LOCK:
                if WORKFLOW_STATE["job_id"] != job_id:
                    return
                WORKFLOW_STATE["files"][index]["status"] = "processing"
                WORKFLOW_STATE["summary"] = set_summary_from_files(
                    WORKFLOW_STATE["files"]
                )
                WORKFLOW_STATE["message"] = f"Codificando {doc_name}..."
            append_workflow_log(f"Iniciando archivo: {doc_name}")

            try:
                result = workflow_app.invoke(
                    {
                        **({"output_dir": str(output_dir), "markdown_dir": str(markdown_dir)} if project_id else {}),
                        "codebook": inputs["codebook"]["catalog"] if project_id else default_catalog(),
                        "csv_text": csv_text,
                        "md_text": "",
                        "document_path": str(doc_path),
                        "original_document_name": doc.get("original_name") or doc_name,
                        "contexto_estudio": contexto_estudio,
                        "coding_policy": inputs.get("coding_policy", {}) if project_id else {},
                        "matriz_vaciado_final": [],
                        "revision_matriz": {},
                    },
                    context=inference,
                )

                if project_id:
                    from app.database import Result, Document
                    from sqlalchemy import select
                    markdown = (result or {}).get("md_text", "")
                    with Session.begin() as db:
                        record = db.scalar(select(Document).where(Document.project_id == project_id, Document.name == doc_name))
                        if record:
                            record.markdown = markdown
                        db.add(Result(execution_id=job_id, document_name=doc_name,
                                      rows=(result or {}).get("revision_matriz", {}).get("rows", []),
                                      markdown=markdown, export_path=str(output_dir / (doc_path.stem + ".xlsx"))))

                with WORKFLOW_LOCK:
                    if WORKFLOW_STATE["job_id"] != job_id:
                        return
                    WORKFLOW_STATE["files"][index]["status"] = "completed"
                    WORKFLOW_STATE["files"][index]["error"] = None
                    WORKFLOW_STATE["summary"] = set_summary_from_files(
                        WORKFLOW_STATE["files"]
                    )
                append_workflow_log(f"Archivo completado: {doc_name}", "success")

            except Exception as workflow_error:
                with WORKFLOW_LOCK:
                    if WORKFLOW_STATE["job_id"] != job_id:
                        return
                    WORKFLOW_STATE["files"][index]["status"] = "error"
                    WORKFLOW_STATE["files"][index]["error"] = public_error(workflow_error)
                    WORKFLOW_STATE["summary"] = set_summary_from_files(
                        WORKFLOW_STATE["files"]
                    )
                append_workflow_log(
                    f"Error en archivo {doc_name}: {public_error(workflow_error)}", "error"
                )

        with WORKFLOW_LOCK:
            if WORKFLOW_STATE["job_id"] != job_id:
                return

            summary = WORKFLOW_STATE["summary"]
            WORKFLOW_STATE["running"] = False
            WORKFLOW_STATE["status"] = (
                "completed_with_errors" if summary["errors"] > 0 else "completed"
            )
            WORKFLOW_STATE["message"] = (
                f"Codificación finalizada: {summary['completed']} completados, {summary['errors']} con error."
            )
            WORKFLOW_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            persist_workflow_state()
        append_workflow_log(
            f"Job finalizado. Completados={summary['completed']} Errores={summary['errors']}.",
            "success" if summary["errors"] == 0 else "warning",
        )

    except Exception as e:
        with WORKFLOW_LOCK:
            if WORKFLOW_STATE["job_id"] != job_id:
                return
            WORKFLOW_STATE["running"] = False
            WORKFLOW_STATE["status"] = "failed"
            WORKFLOW_STATE["message"] = f"Error al ejecutar workflow: {public_error(e)}"
            WORKFLOW_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            persist_workflow_state()
        append_workflow_log(f"Error general del workflow: {public_error(e)}", "error")

    finally:
        persist_workflow_state()
