"""Relational persistence. Credentials never enter these models."""
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint, create_engine, event, inspect, select
from app.coding_policy import resolve_policy
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DATA_DIR = Path(os.environ.get("WORKFLOW_DATA_DIR", "data")).resolve()

class Base(DeclarativeBase):
    pass

class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300), default="")
    codebook_mode: Mapped[str] = mapped_column(String, default="default")
    codebook_catalog: Mapped[list | None] = mapped_column(JSON, nullable=True)
    codebook_name: Mapped[str | None] = mapped_column(String, nullable=True)
    codebook_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    context: Mapped[str] = mapped_column(Text, default="")
    coding_policy: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String, default=lambda: datetime.now(timezone.utc).isoformat())
    deleted: Mapped[bool] = mapped_column(default=False)

class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("project_id", "kind", "sha256"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    original_name: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    path: Mapped[str] = mapped_column(Text)
    size: Mapped[int]
    modified_at: Mapped[float]
    markdown: Mapped[str | None] = mapped_column(Text, nullable=True)

class Execution(Base):
    __tablename__ = "executions"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    context: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSON)
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String, default=lambda: datetime.now(timezone.utc).isoformat())

class Result(Base):
    __tablename__ = "results"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    execution_id: Mapped[str] = mapped_column(ForeignKey("executions.id"), index=True)
    document_name: Mapped[str] = mapped_column(String)
    rows: Mapped[list] = mapped_column(JSON)
    markdown: Mapped[str] = mapped_column(Text, default="")
    export_path: Mapped[str] = mapped_column(Text)


class ClassificationVariable(Base):
    __tablename__ = "classification_variables"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String)
    options: Mapped[list] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[str] = mapped_column(String, default=lambda: datetime.now(timezone.utc).isoformat())


class ClassificationValue(Base):
    __tablename__ = "classification_values"
    variable_id: Mapped[str] = mapped_column(ForeignKey("classification_variables.id", ondelete="CASCADE"), primary_key=True)
    # Keep values for retired documents so their historical exports can still be enriched.
    document_id: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[object] = mapped_column(JSON)

DATA_DIR.mkdir(parents=True, exist_ok=True)
engine = create_engine("sqlite:///" + str(DATA_DIR / "workflow.sqlite3"), connect_args={"check_same_thread": False, "timeout": 30})
@event.listens_for(engine, "connect")
def configure_sqlite(connection, _):
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
Session = sessionmaker(engine, expire_on_commit=False)

def project_dict(p):
    return {"id": p.id, "name": p.name, "description": p.description, "context": p.context,
            "coding_policy": resolve_policy(p.coding_policy).model_dump(), "createdAt": p.created_at}

def project_dirs(project_id):
    root = DATA_DIR / "projects" / project_id
    dirs = tuple(root / name for name in ("transcripciones", "csv", "markdown", "resultados"))
    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)
    return dirs

def init_database():
    Base.metadata.create_all(engine)
    # Existing SQLite projects retain evaluated-only coding. Safe to run repeatedly.
    with engine.begin() as connection:
        if "coding_policy" not in {column["name"] for column in inspect(connection).get_columns("projects")}:
            connection.exec_driver_sql("ALTER TABLE projects ADD COLUMN coding_policy JSON NOT NULL DEFAULT '{}'")
    with Session.begin() as db:
        for job in db.scalars(select(Execution)):
            if job.snapshot.get("running"):
                state = dict(job.snapshot)
                state.update(running=False, status="interrupted", message="Ejecución interrumpida al cerrar la aplicación. Puedes iniciar una nueva codificación.", finished_at=datetime.now(timezone.utc).isoformat())
                for item in state.get("files", []):
                    if item["status"] in ("pending", "processing"):
                        item["status"] = "error"
                        item["error"] = "Ejecución interrumpida."
                from app.api.runtime import set_summary_from_files
                state["summary"] = set_summary_from_files(state.get("files", []))
                job.snapshot = state
    import_legacy_files()

def import_legacy_files():
    """Import old shared folders once; retain the original files."""
    import hashlib
    import shutil
    marker = DATA_DIR / ".legacy-imported"
    if marker.exists():
        return
    sources = [(p, kind) for folder, kind in ((Path("app/docs/transcripciones"), "document"), (Path("app/docs/csv"), "csv")) if folder.exists() for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ({".csv"} if kind == "csv" else {".pdf", ".doc", ".docx"})]
    with Session.begin() as db:
        if sources:
            project = db.get(Project, "legacy-import")
            if project is None:
                project = Project(id="legacy-import", name="Proyecto importado", description="Archivos previos a la base de datos")
                db.add(project)
                db.flush()
            dirs = project_dirs(project.id)
            for source, kind in sources:
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                if db.scalar(select(Document).where(Document.project_id == project.id, Document.kind == kind, Document.sha256 == digest)):
                    continue
                dest = dirs[0 if kind == "document" else 1] / source.name
                shutil.copy2(source, dest)
                md = Path("app/docs/markdown") / (source.stem + ".md")
                db.add(Document(project_id=project.id, kind=kind, name=dest.name, original_name=source.name, sha256=digest, path=str(dest), size=dest.stat().st_size, modified_at=dest.stat().st_mtime, markdown=md.read_text() if md.exists() else None))
    marker.touch()
