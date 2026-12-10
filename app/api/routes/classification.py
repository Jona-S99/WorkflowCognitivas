"""Researcher-owned case attributes. Never supplied to the coding model."""
import io
import math
import unicodedata
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictStr, StrictInt, StrictFloat, field_validator, model_validator
from sqlalchemy import select

from app import database
from app.database import ClassificationVariable as Variable, ClassificationValue as Value, Document, Execution, Result
from app.api.routes.projects import require_project
from app.api.runtime import WORKFLOW_LOCK

router = APIRouter(prefix="/api/projects")


def normalized(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


class VariableInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["select", "number", "text"]
    options: list[str] = Field(default_factory=list, max_length=200)
    version: int | None = None
    confirm_loss: bool = False

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError("Escribe un nombre sin saltos de línea.")
        return value

    @model_validator(mode="after")
    def clean_options(self):
        self.options = [option.strip() for option in self.options]
        if self.kind != "select":
            self.options = []
        elif not self.options or any(not x or len(x) > 120 for x in self.options):
            raise ValueError("Agrega opciones de entre 1 y 120 caracteres.")
        if len({normalized(x) for x in self.options}) != len(self.options):
            raise ValueError("Las opciones no pueden repetirse.")
        return self


class ValueInput(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=10000)
    version: int
    value: StrictStr | StrictInt | StrictFloat | None


def variable_dict(variable):
    return {key: getattr(variable, key) for key in ("id", "name", "kind", "options", "version")}


def get_variable(db, project_id, variable_id):
    variable = db.get(Variable, variable_id)
    if variable is None or variable.project_id != project_id:
        raise HTTPException(404, "Variable no encontrada.")
    return variable


def check_version(variable, version):
    if version != variable.version:
        raise HTTPException(409, "La variable cambió. Actualiza la clasificación antes de guardar.")


def check_name(db, project_id, payload, exclude=None):
    for variable in db.scalars(select(Variable).where(Variable.project_id == project_id)):
        if variable.id != exclude and normalized(variable.name) == normalized(payload.name):
            raise HTTPException(422, "Ya existe una variable con ese nombre.")


@router.get("/{project}/classification")
def classification(project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session() as db:
        variables = list(db.scalars(select(Variable).where(Variable.project_id == project_id).order_by(Variable.created_at, Variable.id)))
        values = {}
        for item in db.scalars(select(Value).join(Variable).where(Variable.project_id == project_id)):
            values.setdefault(item.document_id, {})[item.variable_id] = item.value
        cases = [{"id": doc.id, "name": doc.original_name, "values": values.get(doc.id, {})}
                 for doc in db.scalars(select(Document).where(Document.project_id == project_id, Document.kind == "document").order_by(Document.modified_at, Document.id))]
        return {"variables": [variable_dict(v) for v in variables], "cases": cases}


@router.post("/{project}/classification/variables", status_code=201)
def create_variable(payload: VariableInput, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session.begin() as db:
        check_name(db, project_id, payload)
        variable = Variable(project_id=project_id, name=payload.name, kind=payload.kind, options=payload.options)
        db.add(variable)
        db.flush()
        return variable_dict(variable)


@router.patch("/{project}/classification/variables/{variable_id}")
def update_variable(variable_id: str, payload: VariableInput, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session.begin() as db:
        variable = get_variable(db, project_id, variable_id)
        check_version(variable, payload.version)
        check_name(db, project_id, payload, variable_id)
        values = list(db.scalars(select(Value).where(Value.variable_id == variable_id)))
        lost = [v for v in values if variable.kind != payload.kind or (payload.kind == "select" and v.value not in payload.options)]
        if lost and not payload.confirm_loss:
            raise HTTPException(409, {"message": f"Este cambio borrará {len(lost)} valores. ¿Continuar?", "requires_confirmation": True})
        for item in lost:
            db.delete(item)
        variable.name, variable.kind, variable.options = payload.name, payload.kind, payload.options
        variable.version += 1
        return variable_dict(variable)


@router.delete("/{project}/classification/variables/{variable_id}")
def delete_variable(variable_id: str, version: int, confirm_loss: bool = False, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session.begin() as db:
        variable = get_variable(db, project_id, variable_id)
        check_version(variable, version)
        values = list(db.scalars(select(Value).where(Value.variable_id == variable_id)))
        if values and not confirm_loss:
            raise HTTPException(409, {"message": f"Se eliminarán la variable y sus {len(values)} valores. ¿Continuar?", "requires_confirmation": True})
        db.delete(variable)
        return {"success": True}


@router.put("/{project}/classification/variables/{variable_id}/values")
def save_values(variable_id: str, payload: ValueInput, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session.begin() as db:
        variable = get_variable(db, project_id, variable_id)
        check_version(variable, payload.version)
        ids = set(payload.document_ids)
        found = set(db.scalars(select(Document.id).where(Document.project_id == project_id, Document.kind == "document", Document.id.in_(ids))))
        if found != ids:
            raise HTTPException(404, "Uno o más casos ya no están disponibles en este proyecto.")
        value = payload.value
        if value is not None:
            if variable.kind == "number":
                try:
                    valid_number = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
                except OverflowError:
                    valid_number = False
                if not valid_number:
                    raise HTTPException(422, "Escribe un número válido.")
            elif not isinstance(value, str) or not value.strip() or len(value) > 2000:
                raise HTTPException(422, "Escribe un valor de entre 1 y 2000 caracteres.")
            elif variable.kind == "select" and value not in variable.options:
                raise HTTPException(422, "Selecciona una de las opciones de la variable.")
        for document_id in ids:
            record = db.get(Value, (variable_id, document_id))
            if value is None:
                if record is not None:
                    db.delete(record)
            elif record is None:
                db.add(Value(variable_id=variable_id, document_id=document_id, value=value))
            else:
                record.value = value
        return {"success": True}


def result_case(db, execution, record):
    inputs = execution.inputs.get("documents", [])
    item = next((d for d in inputs if d.get("name") == record.document_name), None)
    if item and item.get("id"):
        return item["id"], item.get("original_name") or record.document_name
    doc = db.scalar(select(Document).where(Document.project_id == execution.project_id, Document.name == record.document_name, Document.kind == "document"))
    return (doc.id, doc.original_name) if doc else (None, record.document_name)


@router.get("/{project}/results/{result_id}/classification-preview")
def export_preview(result_id: str, project_id: str = Depends(require_project)):
    with WORKFLOW_LOCK, database.Session() as db:
        record = db.scalar(select(Result).join(Execution).where(Result.id == result_id, Execution.project_id == project_id))
        if record is None:
            raise HTTPException(404, "Resultado no encontrado.")
        case_id, name = result_case(db, db.get(Execution, record.execution_id), record)
        values = {v.variable_id: v.value for v in db.scalars(select(Value).join(Variable).where(Variable.project_id == project_id, Value.document_id == case_id))} if case_id else {}
        return {"case_id": case_id, "name": name, "rows": len(record.rows), "values": values}


@router.get("/{project}/results/{result_id}/classification-export")
def export_classification(result_id: str, variable_ids: list[str] = Query(default=[]), project_id: str = Depends(require_project)):
    # Build a fresh download in memory; historical rows and workbooks stay immutable.
    with WORKFLOW_LOCK, database.Session() as db:
        record = db.scalar(select(Result).join(Execution).where(Result.id == result_id, Execution.project_id == project_id))
        if record is None:
            raise HTTPException(404, "Resultado no encontrado.")
        execution = db.get(Execution, record.execution_id)
        case_id, name = result_case(db, execution, record)
        variables = [get_variable(db, project_id, vid) for vid in dict.fromkeys(variable_ids)]
        if not variables:
            raise HTTPException(422, "Selecciona al menos una variable.")
        attributes = {v.id: db.get(Value, (v.id, case_id)) if case_id else None for v in variables}
        rows = record.rows
        columns = list(dict.fromkeys(key for row in rows for key in row if key not in {"caso_id", "nombre_archivo"}))
        output = io.BytesIO()
        # Extend the application's existing XLSX export stack.
        import xlsxwriter
        with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}) as workbook:
            sheet = workbook.add_worksheet("Matriz")
            headers = ["caso_id", "nombre_archivo", *columns, *[f"clasificacion:{v.name}" for v in variables]]
            header_format = workbook.add_format({"bold": True, "bg_color": "#E4EEE9", "text_wrap": True, "valign": "top"})
            body_format = workbook.add_format({"text_wrap": True, "valign": "top"})
            sheet.write_row(0, 0, headers, header_format)
            for index, row in enumerate(rows, 1):
                sheet.write_row(index, 0, [case_id, name, *[row.get(col) for col in columns], *[attributes[v.id].value if attributes[v.id] else None for v in variables]], body_format)
            sheet.freeze_panes(1, 2)
            sheet.autofilter(0, 0, len(rows), len(headers) - 1)
            sheet.set_row(0, 32)
            sheet.set_column(0, 0, 38)
            sheet.set_column(1, 1, 32)
            sheet.set_column(2, len(headers) - 1, 24)
            dictionary = workbook.add_worksheet("Variables")
            dictionary.write_row(0, 0, ["Columna", "Tipo", "Opciones permitidas"], header_format)
            for index, variable in enumerate(variables, 1):
                dictionary.write_row(index, 0, [f"clasificacion:{variable.name}", {"select": "Selección única", "number": "Número", "text": "Texto"}[variable.kind], " · ".join(variable.options)], body_format)
            dictionary.write(len(variables) + 2, 0, "Los valores vacíos significan sin completar. Clasificación vigente al descargar.")
            dictionary.set_column(0, 0, 40)
            dictionary.set_column(1, 1, 22)
            dictionary.set_column(2, 2, 65)
            dictionary.freeze_panes(1, 0)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="matriz_clasificada_{result_id}.xlsx"'})
